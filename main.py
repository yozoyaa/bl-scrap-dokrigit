"""CLI entry point for the Student Document Downloader."""

import argparse
import asyncio
import signal
import sys
import threading
from pathlib import Path
from typing import Optional

from rich.console import Console

from config import load_config
from core.async_downloader import AsyncDocumentDownloader
from core.downloader import DocumentDownloader
from core.exceptions import DownloaderError
from core.organizer import DirectoryOrganizer
from core.progress import (
    DownloadDashboard,
    close_logging,
    setup_logging,
    write_summary_report,
)
from core.scanner import StudentScanner
from core.validator import FileValidator
from models.document import DiscoveryMode


def _split_csv(value: Optional[str]) -> Optional[list[str]]:
    if value is None:
        return None
    items = [item.strip() for item in value.split(",") if item.strip()]
    return items


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Automated student document downloader with trap-safe empty NIM handling."
    )
    parser.add_argument("--base-url", help="Override BASE_URL endpoint")
    parser.add_argument("--manifest-url", help="Override MANIFEST_URL endpoint")
    parser.add_argument(
        "--allowed-hosts",
        help="Comma-separated permitted hostnames (e.g., budiluhur-python-uas.xyz)",
    )
    parser.add_argument(
        "--url-template",
        help="Override DOCUMENT_URL_TEMPLATE (e.g., {base_url}/{nim}/{document}-{nim}.{extension})",
    )
    parser.add_argument(
        "--no-verify-ssl",
        action="store_true",
        help="Disable SSL certificate verification for HTTPS test endpoints",
    )
    parser.add_argument(
        "--mode",
        choices=[m.value for m in DiscoveryMode],
        help="Discovery mode: auto, manifest, or extension_fallback",
    )
    parser.add_argument(
        "--scan-mode",
        choices=["allowlist", "range"],
        help="Override dataset scan_mode",
    )
    parser.add_argument("--workers", type=int, help="Maximum concurrent workers (1..128)")
    parser.add_argument("--output-dir", type=Path, help="Override DOWNLOAD_DIR output folder")
    parser.add_argument(
        "--overwrite",
        action="store_true",
        default=None,
        help="Overwrite existing downloaded files",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Preview targeted students and candidate URLs without downloading or writing files",
    )
    parser.add_argument(
        "--check-only",
        action="store_true",
        help="Check live URLs and validate images without saving any files to disk",
    )
    parser.add_argument(
        "--fast-head",
        action="store_true",
        help="Use HTTP HEAD probes in --check-only mode when supported (falls back to GET if 405)",
    )
    parser.add_argument(
        "--engine",
        choices=["async", "sync"],
        help="HTTP engine: async (HTTP/2, default) or sync (requests)",
    )
    parser.add_argument("--years", help="Comma-separated academic years filter (e.g., 25,23)")
    parser.add_argument("--faculties", help="Comma-separated faculty codes filter (e.g., 11,31)")
    parser.add_argument("--programs", help="Comma-separated program codes filter (e.g., 50,51)")
    parser.add_argument("--degrees", help="Comma-separated degree levels (default: S1)")
    parser.add_argument("--reg-start", type=int, help="Dynamic registration start (1..9999)")
    parser.add_argument("--reg-end", type=int, help="Dynamic registration end (1..9999)")
    parser.add_argument(
        "--max-reg",
        type=int,
        help="Shorthand alias for --reg-end (e.g., 100, 500, 1000, 2000)",
    )
    parser.add_argument(
        "--extensions",
        help="Comma-separated extensions override (e.g., jpg,jpeg,png)",
    )
    parser.add_argument(
        "--stop-after-empty",
        type=int,
        help="Stop a (year, faculty, program) group after N consecutive empty NIMs (0 = disabled)",
    )
    return parser


def main(argv: Optional[list[str]] = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    console = Console()

    effective_reg_end = args.max_reg if args.max_reg is not None else args.reg_end

    if args.dry_run and args.check_only:
        console.print("[bold red]Configuration error:[/bold red] --dry-run and --check-only cannot be used together.")
        return 1
    if args.fast_head and not args.check_only:
        console.print("[bold red]Configuration error:[/bold red] --fast-head can only be used together with --check-only.")
        return 1

    try:
        config = load_config(
            base_url=args.base_url,
            manifest_url=args.manifest_url,
            allowed_hosts=_split_csv(args.allowed_hosts),
            document_url_template=args.url_template,
            verify_ssl=False if args.no_verify_ssl else None,
            discovery_mode=DiscoveryMode(args.mode) if args.mode else None,
            scan_mode_override=args.scan_mode,
            max_workers=args.workers,
            download_dir=args.output_dir,
            overwrite_existing=args.overwrite,
            check_only=args.check_only,
            fast_head=args.fast_head,
            http_engine=args.engine,
            filter_years=_split_csv(args.years),
            filter_faculties=_split_csv(args.faculties),
            filter_programs=_split_csv(args.programs),
            allowed_degree_levels=_split_csv(args.degrees),
            reg_start=args.reg_start,
            reg_end=effective_reg_end,
            supported_extensions=_split_csv(args.extensions),
            max_consecutive_empty=args.stop_after_empty,
        )
        scanner = StudentScanner(config)
        dataset_summary = scanner.get_summary()
    except (DownloaderError, ValueError) as exc:
        console.print(f"[bold red]Configuration error:[/bold red] {exc}")
        return 1

    if args.dry_run:
        dashboard = DownloadDashboard(console=console)
        dashboard.print_header(config, dataset_summary, config.discovery_mode.value)
        console.print("[yellow]DRY RUN — no HTTP requests or file writes will be performed.[/yellow]")
        preview_limit = 20
        shown = 0
        for student in scanner.iter_students():
            if shown < preview_limit:
                sample_url = config.document_url_template.format(
                    base_url=config.base_url,
                    nim=student.nim,
                    document=config.document_types[0],
                    extension=config.supported_extensions[0],
                )
                console.print(
                    f"  {student.nim} | {student.academic_year}/{student.faculty_code}/{student.program_code} "
                    f"({student.program_name} - {student.degree_level}) -> e.g. {sample_url}"
                )
                shown += 1
            else:
                break
        remaining = dataset_summary.student_count - shown
        if remaining > 0:
            console.print(f"  ... and {remaining} more student(s)")
        return 0

    logger = setup_logging(config.log_dir)
    logger.info(
        "Starting downloader (mode=%s, discovery=%s, scan_mode=%s, degrees=%s, base_url=%s)",
        config.app_mode,
        config.discovery_mode.value,
        dataset_summary.scan_mode,
        ",".join(dataset_summary.degree_levels),
        config.base_url,
    )

    cancel_event = threading.Event()

    def _handle_sigint(signum: int, frame: object) -> None:
        if not cancel_event.is_set():
            cancel_event.set()
            console.print("\n[yellow]Interrupt received — finishing active tasks and cleaning up...[/yellow]")

    previous_handler = signal.getsignal(signal.SIGINT)
    signal.signal(signal.SIGINT, _handle_sigint)

    organizer = DirectoryOrganizer(config.download_dir)
    validator = FileValidator(config.ignore_content_hashes)
    dashboard = DownloadDashboard(console=console)

    try:
        if config.http_engine == "async":
            async def _run_async() -> object:
                downloader = AsyncDocumentDownloader(
                    config=config,
                    organizer=organizer,
                    validator=validator,
                    cancel_event=cancel_event,
                )
                async with downloader.build_client() as client:
                    effective_mode = await downloader.initialize_discovery(client)
                    dashboard.print_header(config, dataset_summary, effective_mode)
                    with dashboard.start_progress(
                        dataset_summary.student_count, check_only=config.check_only
                    ):
                        return await downloader.run_async(
                            scanner.iter_students(),
                            on_student_complete=dashboard.on_student_complete,
                            client=client,
                        )

            summary = asyncio.run(_run_async())
        else:
            with DocumentDownloader(
                config=config,
                organizer=organizer,
                validator=validator,
                cancel_event=cancel_event,
            ) as downloader:
                effective_mode = downloader.initialize_discovery()
                dashboard.print_header(config, dataset_summary, effective_mode)

                with dashboard.start_progress(
                    dataset_summary.student_count, check_only=config.check_only
                ):
                    summary = downloader.run(
                        scanner.iter_students(),
                        on_student_complete=dashboard.on_student_complete,
                    )

        write_summary_report(summary, config.log_dir)
        dashboard.print_summary(summary)
        logger.info(
            "Run finished: complete=%d, partial=%d, empty_ignored=%d, failed=%d, downloaded=%d, found=%d",
            summary.complete_students,
            summary.partial_students,
            summary.empty_ignored_students,
            summary.failed_students,
            summary.documents_downloaded,
            summary.documents_found,
        )
        return 130 if summary.cancelled else 0
    except DownloaderError as exc:
        logger.error("Downloader aborted: %s", exc)
        console.print(f"[bold red]Error:[/bold red] {exc}")
        return 1
    except Exception as exc:
        logger.exception("Unexpected error during execution")
        console.print(f"[bold red]Unexpected error:[/bold red] {exc}")
        return 1
    finally:
        signal.signal(signal.SIGINT, previous_handler)
        close_logging()


if __name__ == "__main__":
    sys.exit(main())
