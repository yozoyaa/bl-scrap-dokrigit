# Student Document Downloader

A modular, reliable Python application for automatically downloading, validating, and organizing student document images from a configurable HTTP endpoint. Designed with a local FastAPI mock server and synthetic S1-only dataset, and easily switchable to any authorized test or evaluation endpoint via `.env` or CLI flags.

---

## 1. Project Overview

Key capabilities:
- **S1-Only Academic Iteration:** Processes configured S1 faculties and study programs deterministically in `(academic_year DESC, faculty_code ASC, program_code ASC, registration_number ASC)` order while excluding D3 (`3x`) and S2/Magister (`6x`) programs by default.
- **Dynamic Registration Ranges:** Supports switching registration bounds dynamically via CLI (`--max-reg 100`, `500`, `1000`, `2000`) or `.env` (`REG_START`, `REG_END`) using lazy generator scanning (`O(1)` memory).
- **Dual Discovery Modes:** Supports `manifest` lookup, ordered `extension_fallback` (`jpg, jpeg, png, webp, gif, bmp, tiff, tif`), and `auto` (uses manifest when reachable, automatically falls back otherwise).
- **Empty / Missing NIM Trap Resistance:** Cleanly ignores NIMs that have no data at all (`404`, `410`, `204`, `200` with 0-byte/whitespace bodies, HTML/JSON soft-404 pages, or known placeholder SHA-256 hashes) without retrying endlessly, polluting `errors.log`, or leaving empty folders on disk.
- **Two-Pass Pillow Validation:** Verifies headers (`verify()`) and full pixel payloads (`load()`), preserves original image bytes untouched, and saves files under their true detected format extension.

> **Scope & Authorization Notice:** Always use synthetic identifiers or explicitly authorized endpoints/datasets. The `ALLOWED_HOSTS` configuration guardrail blocks unapproved hostnames at startup.

---

## 2. Python Requirements

- **Python 3.11+** (developed and tested on **Python 3.12** on Windows).

---

## 3. Virtual Environment Setup

```bash
python -m venv .venv
```

Activate on **Windows (PowerShell)**:

```powershell
.venv\Scripts\Activate.ps1
```

Activate on **Windows (Command Prompt)**:

```cmd
.venv\Scripts\activate.bat
```

Activate on **Linux / macOS**:

```bash
source .venv/bin/activate
```

---

## 4. Dependency Installation

```bash
pip install -r requirements.txt
```

---

## 5. Configuration Instructions

Copy `.env.example` to `.env` if you want persistent custom defaults:

```powershell
Copy-Item .env.example .env
```

Key environment variables:

| Variable | Default | Description |
|---|---|---|
| `BASE_URL` | `http://127.0.0.1:8000/dokrigit` | Base document endpoint |
| `MANIFEST_URL` | `http://127.0.0.1:8000/manifest` | Optional manifest JSON endpoint |
| `ALLOWED_HOSTS` | `127.0.0.1,localhost` | Permitted hostnames guardrail |
| `DOCUMENT_URL_TEMPLATE` | `{base_url}/{nim}/{document}-{nim}.{extension}` | Configurable URL template |
| `URL_QUERY_PARAMS` | *(empty)* | Optional query parameters (`k=v&k2=v2` or JSON) |
| `DOCUMENT_TYPES` | `AKTALAHIR,KK,KTP` | Document categories to fetch |
| `SUPPORTED_EXTENSIONS` | `jpg,jpeg,png,webp,gif,bmp,tiff,tif` | Extension trial order in fallback mode |
| `ALLOWED_DEGREE_LEVELS` | `S1` | Allowed degree levels (`S1` excludes D3/S2) |
| `DISCOVERY_MODE` | `auto` | `auto`, `manifest`, or `extension_fallback` |
| `REG_START` / `REG_END` | *(empty)* | Global registration range overrides (`1..9999`) |
| `MAX_CONSECUTIVE_EMPTY` | `0` | Early-stop threshold per program (`0` = disabled) |
| `IGNORE_CONTENT_HASHES` | *(empty)* | Comma-separated placeholder SHA-256 digests to ignore |
| `MAX_WORKERS` | `3` | Concurrent worker threads/tasks (`1..128`) |
| `HTTP_ENGINE` | `async` | HTTP engine: `async` (HTTP/2 `httpx`) or `sync` (`requests`) |
| `MAX_RETRIES` | `3` | Retry attempts for transient network/`5xx` errors only |
| `OVERWRITE_EXISTING` | `false` | Skip existing valid files when `false` |

---

## 6. Dataset Structure (`data/`)

- `data/faculties.json`: Maps faculty codes (`11`, `31`, `41`, `51`, `71`) to names and S1 program codes.
- `data/programs.json`: Faculty-scoped `faculty_code -> program_code` map (`50`, `51`, `52`) with `name`, `degree_level` (`"S1"`), `registration_range`, and `registration_padding`.
- `data/students.json`: Defines `academic_years` (descending), `nim_template`, `scan_mode` (`"allowlist"` or `"range"`), and `allowed_nims`.

---

## 7. Running the Mock Server

Start the local FastAPI mock server (automatically seeds `mock_server/sample_data/` on first run):

```bash
python -m mock_server.server
```

To simulate an evaluation server **without a manifest** (testing `auto` / `extension_fallback` mode):

```bash
python -m mock_server.server --no-manifest
```

---

## 8. Running the Downloader

### Quick Exam Usage (`run.ps1`)

On Windows PowerShell, use `run.ps1` for one-command execution (automatically adds the URL's host to `--allowed-hosts`, switches external URLs to `extension_fallback`, and switches `-MaxReg` to `range` mode). If PowerShell script execution is restricted on your PC, prefix with `powershell -ExecutionPolicy Bypass -File`:

```powershell
# 1. Preview URLs offline (dry run: 0 HTTP requests, 0 files written)
powershell -ExecutionPolicy Bypass -File .\run.ps1 -BaseUrl "https://budiluhur-python-uas.xyz/dokrigit" -MaxReg 100 -DryRun

# 2. Check live URLs & count valid images vs. empty/404 without saving any files
#    (Add -FastHead to probe via HTTP HEAD on Nginx/static servers without downloading image bytes)
powershell -ExecutionPolicy Bypass -File .\run.ps1 -BaseUrl "https://budiluhur-python-uas.xyz/dokrigit" -MaxReg 500 -CheckOnly -FastHead

# 3. Download dynamically (100 / 500 / 1000 / 2000) with a clean output folder
powershell -ExecutionPolicy Bypass -File .\run.ps1 -BaseUrl "https://budiluhur-python-uas.xyz/dokrigit" -MaxReg 2000 -Clean

# 4. Override years or extensions if needed
powershell -ExecutionPolicy Bypass -File .\run.ps1 -BaseUrl "https://budiluhur-python-uas.xyz/dokrigit" -MaxReg 500 -Years "26,25,24,23" -Extensions "jpg,jpeg,png"
```

Or edit `.env` directly (`BASE_URL`, `ALLOWED_HOSTS`, `SCAN_MODE`, `DISCOVERY_MODE`, `REG_END`) and simply run:

```powershell
powershell -ExecutionPolicy Bypass -File .\run.ps1
```

### Direct Python CLI (`main.py`)

Run against the default mock server or `.env` settings:

```bash
python main.py
```

### Common CLI Examples

```bash
# Preview targeted students and URLs without downloading
python main.py --dry-run

# Force extension-fallback discovery with faster extension subset
python main.py --mode extension_fallback --extensions jpg,jpeg,png

# Dynamic range scanning (switch freely between 100, 500, 1000, or 2000)
python main.py --scan-mode range --max-reg 100
python main.py --scan-mode range --max-reg 500
python main.py --scan-mode range --max-reg 1000
python main.py --scan-mode range --max-reg 2000

# Filter to specific academic year, faculty, and program
python main.py --scan-mode range --max-reg 2000 --years 23 --faculties 11 --programs 50
```

---

## 9. Output Directory Explanation

Valid downloaded documents are organized lazily under `downloads/` (temp files are staged in `downloads/.tmp/` and removed on completion):

```text
downloads/
└── {academic_year}/
    └── {faculty_code}/
        └── {program_code}/
            └── {registration_padded}/
                ├── AKTALAHIR.png
                ├── KK.jpg
                └── KTP.jpeg
```

Runtime logs and reports are saved under `logs/`:
- `logs/application.log` (`INFO`+ activity, discovery mode, skipped/empty notices)
- `logs/errors.log` (`ERROR`+ genuine network/server failures and corrupted images only)
- `logs/summary_report.json` (structured run summary with per-document status & SHA-256 hashes)

---

## 10. Running Automated Tests

```bash
pytest -v
```

---

## 11. Supported Image Formats

| Detected Format | Canonical Saved Extension |
|---|---|
| PNG | `.png` |
| JPEG | `.jpg` |
| WEBP | `.webp` |
| GIF | `.gif` |
| BMP | `.bmp` |
| TIFF | `.tiff` |

If a server returns JPEG bytes under a `.png` URL, the downloader detects the real format and saves it as `.jpg`.

---

## 12. Error Handling & Empty / Trap NIM Behavior

- **Ignored cleanly (`EMPTY_OR_MISSING` -> Student `EMPTY`):** HTTP `404`, `410`, `204`, HTTP `200` with `0`-byte/whitespace bodies, HTML/XML/JSON soft-404 pages, and `IGNORE_CONTENT_HASHES` matches. These perform **0 retries**, create **0 directories**, and are **not** logged as errors in `logs/errors.log`.
- **Retried with exponential backoff + jitter:** Only transient failures (`Timeout`, `ConnectionError`, `429`, `500`, `502`, `503`, `504`).
- **Marked `FAILED` & logged to `errors.log`:** Corrupted binary images or exhausted transient retries.

---

## 13. Configuring Another Authorized Endpoint

1. Update `.env` (works with both `http://` and `https://` endpoints; wildcard subdomains like `*.budiluhur-python-uas.xyz` are supported):
   ```env
   APP_MODE=AUTHORIZED_TEST
   BASE_URL=https://budiluhur-python-uas.xyz/dokrigit
   MANIFEST_URL=
   ALLOWED_HOSTS=budiluhur-python-uas.xyz
   DISCOVERY_MODE=extension_fallback
   DOCUMENT_URL_TEMPLATE={base_url}/{nim}/{document}-{nim}.{extension}
   ```
2. Or pass overrides directly on the command line in one step (switching `--base-url` automatically disables the default localhost `MANIFEST_URL` unless `--manifest-url` is explicitly provided):
   ```bash
   python main.py --dry-run --base-url https://budiluhur-python-uas.xyz/dokrigit --allowed-hosts budiluhur-python-uas.xyz --scan-mode range --max-reg 100
   ```
   If the server uses a custom URL template or self-signed HTTPS certificate, add `--url-template "..."` or `--no-verify-ssl`.
