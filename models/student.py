"""Pydantic models describing academic hierarchy and synthetic students."""

from typing import Literal

from pydantic import BaseModel, Field, field_validator


class FacultyConfig(BaseModel):
    """Configuration for a university faculty and its study program codes."""

    name: str = Field(..., min_length=1)
    programs: list[str] = Field(default_factory=list)


class ProgramConfig(BaseModel):
    """Configuration for a faculty-scoped study program."""

    name: str = Field(..., min_length=1)
    degree_level: str = Field(default="S1", min_length=1)
    registration_range: tuple[int, int] = (1, 10)
    registration_padding: int = Field(default=4, ge=1, le=8)

    @field_validator("degree_level")
    @classmethod
    def _normalize_degree_level(cls, value: str) -> str:
        return value.strip().upper()

    @field_validator("registration_range")
    @classmethod
    def _validate_range(cls, value: tuple[int, int]) -> tuple[int, int]:
        start, end = value
        if start < 1 or end > 9999 or start > end:
            raise ValueError(
                f"Invalid registration_range {value}; expected 1 <= start <= end <= 9999"
            )
        return (start, end)


class AcademicDataset(BaseModel):
    """Top-level student dataset specification loaded from data/students.json."""

    academic_years: list[str] = Field(..., min_length=1)
    nim_template: str = Field(
        default="{academic_year}{faculty_code}{program_code}{registration_padded}",
        min_length=1,
    )
    scan_mode: Literal["allowlist", "range"] = "allowlist"
    allowed_nims: list[str] = Field(default_factory=list)

    @field_validator("academic_years")
    @classmethod
    def _validate_years(cls, values: list[str]) -> list[str]:
        cleaned = [str(y).strip() for y in values if str(y).strip()]
        if not cleaned:
            raise ValueError("academic_years cannot be empty")
        return cleaned

    @field_validator("allowed_nims")
    @classmethod
    def _normalize_nims(cls, values: list[str]) -> list[str]:
        return [str(n).strip() for n in values if str(n).strip()]


class Student(BaseModel):
    """Resolved student record yielded by StudentScanner."""

    academic_year: str
    faculty_code: str
    faculty_name: str
    program_code: str
    program_name: str
    degree_level: str
    registration_number: int
    registration_padded: str
    nim: str


class DatasetSummary(BaseModel):
    """Metadata summary computed by StudentScanner without materializing full ranges."""

    years: list[str]
    degree_levels: list[str]
    faculty_count: int
    program_count: int
    student_count: int
    scan_mode: Literal["allowlist", "range"]
