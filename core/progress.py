"""Logging setup, Rich terminal dashboard, and JSON summary report writer."""

import json
import logging
from pathlib import Path
import threading
from typing import Optional

from rich.console import Console
from rich.progress import (
    BarColumn,
    MofNCompleteColumn,
    Progress,
    SpinnerColumn,
    TextColumn,
    TimeElapsedColumn,
)

from config import AppConfig
from models.document import DocumentStatus, RunSummary, StudentDownloadResult
from models.student import DatasetSummary


def setup_logging(log_dir: Path) -> logging.Logger:
    """Configure UTF-8 application.log (INFO+) and errors.log (ERROR+)."""
    log_dir.mkdir(parents=True, exist_ok=True)
    app_logger = logging.getLogger("downloader")
    app_logger.setLevel(logging.INFO)
    app_logger.propagate = False

    close_logging()

    formatter = logging.Formatter(
        fmt="%(asctime)s | %(levelname)-8s | %(name)s | %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )

    app_handler = logging.FileHandler(log_dir / "application.log", encoding="utf-8")
    app_handler.setLevel(logging.INFO)
    app_handler.setFormatter(formatter)

    err_handler = logging.FileHandler(log_dir / "errors.log", encoding="utf-8")
    err_handler.setLevel(logging.ERROR)
    err_handler.setFormatter(formatter)

    app_logger.addHandler(app_handler)
    app_logger.addHandler(err_handler)
    return app_logger


def close_logging() -> None:
    """Flush and close all handlers attached to the downloader logger."""
    app_logger = logging.getLogger("downloader")
    for handler in list(app_logger.handlers):
        try:
            handler.flush()
            handler.close()
        finally:
            app_logger.removeHandler(handler)


def write_summary_report(summary: RunSummary, log_dir: Path) -> Path:
    """Serialize RunSummary to logs/summary_report.json (or check_report.json) using UTF-8."""
    log_dir.mkdir(parents=True, exist_ok=True)
    filename = "check_report.json" if summary.check_only else "summary_report.json"
    report_path = log_dir / filename
    summary.report_path = report_path
    payload = summary.model_dump(mode="json")
    report_path.write_text(
        json.dumps(payload, indent=2, ensure_ascii=False),
        encoding="utf-8",
    )
    return report_path


class DownloadDashboard:
    """Thread-safe Rich terminal dashboard displaying live download progress."""

    def __init__(self, console: Optional[Console] = None) -> None:
        self.console = console or Console()
        self._lock = threading.Lock()
        self.downloaded = 0
        self.found = 0
        self.skipped = 0
        self.empty = 0
        self.failed = 0
        self.processed = 0
        self._check_only = False
        self._progress: Optional[Progress] = None
        self._task_id = None

    def print_header(
        self,
        config: AppConfig,
        dataset_summary: DatasetSummary,
        discovery_effective: str,
    ) -> None:
        years_label = (
            f"{dataset_summary.years[0]} - {dataset_summary.years[-1]}"
            if len(dataset_summary.years) > 1
            else (dataset_summary.years[0] if dataset_summary.years else "None")
        )
        check_tag = " [CHECK ONLY — no files downloaded]" if config.check_only else ""
        head_tag = " [FAST HEAD]" if (config.check_only and config.fast_head) else ""
        engine_label = "ASYNC (HTTP/2)" if config.http_engine == "async" else "SYNC (requests)"
        self.console.print("=" * 56)
        self.console.print("       STUDENT DOCUMENT DOWNLOADER", style="bold cyan")
        self.console.print("=" * 56)
        self.console.print(
            f"Mode             : {config.app_mode} (Discovery: {config.discovery_mode.value.upper()} -> {discovery_effective.upper()}){check_tag}{head_tag}"
        )
        self.console.print(f"Engine           : {engine_label}")
        self.console.print(f"Scan Mode        : {dataset_summary.scan_mode.upper()}")
        self.console.print(f"Degree Levels    : {', '.join(dataset_summary.degree_levels)}")
        self.console.print(f"Academic Years   : {years_label}")
        self.console.print(f"Faculties        : {dataset_summary.faculty_count}")
        self.console.print(f"Programs         : {dataset_summary.program_count}")
        self.console.print(f"Students         : {dataset_summary.student_count}")
        self.console.print(f"Documents/Student: {len(config.document_types)}")
        self.console.print(f"Workers          : {config.max_workers}")
        self.console.print("-" * 56)

    def start_progress(self, total_students: int, check_only: bool = False) -> Progress:
        self._check_only = check_only
        self._progress = Progress(
            SpinnerColumn(),
            TextColumn("[progress.description]{task.description}"),
            BarColumn(),
            MofNCompleteColumn(),
            TimeElapsedColumn(),
            console=self.console,
        )
        self._task_id = self._progress.add_task(
            "Checking URLs" if check_only else "Processing students",
            total=total_students,
        )
        return self._progress

    def on_student_complete(self, result: StudentDownloadResult) -> None:
        with self._lock:
            self.processed += 1
            for doc in result.documents:
                if doc.status == DocumentStatus.DOWNLOADED:
                    self.downloaded += 1
                elif doc.status == DocumentStatus.FOUND:
                    self.found += 1
                elif doc.status == DocumentStatus.SKIPPED_EXISTING:
                    self.skipped += 1
                elif doc.status == DocumentStatus.EMPTY_OR_MISSING:
                    self.empty += 1
                elif doc.status == DocumentStatus.FAILED:
                    self.failed += 1

            if self._progress is not None and self._task_id is not None:
                desc = (
                    f"Found:{self.found} Empty:{self.empty} Err:{self.failed}"
                    if self._check_only
                    else f"DL:{self.downloaded} Skip:{self.skipped} Empty:{self.empty} Err:{self.failed}"
                )
                self._progress.update(
                    self._task_id,
                    advance=1,
                    description=desc,
                )

    def print_summary(self, summary: RunSummary) -> None:
        self.console.print("-" * 56)
        if summary.check_only:
            status_label = (
                "Check Cancelled (Partial Run)"
                if summary.cancelled
                else "Check Completed! (No files downloaded)"
            )
        else:
            status_label = "Cancelled (Partial Run)" if summary.cancelled else "Completed!"
        self.console.print(status_label, style="bold yellow" if summary.cancelled else "bold green")
        self.console.print(f"Total Students          : {summary.total_students}")
        self.console.print(f"Complete Students       : {summary.complete_students}")
        self.console.print(f"Partial Students        : {summary.partial_students}")
        self.console.print(f"Ignored / Empty Students: {summary.empty_ignored_students}")
        self.console.print(f"Failed Students         : {summary.failed_students}")
        if summary.check_only:
            self.console.print(f"URLs / Docs With Image  : {summary.documents_found}")
            self.console.print(f"URLs / Docs Empty       : {summary.documents_empty}")
            self.console.print(f"URLs / Docs Failed      : {summary.documents_failed}")
            self.console.print(f"Total HTTP Probes       : {summary.total_http_attempts}")
            self.console.print(f"Duration                : {summary.duration_seconds:.2f}s")
            if summary.report_path:
                self.console.print(f"Check Report            : {summary.report_path}")
        else:
            self.console.print(f"Documents Downloaded    : {summary.documents_downloaded}")
            self.console.print(f"Documents Skipped       : {summary.documents_skipped}")
            self.console.print(f"Documents Empty/Missing : {summary.documents_empty}")
            self.console.print(f"Documents Failed        : {summary.documents_failed}")
            self.console.print(f"Duration                : {summary.duration_seconds:.2f}s")
            self.console.print(f"Output Directory        : {summary.output_dir}")
            if summary.report_path:
                self.console.print(f"Summary Report          : {summary.report_path}")
        self.console.print("=" * 56)
