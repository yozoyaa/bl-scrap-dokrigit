"""Unit and ASGI integration tests for AsyncDocumentDownloader (HTTP/2 + Fast HEAD)."""

import asyncio
import json
from pathlib import Path

import httpx
import pytest

from config import AppConfig
from core.async_downloader import AsyncDocumentDownloader
from core.organizer import DirectoryOrganizer
from core.scanner import StudentScanner
from core.validator import FileValidator, compute_sha256
from mock_server.server import create_app
from models.document import DiscoveryMode, DocumentStatus, StudentStatus
from models.student import Student
from tests.conftest import make_image_bytes


def _student(reg: int) -> Student:
    return Student(
        academic_year="23",
        faculty_code="11",
        faculty_name="FTI",
        program_code="50",
        program_name="Teknik Informatika",
        degree_level="S1",
        registration_number=reg,
        registration_padded=f"{reg:04d}",
        nim=f"231150{reg:04d}",
    )


def test_async_auto_fallback_to_extension_mode(test_config: AppConfig) -> None:
    student = _student(1)
    cfg = test_config.model_copy(
        update={
            "supported_extensions": ["jpg", "png"],
            "document_types": ["AKTALAHIR", "KTP"],
        }
    )

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path == "/manifest":
            return httpx.Response(404)
        if path.endswith("AKTALAHIR-2311500001.jpg"):
            return httpx.Response(404)
        if path.endswith("AKTALAHIR-2311500001.png"):
            return httpx.Response(200, content=make_image_bytes("PNG"))
        if path.endswith("KTP-2311500001.jpg"):
            return httpx.Response(200, content=make_image_bytes("JPEG"))
        return httpx.Response(404)

    organizer = DirectoryOrganizer(cfg.download_dir)
    dl = AsyncDocumentDownloader(
        cfg, organizer, FileValidator(), transport=httpx.MockTransport(handler)
    )
    summary = dl.run([student])

    assert summary.discovery_mode_effective == "extension_fallback"
    assert summary.complete_students == 1
    assert summary.documents_downloaded == 2
    assert (organizer.get_student_dir(student) / "AKTALAHIR.png").exists()
    assert (organizer.get_student_dir(student) / "KTP.jpg").exists()


@pytest.mark.parametrize(
    "trap_kind",
    ["all_404", "empty_200", "no_content_204", "html_soft_404", "json_soft_404", "placeholder_hash"],
)
def test_async_trap_nims_zero_retries_and_zero_folders(
    test_config: AppConfig, tmp_path: Path, trap_kind: str
) -> None:
    student = _student(967)
    placeholder_bytes = make_image_bytes("PNG")
    ph_file = tmp_path / "ph.png"
    ph_file.write_bytes(placeholder_bytes)
    ph_hash = compute_sha256(ph_file)

    cfg = test_config.model_copy(
        update={
            "discovery_mode": DiscoveryMode.EXTENSION_FALLBACK,
            "document_types": ["AKTALAHIR", "KK", "KTP"],
            "supported_extensions": ["jpg", "png", "jpeg"],
            "max_retries": 3,
            "ignore_content_hashes": [ph_hash] if trap_kind == "placeholder_hash" else [],
        }
    )

    call_count = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal call_count
        call_count += 1
        if trap_kind == "all_404":
            return httpx.Response(404)
        if trap_kind == "empty_200":
            return httpx.Response(200, content=b"")
        if trap_kind == "no_content_204":
            return httpx.Response(204)
        if trap_kind == "html_soft_404":
            return httpx.Response(200, text="<html><body>Not found</body></html>")
        if trap_kind == "json_soft_404":
            return httpx.Response(200, json={"data": None})
        return httpx.Response(200, content=placeholder_bytes)

    organizer = DirectoryOrganizer(cfg.download_dir)
    dl = AsyncDocumentDownloader(
        cfg,
        organizer,
        FileValidator(cfg.ignore_content_hashes),
        transport=httpx.MockTransport(handler),
    )
    summary = dl.run([student])

    assert call_count == 9
    assert summary.empty_ignored_students == 1
    assert summary.failed_students == 0
    assert summary.documents_empty == 3
    assert summary.students[0].status == StudentStatus.EMPTY
    assert not organizer.get_student_dir(student).exists()
    assert not organizer.staging_dir.exists()


def test_async_transient_timeout_and_503_retries_recover_and_exhaust(
    test_config: AppConfig,
) -> None:
    student = _student(1)
    cfg = test_config.model_copy(
        update={
            "discovery_mode": DiscoveryMode.EXTENSION_FALLBACK,
            "document_types": ["KTP"],
            "supported_extensions": ["jpg"],
            "max_retries": 2,
        }
    )

    attempts = 0

    def recover_handler(request: httpx.Request) -> httpx.Response:
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            raise httpx.ReadTimeout("timed out", request=request)
        if attempts == 2:
            return httpx.Response(503)
        return httpx.Response(200, content=make_image_bytes("JPEG"))

    dl_ok = AsyncDocumentDownloader(
        cfg,
        DirectoryOrganizer(cfg.download_dir),
        FileValidator(),
        transport=httpx.MockTransport(recover_handler),
    )
    summary_ok = dl_ok.run([student])
    assert attempts == 3
    assert summary_ok.complete_students == 1
    assert summary_ok.students[0].documents[0].attempts == 3

    fail_attempts = 0

    def fail_handler(request: httpx.Request) -> httpx.Response:
        nonlocal fail_attempts
        fail_attempts += 1
        return httpx.Response(503)

    dl_fail = AsyncDocumentDownloader(
        cfg.model_copy(update={"download_dir": cfg.download_dir / "fail"}),
        DirectoryOrganizer(cfg.download_dir / "fail"),
        FileValidator(),
        transport=httpx.MockTransport(fail_handler),
    )
    summary_fail = dl_fail.run([student])
    assert fail_attempts == 3
    assert summary_fail.failed_students == 1
    assert summary_fail.students[0].status == StudentStatus.FAILED


def test_async_check_only_and_fast_head_behavior(
    tmp_path: Path, sample_dataset_dir: Path
) -> None:
    # 1 = image/jpeg via HEAD (no GET), 2 = 405 HEAD falls back to GET image,
    # 3 = text/html via HEAD (empty, no GET), 4 = 404 via HEAD (empty)
    students = [_student(1), _student(2), _student(3), _student(4)]
    cfg = AppConfig(
        _env_file=None,
        base_url="http://127.0.0.1:8000/dokrigit",
        manifest_url=None,
        allowed_hosts=["127.0.0.1"],
        data_dir=sample_dataset_dir,
        download_dir=tmp_path / "fast_head_dl",
        log_dir=tmp_path / "fast_head_logs",
        discovery_mode=DiscoveryMode.EXTENSION_FALLBACK,
        document_types=["KTP"],
        supported_extensions=["jpg"],
        retry_delay=0.0,
        max_workers=4,
        check_only=True,
        fast_head=True,
    )

    methods_by_nim: dict[str, list[str]] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        nim = request.url.path.split("/")[2]
        methods_by_nim.setdefault(nim, []).append(request.method)

        if nim == "2311500001":
            return httpx.Response(
                200, headers={"Content-Type": "image/jpeg", "Content-Length": "12345"}
            )
        if nim == "2311500002":
            if request.method == "HEAD":
                return httpx.Response(405)
            return httpx.Response(200, content=make_image_bytes("PNG"))
        if nim == "2311500003":
            return httpx.Response(200, headers={"Content-Type": "text/html; charset=utf-8"})
        return httpx.Response(404)

    dl = AsyncDocumentDownloader(
        cfg,
        DirectoryOrganizer(cfg.download_dir),
        FileValidator(),
        transport=httpx.MockTransport(handler),
    )
    summary = dl.run(students)

    assert summary.check_only is True
    assert summary.complete_students == 2
    assert summary.empty_ignored_students == 2
    assert summary.documents_found == 2
    assert summary.documents_empty == 2
    assert methods_by_nim["2311500001"] == ["HEAD"]
    assert methods_by_nim["2311500002"] == ["HEAD", "GET"]
    assert methods_by_nim["2311500003"] == ["HEAD"]
    assert methods_by_nim["2311500004"] == ["HEAD"]
    assert not cfg.download_dir.exists()


def test_async_concurrency_and_max_consecutive_empty(test_config: AppConfig) -> None:
    students = [_student(1), _student(2), _student(3)]

    def handler(request: httpx.Request) -> httpx.Response:
        if "2311500003" in request.url.path:
            return httpx.Response(200, content=make_image_bytes("JPEG"))
        return httpx.Response(404)

    for workers in (1, 8):
        cfg = test_config.model_copy(
            update={
                "download_dir": test_config.download_dir / f"async_w{workers}",
                "discovery_mode": DiscoveryMode.EXTENSION_FALLBACK,
                "document_types": ["KTP"],
                "supported_extensions": ["jpg"],
                "max_workers": workers,
                "max_consecutive_empty": 0,
            }
        )
        dl = AsyncDocumentDownloader(
            cfg,
            DirectoryOrganizer(cfg.download_dir),
            FileValidator(),
            transport=httpx.MockTransport(handler),
        )
        summary = dl.run(students)
        assert summary.total_students == 3
        assert summary.complete_students == 1
        assert summary.empty_ignored_students == 2
        assert summary.documents_downloaded == 1

    cfg_stop = test_config.model_copy(
        update={
            "download_dir": test_config.download_dir / "async_stop",
            "discovery_mode": DiscoveryMode.EXTENSION_FALLBACK,
            "document_types": ["KTP"],
            "supported_extensions": ["jpg"],
            "max_workers": 8,
            "max_consecutive_empty": 2,
        }
    )
    dl_stop = AsyncDocumentDownloader(
        cfg_stop,
        DirectoryOrganizer(cfg_stop.download_dir),
        FileValidator(),
        transport=httpx.MockTransport(handler),
    )
    summary_stop = dl_stop.run(students)
    assert summary_stop.total_students == 2
    assert summary_stop.documents_downloaded == 0


@pytest.mark.parametrize("manifest_enabled", [True, False])
def test_async_full_asgi_integration_with_mock_server(
    tmp_path: Path, manifest_enabled: bool
) -> None:
    sample_dir = tmp_path / f"sample_{manifest_enabled}"
    app = create_app(sample_dir=sample_dir, manifest_enabled=manifest_enabled, reseed=True)
    transport = httpx.ASGITransport(app=app)

    cfg = AppConfig(
        _env_file=None,
        app_mode="TEST",
        base_url="http://testserver/dokrigit",
        manifest_url="http://testserver/manifest",
        allowed_hosts=["testserver"],
        data_dir=Path("data"),
        download_dir=tmp_path / f"dl_{manifest_enabled}",
        log_dir=tmp_path / f"logs_{manifest_enabled}",
        discovery_mode=DiscoveryMode.AUTO,
        max_workers=8,
        retry_delay=0.0,
    )
    scanner = StudentScanner(cfg)
    organizer = DirectoryOrganizer(cfg.download_dir)
    dl = AsyncDocumentDownloader(cfg, organizer, FileValidator(), transport=transport)
    summary = dl.run(scanner.iter_students())

    expected_mode = "manifest" if manifest_enabled else "extension_fallback"
    assert summary.discovery_mode_effective == expected_mode
    assert summary.total_students == 19
    assert summary.complete_students == 13
    assert summary.partial_students == 2
    assert summary.empty_ignored_students == 4
    assert summary.failed_students == 0
    assert summary.documents_downloaded == 43
    assert summary.documents_empty == 13
    assert summary.documents_failed == 1
    assert (cfg.download_dir / "23" / "11" / "50" / "0003" / "KTP.jpg").is_file()
    for trap_reg in ("0967", "0005", "0006", "0007"):
        assert not (cfg.download_dir / "23" / "11" / "50" / trap_reg).exists()
    assert not (cfg.download_dir / ".tmp").exists()
