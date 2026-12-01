"""Deterministic generator for synthetic sample images, manifest, and trap fixtures."""

import json
from pathlib import Path
import shutil

from PIL import Image, ImageDraw

DEFAULT_SAMPLE_DIR = Path(__file__).resolve().parent / "sample_data"

_PIL_SAVE_FORMAT = {
    "png": "PNG",
    "jpg": "JPEG",
    "jpeg": "JPEG",
    "webp": "WEBP",
    "gif": "GIF",
    "bmp": "BMP",
    "tiff": "TIFF",
    "tif": "TIFF",
}

_COMPLETE_STUDENTS: dict[str, dict[str, str]] = {
    "2511500001": {"AKTALAHIR": "png", "KK": "jpg", "KTP": "webp"},
    "2411500001": {"AKTALAHIR": "jpeg", "KK": "png", "KTP": "gif"},
    "2311500001": {"AKTALAHIR": "png", "KK": "jpg", "KTP": "jpeg"},
    "2311510001": {"AKTALAHIR": "bmp", "KK": "tiff", "KTP": "png"},
    "2311520001": {"AKTALAHIR": "jpg", "KK": "webp", "KTP": "tif"},
    "2331500001": {"AKTALAHIR": "png", "KK": "jpg", "KTP": "webp"},
    "2331510001": {"AKTALAHIR": "jpeg", "KK": "png", "KTP": "gif"},
    "2341500001": {"AKTALAHIR": "png", "KK": "bmp", "KTP": "jpg"},
    "2341510001": {"AKTALAHIR": "webp", "KK": "png", "KTP": "tiff"},
    "2351500001": {"AKTALAHIR": "jpg", "KK": "jpeg", "KTP": "png"},
    "2351510001": {"AKTALAHIR": "png", "KK": "jpg", "KTP": "webp"},
    "2371500001": {"AKTALAHIR": "png", "KK": "jpg", "KTP": "jpeg"},
}

_BG_COLORS = {
    "AKTALAHIR": (232, 244, 252),
    "KK": (236, 250, 238),
    "KTP": (252, 244, 232),
}


def _render_synthetic_image(dest: Path, nim: str, doc_type: str, save_fmt: str) -> None:
    dest.parent.mkdir(parents=True, exist_ok=True)
    bg = _BG_COLORS.get(doc_type, (240, 240, 240))
    img = Image.new("RGB", (320, 200), color=bg)
    draw = ImageDraw.Draw(img)
    draw.rectangle([(10, 10), (309, 189)], outline=(50, 70, 110), width=3)
    draw.text((24, 34), "SYNTHETIC TEST DOCUMENT", fill=(20, 35, 70))
    draw.text((24, 78), f"DOC : {doc_type}", fill=(30, 30, 30))
    draw.text((24, 108), f"NIM : {nim}", fill=(30, 30, 30))
    draw.text((24, 138), f"FMT : {save_fmt}", fill=(70, 70, 70))
    img.save(dest, format=save_fmt)


def seed_sample_data(sample_dir: Path = DEFAULT_SAMPLE_DIR, force: bool = False) -> Path:
    """Create deterministic synthetic images, manifest.json, and trap scenario config."""
    manifest_path = sample_dir / "manifest.json"
    scenarios_path = sample_dir / "scenarios.json"

    if not force and manifest_path.exists() and scenarios_path.exists():
        return sample_dir

    if force and sample_dir.exists():
        shutil.rmtree(sample_dir)

    sample_dir.mkdir(parents=True, exist_ok=True)
    manifest: dict[str, dict[str, str]] = {}

    # 1. Complete mixed-format S1 students across all 5 faculties
    for nim, docs in _COMPLETE_STUDENTS.items():
        manifest[nim] = dict(docs)
        for doc_type, ext in docs.items():
            filename = f"{doc_type}-{nim}.{ext}"
            _render_synthetic_image(
                sample_dir / nim / filename,
                nim=nim,
                doc_type=doc_type,
                save_fmt=_PIL_SAVE_FORMAT[ext],
            )

    # 2. Partial student (KK missing -> 404)
    manifest["2311500002"] = {"AKTALAHIR": "png", "KTP": "jpg"}
    _render_synthetic_image(
        sample_dir / "2311500002" / "AKTALAHIR-2311500002.png",
        "2311500002",
        "AKTALAHIR",
        "PNG",
    )
    _render_synthetic_image(
        sample_dir / "2311500002" / "KTP-2311500002.jpg",
        "2311500002",
        "KTP",
        "JPEG",
    )

    # 3. Mismatched extension student (KTP served as .png URL with JPEG bytes)
    manifest["2311500003"] = {"AKTALAHIR": "png", "KK": "webp", "KTP": "png"}
    _render_synthetic_image(
        sample_dir / "2311500003" / "AKTALAHIR-2311500003.png",
        "2311500003",
        "AKTALAHIR",
        "PNG",
    )
    _render_synthetic_image(
        sample_dir / "2311500003" / "KK-2311500003.webp",
        "2311500003",
        "KK",
        "WEBP",
    )
    _render_synthetic_image(
        sample_dir / "2311500003" / "KTP-2311500003.png",
        "2311500003",
        "KTP",
        "JPEG",
    )

    # 4. Corrupted binary student (KK is truncated PNG bytes; AKTALAHIR & KTP valid)
    manifest["2311500004"] = {"AKTALAHIR": "jpg", "KK": "png", "KTP": "png"}
    _render_synthetic_image(
        sample_dir / "2311500004" / "AKTALAHIR-2311500004.jpg",
        "2311500004",
        "AKTALAHIR",
        "JPEG",
    )
    _render_synthetic_image(
        sample_dir / "2311500004" / "KTP-2311500004.png",
        "2311500004",
        "KTP",
        "PNG",
    )
    corrupt_path = sample_dir / "2311500004" / "KK-2311500004.png"
    corrupt_path.parent.mkdir(parents=True, exist_ok=True)
    corrupt_path.write_bytes(b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00corrupted")

    # 5-8. Trap NIMs (empty / 204 / soft-404 / 404)
    # List 0005, 0006, 0007 in manifest so both manifest & --no-manifest runs test them;
    # 2311500967 is absent from manifest and returns 404 on every URL.
    manifest["2311500005"] = {"AKTALAHIR": "jpg", "KK": "jpg", "KTP": "jpg"}
    manifest["2311500006"] = {"AKTALAHIR": "png", "KK": "png", "KTP": "png"}
    manifest["2311500007"] = {"AKTALAHIR": "jpg", "KK": "jpg", "KTP": "jpg"}

    scenarios = {
        "2311500005": "empty_200",
        "2311500006": "no_content_204",
        "2311500007": "soft_404",
        "2311500967": "not_found_404",
    }

    manifest_path.write_text(
        json.dumps(manifest, indent=2, sort_keys=True),
        encoding="utf-8",
    )
    scenarios_path.write_text(
        json.dumps(scenarios, indent=2, sort_keys=True),
        encoding="utf-8",
    )
    return sample_dir


if __name__ == "__main__":
    out_dir = seed_sample_data(force=True)
    print(f"Seeded synthetic mock data into {out_dir}")
