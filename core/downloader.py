"""HTTP downloader with manifest/extension discovery and trap-safe empty handling."""

from concurrent.futures import FIRST_COMPLETED, Future, ThreadPoolExecutor, wait
import logging
from pathlib import Path
import random
import tempfile
import threading
import time
from typing import Callable, Iterable, Optional

import requests
from requests.adapters import HTTPAdapter

from config import AppConfig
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

logger = logging.getLogger("downloader.core")

_EMPTY_HTTP_STATUSES = {404, 410, 204}
_RETRYABLE_HTTP_STATUSES = {429, 500, 502, 503, 504}


def parse_manifest_payload(payload: object) -> dict[str, dict[str, str]]:
    """Normalize supported manifest JSON shapes into {nim: {DOC: ext}}."""
    if isinstance(payload, dict) and "students" in payload and isinstance(payload["students"], dict):
        payload = payload["students"]

    if isinstance(payload, dict) and "student" in payload and "documents" in payload:
        nim = str(payload["student"]).strip()
        docs = payload["documents"]
        return {
            nim: {
                str(k).upper(): str(v).lower().lstrip(".")
                for k, v in docs.items()
                if v
            }
        }

    if isinstance(payload, list):
        parsed_list: dict[str, dict[str, str]] = {}
        for item in payload:
            if isinstance(item, dict) and "student" in item and "documents" in item:
                nim = str(item["student"]).strip()
                docs = item["documents"] or {}
                parsed_list[nim] = {
                    str(k).upper(): str(v).lower().lstrip(".")
                    for k, v in docs.items()
                    if v
                }
        return parsed_list

    if isinstance(payload, dict):
        parsed: dict[str, dict[str, str]] = {}
        for nim, docs in payload.items():
            if isinstance(docs, dict):
                parsed[str(nim).strip()] = {
                    str(k).upper(): str(v).lower().lstrip(".")
                    for k, v in docs.items()
                    if v
                }
        return parsed

    raise DownloaderError("Unsupported manifest JSON structure")


class DocumentDownloader:
    """Downloads, validates, and organizes student documents with trap resistance."""

    def __init__(
        self,
        config: AppConfig,
        organizer: DirectoryOrganizer,
        validator: FileValidator,
        cancel_event: Optional[threading.Event] = None,
    ) -> None:
        self.config = config
        self.organizer = organizer
        self.validator = validator
        self.cancel_event = cancel_event or threading.Event()

        self._thread_local = threading.local()
        self._sessions: list[requests.Session] = []
        self._sessions_lock = threading.Lock()

        self._manifest: Optional[dict[str, dict[str, str]]] = None
        self.effective_discovery_mode: str = DiscoveryMode.EXTENSION_FALLBACK.value
        self._discovery_initialized: bool = False

    def __enter__(self) -> "DocumentDownloader":
        return self

    def __exit__(self, exc_type: object, exc: object, tb: object) -> None:
        self.close()

    def close(self) -> None:
        """Close all thread-local HTTP sessions created during this run."""
        with self._sessions_lock:
            for session in self._sessions:
                try:
                    session.close()
                except Exception:
                    pass
            self._sessions.clear()

    def _get_session(self) -> requests.Session:
        session = getattr(self._thread_local, "session", None)
        if session is None:
            session = requests.Session()
            adapter = HTTPAdapter(
                pool_connections=4,
                pool_maxsize=4,
                max_retries=0,
            )
            session.mount("http://", adapter)
            session.mount("https://", adapter)
            session.headers.update({"User-Agent": "StudentDocumentDownloader/1.0"})
            self._thread_local.session = session
            with self._sessions_lock:
                self._sessions.append(session)
        return session

    def _parse_manifest_payload(self, payload: object) -> dict[str, dict[str, str]]:
        return parse_manifest_payload(payload)

    def initialize_discovery(self) -> str:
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
            session = self._get_session()
            with session.get(
                manifest_url,
                timeout=self.config.request_timeout,
                verify=self.config.verify_ssl,
            ) as resp:
                if resp.status_code == 200:
                    self._manifest = self._parse_manifest_payload(resp.json())
                    self.effective_discovery_mode = DiscoveryMode.MANIFEST.value
                    self._discovery_initialized = True
                    logger.info(
                        "Loaded manifest from %s (%d student entries)",
                        manifest_url,
                        len(self._manifest),
                    )
                    return self.effective_discovery_mode
                msg = f"Manifest endpoint {manifest_url} returned HTTP {resp.status_code}"
        except (requests.RequestException, ValueError, DownloaderError) as exc:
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

    def _sleep_respecting_cancel(self, seconds: float) -> None:
        if seconds > 0:
            self.cancel_event.wait(seconds)

    def _download_candidate_url(
        self,
        student: Student,
        doc_type: str,
        url: str,
    ) -> tuple[DocumentResult, int]:
        """Attempt one candidate URL with retries ONLY on transient errors.

        Raises EmptyResponseError for 404/410/204/0-byte/soft-404/ignored hashes.
        Raises ImageValidationError for corrupted binary payloads or 4xx errors.
        Raises TransientDownloadError when transient retries are exhausted.
        """
        session = self._get_session()
        max_bytes = int(self.config.max_file_size_mb * 1024 * 1024)
        params = self.config.url_query_params or None
        attempts = 0

        for retry_idx in range(self.config.max_retries + 1):
            if self.cancel_event.is_set():
                raise TransientDownloadError("Download cancelled by user")

            attempts += 1
            temp_path = None
            finalized = False

            try:
                if self.config.request_delay_ms > 0:
                    self._sleep_respecting_cancel(self.config.request_delay_ms / 1000.0)

                with session.get(
                    url,
                    params=params,
                    stream=True,
                    timeout=self.config.request_timeout,
                    verify=self.config.verify_ssl,
                ) as resp:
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
                        for chunk in resp.iter_content(chunk_size=16_384):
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

                # Stream closed & temp file flushed; validate outside HTTP context
                validated = self.validator.validate_file(temp_path)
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
                            attempts=attempts,
                        ),
                        attempts,
                    )

                final_path = self.organizer.finalize_download(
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
                        attempts=attempts,
                    ),
                    attempts,
                )

            except EmptyResponseError:
                raise
            except ImageValidationError:
                raise
            except (requests.Timeout, requests.ConnectionError, TransientDownloadError) as exc:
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
                    self._sleep_respecting_cancel(base_delay + jitter)
                    continue
                raise TransientDownloadError(str(exc)) from exc
            except requests.RequestException as exc:
                raise ImageValidationError(f"HTTP client error: {exc}") from exc
            finally:
                if not finalized and temp_path is not None and temp_path.exists():
                    temp_path.unlink(missing_ok=True)

        raise TransientDownloadError(f"Exhausted retries for {url}")

    def download_document(self, student: Student, doc_type: str) -> DocumentResult:
        """Download a single document category for a student, ignoring empty/404 traps."""
        if not self.config.check_only and not self.config.overwrite_existing:
            existing = self.organizer.find_existing_document(
                student, doc_type, self.config.supported_extensions
            )
            if existing is not None:
                logger.info(
                    "Skipped existing %s for %s -> %s",
                    doc_type,
                    student.nim,
                    existing,
                )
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
                logger.debug(
                    "Manifest indicates missing %s for %s; ignoring",
                    doc_type,
                    student.nim,
                )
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
                result, _ = self._download_candidate_url(student, doc_type, url)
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
                logger.debug(
                    "Empty/missing %s for %s at %s: %s",
                    doc_type,
                    student.nim,
                    url,
                    exc,
                )
                continue
            except (ImageValidationError, TransientDownloadError) as exc:
                total_attempts += max(1, self.config.max_retries + 1) if isinstance(exc, TransientDownloadError) else 1
                logger.error(
                    "Failed %s for %s (%s): %s",
                    doc_type,
                    student.nim,
                    url,
                    exc,
                )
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

    def process_student(self, student: Student) -> StudentDownloadResult:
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
            docs.append(self.download_document(student, doc_type))

        result = StudentDownloadResult(student=student, documents=docs)
        if result.status == StudentStatus.EMPTY:
            logger.info("NIM %s returned no documents (EMPTY - ignored)", student.nim)
        return result

    def run(
        self,
        students: Iterable[Student],
        on_student_complete: Optional[Callable[[StudentDownloadResult], None]] = None,
    ) -> RunSummary:
        """Execute downloads sequentially or with a bounded ThreadPoolExecutor."""
        start_time = time.monotonic()
        self.initialize_discovery()

        results: list[StudentDownloadResult] = []
        consecutive_empty_by_group: dict[tuple[str, str, str], int] = {}
        skipped_groups: set[tuple[str, str, str]] = set()
        max_empty = self.config.max_consecutive_empty

        try:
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

                    student_result = self.process_student(student)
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
                max_in_flight = self.config.max_workers * 4
                student_iter = iter(students)
                with ThreadPoolExecutor(max_workers=self.config.max_workers) as executor:
                    in_flight: dict[Future[StudentDownloadResult], int] = {}
                    exhausted = False
                    seq = 0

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
                            fut = executor.submit(self.process_student, student)
                            in_flight[fut] = seq
                            seq += 1

                    _fill_pool()
                    indexed_results: list[tuple[int, StudentDownloadResult]] = []

                    while in_flight:
                        done, _ = wait(in_flight.keys(), return_when=FIRST_COMPLETED)
                        for fut in done:
                            idx = in_flight.pop(fut)
                            student_result = fut.result()
                            indexed_results.append((idx, student_result))
                            if on_student_complete is not None:
                                on_student_complete(student_result)
                        _fill_pool()

                    indexed_results.sort(key=lambda pair: pair[0])
                    results = [res for _, res in indexed_results]
        finally:
            self.organizer.cleanup_staging_dir()
            self.close()

        duration = round(time.monotonic() - start_time, 3)

        summary = RunSummary(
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
            total_http_attempts=sum(
                d.attempts for r in results for d in r.documents
            ),
            students=results,
        )
        return summary
