"""Unit tests for DocumentDownloader covering traps, retries, query params, and concurrency."""

from pathlib import Path

from pydantic import ValidationError
import pytest
import requests
import responses

from config import AppConfig
from core.downloader import DocumentDownloader
from core.exceptions import UnauthorizedHostError
from core.organizer import DirectoryOrganizer
from core.scanner import StudentScanner
from core.validator import FileValidator, compute_sha256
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


def _run_single(config: AppConfig, student: Student, validator: FileValidator | None = None):
    organizer = DirectoryOrganizer(config.download_dir)
    val = validator or FileValidator(config.ignore_content_hashes)
    with DocumentDownloader(config, organizer, val) as dl:
        return dl.run([student]), organizer


def test_manifest_and_auto_fallback_to_extension_mode(test_config: AppConfig) -> None:
    student = _student(1)
    cfg = test_config.model_copy(
        update={
            "supported_extensions": ["jpg", "png"],
            "document_types": ["AKTALAHIR", "KTP"],
        }
    )

    with responses.RequestsMock() as rsps:
        rsps.add(responses.GET, cfg.manifest_url, status=404)
        rsps.add(
            responses.GET,
            f"{cfg.base_url}/{student.nim}/AKTALAHIR-{student.nim}.jpg",
            status=404,
        )
        rsps.add(
            responses.GET,
            f"{cfg.base_url}/{student.nim}/AKTALAHIR-{student.nim}.png",
            body=make_image_bytes("PNG"),
            status=200,
        )
        rsps.add(
            responses.GET,
            f"{cfg.base_url}/{student.nim}/KTP-{student.nim}.jpg",
            body=make_image_bytes("JPEG"),
            status=200,
        )

        summary, organizer = _run_single(cfg, student)

    assert summary.discovery_mode_effective == "extension_fallback"
    assert summary.complete_students == 1
    assert summary.documents_downloaded == 2
    assert (organizer.get_student_dir(student) / "AKTALAHIR.png").exists()
    assert (organizer.get_student_dir(student) / "KTP.jpg").exists()


@pytest.mark.parametrize(
    "trap_kind",
    ["all_404", "empty_200", "no_content_204", "html_soft_404", "json_soft_404", "placeholder_hash"],
)
def test_trap_nims_zero_retries_and_zero_empty_folders(
    test_config: AppConfig, tmp_path: Path, trap_kind: str
) -> None:
    student = _student(967)
    placeholder_bytes = make_image_bytes("PNG")
    placeholder_file = tmp_path / "ph.png"
    placeholder_file.write_bytes(placeholder_bytes)
    placeholder_hash = compute_sha256(placeholder_file)

    cfg = test_config.model_copy(
        update={
            "discovery_mode": DiscoveryMode.EXTENSION_FALLBACK,
            "document_types": ["AKTALAHIR", "KK", "KTP"],
            "supported_extensions": ["jpg", "png", "jpeg"],
            "max_retries": 3,
            "ignore_content_hashes": [placeholder_hash] if trap_kind == "placeholder_hash" else [],
        }
    )

    with responses.RequestsMock() as rsps:
        for doc in cfg.document_types:
            for ext in cfg.supported_extensions:
                url = f"{cfg.base_url}/{student.nim}/{doc}-{student.nim}.{ext}"
                if trap_kind == "all_404":
                    rsps.add(responses.GET, url, status=404)
                elif trap_kind == "empty_200":
                    rsps.add(responses.GET, url, body=b"", status=200)
                elif trap_kind == "no_content_204":
                    rsps.add(responses.GET, url, status=204)
                elif trap_kind == "html_soft_404":
                    rsps.add(responses.GET, url, body="<html><body>Not found</body></html>", status=200)
                elif trap_kind == "json_soft_404":
                    rsps.add(responses.GET, url, json={"data": None}, status=200)
                elif trap_kind == "placeholder_hash":
                    rsps.add(responses.GET, url, body=placeholder_bytes, status=200)

        summary, organizer = _run_single(cfg, student)

        # Exactly 1 HTTP call per (doc, ext) = 9 total calls -> ZERO retries!
        assert len(rsps.calls) == 9

    assert summary.empty_ignored_students == 1
    assert summary.failed_students == 0
    assert summary.documents_empty == 3
    assert summary.students[0].status == StudentStatus.EMPTY
    assert not organizer.get_student_dir(student).exists()
    assert not organizer.staging_dir.exists()


def test_transient_503_and_timeout_retries_recover(test_config: AppConfig) -> None:
    student = _student(1)
    cfg = test_config.model_copy(
        update={
            "discovery_mode": DiscoveryMode.EXTENSION_FALLBACK,
            "document_types": ["KTP"],
            "supported_extensions": ["jpg"],
            "max_retries": 2,
        }
    )
    url = f"{cfg.base_url}/{student.nim}/KTP-{student.nim}.jpg"

    with responses.RequestsMock() as rsps:
        rsps.add(responses.GET, url, body=requests.Timeout("timed out"))
        rsps.add(responses.GET, url, status=503)
        rsps.add(responses.GET, url, body=make_image_bytes("JPEG"), status=200)

        summary, _ = _run_single(cfg, student)
        assert len(rsps.calls) == 3

    assert summary.complete_students == 1
    assert summary.documents_downloaded == 1
    assert summary.students[0].documents[0].attempts == 3


def test_transient_exhaustion_marks_failed(test_config: AppConfig) -> None:
    student = _student(1)
    cfg = test_config.model_copy(
        update={
            "discovery_mode": DiscoveryMode.EXTENSION_FALLBACK,
            "document_types": ["KTP"],
            "supported_extensions": ["jpg"],
            "max_retries": 2,
        }
    )
    url = f"{cfg.base_url}/{student.nim}/KTP-{student.nim}.jpg"

    with responses.RequestsMock() as rsps:
        for _ in range(3):
            rsps.add(responses.GET, url, status=503)
        summary, _ = _run_single(cfg, student)
        assert len(rsps.calls) == 3

    assert summary.failed_students == 1
    assert summary.documents_failed == 1
    assert summary.students[0].status == StudentStatus.FAILED


def test_existing_file_skipped_and_query_params_forwarded(test_config: AppConfig) -> None:
    student = _student(1)
    cfg = test_config.model_copy(
        update={
            "discovery_mode": DiscoveryMode.EXTENSION_FALLBACK,
            "document_types": ["AKTALAHIR", "KTP"],
            "supported_extensions": ["jpg"],
            "url_query_params": {"token": "abc123"},
        }
    )
    organizer = DirectoryOrganizer(cfg.download_dir)
    existing_dir = organizer.get_student_dir(student)
    existing_dir.mkdir(parents=True, exist_ok=True)
    (existing_dir / "AKTALAHIR.png").write_bytes(make_image_bytes("PNG"))

    with responses.RequestsMock() as rsps:
        rsps.add(
            responses.GET,
            f"{cfg.base_url}/{student.nim}/KTP-{student.nim}.jpg?token=abc123",
            body=make_image_bytes("JPEG"),
            status=200,
        )
        with DocumentDownloader(cfg, organizer, FileValidator()) as dl:
            summary = dl.run([student])

        assert len(rsps.calls) == 1
        assert "token=abc123" in rsps.calls[0].request.url

    assert summary.documents_skipped == 1
    assert summary.documents_downloaded == 1


def test_allowed_hosts_guardrail_rejects_unapproved_host(test_config: AppConfig) -> None:
    with pytest.raises(UnauthorizedHostError):
        AppConfig(
            _env_file=None,
            base_url="https://unauthorized.example.com/dokrigit",
            allowed_hosts=["127.0.0.1", "localhost"],
        )


def test_multi_worker_matches_sequential(test_config: AppConfig) -> None:
    students = [_student(1), _student(2), _student(3)]
    for workers in (1, 3):
        cfg = test_config.model_copy(
            update={
                "download_dir": test_config.download_dir / f"w{workers}",
                "discovery_mode": DiscoveryMode.EXTENSION_FALLBACK,
                "document_types": ["KTP"],
                "supported_extensions": ["jpg"],
                "max_workers": workers,
            }
        )
        with responses.RequestsMock(assert_all_requests_are_fired=False) as rsps:
            for st in students:
                url = f"{cfg.base_url}/{st.nim}/KTP-{st.nim}.jpg"
                if st.registration_number == 2:
                    rsps.add(responses.GET, url, status=404)
                else:
                    rsps.add(responses.GET, url, body=make_image_bytes("JPEG"), status=200)

            with DocumentDownloader(
                cfg, DirectoryOrganizer(cfg.download_dir), FileValidator()
            ) as dl:
                summary = dl.run(students)

        assert summary.complete_students == 2
        assert summary.empty_ignored_students == 1
        assert summary.documents_downloaded == 2


def test_max_consecutive_empty_early_stop_vs_disabled(test_config: AppConfig) -> None:
    # NIMs 1 (empty), 2 (empty), 3 (valid!) -> disabled (0) reaches 3; enabled (2) stops before 3
    students = [_student(1), _student(2), _student(3)]

    cfg_disabled = test_config.model_copy(
        update={
            "download_dir": test_config.download_dir / "gap_ok",
            "discovery_mode": DiscoveryMode.EXTENSION_FALLBACK,
            "document_types": ["KTP"],
            "supported_extensions": ["jpg"],
            "max_consecutive_empty": 0,
        }
    )
    with responses.RequestsMock() as rsps:
        rsps.add(responses.GET, f"{cfg_disabled.base_url}/2311500001/KTP-2311500001.jpg", status=404)
        rsps.add(responses.GET, f"{cfg_disabled.base_url}/2311500002/KTP-2311500002.jpg", status=404)
        rsps.add(
            responses.GET,
            f"{cfg_disabled.base_url}/2311500003/KTP-2311500003.jpg",
            body=make_image_bytes("JPEG"),
            status=200,
        )
        with DocumentDownloader(
            cfg_disabled, DirectoryOrganizer(cfg_disabled.download_dir), FileValidator()
        ) as dl:
            summary_disabled = dl.run(students)

    assert summary_disabled.total_students == 3
    assert summary_disabled.documents_downloaded == 1

    cfg_stop = cfg_disabled.model_copy(
        update={
            "download_dir": test_config.download_dir / "gap_stop",
            "max_consecutive_empty": 2,
        }
    )
    with responses.RequestsMock() as rsps:
        rsps.add(responses.GET, f"{cfg_stop.base_url}/2311500001/KTP-2311500001.jpg", status=404)
        rsps.add(responses.GET, f"{cfg_stop.base_url}/2311500002/KTP-2311500002.jpg", status=404)
        with DocumentDownloader(
            cfg_stop, DirectoryOrganizer(cfg_stop.download_dir), FileValidator()
        ) as dl:
            summary_stop = dl.run(students)

    assert summary_stop.total_students == 2
    assert summary_stop.documents_downloaded == 0


def test_http_https_external_domain_wildcard_and_manifest_autoclear(
    tmp_path: Path, sample_dataset_dir: Path
) -> None:
    for scheme in ("http", "https"):
        cfg = AppConfig(
            _env_file=None,
            base_url=f"{scheme}://budiluhur-python-uas.xyz/dokrigit",
            allowed_hosts=["*.budiluhur-python-uas.xyz"],
            data_dir=sample_dataset_dir,
            download_dir=tmp_path / f"dl_{scheme}",
            log_dir=tmp_path / f"logs_{scheme}",
            retry_delay=0.0,
        )
        assert cfg.manifest_url is None

        sub_cfg = AppConfig(
            _env_file=None,
            base_url=f"{scheme}://cdn.budiluhur-python-uas.xyz/dokrigit",
            allowed_hosts=["*.budiluhur-python-uas.xyz"],
            data_dir=sample_dataset_dir,
            download_dir=tmp_path / f"dl_sub_{scheme}",
            log_dir=tmp_path / f"logs_sub_{scheme}",
        )
        assert sub_cfg.manifest_url is None

        with DocumentDownloader(
            cfg, DirectoryOrganizer(cfg.download_dir), FileValidator()
        ) as dl:
            assert dl.initialize_discovery() == "extension_fallback"

    with pytest.raises(UnauthorizedHostError):
        AppConfig(
            _env_file=None,
            base_url="https://evil-budiluhur-python-uas.xyz/dokrigit",
            allowed_hosts=["*.budiluhur-python-uas.xyz"],
        )


def test_check_only_mode_counts_images_and_empty_without_saving_files(
    tmp_path: Path, sample_dataset_dir: Path
) -> None:
    students = [_student(1), _student(2), _student(3), _student(4)]
    cfg = AppConfig(
        _env_file=None,
        base_url="http://127.0.0.1:8000/dokrigit",
        manifest_url=None,
        allowed_hosts=["127.0.0.1"],
        data_dir=sample_dataset_dir,
        download_dir=tmp_path / "check_only_dl",
        log_dir=tmp_path / "check_only_logs",
        discovery_mode=DiscoveryMode.EXTENSION_FALLBACK,
        document_types=["AKTALAHIR", "KTP"],
        supported_extensions=["jpg"],
        retry_delay=0.0,
        check_only=True,
    )

    with responses.RequestsMock() as rsps:
        # Student 1 (complete: 2 valid images)
        rsps.add(responses.GET, f"{cfg.base_url}/2311500001/AKTALAHIR-2311500001.jpg", body=make_image_bytes("PNG"), status=200)
        rsps.add(responses.GET, f"{cfg.base_url}/2311500001/KTP-2311500001.jpg", body=make_image_bytes("JPEG"), status=200)
        # Student 2 (partial: 1 valid, 1 empty 404)
        rsps.add(responses.GET, f"{cfg.base_url}/2311500002/AKTALAHIR-2311500002.jpg", body=make_image_bytes("JPEG"), status=200)
        rsps.add(responses.GET, f"{cfg.base_url}/2311500002/KTP-2311500002.jpg", status=404)
        # Student 3 (empty trap: 2 empty)
        rsps.add(responses.GET, f"{cfg.base_url}/2311500003/AKTALAHIR-2311500003.jpg", status=404)
        rsps.add(responses.GET, f"{cfg.base_url}/2311500003/KTP-2311500003.jpg", body=b"", status=200)
        # Student 4 (failed: 2 corrupted binaries)
        rsps.add(responses.GET, f"{cfg.base_url}/2311500004/AKTALAHIR-2311500004.jpg", body=b"\x89PNG\r\n\x1a\ncorrupt", status=200)
        rsps.add(responses.GET, f"{cfg.base_url}/2311500004/KTP-2311500004.jpg", body=b"\x89PNG\r\n\x1a\ncorrupt", status=200)

        with DocumentDownloader(
            cfg, DirectoryOrganizer(cfg.download_dir), FileValidator()
        ) as dl:
            summary = dl.run(students)

    assert summary.check_only is True
    assert summary.complete_students == 1
    assert summary.partial_students == 1
    assert summary.empty_ignored_students == 1
    assert summary.failed_students == 1
    assert summary.documents_found == 3
    assert summary.documents_downloaded == 0
    assert summary.documents_empty == 3
    assert summary.documents_failed == 2
    assert summary.total_http_attempts == 8
    assert all(d.saved_path is None for r in summary.students for d in r.documents)
    assert not cfg.download_dir.exists()


def test_max_workers_allows_up_to_128_and_rejects_above() -> None:
    cfg = AppConfig(_env_file=None, max_workers=128)
    assert cfg.max_workers == 128

    with pytest.raises(ValidationError):
        AppConfig(_env_file=None, max_workers=129)
