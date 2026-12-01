"""Pydantic models and enums for document validation, results, and run reports."""

from enum import Enum
from pathlib import Path
from typing import Optional

from pydantic import BaseModel, Field, computed_field

from models.student import Student


class DiscoveryMode(str, Enum):
    """How document URLs/extensions are discovered for each student."""

    AUTO = "auto"
    MANIFEST = "manifest"
    EXTENSION_FALLBACK = "extension_fallback"


class DocumentStatus(str, Enum):
    """Per-document download outcome."""

    DOWNLOADED = "downloaded"
    FOUND = "found"
    SKIPPED_EXISTING = "skipped_existing"
    EMPTY_OR_MISSING = "empty_or_missing"
    FAILED = "failed"


class StudentStatus(str, Enum):
    """Aggregate student outcome distinguishing ignored empty NIMs from failures."""

    COMPLETE = "complete"
    PARTIAL = "partial"
    EMPTY = "empty"
    FAILED = "failed"


class ValidatedImage(BaseModel):
    """Result of validating a staged file with Pillow and hashing."""

    image_format: str
    canonical_extension: str
    sha256: str
    size_bytes: int
    width: int
    height: int


class DocumentResult(BaseModel):
    """Outcome record for a single student document category."""

    nim: str
    document_type: str
    status: DocumentStatus
    url: Optional[str] = None
    detected_format: Optional[str] = None
    saved_path: Optional[str] = None
    sha256: Optional[str] = None
    bytes_written: int = 0
    attempts: int = 0
    error_message: Optional[str] = None


class StudentDownloadResult(BaseModel):
    """Aggregated download outcome for one student."""

    student: Student
    documents: list[DocumentResult] = Field(default_factory=list)

    @computed_field
    @property
    def status(self) -> StudentStatus:
        """Classify student as COMPLETE, PARTIAL, EMPTY (ignored), or FAILED."""
        if not self.documents:
            return StudentStatus.EMPTY

        succeeded = sum(
            1
            for doc in self.documents
            if doc.status
            in {
                DocumentStatus.DOWNLOADED,
                DocumentStatus.FOUND,
                DocumentStatus.SKIPPED_EXISTING,
            }
        )
        failed = sum(1 for doc in self.documents if doc.status == DocumentStatus.FAILED)

        if succeeded == len(self.documents):
            return StudentStatus.COMPLETE
        if succeeded > 0:
            return StudentStatus.PARTIAL
        if failed > 0:
            return StudentStatus.FAILED
        return StudentStatus.EMPTY


class RunSummary(BaseModel):
    """Final run metrics serialized to logs/summary_report.json."""

    app_mode: str
    discovery_mode_requested: str
    discovery_mode_effective: str
    base_url: str
    output_dir: str
    duration_seconds: float
    cancelled: bool = False
    check_only: bool = False
    total_students: int = 0
    complete_students: int = 0
    partial_students: int = 0
    empty_ignored_students: int = 0
    failed_students: int = 0
    documents_downloaded: int = 0
    documents_found: int = 0
    documents_skipped: int = 0
    documents_empty: int = 0
    documents_failed: int = 0
    total_http_attempts: int = 0
    students: list[StudentDownloadResult] = Field(default_factory=list)
    report_path: Optional[Path] = None
