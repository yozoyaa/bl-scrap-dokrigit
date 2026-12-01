"""Async HTTP/2 downloader engine powered by asyncio and httpx."""

import asyncio
import logging
from pathlib import Path
import random
import tempfile
import threading
import time
from typing import Callable, Iterable, Optional

import httpx

from config import AppConfig
from core.downloader import (
    _EMPTY_HTTP_STATUSES,
    _RETRYABLE_HTTP_STATUSES,
    parse_manifest_payload,
)
from core.exceptions import (
    DownloaderError,
    EmptyResponseError,
    ImageValidationError,
    TransientDownloadError,
)
from core.organizer import DirectoryOrganizer
from core.validator import FileValidator
from models.document import (
    DiscoveryMode,
    DocumentResult,
    DocumentStatus,
    RunSummary,
    StudentDownloadResult,
    StudentStatus,
)
from models.student import Student

logger = logging.getLogger("downloader.async")


class AsyncDocumentDownloader:
    """Async HTTP/2 downloader with multiplexed connection pooling and trap resistance."""

    def __init__(
        self,
        config: AppConfig,
        organizer: DirectoryOrganizer,
        validator: FileValidator,
        cancel_event: Optional[threading.Event] = None,
        transport: Optional[httpx.AsyncBaseTransport] = None,
    ) -> None:
        self.config = config
        self.organizer = organizer
        self.validator = validator
        self.cancel_event = cancel_event or threading.Event()
        self.transport = transport

        self._manifest: Optional[dict[str, dict[str, str]]] = None
        self.effective_discovery_mode: str = DiscoveryMode.EXTENSION_FALLBACK.value
        self._discovery_initialized: bool = False

    def build_client(self) -> httpx.AsyncClient:
        """Create configured httpx.AsyncClient (HTTP/2 enabled for live network runs)."""
        headers = {"User-Agent": "StudentDocumentDownloader/1.0"}
        timeout = httpx.Timeout(
            connect=min(10.0, self.config.request_timeout),
            read=self.config.request_timeout,
            write=self.config.request_timeout,
            pool=self.config.request_timeout,
        )
        if self.transport is not None:
            return httpx.AsyncClient(
                transport=self.transport,
                timeout=timeout,
                follow_redirects=True,
                headers=headers,
            )

        limits = httpx.Limits(
            max_connections=max(self.config.max_workers, 20),
            max_keepalive_connections=min(self.config.max_workers, 64),
            keepalive_expiry=30.0,
        )
        return httpx.AsyncClient(
            http2=True,
            limits=limits,
            timeout=timeout,
            verify=self.config.verify_ssl,
            follow_redirects=True,
            headers=headers,
        )

    async def initialize_discovery(self, client: httpx.AsyncClient) -> str:
        """Load manifest if configured/reachable and resolve effective discovery mode."""
        if self._discovery_initialized:
            return self.effective_discovery_mode

        requested = self.config.discovery_mode
        if requested == DiscoveryMode.EXTENSION_FALLBACK:
            self._manifest = None
            self.effective_discovery_mode = DiscoveryMode.EXTENSION_FALLBACK.value
            self._discovery_initialized = True
            logger.info("Discovery mode set to EXTENSION_FALLBACK")
            return self.effective_discovery_mode

        manifest_url = self.config.manifest_url
        if not manifest_url:
            if requested == DiscoveryMode.MANIFEST:
                raise DownloaderError("DISCOVERY_MODE=manifest requires MANIFEST_URL to be set")
            self._manifest = None
            self.effective_discovery_mode = DiscoveryMode.EXTENSION_FALLBACK.value
            self._discovery_initialized = True
            logger.info("MANIFEST_URL not set; falling back to EXTENSION_FALLBACK")
            return self.effective_discovery_mode

        try:
            resp = await client.get(manifest_url)
            if resp.status_code == 200:
                self._manifest = parse_manifest_payload(resp.json())
                self.effective_discovery_mode = DiscoveryMode.MANIFEST.value
                self._discovery_initialized = True
                logger.info(
                    "Loaded manifest from %s (%d student entries)",
                    manifest_url,
                    len(self._manifest),
                )
                return self.effective_discovery_mode
            msg = f"Manifest endpoint {manifest_url} returned HTTP {resp.status_code}"
        except (httpx.HTTPError, ValueError, DownloaderError) as exc:
            msg = f"Failed to load manifest from {manifest_url}: {exc}"

        if requested == DiscoveryMode.MANIFEST:
            raise DownloaderError(msg)

        self._manifest = None
        self.effective_discovery_mode = DiscoveryMode.EXTENSION_FALLBACK.value
        self._discovery_initialized = True
        logger.info("%s; falling back to EXTENSION_FALLBACK", msg)
        return self.effective_discovery_mode

    def build_document_url(self, nim: str, document_type: str, extension: str) -> str:
        """Format the configured document URL template."""
        return self.config.document_url_template.format(
            base_url=self.config.base_url,
            nim=nim,
            document=document_type,
            extension=extension,
        )

    async def _sleep_respecting_cancel(self, seconds: float) -> None:
        remaining = seconds
        while remaining > 0 and not self.cancel_event.is_set():
            step = min(0.1, remaining)
            await asyncio.sleep(step)
            remaining -= step

    async def _fast_head_probe(
        self,
        client: httpx.AsyncClient,
        student: Student,
        doc_type: str,
        url: str,
    ) -> tuple[Optional[DocumentResult], int]:
        """Probe URL via HEAD in check-only fast-head mode.

        Returns (DocumentResult, attempts) on definitive image hit, or (None, attempts)
        when HEAD is unsupported/ambiguous so the caller falls back to streaming GET.
        """
        params = self.config.url_query_params or None
        attempts = 0

        for retry_idx in range(self.config.max_retries + 1):
            if self.cancel_event.is_set():
                raise TransientDownloadError("Check cancelled by user")

            attempts += 1
            try:
                if self.config.request_delay_ms > 0:
                    await self._sleep_respecting_cancel(self.config.request_delay_ms / 1000.0)

                resp = await client.head(url, params=params)
                status = resp.status_code

                if status in _EMPTY_HTTP_STATUSES:
                    raise EmptyResponseError(f"HTTP {status} (empty/missing)")

                if status in {405, 501}:
                    return None, attempts

                if status in _RETRYABLE_HTTP_STATUSES:
                    raise TransientDownloadError(f"HTTP {status} from {url}")

                if status != 200:
                    raise ImageValidationError(f"Unexpected HTTP {status} from {url}")

                cl_header = resp.headers.get("Content-Length")
                if cl_header is not None and cl_header.strip() == "0":
                    raise EmptyResponseError("HTTP 200 with Content-Length: 0")

                ctype = (
                    (resp.headers.get("Content-Type") or "")
                    .split(";", 1)[0]
                    .strip()
                    .lower()
                )
                if ctype.startswith(("text/", "application/json", "application/xml")):
                    raise EmptyResponseError(f"HEAD returned non-image Content-Type: {ctype}")

                if ctype.startswith("image/"):
                    size = (
                        int(cl_header.strip())
                        if cl_header is not None and cl_header.strip().isdigit()
                        else 0
                    )
                    fmt = ctype.split("/", 1)[1].upper()
                    return (
                        DocumentResult(
                            nim=student.nim,
                            document_type=doc_type,
                            status=DocumentStatus.FOUND,
                            url=url,
                            detected_format=fmt,
                            saved_path=None,
                            bytes_written=size,
                            attempts=attempts,
                        ),
                        attempts,
                    )

                return None, attempts

            except (EmptyResponseError, ImageValidationError):
                raise
            except (
                httpx.TimeoutException,
                httpx.NetworkError,
                httpx.RemoteProtocolError,
                TransientDownloadError,
            ) as exc:
                if retry_idx < self.config.max_retries and not self.cancel_event.is_set():
                    base_delay = self.config.retry_delay * (2**retry_idx)
                    jitter = random.uniform(0.0, 0.25 * base_delay) if base_delay > 0 else 0.0
                    logger.info(
                        "Retry %d/%d (HEAD) for %s (%s): %s",
                        retry_idx + 1,
                        self.config.max_retries,
                        student.nim,
                        doc_type,
                        exc,
                    )
                    await self._sleep_respecting_cancel(base_delay + jitter)
                    continue
                raise TransientDownloadError(str(exc)) from exc
            except httpx.HTTPError as exc:
                raise ImageValidationError(f"HTTP client error: {exc}") from exc

        raise TransientDownloadError(f"Exhausted retries for {url}")

    async def _download_candidate_url(
        self,
        client: httpx.AsyncClient,
        student: Student,
        doc_type: str,
        url: str,
    ) -> tuple[DocumentResult, int]:
        """Fetch and validate one candidate URL with retries ONLY on transient errors."""
        head_attempts = 0
        if self.config.check_only and self.config.fast_head:
            head_result, head_attempts = await self._fast_head_probe(
                client, student, doc_type, url
            )
            if head_result is not None:
                return head_result, head_attempts

        max_bytes = int(self.config.max_file_size_mb * 1024 * 1024)
        params = self.config.url_query_params or None
        attempts = 0

        for retry_idx in range(self.config.max_retries + 1):
            if self.cancel_event.is_set():
                raise TransientDownloadError("Download cancelled by user")

            attempts += 1
            temp_path: Optional[Path] = None
            finalized = False

            try:
                if self.config.request_delay_ms > 0:
                    await self._sleep_respecting_cancel(self.config.request_delay_ms / 1000.0)

                async with client.stream("GET", url, params=params) as resp:
                    status = resp.status_code

                    if status in _EMPTY_HTTP_STATUSES:
                        raise EmptyResponseError(f"HTTP {status} (empty/missing)")

                    if status in _RETRYABLE_HTTP_STATUSES:
                        raise TransientDownloadError(f"HTTP {status} from {url}")

                    if status != 200:
                        raise ImageValidationError(f"Unexpected HTTP {status} from {url}")

                    content_length = resp.headers.get("Content-Length")
                    if content_length is not None and content_length.strip() == "0":
                        raise EmptyResponseError("HTTP 200 with Content-Length: 0")

                    if self.config.check_only:
                        with tempfile.NamedTemporaryFile(
                            prefix="sdd_check_", suffix=".part", delete=False
                        ) as tmp:
                            temp_path = Path(tmp.name)
                    else:
                        temp_path = self.organizer.create_temp_path()

                    bytes_written = 0
                    with temp_path.open("wb") as fh:
                        async for chunk in resp.aiter_bytes(chunk_size=16_384):
                            if self.cancel_event.is_set():
                                raise TransientDownloadError("Download cancelled during stream")
                            if not chunk:
                                continue
                            bytes_written += len(chunk)
                            if bytes_written > max_bytes:
                                raise ImageValidationError(
                                    f"Payload exceeds MAX_FILE_SIZE_MB ({self.config.max_file_size_mb} MB)"
                                )
                            fh.write(chunk)

                    if bytes_written == 0:
                        raise EmptyResponseError("HTTP 200 with 0-byte body")

                # Stream closed & temp file flushed; run Pillow validation off event loop
                validated = await asyncio.to_thread(self.validator.validate_file, temp_path)
                total_url_attempts = head_attempts + attempts
                if self.config.check_only:
                    return (
                        DocumentResult(
                            nim=student.nim,
                            document_type=doc_type,
                            status=DocumentStatus.FOUND,
                            url=url,
                            detected_format=validated.image_format,
                            saved_path=None,
                            sha256=validated.sha256,
                            bytes_written=validated.size_bytes,
                            attempts=total_url_attempts,
                        ),
                        total_url_attempts,
                    )

                final_path = await asyncio.to_thread(
                    self.organizer.finalize_download,
                    temp_path=temp_path,
                    student=student,
                    document_type=doc_type,
                    canonical_ext=validated.canonical_extension,
                    overwrite=self.config.overwrite_existing,
                    extensions=self.config.supported_extensions,
                )
                finalized = True

                return (
                    DocumentResult(
                        nim=student.nim,
                        document_type=doc_type,
                        status=DocumentStatus.DOWNLOADED,
                        url=url,
                        detected_format=validated.image_format,
                        saved_path=str(final_path),
                        sha256=validated.sha256,
                        bytes_written=validated.size_bytes,
                        attempts=total_url_attempts,
                    ),
                    total_url_attempts,
                )

            except (EmptyResponseError, ImageValidationError):
                raise
            except (
                httpx.TimeoutException,
                httpx.NetworkError,
                httpx.RemoteProtocolError,
                TransientDownloadError,
            ) as exc:
                if retry_idx < self.config.max_retries and not self.cancel_event.is_set():
                    base_delay = self.config.retry_delay * (2**retry_idx)
                    jitter = random.uniform(0.0, 0.25 * base_delay) if base_delay > 0 else 0.0
                    logger.info(
                        "Retry %d/%d for %s (%s): %s",
                        retry_idx + 1,
                        self.config.max_retries,
                        student.nim,
                        doc_type,
                        exc,
                    )
                    await self._sleep_respecting_cancel(base_delay + jitter)
                    continue
                raise TransientDownloadError(str(exc)) from exc
            except httpx.HTTPError as exc:
                raise ImageValidationError(f"HTTP client error: {exc}") from exc
            finally:
                if not finalized and temp_path is not None and temp_path.exists():
                    temp_path.unlink(missing_ok=True)

        raise TransientDownloadError(f"Exhausted retries for {url}")

    async def download_document(
        self, client: httpx.AsyncClient, student: Student, doc_type: str
    ) -> DocumentResult:
        """Download or check a single document category for a student."""
        if not self.config.check_only and not self.config.overwrite_existing:
            existing = await asyncio.to_thread(
                self.organizer.find_existing_document,
                student,
                doc_type,
                self.config.supported_extensions,
            )
            if existing is not None:
                logger.info("Skipped existing %s for %s -> %s", doc_type, student.nim, existing)
                return DocumentResult(
                    nim=student.nim,
                    document_type=doc_type,
                    status=DocumentStatus.SKIPPED_EXISTING,
                    saved_path=str(existing),
                    bytes_written=existing.stat().st_size,
                    attempts=0,
                )

        if self._manifest is not None:
            student_docs = self._manifest.get(student.nim, {})
            manifest_ext = student_docs.get(doc_type)
            if not manifest_ext:
                logger.debug("Manifest indicates missing %s for %s; ignoring", doc_type, student.nim)
                return DocumentResult(
                    nim=student.nim,
                    document_type=doc_type,
                    status=DocumentStatus.EMPTY_OR_MISSING,
                    attempts=0,
                )
            candidate_extensions = [manifest_ext]
        else:
            candidate_extensions = list(self.config.supported_extensions)

        total_attempts = 0
        last_url: Optional[str] = None

        for ext in candidate_extensions:
            if self.cancel_event.is_set():
                return DocumentResult(
                    nim=student.nim,
                    document_type=doc_type,
                    status=DocumentStatus.FAILED,
                    url=last_url,
                    attempts=total_attempts,
                    error_message="Cancelled",
                )

            url = self.build_document_url(student.nim, doc_type, ext)
            last_url = url
            try:
                result, _ = await self._download_candidate_url(client, student, doc_type, url)
                result.attempts = total_attempts + result.attempts
                if result.status == DocumentStatus.FOUND:
                    logger.info(
                        "Found valid %s for %s (%s, %d bytes) [check-only]",
                        doc_type,
                        student.nim,
                        result.detected_format,
                        result.bytes_written,
                    )
                else:
                    logger.info(
                        "Downloaded %s for %s as %s (%d bytes)",
                        doc_type,
                        student.nim,
                        result.saved_path,
                        result.bytes_written,
                    )
                return result
            except EmptyResponseError as exc:
                total_attempts += 1
                logger.debug("Empty/missing %s for %s at %s: %s", doc_type, student.nim, url, exc)
                continue
            except (ImageValidationError, TransientDownloadError) as exc:
                total_attempts += (
                    max(1, self.config.max_retries + 1)
                    if isinstance(exc, TransientDownloadError)
                    else 1
                )
                logger.error("Failed %s for %s (%s): %s", doc_type, student.nim, url, exc)
                return DocumentResult(
                    nim=student.nim,
                    document_type=doc_type,
                    status=DocumentStatus.FAILED,
                    url=url,
                    attempts=total_attempts,
                    error_message=str(exc),
                )

        logger.info(
            "Ignored empty/missing %s for %s across %d extension(s)",
            doc_type,
            student.nim,
            len(candidate_extensions),
        )
        return DocumentResult(
            nim=student.nim,
            document_type=doc_type,
            status=DocumentStatus.EMPTY_OR_MISSING,
            url=last_url,
            attempts=total_attempts,
        )

    async def process_student(
        self, client: httpx.AsyncClient, student: Student
    ) -> StudentDownloadResult:
        """Process all configured document categories for one student."""
        logger.info(
            "Processing NIM %s (Year=%s, Faculty=%s, Program=%s, Reg=%s)",
            student.nim,
            student.academic_year,
            student.faculty_code,
            student.program_code,
            student.registration_padded,
        )
        docs: list[DocumentResult] = []
        for doc_type in self.config.document_types:
            if self.cancel_event.is_set():
                break
            docs.append(await self.download_document(client, student, doc_type))

        result = StudentDownloadResult(student=student, documents=docs)
        if result.status == StudentStatus.EMPTY:
            logger.info("NIM %s returned no documents (EMPTY - ignored)", student.nim)
        return result

    async def run_async(
        self,
        students: Iterable[Student],
        on_student_complete: Optional[Callable[[StudentDownloadResult], None]] = None,
        client: Optional[httpx.AsyncClient] = None,
    ) -> RunSummary:
        """Execute downloads concurrently via asyncio + HTTP/2 connection multiplexing."""
        start_time = time.monotonic()
        results: list[StudentDownloadResult] = []
        consecutive_empty_by_group: dict[tuple[str, str, str], int] = {}
        skipped_groups: set[tuple[str, str, str]] = set()
        max_empty = self.config.max_consecutive_empty

        owns_client = client is None
        active_client = client or self.build_client()

        try:
            if owns_client:
                await active_client.__aenter__()
            await self.initialize_discovery(active_client)

            if self.config.max_workers == 1 or max_empty > 0:
                for student in students:
                    if self.cancel_event.is_set():
                        break
                    group_key = (
                        student.academic_year,
                        student.faculty_code,
                        student.program_code,
                    )
                    if group_key in skipped_groups:
                        continue

                    student_result = await self.process_student(active_client, student)
                    results.append(student_result)
                    if on_student_complete is not None:
                        on_student_complete(student_result)

                    if max_empty > 0:
                        if student_result.status == StudentStatus.EMPTY:
                            count = consecutive_empty_by_group.get(group_key, 0) + 1
                            consecutive_empty_by_group[group_key] = count
                            if count >= max_empty:
                                skipped_groups.add(group_key)
                                logger.info(
                                    "Stopping group %s early after %d consecutive empty NIMs",
                                    group_key,
                                    count,
                                )
                        else:
                            consecutive_empty_by_group[group_key] = 0
            else:
                sem = asyncio.Semaphore(self.config.max_workers)
                max_in_flight = self.config.max_workers * 2
                student_iter = iter(students)
                in_flight: dict[asyncio.Task[StudentDownloadResult], int] = {}
                exhausted = False
                seq = 0

                async def _bounded_process(st: Student) -> StudentDownloadResult:
                    async with sem:
                        return await self.process_student(active_client, st)

                def _fill_pool() -> None:
                    nonlocal exhausted, seq
                    while (
                        not exhausted
                        and not self.cancel_event.is_set()
                        and len(in_flight) < max_in_flight
                    ):
                        try:
                            student = next(student_iter)
                        except StopIteration:
                            exhausted = True
                            break
                        task = asyncio.create_task(_bounded_process(student))
                        in_flight[task] = seq
                        seq += 1

                _fill_pool()
                indexed_results: list[tuple[int, StudentDownloadResult]] = []

                while in_flight:
                    done, _ = await asyncio.wait(
                        in_flight.keys(), return_when=asyncio.FIRST_COMPLETED
                    )
                    for task in done:
                        idx = in_flight.pop(task)
                        student_result = task.result()
                        indexed_results.append((idx, student_result))
                        if on_student_complete is not None:
                            on_student_complete(student_result)
                    _fill_pool()

                indexed_results.sort(key=lambda pair: pair[0])
                results = [res for _, res in indexed_results]
        finally:
            if owns_client:
                await active_client.__aexit__(None, None, None)
            if not self.config.check_only:
                self.organizer.cleanup_staging_dir()

        duration = round(time.monotonic() - start_time, 3)

        return RunSummary(
            app_mode=self.config.app_mode,
            discovery_mode_requested=self.config.discovery_mode.value,
            discovery_mode_effective=self.effective_discovery_mode,
            base_url=self.config.base_url,
            output_dir=str(self.config.download_dir),
            duration_seconds=duration,
            cancelled=self.cancel_event.is_set(),
            check_only=self.config.check_only,
            total_students=len(results),
            complete_students=sum(1 for r in results if r.status == StudentStatus.COMPLETE),
            partial_students=sum(1 for r in results if r.status == StudentStatus.PARTIAL),
            empty_ignored_students=sum(1 for r in results if r.status == StudentStatus.EMPTY),
            failed_students=sum(1 for r in results if r.status == StudentStatus.FAILED),
            documents_downloaded=sum(
                1
                for r in results
                for d in r.documents
                if d.status == DocumentStatus.DOWNLOADED
            ),
            documents_found=sum(
                1
                for r in results
                for d in r.documents
                if d.status == DocumentStatus.FOUND
            ),
            documents_skipped=sum(
                1
                for r in results
                for d in r.documents
                if d.status == DocumentStatus.SKIPPED_EXISTING
            ),
            documents_empty=sum(
                1
                for r in results
                for d in r.documents
                if d.status == DocumentStatus.EMPTY_OR_MISSING
            ),
            documents_failed=sum(
                1
                for r in results
                for d in r.documents
                if d.status == DocumentStatus.FAILED
            ),
            total_http_attempts=sum(d.attempts for r in results for d in r.documents),
            students=results,
        )

    def run(
        self,
        students: Iterable[Student],
        on_student_complete: Optional[Callable[[StudentDownloadResult], None]] = None,
    ) -> RunSummary:
        """Synchronous convenience wrapper around run_async."""
        return asyncio.run(self.run_async(students, on_student_complete=on_student_complete))
