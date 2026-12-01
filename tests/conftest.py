"""Shared pytest fixtures for image generation, dataset creation, and app config."""

from io import BytesIO
import json
from pathlib import Path

from PIL import Image
import pytest

from config import AppConfig


def make_image_bytes(fmt: str = "PNG", size: tuple[int, int] = (64, 48), color: tuple[int, int, int] = (40, 120, 200)) -> bytes:
    """Create valid in-memory image bytes in the requested Pillow format."""
    buf = BytesIO()
    Image.new("RGB", size, color=color).save(buf, format=fmt)
    return buf.getvalue()


@pytest.fixture
def sample_dataset_dir(tmp_path: Path) -> Path:
    """Create a complete synthetic S1 dataset directory for scanner/downloader tests."""
    data_dir = tmp_path / "data"
    data_dir.mkdir(parents=True, exist_ok=True)

    faculties = {
        "11": {"name": "Fakultas Teknologi Informasi", "programs": ["50", "51", "52"]},
        "31": {"name": "Fakultas Ekonomi dan Bisnis", "programs": ["50", "51"]},
        "41": {"name": "Fakultas Ilmu Sosial dan Ilmu Politik", "programs": ["50", "51"]},
        "51": {"name": "Fakultas Teknik", "programs": ["50", "51"]},
        "71": {"name": "Fakultas Ilmu Komunikasi", "programs": ["50"]},
    }
    programs = {
        "11": {
            "50": {"name": "Teknik Informatika", "degree_level": "S1", "registration_range": [1, 5], "registration_padding": 4},
            "51": {"name": "Sistem Informasi", "degree_level": "S1", "registration_range": [1, 5], "registration_padding": 4},
            "52": {"name": "Sistem Komputer", "degree_level": "S1", "registration_range": [1, 5], "registration_padding": 4},
        },
        "31": {
            "50": {"name": "Manajemen", "degree_level": "S1", "registration_range": [1, 5], "registration_padding": 4},
            "51": {"name": "Akuntansi", "degree_level": "S1", "registration_range": [1, 5], "registration_padding": 4},
        },
        "41": {
            "50": {"name": "Hubungan Internasional", "degree_level": "S1", "registration_range": [1, 5], "registration_padding": 4},
            "51": {"name": "Kriminologi", "degree_level": "S1", "registration_range": [1, 5], "registration_padding": 4},
        },
        "51": {
            "50": {"name": "Teknik Elektro", "degree_level": "S1", "registration_range": [1, 5], "registration_padding": 4},
            "51": {"name": "Teknik Arsitektur", "degree_level": "S1", "registration_range": [1, 5], "registration_padding": 4},
        },
        "71": {
            "50": {"name": "Ilmu Komunikasi", "degree_level": "S1", "registration_range": [1, 5], "registration_padding": 4},
        },
    }
    students = {
        "academic_years": ["23", "25", "24"],
        "nim_template": "{academic_year}{faculty_code}{program_code}{registration_padded}",
        "scan_mode": "allowlist",
        "allowed_nims": [
            "2311500967",
            "2311500001",
            "2511500001",
            "2411500001",
            "2331500001",
            "2341500001",
            "2351500001",
            "2371500001",
        ],
    }

    (data_dir / "faculties.json").write_text(json.dumps(faculties), encoding="utf-8")
    (data_dir / "programs.json").write_text(json.dumps(programs), encoding="utf-8")
    (data_dir / "students.json").write_text(json.dumps(students), encoding="utf-8")
    return data_dir


@pytest.fixture
def test_config(tmp_path: Path, sample_dataset_dir: Path) -> AppConfig:
    """Create isolated AppConfig using tmp_path directories and fast zero-delay retries."""
    return AppConfig(
        _env_file=None,
        app_mode="TEST",
        base_url="http://127.0.0.1:8000/dokrigit",
        manifest_url="http://127.0.0.1:8000/manifest",
        allowed_hosts=["127.0.0.1", "localhost"],
        data_dir=sample_dataset_dir,
        download_dir=tmp_path / "downloads",
        log_dir=tmp_path / "logs",
        retry_delay=0.0,
        max_retries=2,
        max_workers=1,
    )
