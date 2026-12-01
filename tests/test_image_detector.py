"""Unit tests for image format detection, two-pass Pillow validation, and trap rejection."""

from pathlib import Path

import pytest

from core.exceptions import EmptyResponseError, ImageValidationError
from core.image_detector import detect_and_verify_image
from core.validator import FileValidator, compute_sha256
from tests.conftest import make_image_bytes


@pytest.mark.parametrize(
    ("pil_fmt", "expected_ext"),
    [
        ("PNG", "png"),
        ("JPEG", "jpg"),
        ("WEBP", "webp"),
        ("GIF", "gif"),
        ("BMP", "bmp"),
        ("TIFF", "tiff"),
    ],
)
def test_detect_valid_image_formats(tmp_path: Path, pil_fmt: str, expected_ext: str) -> None:
    sample = tmp_path / f"doc.{expected_ext}"
    sample.write_bytes(make_image_bytes(pil_fmt))

    fmt, ext, width, height = detect_and_verify_image(sample)
    assert fmt == pil_fmt
    assert ext == expected_ext
    assert (width, height) == (64, 48)


def test_mismatched_extension_detects_real_format(tmp_path: Path) -> None:
    disguised = tmp_path / "KTP-2311500003.png"
    disguised.write_bytes(make_image_bytes("JPEG"))

    fmt, ext, _, _ = detect_and_verify_image(disguised)
    assert fmt == "JPEG"
    assert ext == "jpg"


@pytest.mark.parametrize(
    "payload",
    [
        b"",
        b"   \r\n\t  ",
        b"<!DOCTYPE html><html><body>404</body></html>",
        b"<html><body>Empty</body></html>",
        b'{"error": "not found", "data": null}',
        b"Not Found",
    ],
)
def test_rejects_empty_and_soft_error_payloads(tmp_path: Path, payload: bytes) -> None:
    path = tmp_path / "trap.part"
    path.write_bytes(payload)

    with pytest.raises(EmptyResponseError):
        FileValidator().validate_file(path)


def test_rejects_corrupted_binary_image(tmp_path: Path) -> None:
    corrupt = tmp_path / "broken.part"
    png_bytes = make_image_bytes("PNG")
    corrupt.write_bytes(png_bytes[: len(png_bytes) // 2])

    with pytest.raises(ImageValidationError):
        detect_and_verify_image(corrupt)


def test_rejects_ignored_placeholder_sha256(tmp_path: Path) -> None:
    placeholder = tmp_path / "placeholder.part"
    placeholder.write_bytes(make_image_bytes("PNG"))
    digest = compute_sha256(placeholder)

    validator = FileValidator(ignore_content_hashes=[digest])
    with pytest.raises(EmptyResponseError):
        validator.validate_file(placeholder)
