"""Image format detection and two-pass Pillow verification."""

from pathlib import Path

from PIL import Image, ImageFile, UnidentifiedImageError

from core.exceptions import EmptyResponseError, ImageValidationError

# Cap pixel count to avoid decompression bombs (~89 megapixels)
Image.MAX_IMAGE_PIXELS = 89_478_485

FORMAT_TO_EXTENSION: dict[str, str] = {
    "PNG": "png",
    "JPEG": "jpg",
    "WEBP": "webp",
    "GIF": "gif",
    "BMP": "bmp",
    "TIFF": "tiff",
}

_TEXT_PREFIXES = (
    b"<!doctype",
    b"<html",
    b"<head",
    b"<body",
    b"<?xml",
    b"{",
    b"[",
)


def _is_soft_error_text(sample: bytes) -> bool:
    """Detect empty, whitespace, HTML, XML, JSON, or small plain-text payloads."""
    stripped = sample.lstrip(b"\xef\xbb\xbf \t\r\n")
    if not stripped:
        return True
    lowered = stripped.lower()
    if any(lowered.startswith(prefix) for prefix in _TEXT_PREFIXES):
        return True
    if lowered in {b"null", b"none", b"empty", b"not found"}:
        return True
    return False


def detect_and_verify_image(file_path: Path) -> tuple[str, str, int, int]:
    """Verify image integrity in two Pillow passes and return (format, ext, width, height)."""
    if not file_path.exists():
        raise EmptyResponseError(f"File does not exist: {file_path}")

    size = file_path.stat().st_size
    if size == 0:
        raise EmptyResponseError("Downloaded file is 0 bytes")

    with file_path.open("rb") as fh:
        head = fh.read(512)

    if _is_soft_error_text(head):
        raise EmptyResponseError("Response contains empty, HTML, XML, or JSON payload")

    # Pass 1: header & structural verification
    try:
        with Image.open(file_path) as img:
            img_format = (img.format or "").upper()
            img.verify()
    except UnidentifiedImageError as exc:
        # Small plain-text 404/error messages should be ignored as empty soft-404s
        if size <= 4096:
            try:
                text = file_path.read_bytes().decode("utf-8")
                if text.isprintable() or all(ch.isspace() or ch.isprintable() for ch in text):
                    raise EmptyResponseError("Response is plain-text error message") from exc
            except UnicodeDecodeError:
                pass
        raise ImageValidationError(f"Unrecognized or corrupted image payload: {exc}") from exc
    except Exception as exc:
        raise ImageValidationError(f"Image structural verification failed: {exc}") from exc

    if img_format not in FORMAT_TO_EXTENSION:
        raise ImageValidationError(f"Unsupported image format: {img_format or 'UNKNOWN'}")

    # Pass 2: full pixel decode with truncated images rejected
    previous_flag = ImageFile.LOAD_TRUNCATED_IMAGES
    ImageFile.LOAD_TRUNCATED_IMAGES = False
    try:
        with Image.open(file_path) as img:
            width, height = img.size
            img.load()
    except Exception as exc:
        raise ImageValidationError(f"Corrupted or truncated image payload: {exc}") from exc
    finally:
        ImageFile.LOAD_TRUNCATED_IMAGES = previous_flag

    return img_format, FORMAT_TO_EXTENSION[img_format], width, height
