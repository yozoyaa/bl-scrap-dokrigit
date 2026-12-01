"""Unit tests for DirectoryOrganizer lazy creation, staging, and atomic moves."""

from pathlib import Path

from core.organizer import DirectoryOrganizer
from models.student import Student


def _make_student(reg: int = 1) -> Student:
    return Student(
        academic_year="23",
        faculty_code="11",
        faculty_name="FTI",
        program_code="50",
        program_name="Teknik Informatika",
        degree_level="S1",
        registration_number=reg,
        registration_padded=f"{reg:04d}",
        nim=f"231150{reg:04d}",
    )


def test_lazy_directory_creation_and_hierarchy(tmp_path: Path) -> None:
    download_dir = tmp_path / "downloads"
    organizer = DirectoryOrganizer(download_dir)
    student = _make_student(7)

    # Querying dir or checking existing files must NOT create folders on disk
    assert organizer.find_existing_document(student, "KTP", ["jpg", "png"]) is None
    assert not organizer.get_student_dir(student).exists()

    temp_file = organizer.create_temp_path()
    temp_file.write_bytes(b"valid-image-bytes")

    final_path = organizer.finalize_download(
        temp_path=temp_file,
        student=student,
        document_type="KTP",
        canonical_ext="jpg",
    )

    assert final_path == download_dir / "23" / "11" / "50" / "0007" / "KTP.jpg"
    assert final_path.exists()
    assert not temp_file.exists()


def test_extension_agnostic_lookup_and_clean_overwrite(tmp_path: Path) -> None:
    organizer = DirectoryOrganizer(tmp_path / "downloads")
    student = _make_student(3)

    temp_png = organizer.create_temp_path()
    temp_png.write_bytes(b"first")
    first_path = organizer.finalize_download(temp_png, student, "KTP", "png")

    found = organizer.find_existing_document(student, "KTP", ["jpg", "jpeg"])
    assert found == first_path

    temp_jpg = organizer.create_temp_path()
    temp_jpg.write_bytes(b"second")
    second_path = organizer.finalize_download(
        temp_jpg,
        student,
        "KTP",
        "jpg",
        overwrite=True,
        extensions=["png", "jpg"],
    )

    assert second_path.exists()
    assert not first_path.exists()


def test_cleanup_staging_dir_removes_leftover_parts(tmp_path: Path) -> None:
    organizer = DirectoryOrganizer(tmp_path / "downloads")
    part = organizer.create_temp_path()
    part.write_bytes(b"partial")
    assert organizer.staging_dir.exists()

    organizer.cleanup_staging_dir()
    assert not part.exists()
    assert not organizer.staging_dir.exists()
