"""Unit tests for StudentScanner ordering, allowlist/range modes, and S1 filtering."""

import json
from pathlib import Path
import types

import pytest

from config import AppConfig
from core.exceptions import DatasetConfigError
from core.scanner import StudentScanner


def test_scanner_deterministic_ordering(test_config: AppConfig) -> None:
    scanner = StudentScanner(test_config)
    students = list(scanner.iter_students())

    assert [s.nim for s in students] == [
        "2511500001",
        "2411500001",
        "2311500001",
        "2311500967",
        "2331500001",
        "2341500001",
        "2351500001",
        "2371500001",
    ]


def test_faculty_scoped_program_resolution(test_config: AppConfig) -> None:
    scanner = StudentScanner(test_config)
    by_nim = {s.nim: s for s in scanner.iter_students()}

    assert by_nim["2311500001"].program_name == "Teknik Informatika"
    assert by_nim["2331500001"].program_name == "Manajemen"
    assert by_nim["2341500001"].program_name == "Hubungan Internasional"
    assert by_nim["2351500001"].program_name == "Teknik Elektro"
    assert by_nim["2371500001"].program_name == "Ilmu Komunikasi"


def test_s1_only_degree_filtering_excludes_d3_and_s2(tmp_path: Path) -> None:
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    faculties = {
        "11": {"name": "FTI", "programs": ["50", "31", "32"]},
        "12": {"name": "Pascasarjana FTI", "programs": ["60"]},
        "32": {"name": "Pascasarjana FEB", "programs": ["60", "61"]},
        "72": {"name": "Pascasarjana FIKOM", "programs": ["60"]},
    }
    programs = {
        "11": {
            "50": {"name": "Teknik Informatika", "degree_level": "S1", "registration_range": [1, 2]},
            "31": {"name": "Manajemen Informatika", "degree_level": "D3", "registration_range": [1, 2]},
            "32": {"name": "Komputerisasi Akuntansi", "degree_level": "D3", "registration_range": [1, 2]},
        },
        "12": {"60": {"name": "Magister Ilmu Komputer", "degree_level": "S2", "registration_range": [1, 2]}},
        "32": {
            "60": {"name": "Magister Manajemen", "degree_level": "S2", "registration_range": [1, 2]},
            "61": {"name": "Magister Akuntansi", "degree_level": "S2", "registration_range": [1, 2]},
        },
        "72": {"60": {"name": "Magister Ilmu Komunikasi", "degree_level": "S2", "registration_range": [1, 2]}},
    }
    students = {
        "academic_years": ["23"],
        "scan_mode": "allowlist",
        "allowed_nims": [
            "2311500001",
            "2311310001",
            "2311320001",
            "2312600001",
            "2332600001",
            "2332610001",
            "2372600001",
        ],
    }
    (data_dir / "faculties.json").write_text(json.dumps(faculties), encoding="utf-8")
    (data_dir / "programs.json").write_text(json.dumps(programs), encoding="utf-8")
    (data_dir / "students.json").write_text(json.dumps(students), encoding="utf-8")

    cfg = AppConfig(_env_file=None, data_dir=data_dir, allowed_degree_levels=["S1"])
    scanner = StudentScanner(cfg)
    result = list(scanner.iter_students())

    assert [s.nim for s in result] == ["2311500001"]
    assert scanner.get_summary().student_count == 1


@pytest.mark.parametrize("max_reg", [100, 500, 1000, 2000])
def test_dynamic_reg_range_overrides_and_generator_streaming(
    test_config: AppConfig, max_reg: int
) -> None:
    cfg = test_config.model_copy(
        update={
            "scan_mode_override": "range",
            "filter_years": ["23"],
            "filter_faculties": ["11"],
            "filter_programs": ["50"],
            "reg_start": 1,
            "reg_end": max_reg,
        }
    )
    scanner = StudentScanner(cfg)
    summary = scanner.get_summary()
    assert summary.student_count == max_reg

    gen = scanner.iter_students()
    assert isinstance(gen, types.GeneratorType)

    items = list(gen)
    assert len(items) == max_reg
    assert items[0].nim == "2311500001"
    assert items[-1].nim == f"231150{max_reg:04d}"


def test_cli_filters_and_invalid_dataset_rejection(
    test_config: AppConfig, tmp_path: Path
) -> None:
    filtered_cfg = test_config.model_copy(
        update={"filter_years": ["24"], "filter_faculties": ["11"]}
    )
    filtered = list(StudentScanner(filtered_cfg).iter_students())
    assert [s.nim for s in filtered] == ["2411500001"]

    bad_dir = tmp_path / "bad_data"
    bad_dir.mkdir()
    (bad_dir / "faculties.json").write_text(
        json.dumps({"11": {"name": "FTI", "programs": ["99"]}}), encoding="utf-8"
    )
    (bad_dir / "programs.json").write_text(json.dumps({"11": {}}), encoding="utf-8")
    (bad_dir / "students.json").write_text(
        json.dumps({"academic_years": ["23"], "allowed_nims": []}), encoding="utf-8"
    )

    bad_cfg = test_config.model_copy(update={"data_dir": bad_dir})
    with pytest.raises(DatasetConfigError):
        StudentScanner(bad_cfg)


def test_dynamic_years_in_range_mode_and_env_aliases(
    test_config: AppConfig, sample_dataset_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cfg = test_config.model_copy(
        update={
            "scan_mode_override": "range",
            "filter_years": ["25", "26"],
            "filter_faculties": ["11"],
            "filter_programs": ["50"],
            "reg_start": 1,
            "reg_end": 2,
        }
    )
    students = list(StudentScanner(cfg).iter_students())
    assert [s.nim for s in students] == [
        "2611500001",
        "2611500002",
        "2511500001",
        "2511500002",
    ]

    monkeypatch.setenv("SCAN_MODE", "range")
    monkeypatch.setenv("YEARS", "26,25")
    env_cfg = AppConfig(_env_file=None, data_dir=sample_dataset_dir)
    assert env_cfg.scan_mode_override == "range"
    assert env_cfg.filter_years == ["26", "25"]
