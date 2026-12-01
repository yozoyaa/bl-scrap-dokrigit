"""Directory hierarchy organizer with lazy creation and atomic staging."""

import threading
import uuid
from pathlib import Path
from typing import Iterable, Optional

from models.student import Student


class DirectoryOrganizer:
    """Manages staging temp files and organizing validated student documents."""

    def __init__(self, download_dir: Path) -> None:
        self.download_dir = download_dir
        self.staging_dir = download_dir / ".tmp"
        self._lock = threading.Lock()

    def get_student_dir(self, student: Student) -> Path:
        """Return target student directory path without creating it on disk."""
        return (
            self.download_dir
            / student.academic_year
            / student.faculty_code
            / student.program_code
            / student.registration_padded
        )

    def create_temp_path(self) -> Path:
        """Allocate a unique temp file path inside downloads/.tmp/."""
        with self._lock:
            self.staging_dir.mkdir(parents=True, exist_ok=True)
        return self.staging_dir / f"{uuid.uuid4().hex}.part"

    def find_existing_document(
        self,
        student: Student,
        document_type: str,
        extensions: Iterable[str],
    ) -> Optional[Path]:
        """Check across all possible extensions whether a valid non-empty file already exists."""
        student_dir = self.get_student_dir(student)
        if not student_dir.exists():
            return None

        candidate_exts = list(
            dict.fromkeys(
                [ext.lower().lstrip(".") for ext in extensions]
                + ["jpg", "jpeg", "png", "webp", "gif", "bmp", "tiff", "tif"]
            )
        )
        for ext in candidate_exts:
            candidate = student_dir / f"{document_type}.{ext}"
            if candidate.is_file() and candidate.stat().st_size > 0:
                return candidate
        return None

    def finalize_download(
        self,
        temp_path: Path,
        student: Student,
        document_type: str,
        canonical_ext: str,
        overwrite: bool = False,
        extensions: Iterable[str] = (),
    ) -> Path:
        """Lazily create target directory and atomically move validated file into place."""
        student_dir = self.get_student_dir(student)
        final_path = student_dir / f"{document_type}.{canonical_ext}"

        with self._lock:
            student_dir.mkdir(parents=True, exist_ok=True)
            if overwrite:
                stale_exts = set(
                    [ext.lower().lstrip(".") for ext in extensions]
                    + ["jpg", "jpeg", "png", "webp", "gif", "bmp", "tiff", "tif"]
                )
                for ext in stale_exts:
                    if ext == canonical_ext:
                        continue
                    stale_path = student_dir / f"{document_type}.{ext}"
                    if stale_path.is_file():
                        stale_path.unlink()
            temp_path.replace(final_path)

        return final_path

    def cleanup_staging_dir(self) -> None:
        """Remove any leftover .part/.tmp files and delete staging dir when empty."""
        with self._lock:
            if not self.staging_dir.exists():
                return
            for item in self.staging_dir.iterdir():
                if item.is_file() and item.suffix in {".part", ".tmp"}:
                    item.unlink(missing_ok=True)
            try:
                if not any(self.staging_dir.iterdir()):
                    self.staging_dir.rmdir()
            except OSError:
                pass
