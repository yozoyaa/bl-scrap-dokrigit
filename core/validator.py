"""File integrity validator combining size, SHA-256 placeholder checks, and Pillow."""

import hashlib
from pathlib import Path
from typing import Iterable

from core.exceptions import EmptyResponseError
from core.image_detector import detect_and_verify_image
from models.document import ValidatedImage


def compute_sha256(file_path: Path, chunk_size: int = 65_536) -> str:
    """Compute hex SHA-256 digest of a file without loading it all into memory."""
    digest = hashlib.sha256()
    with file_path.open("rb") as fh:
        while chunk := fh.read(chunk_size):
            digest.update(chunk)
    return digest.hexdigest().lower()


class FileValidator:
    """Validates staged downloads before they are finalized into student directories."""

    def __init__(self, ignore_content_hashes: Iterable[str] = ()) -> None:
        self.ignore_content_hashes = {
            h.strip().lower() for h in ignore_content_hashes if h.strip()
        }

    def validate_file(self, temp_path: Path) -> ValidatedImage:
        """Validate temp_path and return ValidatedImage metadata or raise typed errors."""
        if not temp_path.exists() or temp_path.stat().st_size == 0:
            raise EmptyResponseError("Downloaded response body is empty")

        size_bytes = temp_path.stat().st_size
        sha256 = compute_sha256(temp_path)
        if sha256 in self.ignore_content_hashes:
            raise EmptyResponseError(
                f"Response matches ignored placeholder SHA-256: {sha256}"
            )

        img_format, canonical_ext, width, height = detect_and_verify_image(temp_path)
        return ValidatedImage(
            image_format=img_format,
            canonical_extension=canonical_ext,
            sha256=sha256,
            size_bytes=size_bytes,
            width=width,
            height=height,
        )
