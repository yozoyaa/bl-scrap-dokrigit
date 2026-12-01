# Build a Python Student Document Downloader

## Project Objective

Build a complete, reliable, and maintainable Python application that automatically downloads student document images from a configurable HTTP endpoint.

The application is initially developed using a local mock server and synthetic dataset for academic demonstration purposes. The architecture must make it easy to switch to an authorized evaluation or test endpoint later via configuration or CLI flags without rewriting core application logic.

The application must support:
- Automatic student identifier (NIM) generation and ordering from configured academic data.
- Descending academic year, ascending Fakultas, ascending Program Studi, and ascending registration number iteration.
- Dual document discovery: manifest-based lookup (`manifest` mode), ordered extension resolution (`extension_fallback` mode), and automatic fallback (`auto` mode).
- Automatic real image file type detection and two-pass integrity validation using Pillow.
- Downloading multiple document categories (`AKTALAHIR`, `KK`, `KTP`).
- **Empty / Missing NIM Handling (Trap Resistance):** Some NIMs (for example `2311500967` across `.jpg`/`.png`/`.jpeg` or any extension combination) may have no data at all or return empty/non-image HTTP responses. The downloader must ignore empty/missing URLs cleanly without crashing, wasting retries, polluting `errors.log`, or creating empty directories.
- Lazy directory creation and atomic file organization.
- Progress tracking, structured logging, JSON run summaries, retries with exponential backoff (for transient errors only), and clean error handling.

**Important scope restriction:** Use only synthetic student identifiers and a local mock document server or an explicitly authorized test dataset/endpoint. Never enumerate real student identifiers or retrieve private student documents from an unapproved endpoint. Enforce an explicit `ALLOWED_HOSTS` configuration guardrail and support an explicit allowlist of authorized test identifiers.

---

## 1. Technology Stack

Use **Python 3.11 or newer** (the project workspace uses Python 3.12).

Use established libraries rather than implementing everything from scratch.

Recommended dependencies (pin compatible versions in `requirements.txt`):
- `requests`: HTTP requests, connection pooling, and streaming file downloads.
- `Pillow`: Two-pass image validation (`verify()` + `load()`) and real image format identification.
- `pydantic` & `pydantic-settings`: Configuration validation, environment loading, and structured data models.
- `python-dotenv`: `.env` file loading.
- `rich`: Live terminal dashboard, progress bar, and summary tables (with `tqdm` available if needed).
- `fastapi` & `uvicorn`: Local concurrent mock HTTP server.
- `pytest`: Automated testing.
- `responses`: Deterministic HTTP mocking during unit tests.
- `httpx`: FastAPI `TestClient` integration tests for the mock server.

Use Python standard libraries where appropriate:
- `pathlib`: Cross-platform (Windows-safe) file and directory management.
- `logging`: Dual-sink application and error logging.
- `json`: Configuration, dataset, manifest, and summary report serialization.
- `concurrent.futures`: Bounded worker pool (`ThreadPoolExecutor`) for controlled concurrency.
- `threading`: Thread-local `requests.Session` management and cancellation events.
- `argparse`: CLI overrides without editing `.env`.
- `signal`: Graceful `SIGINT` (`Ctrl+C`) cancellation and temp file cleanup.
- `hashlib`: Streaming SHA-256 file integrity hashing and placeholder-response filtering.
- `mimetypes`: MIME type utilities.

Keep dependencies reasonable. Avoid unnecessary frameworks.

---

## 2. Project Architecture

Place the application directly at the workspace root (`AutoDownload/`, alongside `.venv` and `TODO.md`) with a clean modular separation of responsibilities:

```text
AutoDownload/
│
├── main.py
├── config.py
│
├── core/
│   ├── __init__.py
│   ├── exceptions.py
│   ├── scanner.py
│   ├── downloader.py
│   ├── image_detector.py
│   ├── validator.py
│   ├── organizer.py
│   └── progress.py
│
├── models/
│   ├── __init__.py
│   ├── student.py
│   └── document.py
│
├── data/
│   ├── faculties.json
│   ├── programs.json
│   └── students.json
│
├── mock_server/
│   ├── __init__.py
│   ├── seed_data.py
│   ├── server.py
│   └── sample_data/          # Auto-generated synthetic test assets (gitignored)
│
├── tests/
│   ├── conftest.py
│   ├── test_scanner.py
│   ├── test_downloader.py
│   ├── test_image_detector.py
│   ├── test_organizer.py
│   └── test_mock_server.py
│
├── downloads/                # Output files; transient downloads/.tmp/ removed on exit
├── logs/                     # application.log, errors.log, summary_report.json
│
├── .env.example
├── .gitignore
├── requirements.txt
└── README.md
```

Keep responsibilities strictly separated. Do not place business logic inside `main.py`.

---

## 3. Configuration & CLI Overrides

Create a centralized configuration system in `config.py` using `pydantic-settings` and `python-dotenv`.

### `.env.example`

```env
# Endpoint & security configuration
APP_MODE=MOCK
BASE_URL=http://127.0.0.1:8000/dokrigit
MANIFEST_URL=http://127.0.0.1:8000/manifest
ALLOWED_HOSTS=127.0.0.1,localhost

# URL & document configuration
DOCUMENT_URL_TEMPLATE={base_url}/{nim}/{document}-{nim}.{extension}
URL_QUERY_PARAMS=
DOCUMENT_TYPES=AKTALAHIR,KK,KTP
SUPPORTED_EXTENSIONS=jpg,jpeg,png,webp,gif,bmp,tiff,tif

# Academic filtering & dynamic range overrides
ALLOWED_DEGREE_LEVELS=S1
REG_START=
REG_END=
MAX_CONSECUTIVE_EMPTY=0
# Options: auto (use manifest if reachable, else extension_fallback), manifest, extension_fallback
DISCOVERY_MODE=auto
IGNORE_CONTENT_HASHES=

# Output & dataset paths
DATA_DIR=data
DOWNLOAD_DIR=downloads
LOG_DIR=logs

# HTTP, limits & concurrency tuning
REQUEST_TIMEOUT=15
MAX_RETRIES=3
RETRY_DELAY=1.0
MAX_WORKERS=3
REQUEST_DELAY_MS=0
MAX_FILE_SIZE_MB=25
VERIFY_SSL=true
OVERWRITE_EXISTING=false
```

### Configuration Rules & Validation
- Changing `BASE_URL`, `MANIFEST_URL`, `DOCUMENT_URL_TEMPLATE`, `URL_QUERY_PARAMS`, or `DISCOVERY_MODE` must work without modifying application code.
- **Host Allowlist Guardrail:** Validate the parsed hostname of `BASE_URL` (and `MANIFEST_URL` when set) against `ALLOWED_HOSTS`. Raise `UnauthorizedHostError` immediately on startup if a host is not explicitly permitted.
- **Degree-Level Filtering:** Parse `ALLOWED_DEGREE_LEVELS` (comma-separated, defaulting to `S1`) so non-S1 programs (such as D3 `3x` and S2/Magister `6x`) are strictly excluded unless explicitly enabled.
- **No Hardcoded Query Params:** Never hardcode query parameters such as `v=1796134137`. Parse optional `URL_QUERY_PARAMS` (empty by default; supports `k=v&k2=v2` or JSON object strings) dynamically into request query parameters.
- **Bounded Limits:** Enforce safe validation bounds in Pydantic (`1 <= MAX_WORKERS <= 128`, `REQUEST_TIMEOUT > 0`, `0 <= MAX_RETRIES <= 10`, `MAX_FILE_SIZE_MB > 0`, `REQUEST_DELAY_MS >= 0`, `MAX_CONSECUTIVE_EMPTY >= 0`, and `1 <= REG_START <= REG_END <= 9999` when set).
- **Dynamic Registration Range:** Leave `REG_START` and `REG_END` blank to use each program's `registration_range` in `data/programs.json`, or set `REG_END` (e.g., `100`, `500`, `1000`, `2000`) to scan any dynamic upper bound without editing JSON files. `MAX_CONSECUTIVE_EMPTY=0` (default) disables early stopping so mid-range trap gaps never skip valid later NIMs.
- **Default Extension Order:** When resolving without a manifest, try `SUPPORTED_EXTENSIONS` in order of likelihood: `jpg, jpeg, png, webp, gif, bmp, tiff, tif`.
- **CLI Overrides (`main.py`):** Support `argparse` flags that override `.env` settings for quick testing and evaluation:
  - `--base-url`
  - `--manifest-url`
  - `--mode` (`auto` | `manifest` | `extension_fallback`)
  - `--scan-mode` (`allowlist` | `range`)
  - `--workers`
  - `--output-dir`
  - `--overwrite`
  - `--dry-run` (lists targeted students and URLs without making download requests or writing files)
  - `--years`, `--faculties`, `--programs`, `--degrees` (comma-separated filters; `--degrees` defaults to `S1`)
  - `--reg-start`, `--reg-end`, `--max-reg` (dynamic range bounds, e.g., `--max-reg 2000`; `--max-reg` is a shorthand alias for `--reg-end`)
  - `--extensions` (comma-separated extension override, e.g., `--extensions jpg,jpeg,png` for faster large scans)
  - `--stop-after-empty` (override `MAX_CONSECUTIVE_EMPTY` per `(year, faculty, program)` group; `0` = never stop early)

---

## 4. Student Data and NIM Structure

Implement a configurable, schema-validated student data model matching the 10-digit `YY FF PP RRRR` structure (configurable via `nim_template`).

Conceptual example (`2311500001` and synthetic trap `2311500967`):

```text
NIM:
23 11 50 0001
│  │  ││ └── Digits 7–10 : Registration number (4-digit zero-padded, e.g. 0001, 0967)
│  │  │└──── Digit 6     : Program Studi sequence within the faculty (0, 1, 2, ...)
│  │  └───── Digit 5     : Degree / Jenjang (3 = D3, 5 = S1, 6 = S2 — only 5/S1 included)
│  └──────── Digits 3–4  : Fakultas code (11 = FTI, 31 = FEB, 41 = FISIP, 51 = FT, 71 = FIKOM)
└─────────── Digits 1–2  : Academic year / intake code (e.g. 25, 24, 23)
```

Digits 5–6 together form `program_code` (`50`, `51`, `52`). Treat `YY FF PP RRRR` as a configurable default template (`{academic_year}{faculty_code}{program_code}{registration_padded}`), not a hardcoded universal rule.

### Configured S1-Only Faculty & Program Catalog

Only **S1 (Sarjana)** programs (`degree_level: "S1"`, Digit 5 = `5`) are included in the active dataset. All **D3** (`3x`) and **S2 / Pascasarjana** (`6x`) codes are excluded:

| Faculty Code | Faculty Name | Included S1 Program Codes | Excluded Non-S1 Codes |
|---|---|---|---|
| `11` | Fakultas Teknologi Informasi (FTI) | `50` Teknik Informatika, `51` Sistem Informasi, `52` Sistem Komputer | `31` Manajemen Informatika (D3), `32` Komputerisasi Akuntansi (D3) |
| `31` | Fakultas Ekonomi dan Bisnis (FEB) | `50` Manajemen, `51` Akuntansi | `31` Sekretari (D3) |
| `41` | Fakultas Ilmu Sosial dan Ilmu Politik (FISIP) | `50` Hubungan Internasional, `51` Kriminologi | — |
| `51` | Fakultas Teknik (FT) | `50` Teknik Elektro, `51` Teknik Arsitektur | — |
| `71` | Fakultas Ilmu Komunikasi (FIKOM) | `50` Ilmu Komunikasi | — |
| `12` / `32` / `72` | Program Pascasarjana *(Excluded)* | — | `1260` M.Kom (S2), `3260` M.M (S2), `3261` M.Ak (S2), `7260` M.I.Kom (S2) |

*(Note: Any future adjustments—such as adding newer S1 programs or adapting code mappings—only require editing `data/*.json`.)*

### Consistent Faculty-Scoped Dataset Schemas

Because program codes like `50` and `51` represent different study programs in different faculties (for example, `11`/`50` = Teknik Informatika vs. `31`/`50` = Manajemen vs. `41`/`50` = Hubungan Internasional), `data/programs.json` is **nested by `faculty_code`** to prevent key collisions.

`data/faculties.json` maps **faculty codes** to faculty names and their S1 study program codes:

```json
{
    "11": {
        "name": "Fakultas Teknologi Informasi",
        "programs": ["50", "51", "52"]
    },
    "31": {
        "name": "Fakultas Ekonomi dan Bisnis",
        "programs": ["50", "51"]
    },
    "41": {
        "name": "Fakultas Ilmu Sosial dan Ilmu Politik",
        "programs": ["50", "51"]
    },
    "51": {
        "name": "Fakultas Teknik",
        "programs": ["50", "51"]
    },
    "71": {
        "name": "Fakultas Ilmu Komunikasi",
        "programs": ["50"]
    }
}
```

`data/programs.json` maps **`faculty_code` -> `program_code`** to program metadata (`name`, `degree_level`, `registration_range`, `registration_padding`):

```json
{
    "11": {
        "50": {
            "name": "Teknik Informatika",
            "degree_level": "S1",
            "registration_range": [1, 10],
            "registration_padding": 4
        },
        "51": {
            "name": "Sistem Informasi",
            "degree_level": "S1",
            "registration_range": [1, 10],
            "registration_padding": 4
        },
        "52": {
            "name": "Sistem Komputer",
            "degree_level": "S1",
            "registration_range": [1, 10],
            "registration_padding": 4
        }
    },
    "31": {
        "50": {
            "name": "Manajemen",
            "degree_level": "S1",
            "registration_range": [1, 10],
            "registration_padding": 4
        },
        "51": {
            "name": "Akuntansi",
            "degree_level": "S1",
            "registration_range": [1, 10],
            "registration_padding": 4
        }
    },
    "41": {
        "50": {
            "name": "Hubungan Internasional",
            "degree_level": "S1",
            "registration_range": [1, 10],
            "registration_padding": 4
        },
        "51": {
            "name": "Kriminologi",
            "degree_level": "S1",
            "registration_range": [1, 10],
            "registration_padding": 4
        }
    },
    "51": {
        "50": {
            "name": "Teknik Elektro",
            "degree_level": "S1",
            "registration_range": [1, 10],
            "registration_padding": 4
        },
        "51": {
            "name": "Teknik Arsitektur",
            "degree_level": "S1",
            "registration_range": [1, 10],
            "registration_padding": 4
        }
    },
    "71": {
        "50": {
            "name": "Ilmu Komunikasi",
            "degree_level": "S1",
            "registration_range": [1, 10],
            "registration_padding": 4
        }
    }
}
```

`data/students.json` defines academic years (descending), NIM construction template, scan mode, and explicit permitted synthetic S1 identifiers:

```json
{
    "academic_years": ["25", "24", "23"],
    "nim_template": "{academic_year}{faculty_code}{program_code}{registration_padded}",
    "scan_mode": "allowlist",
    "allowed_nims": [
        "2511500001",
        "2411500001",
        "2311500001",
        "2311500002",
        "2311500003",
        "2311500004",
        "2311500005",
        "2311500006",
        "2311500007",
        "2311500967",
        "2311510001",
        "2311520001",
        "2331500001",
        "2331510001",
        "2341500001",
        "2341510001",
        "2351500001",
        "2351510001",
        "2371500001"
    ]
}
```

Requirements:
- Support multiple academic years (descending), multiple faculties, faculty-scoped study programs (preventing key collisions across `50`/`51`), and configurable registration ranges.
- Enforce `degree_level` filtering (`S1` only by default via `ALLOWED_DEGREE_LEVELS=S1`), ignoring/excluding any D3 (`3x`) or S2/Magister (`6x`) program or NIM.
- Cross-validate every `(faculty_code, program_code)` pair across `faculties.json`, `programs.json`, and `students.json` at load time (`DatasetConfigError` on unknown faculty/program references or malformed NIMs).
- Default to `scan_mode: "allowlist"` so only explicitly permitted synthetic NIMs are processed; support `scan_mode: "range"` only for configured mock/authorized test ranges. Never infer or probe real NIM ranges against an unauthorized endpoint.

---

## 5. Scanner Module

Implement `core/scanner.py`.

Responsibilities:
1. Load and validate `faculties.json`, `programs.json` (nested by `faculty_code`), and `students.json` via Pydantic models (`FacultyConfig`, `ProgramConfig`, `AcademicDataset`).
2. Apply degree-level filtering (`program.degree_level in config.allowed_degree_levels`, defaulting to `{"S1"}`) and optional CLI scope filters (`years`, `faculties`, `programs`, `degrees`). Any D3 (`3x`) or S2/Magister (`6x`) program or NIM is strictly excluded when `ALLOWED_DEGREE_LEVELS=S1`.
3. Resolve program metadata via faculty-scoped lookup `programs[faculty_code][program_code]`.
4. Iterate deterministically in this exact order:
   - **Academic Year**: descending (e.g., `25` -> `24` -> `23`)
   - **Faculty**: ascending (`11` -> `31` -> `41` -> `51` -> `71`)
   - **Program**: ascending (`50` -> `51` -> `52`, S1 only)
   - **Registration Number**: ascending (`0001`, `0002`, ..., `0967`)
5. In `allowlist` mode, match permitted synthetic S1 NIMs belonging to each `(year, faculty, program)` tuple (including explicit out-of-range test/trap NIMs such as `2311500967` when listed in `allowed_nims`), honoring optional `reg_start`/`reg_end` bounds and preserving ascending registration number order.
6. In `range` mode, apply global `REG_START`/`REG_END` overrides when set (otherwise per-program `registration_range`) and generate all S1 NIMs in ascending order.
7. Yield structured `Student` objects lazily via a generator (`Iterator[Student]`) so large ranges (e.g., `1..2000` per program) stay low-memory, and expose dataset summary counts (`years`, `faculty_count`, `program_count`, `student_count`, `degree_levels`) without materializing full lists.

Conceptual iteration order:

```text
25
 ├── Faculty 11 (FTI)
 │    ├── Program 50 (Teknik Informatika - S1)
 │    │    └── Student 0001
 │    ├── Program 51 (Sistem Informasi - S1)
 │    └── Program 52 (Sistem Komputer - S1)
 └── ...

24
 └── ...

23
 ├── Faculty 11 (FTI)
 │    ├── Program 50 (Teknik Informatika - S1)
 │    │    ├── Student 0001
 │    │    ├── ...
 │    │    └── Student 0967 (synthetic trap NIM)
 │    ├── Program 51 (Sistem Informasi - S1)
 │    └── Program 52 (Sistem Komputer - S1)
 ├── Faculty 31 (FEB)
 │    ├── Program 50 (Manajemen - S1)
 │    └── Program 51 (Akuntansi - S1)
 ├── Faculty 41 (FISIP)
 │    ├── Program 50 (Hubungan Internasional - S1)
 │    └── Program 51 (Kriminologi - S1)
 ├── Faculty 51 (FT)
 │    ├── Program 50 (Teknik Elektro - S1)
 │    └── Program 51 (Teknik Arsitektur - S1)
 └── Faculty 71 (FIKOM)
      └── Program 50 (Ilmu Komunikasi - S1)
```

---

## 6. Downloader Module & Trap-Safe Discovery

Implement `core/downloader.py`.

For each student, iterate through configured `DOCUMENT_TYPES`:

| Document | Endpoint Filename Pattern | Saved Local Filename |
|---|---|---|
| Akta Lahir | `AKTALAHIR-{nim}.{extension}` | `AKTALAHIR.{canonical_ext}` |
| Kartu Keluarga | `KK-{nim}.{extension}` | `KK.{canonical_ext}` |
| KTP | `KTP-{nim}.{extension}` | `KTP.{canonical_ext}` |

### Discovery Modes (`DISCOVERY_MODE`)
1. `manifest`:
   - Fetch `MANIFEST_URL` once at startup.
   - If a student or document category is absent from the manifest, immediately classify that document as `EMPTY_OR_MISSING` with **0 HTTP requests**.
2. `extension_fallback`:
   - Used when no manifest exists (e.g., an authorized professor/test endpoint serving `{base_url}/{nim}/{document}-{nim}.{extension}` directly).
   - For each configured document category, try `SUPPORTED_EXTENSIONS` in configured order (`jpg, jpeg, png, webp, gif, bmp, tiff, tif`) and stop on the first valid non-empty image.
3. `auto` (default):
   - Attempt to load `MANIFEST_URL` once at startup; if reachable and valid JSON, use manifest resolution; if `MANIFEST_URL` is unset or returns `404` / connection-unavailable for manifest, log the fallback cleanly and switch to `extension_fallback`.

### Empty / Missing NIM Handling (Trap Resistance)
If a NIM has no data at all (e.g., `2311500967` returns empty/404 across `.jpg`, `.png`, `.jpeg`, etc.), the downloader must handle it fast and cleanly:

- **What counts as Empty / No-Data (Ignore cleanly):**
  - HTTP `404 Not Found`, `410 Gone`, `204 No Content`.
  - HTTP `200 OK` with `Content-Length: 0`, 0-byte response body, or whitespace-only body.
  - HTTP `200 OK` returning an HTML, XML, JSON, or plain-text soft-404 / error page.
  - HTTP `200 OK` whose SHA-256 hash matches an entry in `IGNORE_CONTENT_HASHES` (for servers returning a static placeholder graphic instead of 404).
- **No Retry Storms:**
  - **NEVER retry** `404`, `410`, `204`, empty bodies, or soft-404 HTML/JSON/placeholder responses. Immediately close the response and advance to the next candidate extension (or mark `EMPTY_OR_MISSING` if none remain).
  - **Only retry** genuine transient transport/server failures (`requests.Timeout`, `requests.ConnectionError`, HTTP `429`, `500`, `502`, `503`, `504`) up to `MAX_RETRIES` with exponential backoff + jitter.
- **Extension-Agnostic Skip Check:**
  - Before making any HTTP request when `OVERWRITE_EXISTING=false`, check `organizer.find_existing_document(student, doc_type, SUPPORTED_EXTENSIONS)` across *all* extensions. If already present and non-empty, return `SKIPPED_EXISTING`.
- **Streaming GET (no separate HEAD probe):**
  - Issue `GET` with `stream=True` so valid images do not require two round-trips and non-200 / `Content-Length: 0` responses close immediately without buffering a body.
- **Zero Empty Folders:**
  - Stream bytes only into `downloads/.tmp/{uuid}.part`. Never create `downloads/{year}/{faculty}/{program}/{reg}/` until validation succeeds.

### Download & Validation Flow

```mermaid
flowchart TD
    Start["Scanner yields Student (Year desc, Faculty asc, Program asc, RegNum asc)"] --> DocLoop["For each Document Type (AKTALAHIR, KK, KTP)"]
    DocLoop --> Exists{"Existing valid file and overwrite disabled?"}
    Exists -- Yes --> Skip["Mark SKIPPED_EXISTING"]
    Exists -- No --> Mode{"Discovery Mode"}
    Mode -- "Manifest available" --> ManifestHit{"Document in manifest?"}
    ManifestHit -- No --> EmptyDoc["Mark EMPTY_OR_MISSING (0 HTTP calls, 0 retries)"]
    ManifestHit -- Yes --> SingleExt["Candidates = manifest extension"]
    Mode -- "Extension fallback" --> AllExts["Candidates = SUPPORTED_EXTENSIONS"]
    SingleExt --> Fetch["GET candidate URL (stream=True, thread-local Session)"]
    AllExts --> Fetch
    Fetch --> Resp{"HTTP Status and Headers"}
    Resp -- "404, 410, 204, or Content-Length 0" --> NextExt{"More candidate extensions?"}
    Resp -- "Timeout, ConnError, 429, or 5xx" --> Retry{"Retries remaining?"}
    Retry -- Yes --> Backoff["Exponential backoff + jitter"] --> Fetch
    Retry -- No --> FailDoc["Mark FAILED (log to errors.log)"]
    Resp -- "200 OK with body" --> Stage["Stream to downloads/.tmp/file.part (enforce MAX_FILE_SIZE_MB)"]
    Stage --> Val["Validate: non-empty, SHA-256 ignore check, two-pass Pillow"]
    Val -- "Empty, HTML/JSON soft-404, or ignored hash" --> Del1["Delete temp file"] --> NextExt
    Val -- "Corrupted image binary" --> Del2["Delete temp file"] --> FailDoc
    Val -- "Valid image (real format detected)" --> Save["Lazily mkdir target and atomic replace -> DOC.ext"]
    Save --> DoneDoc["Mark DOWNLOADED (+ SHA-256)"]
    NextExt -- Yes --> Fetch
    NextExt -- No --> EmptyDoc
    Skip --> Summary
    DoneDoc --> Summary
    EmptyDoc --> Summary
    FailDoc --> Summary
    Summary["Classify Student: COMPLETE | PARTIAL | EMPTY (Ignored) | FAILED"]
```

---

## 7. Image Detector and Validator

Implement `core/image_detector.py` and `core/validator.py`.

Supported formats and canonical extension normalization:

| Pillow Format | Canonical Saved Extension |
|---|---|
| `PNG` | `png` |
| `JPEG` | `jpg` |
| `WEBP` | `webp` |
| `GIF` | `gif` |
| `BMP` | `bmp` |
| `TIFF` | `tiff` |

Requirements:
- **Fast Text/Empty Pre-Check:** Reject 0-byte files, whitespace-only payloads, and payloads starting with HTML/XML/JSON markers (`<!doctype`, `<html`, `<xml`, `{`, `[`) as `EmptyResponseError` before calling Pillow.
- **Placeholder Hash Check:** Compute streaming `hashlib.sha256` on the staged file and raise `EmptyResponseError` if the digest appears in `IGNORE_CONTENT_HASHES`.
- **Two-Pass Pillow Verification (`core/image_detector.py`):**
  1. Pass 1: `with Image.open(path) as img: img.verify()` to validate headers and structure.
  2. Pass 2: `with Image.open(path) as img:` with `ImageFile.LOAD_TRUNCATED_IMAGES = False` and bounded `Image.MAX_IMAGE_PIXELS`, call `img.load()` to ensure pixel data is complete and not truncated.
  3. Always keep `Image.open` inside `with` context managers so Windows releases all file handles before `Path.replace()`.
- **Corrupted Binary vs. Empty Text:** Raise `ImageValidationError` for corrupted/truncated binary images (recorded as `FAILED`), distinct from `EmptyResponseError` (treated as missing/empty).
- **Preserve Original Content:** Never re-encode or alter image bytes; only rename using the real detected format (e.g., if a `.png` URL serves genuine JPEG bytes, save as `{DOC}.jpg`).

---

## 8. Directory Organizer

Implement `core/organizer.py`.

Expected output hierarchy:

```text
downloads/
├── 25/
│   └── 11/
│       └── 50/
│           └── 0001/
│               ├── AKTALAHIR.png
│               ├── KK.jpg
│               └── KTP.webp
├── 24/
│   └── ...
└── 23/
    ├── 11/                  # FTI (S1 only)
    │   ├── 50/              # Teknik Informatika
    │   │   ├── 0001/
    │   │   │   ├── AKTALAHIR.png
    │   │   │   ├── KK.jpg
    │   │   │   └── KTP.jpg
    │   │   ├── 0002/
    │   │   └── 0003/
    │   ├── 51/              # Sistem Informasi
    │   └── 52/              # Sistem Komputer
    ├── 31/                  # FEB (50 Manajemen, 51 Akuntansi)
    ├── 41/                  # FISIP (50 Hubungan Internasional, 51 Kriminologi)
    ├── 51/                  # FT (50 Teknik Elektro, 51 Teknik Arsitektur)
    └── 71/                  # FIKOM (50 Ilmu Komunikasi)
```

Requirements:
- Folder hierarchy: `{download_dir}/{academic_year}/{faculty_code}/{program_code}/{registration_padded}/{DOCUMENT_TYPE}.{canonical_ext}`.
- Keep registration numbers zero-padded to configured width (`4` digits by default).
- **Lazy Directory Creation:** Create student directories *only* inside `finalize_download()` after an image passes validation. Trap/empty NIMs must leave **zero directories** on disk.
- **Staging & Atomic Move:** Stage downloads in `downloads/.tmp/{uuid}.part` on the same volume, then move via `temp_path.replace(final_path)`.
- **Extension-Agnostic Duplicate Check:** `find_existing_document(student, document_type, extensions)` checks all configured extensions so existing files are skipped reliably even if the server format differs from candidate order.
- **Clean Overwrite:** When `OVERWRITE_EXISTING=true` and a document's new detected extension differs from an existing file (e.g., replacing `KTP.png` with `KTP.jpg`), remove the stale sibling file atomically.
- **Shutdown Cleanup:** `cleanup_staging_dir()` removes leftover `.part`/`.tmp` files and removes `downloads/.tmp/` when finished.

---

## 9. Progress, Terminal Interface & Run Report

Implement `core/progress.py` using `rich`.

### Student Classification (4 Distinct Categories)
- **`COMPLETE`**: All configured documents (`3 / 3`) downloaded or skipped as existing.
- **`PARTIAL`**: At least `1` document succeeded, but fewer than all configured documents.
- **`EMPTY` (Ignored)**: `0` documents succeeded and `0` failed because all URLs returned empty/404/no-data. **Not counted as a failure; exits cleanly with code `0`.**
- **`FAILED`**: `0` documents succeeded and at least `1` document failed due to actual transport/server errors or corrupted image binary.

### Terminal Interface Example

```text
==================================================
       STUDENT DOCUMENT DOWNLOADER
==================================================

Mode             : MOCK (Discovery: AUTO -> MANIFEST)
Degree Levels    : S1
Academic Years   : 25 - 23
Faculties        : 5
Programs         : 10 (S1 only)
Students         : 19
Documents/Student: 3
Workers          : 3

--------------------------------------------------

[Progress bar]

Students Processed  : 19 / 19
Documents Downloaded: 41
Documents Skipped   : 0
Documents Empty     : 15
Documents Failed    : 1

--------------------------------------------------

Completed!
Total Students          : 19
Complete Students       : 12
Partial Students        : 3
Ignored / Empty Students: 4
Failed Students         : 0
Total Downloaded        : 41
Output Directory        : downloads/
Summary Report          : logs/summary_report.json
==================================================
```

Update the progress bar thread-safely as students complete, and write a structured `logs/summary_report.json` containing run configuration, aggregate counters, and per-student/per-document statuses + SHA-256 digests.

---

## 10. Logging, Exceptions & Error Handling

Define typed exceptions in `core/exceptions.py`:
- `DownloaderError` (base exception)
- `DatasetConfigError`
- `UnauthorizedHostError`
- `EmptyResponseError` (non-retryable empty / soft-404 / placeholder signal)
- `ImageValidationError` (corrupted or unsupported binary image)
- `TransientDownloadError` (retryable timeout / connection / `429` / `5xx`)

Store logs inside:

```text
logs/
├── application.log
├── errors.log
└── summary_report.json
```

Logging requirements:
- Use UTF-8 encoding for all log files.
- `application.log` (`INFO`+): startup configuration (redacting secrets if any), discovery mode selected, academic year/faculty/program progress, per-document results, ignored empty/trap NIM notices, and final summary.
- `errors.log` (`ERROR`+): genuine HTTP `5xx`/timeout exhaustions, corrupted image binaries, and unexpected exceptions. Do **not** pollute `errors.log` with expected missing/trap NIMs (`EMPTY_OR_MISSING`).
- Never log raw binary image contents.
- Never silently swallow unexpected exceptions.
- Handle `SIGINT` (`Ctrl+C`) gracefully: set cancellation event, wait for in-flight workers, close HTTP sessions, and clean up `downloads/.tmp/`.

---

## 11. Mock Server

Build a local mock HTTP server using **FastAPI + Uvicorn** (`mock_server/server.py`) with a deterministic sample generator (`mock_server/seed_data.py`).

Endpoints:
- `GET /health` -> `{"status": "ok", "manifest_enabled": <bool>}`
- `GET /manifest` -> returns full manifest JSON (or `404` when started with `--no-manifest`)
- `GET /manifest/{nim}` -> returns a single student's manifest (or `404`)
- `GET /dokrigit/{nim}/{document}-{nim}.{extension}` -> serves synthetic fixture responses

CLI options for `python -m mock_server.server`:
- `--host` (default `127.0.0.1`)
- `--port` (default `8000`)
- `--no-manifest` (disables `/manifest` endpoints so `auto` and `extension_fallback` modes can be tested end-to-end as if running against the professor's server)

### Required Synthetic Scenarios (Auto-Seeded into `mock_server/sample_data/`)
`seed_data.py` must automatically generate synthetic labeled Pillow images (zero real PII) on first startup if `sample_data/` is missing:
1. **Complete mixed-format S1 students** across years `25`, `24`, `23` and all 5 S1 faculties (`11`, `31`, `41`, `51`, `71`) with S1 programs (`50`, `51`, `52`) using `png`, `jpg`, `jpeg`, `webp`, `gif`, `bmp`, `tiff`.
2. **Partial student** (`2311500002`): only `AKTALAHIR` and `KTP` exist; `KK` returns `404`.
3. **Mismatched extension student** (`2311500003`): manifest/URL serves `KTP-2311500003.png`, payload is genuine JPEG bytes -> downloader must save `KTP.jpg`.
4. **Corrupted binary student** (`2311500004`): `KK` returns truncated invalid PNG bytes (downloader logs error and skips `KK`), while `AKTALAHIR` and `KTP` succeed.
5. **Trap NIM — 404 all extensions** (`2311500967`): returns `404` for every document and extension -> downloader ignores cleanly (`EMPTY`), 0 retries, 0 folders created.
6. **Trap NIM — HTTP 200 empty body** (`2311500005`): returns `200 OK` with `b""` (0 bytes) for every document/extension -> downloader ignores cleanly (`EMPTY`), 0 retries, 0 folders created.
7. **Trap NIM — HTTP 204 No Content** (`2311500006`): returns `204` -> downloader ignores cleanly (`EMPTY`), 0 retries, 0 folders created.
8. **Trap NIM — HTTP 200 soft-404 HTML/JSON** (`2311500007`): returns `200 OK` with `<html><body>Not Found</body></html>` or `{"error": "empty"}` -> downloader ignores cleanly (`EMPTY`), 0 retries, 0 folders created.

Never connect to any real university endpoint from the mock server.

---

## 12. Automated Testing

Use `pytest` with `responses` and `httpx` (never accessing any external/real server):

### `tests/test_scanner.py`
- Descending academic year ordering (`25 -> 24 -> 23`).
- Ascending faculty (`11 -> 31 -> 41 -> 51 -> 71`) and S1 program (`50 -> 51 -> 52`) ordering.
- Ascending registration number ordering.
- Configurable synthetic NIM formatting (`YY FF PP RRRR`).
- **S1-only degree filtering:** confirms D3 (`31`, `32`) and S2/Magister (`1260`, `3260`, `3261`, `7260`) entries are excluded when `ALLOWED_DEGREE_LEVELS=S1`.
- **Faculty-scoped program resolution:** confirms `11/50` resolves to `Teknik Informatika`, `31/50` to `Manajemen`, `41/50` to `Hubungan Internasional`, `51/50` to `Teknik Elektro`, and `71/50` to `Ilmu Komunikasi` with no key collisions.
- Strict `allowlist` enforcement vs. `range` mode.
- Dynamic `reg_start`/`reg_end` overrides (`100`, `500`, `1000`, `2000`) and lazy generator streaming (`Iterator[Student]`).
- CLI filter flags (`years`, `faculties`, `programs`, `degrees`) and invalid dataset rejection (`DatasetConfigError`).

### `tests/test_image_detector.py`
- Real format detection for `PNG`, `JPEG`, `WEBP`, `GIF`, `BMP`, `TIFF`.
- Mismatched extension handling (JPEG bytes in `.png` temp file -> canonical `.jpg`).
- Rejection of 0-byte and whitespace-only files (`EmptyResponseError`).
- Rejection of HTML, XML, and JSON responses (`EmptyResponseError`).
- Rejection of truncated/corrupted binary images (`ImageValidationError`).
- Placeholder SHA-256 rejection via `IGNORE_CONTENT_HASHES` (`EmptyResponseError`).

### `tests/test_organizer.py`
- Correct hierarchy `downloads/{year}/{faculty}/{program}/{reg_padded}/{DOC}.{ext}`.
- Zero-padded 4-digit registration numbers.
- Lazy directory creation (no directory created unless a document is finalized).
- Extension-agnostic `find_existing_document`.
- Safe overwrite including stale sibling extension removal (`KTP.png` -> `KTP.jpg`).
- Staging `.tmp/` cleanup.

### `tests/test_downloader.py`
- Successful downloads in both `manifest` and `extension_fallback` modes (`auto` fallback when `/manifest` returns `404`).
- **Professor's Trap Assertions** (each verifying `StudentStatus.EMPTY`, **0 retries / 1 HTTP call per candidate**, and **0 folders created on disk**):
  - All `404` across extensions.
  - HTTP `200` with `0`-byte body.
  - HTTP `204 No Content`.
  - HTTP `200` with HTML/JSON soft-404.
  - HTTP `200` matching `IGNORE_CONTENT_HASHES`.
- Transient `Timeout`, `ConnectionError`, and HTTP `503` retry with backoff -> succeeds on recovery, marks `FAILED` after `MAX_RETRIES`.
- Existing valid files skipped with 0 HTTP calls when `OVERWRITE_EXISTING=false`.
- Optional `URL_QUERY_PARAMS` passed cleanly without hardcoding.
- `ALLOWED_HOSTS` security check raises `UnauthorizedHostError` for unapproved hosts.
- Multi-worker (`MAX_WORKERS=3`) concurrency produces the exact same results as sequential (`MAX_WORKERS=1`).
- `MAX_CONSECUTIVE_EMPTY` per-program early-stop vs. `0` (disabled) gap tolerance so mid-range empty NIMs do not skip later valid NIMs.

### `tests/test_mock_server.py`
- FastAPI `TestClient` integration tests verifying `/health`, `/manifest`, `/manifest/{nim}`, all synthetic fixtures, trap responses, and `--no-manifest` mode.

---

## 13. Performance, Concurrency & Reliability

Requirements:
- Implement clean sequential execution when `MAX_WORKERS=1`, and bounded `ThreadPoolExecutor` execution when `MAX_WORKERS > 1`.
- Use thread-local `requests.Session` instances (`threading.local()`) with pooled `HTTPAdapter(pool_connections=MAX_WORKERS, pool_maxsize=MAX_WORKERS)` and close all created sessions on teardown.
- Enforce `REQUEST_TIMEOUT`, `MAX_FILE_SIZE_MB` streaming cap, and optional `REQUEST_DELAY_MS`.
- Apply exponential backoff with jitter *only* to retryable transient errors (`Timeout`, `ConnectionError`, `429`, `5xx`), never to `404`/`204`/empty responses.
- Clean up temporary `.part` files in `finally` blocks and remove `downloads/.tmp/` at shutdown.

---

## 14. README Documentation

Write a complete `README.md` containing:
1. Project overview & trap-safe discovery design.
2. Python installation requirements (3.11+, tested on 3.12).
3. Virtual environment setup (`python -m venv .venv`, `.venv\Scripts\activate`).
4. Dependency installation (`pip install -r requirements.txt`).
5. Configuration instructions (`.env` variables & CLI overrides).
6. Dataset structure (`faculties.json`, `programs.json`, `students.json`).
7. How to run the mock server (standard and `--no-manifest` modes).
8. How to run the downloader (`python main.py` + `--dry-run`, `--mode`, etc.).
9. Output directory explanation (`downloads/` and `logs/`).
10. How to execute automated tests (`pytest -v`).
11. Supported image formats and canonical extensions.
12. Error handling, logging, and empty/trap NIM behavior.
13. How to configure another authorized endpoint (`BASE_URL`, `ALLOWED_HOSTS`, `DOCUMENT_URL_TEMPLATE`, `DISCOVERY_MODE=extension_fallback`).

---

## 15. Implementation Guidelines

Follow these development principles:
- Use Python type hints throughout the project.
- Use Pydantic models for configuration and structured data.
- Follow PEP 8.
- Use `pathlib.Path` instead of string path concatenation.
- Use context managers (`with`) for all files, Pillow images, and HTTP sessions/responses.
- Ensure full Windows compatibility (explicit `encoding="utf-8"`, close Pillow handles before `Path.replace()`).
- Separate configuration from application logic.
- Avoid excessive comments explaining obvious code; keep docstrings concise.
- Do not leave placeholder functions or unfinished TODOs.
- Do not claim features work unless implemented and verified.
- Pin compatible dependency versions in `requirements.txt`.

---

## 16. Final Deliverables & Definition of Done

### Deliverables
1. Fully implemented Python source code (`main.py`, `config.py`, `core/`, `models/`).
2. Working local FastAPI mock server (`mock_server/`).
3. Synthetic sample dataset (`data/`).
4. Auto-seeded synthetic sample images in multiple formats + trap fixtures.
5. Configuration files (`.env.example`, `.gitignore`, `requirements.txt`).
6. Complete `pytest` test suite (`tests/`).
7. Complete `README.md`.

### Definition of Done

The project is considered complete only when:
- The mock server starts cleanly in both default and `--no-manifest` modes.
- The downloader processes the synthetic dataset in `(year desc, faculty asc, program asc, registration asc)` order.
- Both `manifest` and `extension_fallback` (`auto`) discovery modes work end-to-end.
- All configured document categories and image formats are detected, validated via two-pass Pillow verification, and saved under their real canonical extensions.
- Empty/trap NIMs (including `404`, `200` 0-byte, `204`, HTML/JSON soft-404) are ignored cleanly without retry storms, `errors.log` entries, or empty folders.
- Idempotent re-run with `OVERWRITE_EXISTING=false` skips existing files without HTTP requests.
- `downloads/.tmp/` is cleaned up and `logs/application.log`, `logs/errors.log`, and `logs/summary_report.json` are accurate.
- All `pytest -v` tests pass with zero failures.
- No real student data or unauthorized university endpoint is accessed.

---

**Implementation Status:** Complete and verified (all 41 `pytest` tests and live mock server E2E runs in both `manifest` and `--no-manifest` modes passed).
