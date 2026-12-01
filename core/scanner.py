"""Academic dataset loader and deterministic lazy student scanner."""

import json
import re
from pathlib import Path
from typing import Iterator

from pydantic import ValidationError

from config import AppConfig
from core.exceptions import DatasetConfigError
from models.student import (
    AcademicDataset,
    DatasetSummary,
    FacultyConfig,
    ProgramConfig,
    Student,
)


def _year_sort_key(year: str) -> tuple[int, str]:
    return (int(year), year) if year.isdigit() else (-1, year)


class StudentScanner:
    """Loads academic configuration and yields authorized Student records deterministically."""

    def __init__(self, config: AppConfig) -> None:
        self.config = config
        self.faculties: dict[str, FacultyConfig] = {}
        self.programs: dict[str, dict[str, ProgramConfig]] = {}
        self.dataset: AcademicDataset
        self._load_and_validate()

    def _read_json(self, path: Path) -> object:
        if not path.exists():
            raise DatasetConfigError(f"Missing dataset file: {path}")
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except json.JSONDecodeError as exc:
            raise DatasetConfigError(f"Invalid JSON in {path}: {exc}") from exc

    def _load_and_validate(self) -> None:
        data_dir = self.config.data_dir
        raw_faculties = self._read_json(data_dir / "faculties.json")
        raw_programs = self._read_json(data_dir / "programs.json")
        raw_students = self._read_json(data_dir / "students.json")

        if not isinstance(raw_faculties, dict) or not isinstance(raw_programs, dict):
            raise DatasetConfigError("faculties.json and programs.json must be JSON objects")

        try:
            self.faculties = {
                str(code): FacultyConfig.model_validate(payload)
                for code, payload in raw_faculties.items()
            }
            self.programs = {}
            for fac_code, prog_map in raw_programs.items():
                if not isinstance(prog_map, dict):
                    raise DatasetConfigError(
                        f"programs.json entry for faculty '{fac_code}' must be an object"
                    )
                self.programs[str(fac_code)] = {
                    str(prog_code): ProgramConfig.model_validate(prog_payload)
                    for prog_code, prog_payload in prog_map.items()
                }
            self.dataset = AcademicDataset.model_validate(raw_students)
        except ValidationError as exc:
            raise DatasetConfigError(f"Dataset schema validation failed: {exc}") from exc

        # Cross-validate every faculty -> program reference
        for fac_code, fac_cfg in self.faculties.items():
            if fac_code not in self.programs:
                raise DatasetConfigError(
                    f"Faculty '{fac_code}' is missing from programs.json"
                )
            for prog_code in fac_cfg.programs:
                if prog_code not in self.programs[fac_code]:
                    raise DatasetConfigError(
                        f"Faculty '{fac_code}' references unknown program '{prog_code}' in programs.json"
                    )

        # Validate every allowlist NIM maps to a declared (year, faculty, program)
        if self.effective_scan_mode == "allowlist":
            self._validate_allowlist_nims()

    @property
    def effective_scan_mode(self) -> str:
        return self.config.scan_mode_override or self.dataset.scan_mode

    def _build_nim_regex(
        self, year: str, faculty_code: str, program_code: str, padding: int
    ) -> re.Pattern[str]:
        pattern = self.dataset.nim_template.format(
            academic_year=re.escape(year),
            faculty_code=re.escape(faculty_code),
            program_code=re.escape(program_code),
            registration_padded=rf"(?P<reg>\d{{{padding}}})",
        )
        return re.compile(rf"^{pattern}$")

    def _validate_allowlist_nims(self) -> None:
        all_matchers: list[re.Pattern[str]] = []
        for year in self.dataset.academic_years:
            for fac_code, fac_cfg in self.faculties.items():
                for prog_code in fac_cfg.programs:
                    prog_cfg = self.programs[fac_code][prog_code]
                    all_matchers.append(
                        self._build_nim_regex(
                            year, fac_code, prog_code, prog_cfg.registration_padding
                        )
                    )

        for nim in self.dataset.allowed_nims:
            if not nim.isdigit():
                raise DatasetConfigError(f"Malformed NIM in allowed_nims: {nim!r}")
            matched = False
            for matcher in all_matchers:
                match = matcher.match(nim)
                if match and int(match.group("reg")) >= 1:
                    matched = True
                    break
            if not matched:
                raise DatasetConfigError(
                    f"NIM '{nim}' in allowed_nims does not match any configured year/faculty/program"
                )

    def _ordered_years(self) -> list[str]:
        if self.effective_scan_mode == "range" and self.config.filter_years:
            return sorted(
                set(self.config.filter_years),
                key=_year_sort_key,
                reverse=True,
            )
        years = sorted(self.dataset.academic_years, key=_year_sort_key, reverse=True)
        if self.config.filter_years:
            wanted = set(self.config.filter_years)
            years = [y for y in years if y in wanted]
        return years

    def _ordered_faculties(self) -> list[str]:
        faculties = sorted(self.faculties.keys())
        if self.config.filter_faculties:
            wanted = set(self.config.filter_faculties)
            faculties = [f for f in faculties if f in wanted]
        return faculties

    def _ordered_programs(self, faculty_code: str) -> list[str]:
        allowed_degrees = set(self.config.allowed_degree_levels)
        fac_cfg = self.faculties[faculty_code]
        progs = sorted(set(fac_cfg.programs))
        if self.config.filter_programs:
            wanted = set(self.config.filter_programs)
            progs = [p for p in progs if p in wanted]
        return [
            p
            for p in progs
            if self.programs[faculty_code][p].degree_level.upper() in allowed_degrees
        ]

    def _effective_bounds(self, prog_cfg: ProgramConfig) -> tuple[int, int]:
        start = (
            self.config.reg_start
            if self.config.reg_start is not None
            else prog_cfg.registration_range[0]
        )
        end = (
            self.config.reg_end
            if self.config.reg_end is not None
            else prog_cfg.registration_range[1]
        )
        if start > end:
            raise DatasetConfigError(
                f"Effective registration range [{start}, {end}] is invalid for program '{prog_cfg.name}'"
            )
        return start, end

    def _allowlist_regs_for_group(
        self, year: str, fac_code: str, prog_code: str, prog_cfg: ProgramConfig
    ) -> list[int]:
        matcher = self._build_nim_regex(
            year, fac_code, prog_code, prog_cfg.registration_padding
        )
        regs: list[int] = []
        for nim in self.dataset.allowed_nims:
            match = matcher.match(nim)
            if not match:
                continue
            reg_num = int(match.group("reg"))
            if self.config.reg_start is not None and reg_num < self.config.reg_start:
                continue
            if self.config.reg_end is not None and reg_num > self.config.reg_end:
                continue
            regs.append(reg_num)
        return sorted(set(regs))

    def get_summary(self) -> DatasetSummary:
        """Compute summary counts without materializing full student lists."""
        years = self._ordered_years()
        faculties = self._ordered_faculties()
        scan_mode = self.effective_scan_mode

        active_faculties: set[str] = set()
        active_programs: set[tuple[str, str]] = set()
        student_count = 0

        for year in years:
            for fac_code in faculties:
                for prog_code in self._ordered_programs(fac_code):
                    prog_cfg = self.programs[fac_code][prog_code]
                    if scan_mode == "allowlist":
                        count = len(
                            self._allowlist_regs_for_group(year, fac_code, prog_code, prog_cfg)
                        )
                    else:
                        start, end = self._effective_bounds(prog_cfg)
                        count = end - start + 1
                    if count > 0:
                        active_faculties.add(fac_code)
                        active_programs.add((fac_code, prog_code))
                        student_count += count

        return DatasetSummary(
            years=years,
            degree_levels=list(self.config.allowed_degree_levels),
            faculty_count=len(active_faculties),
            program_count=len(active_programs),
            student_count=student_count,
            scan_mode=scan_mode,  # type: ignore[arg-type]
        )

    def iter_students(self) -> Iterator[Student]:
        """Yield Student records lazily in (year desc, faculty asc, program asc, reg asc) order."""
        years = self._ordered_years()
        faculties = self._ordered_faculties()
        scan_mode = self.effective_scan_mode

        for year in years:
            for fac_code in faculties:
                fac_cfg = self.faculties[fac_code]
                for prog_code in self._ordered_programs(fac_code):
                    prog_cfg = self.programs[fac_code][prog_code]
                    padding = prog_cfg.registration_padding

                    if scan_mode == "allowlist":
                        reg_iter: list[int] | range = self._allowlist_regs_for_group(
                            year, fac_code, prog_code, prog_cfg
                        )
                    else:
                        start, end = self._effective_bounds(prog_cfg)
                        reg_iter = range(start, end + 1)

                    for reg_num in reg_iter:
                        reg_padded = str(reg_num).zfill(padding)
                        nim = self.dataset.nim_template.format(
                            academic_year=year,
                            faculty_code=fac_code,
                            program_code=prog_code,
                            registration_padded=reg_padded,
                        )
                        yield Student(
                            academic_year=year,
                            faculty_code=fac_code,
                            faculty_name=fac_cfg.name,
                            program_code=prog_code,
                            program_name=prog_cfg.name,
                            degree_level=prog_cfg.degree_level,
                            registration_number=reg_num,
                            registration_padded=reg_padded,
                            nim=nim,
                        )
