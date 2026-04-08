# deploy.md — GCP Deployment Guide for AMC Extraction App

This file is the authoritative instruction set for Claude Code to plan, refactor, and deploy this codebase to GCP. Read `CLAUDE.md` fully before reading this file — all function names, tool names, and file paths below are exact references to the existing codebase.

---

## 0. High-Level Goals

| # | Goal | What changes in the codebase |
|---|------|------------------------------|
| 1 | Every `output_json/{run_id}.json` and `output_xlsx/{run_id}.xlsx` written durably to GCS | `backend/tools.py` → `generate_xlsx`, `backend/main.py` → `/extract` and `/fetch-and-extract` routes |
| 2 | Every `data/scheme_results/{run_id}.json` written to GCS | `backend/agents/scheme_extractor.py` |
| 3 | `uploads/{run_id}.pdf` and `uploads/registry.json` stored in GCS | `backend/main.py` → `POST /extract` upload handler |
| 4 | `data/amc_homepages.json`, `data/amc_cache.json`, and all `Scheme_reports/*.pdf` files live in GCS | `backend/main.py` lifespan + `SCHEME_PDF_MAP` on-demand download |
| 5 | New user-uploaded PDFs via `POST /extract` land in GCS | `backend/main.py` → file save logic in `/extract` handler |
| 6 | CI/CD: push to `main` → Docker build → Artifact Registry → Cloud Run deploy | `.github/workflows/deploy.yml` |
| 7 | All GCP resources declared in Terraform | `terraform/` directory |
| 8 | API keys (`GOOGLE_API_KEY`, `LANGSMITH_API_KEY`) added manually to Secret Manager | Terraform creates the secret shells; human adds the values |

---

## 1. GCP Project Assumptions

- **Project ID**: supplied as `TF_VAR_project_id` in GitHub secrets (e.g. `amc-extraction-prod`)
- **Region**: `asia-south1` (Mumbai — closest to Chennai)
- **GCS Bucket name**: `${project_id}-amc-data` — **one bucket, all prefixes**
- **Artifact Registry repo**: `amc-app`
- **Cloud Run service name**: `amc-extraction-api`

---

## 2. GCS Bucket Layout

One bucket replaces every local directory that currently holds persistent data:

```
gs://${project_id}-amc-data/
│
├── uploads/                        # replaces local uploads/
│   ├── {run_id}.pdf                # PDFs from POST /extract
│   └── registry.json               # replaces uploads/registry.json
│
├── output_json/                    # replaces local output_json/
│   └── {run_id}.json               # ExtractionResult JSON per run
│
├── output_xlsx/                    # replaces local output_xlsx/
│   └── {run_id}.xlsx               # XLSX from generate_xlsx tool
│
├── scheme_results/                 # replaces data/scheme_results/
│   └── {run_id}.json               # scheme extractor JSON per run
│
├── scheme_xlsx/                    # replaces local scheme XLSX output
│   └── {run_id}.xlsx
│
└── static_data/                    # static files uploaded once at deploy time
    ├── amc_homepages.json          # replaces data/amc_homepages.json
    ├── amc_cache.json              # replaces data/amc_cache.json (read-write at runtime)
    └── Scheme_reports/             # replaces local Scheme_reports/
        ├── nippon_consolidated_equity_2024.pdf
        └── ...                     # all PDFs that SCHEME_PDF_MAP currently references
```

**What stays local (in-memory or `/tmp` on Cloud Run):**
- `InMemoryStore` in `backend/memory.py` — nav hints keyed `nav_hints:{amc_name_normalized}`, virtual FS for SKILL.md. These are intentionally ephemeral; do not persist to GCS.
- `/tmp/scheme_pdfs/` — Scheme PDFs downloaded on-demand from GCS, cached in the process-level dict for the lifetime of the Cloud Run instance.
- `/tmp/uploads/{run_id}.pdf` — transient local copy while `read_pdf_text` tool processes it; deleted after upload to GCS.

---

## 3. New Module: `backend/gcs.py`

Create this file. Every other module must import from here — never call `google.cloud.storage` directly elsewhere.

```python
# backend/gcs.py
import os
import json
import datetime
import tempfile
from google.cloud import storage
from dotenv import load_dotenv

load_dotenv()

BUCKET_NAME = os.environ["GCS_BUCKET_NAME"]
_client: storage.Client | None = None


def get_client() -> storage.Client:
    global _client
    if _client is None:
        _client = storage.Client()
    return _client


def get_bucket() -> storage.Bucket:
    return get_client().bucket(BUCKET_NAME)


# ── Core primitives ───────────────────────────────────────────────────────────

def upload_bytes(blob_path: str, data: bytes, content_type: str = "application/octet-stream") -> str:
    blob = get_bucket().blob(blob_path)
    blob.upload_from_string(data, content_type=content_type)
    return f"gs://{BUCKET_NAME}/{blob_path}"


def upload_file(local_path: str, blob_path: str, content_type: str = "application/octet-stream") -> str:
    blob = get_bucket().blob(blob_path)
    blob.upload_from_filename(local_path, content_type=content_type)
    return f"gs://{BUCKET_NAME}/{blob_path}"


def download_bytes(blob_path: str) -> bytes:
    blob = get_bucket().blob(blob_path)
    return blob.download_as_bytes()


def download_to_file(blob_path: str, local_path: str) -> None:
    os.makedirs(os.path.dirname(local_path), exist_ok=True)
    blob = get_bucket().blob(blob_path)
    blob.download_to_filename(local_path)


def blob_exists(blob_path: str) -> bool:
    return get_bucket().blob(blob_path).exists()


def list_blobs(prefix: str) -> list[str]:
    return [b.name for b in get_client().list_blobs(BUCKET_NAME, prefix=prefix)]


# ── JSON helpers ──────────────────────────────────────────────────────────────

def read_json(blob_path: str) -> dict:
    return json.loads(download_bytes(blob_path).decode("utf-8"))


def write_json(blob_path: str, data: dict) -> str:
    return upload_bytes(
        blob_path,
        json.dumps(data, indent=2, ensure_ascii=False).encode("utf-8"),
        "application/json",
    )


def read_json_or_default(blob_path: str, default: dict | list) -> dict | list:
    """Read JSON blob, return default if blob does not exist yet."""
    if not blob_exists(blob_path):
        return default
    return read_json(blob_path)


# ── Download helper ───────────────────────────────────────────────────────────

def signed_download_url(blob_path: str, expiration_minutes: int = 15) -> str:
    """Generate a short-lived V4 signed URL for a blob."""
    blob = get_bucket().blob(blob_path)
    return blob.generate_signed_url(
        expiration=datetime.timedelta(minutes=expiration_minutes),
        method="GET",
        version="v4",
    )
```

Add `google-cloud-storage` to `backend/requirements.txt`.

---

## 4. Refactoring `backend/main.py`

### 4.1 Startup lifespan — replace local file reads

`seed_skill_into_store()` reads `.gemini/skills/SKILL.md` from disk — this file is baked into the Docker image (via `COPY .gemini/ ./.gemini/` in the Dockerfile) and does **not** need GCS. Keep `seed_skill_into_store()` exactly as-is.

Replace the lifespan's local file loading with GCS downloads:

```python
# backend/main.py  — inside the @asynccontextmanager lifespan()

from backend import gcs
import os

STATIC_LOCAL = "/tmp/static"

@asynccontextmanager
async def lifespan(app: FastAPI):
    os.makedirs(STATIC_LOCAL, exist_ok=True)

    # Download amc_homepages.json from GCS (was: data/amc_homepages.json)
    gcs.download_to_file(
        "static_data/amc_homepages.json",
        f"{STATIC_LOCAL}/amc_homepages.json",
    )
    # amc_cache.json: read-write, may not exist yet on first deploy
    _load_amc_cache()

    seed_skill_into_store()   # unchanged — reads from .gemini/skills/SKILL.md on disk
    yield
```

### 4.2 `SCHEME_PDF_MAP` — update values from local paths to GCS blob keys

`SCHEME_PDF_MAP` is currently a `dict[str, str]` mapping `category_key → local path` inside `Scheme_reports/`. Change the values to GCS blob paths under the `static_data/Scheme_reports/` prefix. Keep all existing keys exactly the same — only the values change:

```python
# backend/main.py  — SCHEME_PDF_MAP after refactor
SCHEME_PDF_MAP: dict[str, str] = {
    "equity":   "static_data/Scheme_reports/nippon_consolidated_equity_2024.pdf",
    "debt":     "static_data/Scheme_reports/nippon_consolidated_debt_2024.pdf",
    # ... keep all existing keys; only change the values from local paths to GCS blob paths
    # inspect the current SCHEME_PDF_MAP and mirror every key, replacing the value prefix
    # from "Scheme_reports/" to "static_data/Scheme_reports/"
}

# Process-level cache: category_key → local /tmp path (avoids re-downloading per request)
_scheme_pdf_local_cache: dict[str, str] = {}

def get_scheme_pdf_local_path(category_key: str) -> str:
    """Download Scheme PDF from GCS on first access; return local /tmp path."""
    if category_key in _scheme_pdf_local_cache:
        return _scheme_pdf_local_cache[category_key]
    blob_path = SCHEME_PDF_MAP[category_key]
    local_path = f"/tmp/scheme_pdfs/{category_key}.pdf"
    gcs.download_to_file(blob_path, local_path)
    _scheme_pdf_local_cache[category_key] = local_path
    return local_path
```

Pass `get_scheme_pdf_local_path(category_key)` wherever the current code passes `SCHEME_PDF_MAP[category_key]` directly into the scheme extractor or PDF tools (`get_first_page_text`, `find_scheme_pages`, `extract_tables_from_pages`).

### 4.3 `amc_cache.json` — GCS read/write

`amc_cache.json` is keyed `{amc_name}|||{year}`. Replace all `open("data/amc_cache.json", ...)` with:

```python
# backend/main.py — module-level
_amc_cache: dict = {}

def _load_amc_cache() -> dict:
    global _amc_cache
    _amc_cache = gcs.read_json_or_default("static_data/amc_cache.json", default={})
    return _amc_cache

def _save_amc_cache() -> None:
    gcs.write_json("static_data/amc_cache.json", _amc_cache)
```

Call `_load_amc_cache()` once inside the lifespan. Call `_save_amc_cache()` immediately after a successful extraction result is added to `_amc_cache` using the existing `{amc_name}|||{year}` key format.

### 4.4 `POST /extract` — PDF upload + JSON/XLSX output

Replace the local file save with GCS:

```python
# backend/main.py — POST /extract handler (partial)
import tempfile

@app.post("/extract")
async def extract(file: UploadFile = File(...)):
    run_id = str(uuid.uuid4())
    pdf_bytes = await file.read()

    # 1. Store uploaded PDF in GCS (was: open(f"uploads/{run_id}.pdf", "wb"))
    gcs.upload_bytes(f"uploads/{run_id}.pdf", pdf_bytes, content_type="application/pdf")

    # 2. Update registry.json in GCS (was: open("uploads/registry.json", ...))
    registry = gcs.read_json_or_default("uploads/registry.json", default=[])
    registry.append({"run_id": run_id, "filename": file.filename})
    gcs.write_json("uploads/registry.json", registry)

    # 3. Write PDF to /tmp so read_pdf_text tool can access it locally
    #    read_pdf_text receives a local filesystem path — this is unchanged
    tmp_pdf = f"/tmp/uploads/{run_id}.pdf"
    os.makedirs("/tmp/uploads", exist_ok=True)
    with open(tmp_pdf, "wb") as f:
        f.write(pdf_bytes)

    # 4. Run extraction agent via _stream_agent_to_json() — unchanged
    #    config={"configurable": {"thread_id": run_id}} is still required
    result = await _stream_agent_to_json(run_id=run_id, pdf_path=tmp_pdf)

    # 5. Save extraction JSON to GCS (was: open(f"output_json/{run_id}.json", "w"))
    gcs.write_json(f"output_json/{run_id}.json", result)

    # 6. Clean up local temp PDF
    os.remove(tmp_pdf)

    return {"run_id": run_id, "result": result}
```

### 4.5 `GET /result/{run_id}` — read from GCS

```python
@app.get("/result/{run_id}")
async def get_result(run_id: str):
    # was: open(f"output_json/{run_id}.json")
    return gcs.read_json(f"output_json/{run_id}.json")
```

### 4.6 `GET /download/{run_id}` — XLSX download via signed URL

The frontend stores `run_id` client-side and hits this endpoint to download the XLSX. The redirect to a signed URL is transparent to the frontend.

```python
@app.get("/download/{run_id}")
async def download_xlsx(run_id: str):
    # was: FileResponse(f"output_xlsx/{run_id}.xlsx")
    url = gcs.signed_download_url(f"output_xlsx/{run_id}.xlsx", expiration_minutes=15)
    return RedirectResponse(url=url)
```

### 4.7 `GET /download-scheme/{run_id}` — scheme XLSX via signed URL

```python
@app.get("/download-scheme/{run_id}")
async def download_scheme_xlsx(run_id: str):
    # was: FileResponse for scheme xlsx
    url = gcs.signed_download_url(f"scheme_xlsx/{run_id}.xlsx", expiration_minutes=15)
    return RedirectResponse(url=url)
```

### 4.8 `GET /uploads` — list from GCS registry

```python
@app.get("/uploads")
async def list_uploads():
    # was: os.listdir("uploads/")
    return gcs.read_json_or_default("uploads/registry.json", default=[])
```

### 4.9 `GET /cached/{amc_name}` — unchanged

`_amc_cache` is already loaded into memory at startup from GCS via `_load_amc_cache()`. The route handler reads from the module-level `_amc_cache` dict — no change needed.

### 4.10 `GET /scheme-categories` — unchanged

Reads `SCHEME_PDF_MAP.keys()` — no change needed.

### 4.11 `GET /scheme-names/{category_key}` — pass local PDF path

Wherever this route calls PDF tools (`get_first_page_text` etc.) with `SCHEME_PDF_MAP[category_key]`, replace with `get_scheme_pdf_local_path(category_key)`. The PDF tool functions themselves are unchanged — they still receive a local path.

---

## 5. Refactoring `backend/tools.py` — `generate_xlsx` tool

`generate_xlsx` currently writes to `output_xlsx/{run_id}.xlsx` on disk. The tool is called by the agent as step 5 in the mandatory tool call order (`write_todos → load_nav_hints → read_pdf_text → save_nav_hints_tool → generate_xlsx → return JSON`). Change it to write to a `tempfile`, upload to GCS, then delete:

```python
# backend/tools.py — generate_xlsx tool (relevant section)
import tempfile
from backend import gcs

def generate_xlsx(run_id: str, amc_data: dict, scheme_data: list[dict] | None = None) -> str:
    """
    Creates two sheets:
      - AMC Financials: field/value pairs (one per row)
      - Scheme Financials: one row per scheme, scheme_keys as column headers
    Change: write to tempfile → upload to GCS → return GCS URI.
    """
    with tempfile.NamedTemporaryFile(suffix=".xlsx", delete=False) as tmp:
        tmp_path = tmp.name

    # existing openpyxl / xlsxwriter logic — write to tmp_path unchanged
    _write_xlsx_to_path(tmp_path, amc_data, scheme_data)

    blob_path = f"output_xlsx/{run_id}.xlsx"
    gcs.upload_file(
        tmp_path,
        blob_path,
        content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    )
    os.remove(tmp_path)
    return f"gs://{gcs.BUCKET_NAME}/{blob_path}"
```

The return value (`gs://` URI string) is what the agent receives as the tool result. The agent's system prompt instructs it to include this in the final JSON — this behaviour is unchanged. The `/download/{run_id}` route now serves from GCS rather than a local path, transparent to the agent.

---

## 6. Refactoring `backend/agents/scheme_extractor.py`

This module is an intentional direct LLM-call pipeline — not an agent loop. Keep it that way. Three targeted changes only:

### 6.1 PDF path — use `get_scheme_pdf_local_path()`

`get_first_page_text`, `find_scheme_pages`, and `extract_tables_from_pages` all receive a local file path. Replace the direct `SCHEME_PDF_MAP[category_key]` lookup with `get_scheme_pdf_local_path(category_key)` from `backend/main.py` (or move to a shared `backend/scheme_utils.py` if a circular import arises):

```python
# backend/agents/scheme_extractor.py — before calling PDF tools
from backend.main import get_scheme_pdf_local_path   # or backend.scheme_utils

pdf_local_path = get_scheme_pdf_local_path(category_key)
first_page_text = get_first_page_text(pdf_local_path)
scheme_pages    = find_scheme_pages(pdf_local_path, scheme_name)
tables          = extract_tables_from_pages(pdf_local_path, scheme_pages)
```

### 6.2 Result persistence — GCS instead of `data/scheme_results/`

```python
# backend/agents/scheme_extractor.py — after LLM response is parsed
from backend import gcs

blob_path = f"scheme_results/{run_id}.json"
gcs.write_json(blob_path, parsed_result)
# was: open(f"data/scheme_results/{run_id}.json", "w")
```

### 6.3 Cache check — in-memory first, then GCS

Results are cached by `(category_key, scheme_name)`. Keep the in-memory dict as first-level check so GCS is only hit once per process lifetime per unique pair:

```python
# backend/agents/scheme_extractor.py — module-level
_result_cache: dict[tuple[str, str], dict] = {}   # (category_key, scheme_name) → result

def _get_cached(category_key: str, scheme_name: str) -> dict | None:
    key = (category_key, scheme_name)
    if key in _result_cache:
        return _result_cache[key]
    # Fall back to GCS — scan scheme_results/ blobs for a matching entry
    # This covers results written by a previous Cloud Run instance
    for blob_name in gcs.list_blobs("scheme_results/"):
        candidate = gcs.read_json(blob_name)
        if candidate.get("category_key") == category_key \
                and candidate.get("scheme_name") == scheme_name:
            _result_cache[key] = candidate
            return candidate
    return None
```

Make sure the `parsed_result` dict written to `scheme_results/{run_id}.json` includes top-level `"category_key"` and `"scheme_name"` fields so the cache lookup above can match.

---

## 7. Refactoring `backend/utils/scheme_xlsx_generator.py`

Same pattern as `generate_xlsx` in `backend/tools.py`:

```python
# backend/utils/scheme_xlsx_generator.py
import tempfile, os
from backend import gcs

def generate_scheme_xlsx(run_id: str, scheme_results: list[dict]) -> str:
    with tempfile.NamedTemporaryFile(suffix=".xlsx", delete=False) as tmp:
        tmp_path = tmp.name

    _write_scheme_xlsx_to_path(tmp_path, scheme_results)   # existing logic unchanged

    blob_path = f"scheme_xlsx/{run_id}.xlsx"
    gcs.upload_file(
        tmp_path,
        blob_path,
        content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    )
    os.remove(tmp_path)
    return f"gs://{gcs.BUCKET_NAME}/{blob_path}"
```

---

## 8. Refactoring `backend/crawler_agent.py`

`get_crawler_agent()` returns a lazy singleton using `MemorySaver`. The `download_pdf` tool writes the crawled PDF to a local temp path which is passed to `_stream_agent_to_json()` in the `/fetch-and-extract` route. Keep the crawler tools (`list_pdfs_on_page`, `download_pdf`) and `MemorySaver` entirely unchanged.

Only the `/fetch-and-extract` handler in `main.py` needs updating — after `_stream_agent_to_json()` completes, upload the temp PDF to GCS:

```python
# backend/main.py — POST /fetch-and-extract handler (partial)
@app.post("/fetch-and-extract")
async def fetch_and_extract(amc_name: str):
    run_id = str(uuid.uuid4())

    # 1. Run crawler agent (unchanged — writes to /tmp/crawled/{run_id}.pdf)
    crawler = get_crawler_agent()
    # ... existing crawler invocation with config={"configurable": {"thread_id": run_id}} ...
    tmp_pdf = f"/tmp/crawled/{run_id}.pdf"

    # 2. Run extraction agent (unchanged — _stream_agent_to_json handles streaming)
    result = await _stream_agent_to_json(run_id=run_id, pdf_path=tmp_pdf)

    # 3. Persist PDF + result to GCS
    gcs.upload_file(tmp_pdf, f"uploads/{run_id}.pdf", content_type="application/pdf")
    gcs.write_json(f"output_json/{run_id}.json", result)

    # 4. Update registry
    registry = gcs.read_json_or_default("uploads/registry.json", default=[])
    registry.append({"run_id": run_id, "amc_name": amc_name, "source": "crawler"})
    gcs.write_json("uploads/registry.json", registry)

    # 5. Update amc_cache using existing {amc_name}|||{year} key format
    year = result.get("_meta", {}).get("year", "unknown")
    cache_key = f"{amc_name}|||{year}"
    _amc_cache[cache_key] = result
    _save_amc_cache()

    os.remove(tmp_pdf)
    return {"run_id": run_id, "result": result}
```

---

## 9. What Does NOT Change

| Component | Reason |
|---|---|
| `backend/memory.py` — `InMemoryStore`, `get_store()` | Nav hints (`nav_hints:{amc_name_normalized}`) and virtual FS for SKILL.md are intentionally ephemeral |
| `backend/agent.py` — `create_deep_agent()`, `CompositeBackend` wiring (`/skills/` → StoreBackend, `/nav_hints/` → StoreBackend, default → StateBackend) | Agent architecture is unchanged |
| `backend/agent.py` — tools: `read_pdf_text`, `load_nav_hints`, `save_nav_hints_tool` | These operate on local temp paths or in-memory store — no file persistence |
| Mandatory tool call order enforced in system prompt: `write_todos → load_nav_hints → read_pdf_text → save_nav_hints_tool → generate_xlsx → return JSON` | Unchanged |
| `backend/schema.py` — `ExtractionResult`, Pydantic aliases `_meta`, `_nav_hints` | Schema is unchanged |
| `_stream_agent_to_json()` helper in `main.py` | Async streaming + JSON extraction logic unchanged; `config={"configurable": {"thread_id": run_id}}` still required for StoreBackend |
| `seed_skill_into_store()` — reads `.gemini/skills/SKILL.md`, seeds to `/skills/mf-annual-report-extractor/SKILL.md` in the store | File is baked into Docker image; loaded from disk at startup |
| Agent's `skills=["/skills/"]` parameter | Unchanged |
| `store` passed as `create_deep_agent(store=get_store())` — NOT inside `CompositeBackend` constructor | Unchanged |
| `frontend/` — plain HTML/CSS/JS, two tabs (AMC Financials, Scheme Financials), `run_id` stored client-side | `/download/{run_id}` now redirects to a signed URL — transparent to the frontend |
| Model: `google_genai:gemini-3.1-pro-preview` | Do not change |
| Discovery Mode / Fast Mode logic in `backend/agent.py` | Unchanged |

---

## 10. Environment Variables

Every module calls `load_dotenv()` at the top — this is already the case. Cloud Run injects all vars below into the process environment, so `load_dotenv()` becomes a no-op in production (env vars are already set).

| Variable | Where set | Value |
|---|---|---|
| `GCS_BUCKET_NAME` | Terraform output → Cloud Run env var | `${project_id}-amc-data` |
| `GOOGLE_API_KEY` | Secret Manager (added manually) | Gemini API key — same var name as current `.env` |
| `LANGSMITH_API_KEY` | Secret Manager (added manually) | LangSmith key — same var name as current `.env` |
| `LANGSMITH_PROJECT` | Plain Cloud Run env var | `amc-agent` — same value as current `.env` |
| `LANGSMITH_TRACING` | Plain Cloud Run env var | `true` — same value as current `.env` |

Cloud Run uses the dedicated service account (`amc-cloudrun-sa`) which has `roles/storage.objectAdmin` on the bucket — no credential file or `GOOGLE_APPLICATION_CREDENTIALS` needed.

---

## 11. Dockerfile

```dockerfile
FROM python:3.11-slim

# Chromium: required by crawl4ai → list_pdfs_on_page tool in crawler_agent.py
# gcc/libpq-dev: required by some deepagents/LangSmith transitive deps
# pdfplumber/pypdf work without extra system packages on slim
RUN apt-get update && apt-get install -y \
    chromium \
    chromium-driver \
    gcc \
    libpq-dev \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

COPY backend/requirements.txt ./requirements.txt
RUN pip install --no-cache-dir -r requirements.txt \
    && pip install --no-cache-dir google-cloud-storage

# Application code
COPY backend/   ./backend/
COPY frontend/  ./frontend/

# .gemini/skills/SKILL.md is read by seed_skill_into_store() at startup
# and seeded into the InMemoryStore at /skills/mf-annual-report-extractor/SKILL.md
COPY .gemini/   ./.gemini/

# Only the static JSON that the Dockerfile needs at build time.
# amc_homepages.json: also present in GCS; downloaded fresh at lifespan startup.
# amc_cache.json: NOT copied — downloaded from GCS at lifespan startup.
# Scheme_reports/: NOT copied — downloaded on-demand via get_scheme_pdf_local_path().
COPY data/amc_homepages.json ./data/amc_homepages.json

ENV PORT=8080
EXPOSE 8080

CMD ["uvicorn", "backend.main:app", "--host", "0.0.0.0", "--port", "8080"]
```

`.dockerignore`:
```
__pycache__
*.pyc
.env
uploads/
output_json/
output_xlsx/
Scheme_reports/
data/scheme_results/
data/amc_cache.json
.git
*.md
tests/
terraform/
.github/
```

---

## 12. Terraform (`terraform/`)

### `terraform/variables.tf`

```hcl
variable "project_id" {
  type        = string
  description = "GCP project ID"
}

variable "region" {
  type    = string
  default = "asia-south1"
}
```

### `terraform/versions.tf`

```hcl
terraform {
  required_version = ">= 1.6"
  required_providers {
    google = {
      source  = "hashicorp/google"
      version = "~> 5.0"
    }
  }
  backend "gcs" {
    # This bucket must be created manually before running terraform init (see Section 15)
    bucket = "${var.project_id}-tf-state"
    prefix = "terraform/state"
  }
}

provider "google" {
  project = var.project_id
  region  = var.region
}
```

### `terraform/main.tf`

```hcl
# ── GCS: main data bucket ──────────────────────────────────────────────────
resource "google_storage_bucket" "data" {
  name                        = "${var.project_id}-amc-data"
  location                    = var.region
  force_destroy               = false
  uniform_bucket_level_access = true

  # Versioning keeps full history of every output_json/, output_xlsx/,
  # scheme_results/ write — the durable history requirement
  versioning { enabled = true }

  lifecycle_rule {
    condition { age = 365 }
    action    { type = "Delete" }
  }
}

# ── GCS: Terraform state bucket ────────────────────────────────────────────
resource "google_storage_bucket" "tf_state" {
  name                        = "${var.project_id}-tf-state"
  location                    = var.region
  uniform_bucket_level_access = true
  versioning                  { enabled = true }
}

# ── Artifact Registry ──────────────────────────────────────────────────────
resource "google_artifact_registry_repository" "app" {
  repository_id = "amc-app"
  location      = var.region
  format        = "DOCKER"
  description   = "AMC Extraction App — Docker images"
}

# ── Service Account for Cloud Run ─────────────────────────────────────────
# Named amc-cloudrun-sa; used in Cloud Run template below
resource "google_service_account" "cloudrun_sa" {
  account_id   = "amc-cloudrun-sa"
  display_name = "AMC Cloud Run Service Account"
}

resource "google_storage_bucket_iam_member" "cloudrun_gcs" {
  bucket = google_storage_bucket.data.name
  role   = "roles/storage.objectAdmin"
  member = "serviceAccount:${google_service_account.cloudrun_sa.email}"
}

# ── Secret Manager: shells only — values added manually via gcloud ─────────
# Secret ID "google-api-key" maps to env var GOOGLE_API_KEY (Gemini key)
resource "google_secret_manager_secret" "google_api_key" {
  secret_id = "google-api-key"
  replication { auto {} }
}

# Secret ID "langsmith-api-key" maps to env var LANGSMITH_API_KEY
resource "google_secret_manager_secret" "langsmith_api_key" {
  secret_id = "langsmith-api-key"
  replication { auto {} }
}

resource "google_secret_manager_secret_iam_member" "sa_google_api_key" {
  secret_id = google_secret_manager_secret.google_api_key.secret_id
  role      = "roles/secretmanager.secretAccessor"
  member    = "serviceAccount:${google_service_account.cloudrun_sa.email}"
}

resource "google_secret_manager_secret_iam_member" "sa_langsmith_key" {
  secret_id = google_secret_manager_secret.langsmith_api_key.secret_id
  role      = "roles/secretmanager.secretAccessor"
  member    = "serviceAccount:${google_service_account.cloudrun_sa.email}"
}

# ── Cloud Run v2 service ───────────────────────────────────────────────────
resource "google_cloud_run_v2_service" "app" {
  name     = "amc-extraction-api"
  location = var.region

  template {
    service_account = google_service_account.cloudrun_sa.email

    containers {
      image = "${var.region}-docker.pkg.dev/${var.project_id}/amc-app/amc-extraction-api:latest"

      resources {
        limits = {
          # pdfplumber (garbled-page detection) + Chromium (crawl4ai) are memory-heavy
          memory = "4Gi"
          cpu    = "2"
        }
      }

      # Plain env vars — match exactly the .env keys every module load_dotenv() reads
      env { name = "GCS_BUCKET_NAME";    value = google_storage_bucket.data.name }
      env { name = "LANGSMITH_PROJECT";  value = "amc-agent" }
      env { name = "LANGSMITH_TRACING";  value = "true" }

      # Secret-sourced env vars
      env {
        name = "GOOGLE_API_KEY"
        value_source {
          secret_key_ref {
            secret  = google_secret_manager_secret.google_api_key.secret_id
            version = "latest"
          }
        }
      }
      env {
        name = "LANGSMITH_API_KEY"
        value_source {
          secret_key_ref {
            secret  = google_secret_manager_secret.langsmith_api_key.secret_id
            version = "latest"
          }
        }
      }
    }

    scaling {
      min_instance_count = 0
      max_instance_count = 3
    }
  }

  depends_on = [
    google_secret_manager_secret_iam_member.sa_google_api_key,
    google_secret_manager_secret_iam_member.sa_langsmith_key,
  ]
}

# ── Public access (frontend is served by this same Cloud Run service) ──────
resource "google_cloud_run_v2_service_iam_member" "public" {
  project  = var.project_id
  location = var.region
  name     = google_cloud_run_v2_service.app.name
  role     = "roles/run.invoker"
  member   = "allUsers"
}

# ── Outputs ────────────────────────────────────────────────────────────────
output "cloud_run_url"          { value = google_cloud_run_v2_service.app.uri }
output "bucket_name"            { value = google_storage_bucket.data.name }
output "artifact_registry_repo" { value = "${var.region}-docker.pkg.dev/${var.project_id}/amc-app" }
```

---

## 13. GitHub Actions (`.github/workflows/deploy.yml`)

```yaml
name: Build and Deploy to Cloud Run

on:
  push:
    branches: [main]
  pull_request:
    branches: [main]

env:
  PROJECT_ID: ${{ secrets.GCP_PROJECT_ID }}
  REGION:     asia-south1
  IMAGE:      asia-south1-docker.pkg.dev/${{ secrets.GCP_PROJECT_ID }}/amc-app/amc-extraction-api

jobs:

  # ── 1. Lint + test ────────────────────────────────────────────────────────
  test:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v4

      - uses: actions/setup-python@v5
        with:
          python-version: "3.11"

      - name: Install deps
        run: |
          pip install -r backend/requirements.txt
          pip install pytest ruff

      - name: Lint (ruff)
        run: ruff check backend/

      - name: Unit tests
        # Tests mock backend.gcs.* — see Section 14
        run: pytest tests/ -v --tb=short

  # ── 2. Build + push Docker image ──────────────────────────────────────────
  build:
    needs: test
    if: github.ref == 'refs/heads/main'
    runs-on: ubuntu-latest
    permissions:
      contents: read
      id-token: write

    steps:
      - uses: actions/checkout@v4

      - uses: google-github-actions/auth@v2
        with:
          workload_identity_provider: ${{ secrets.WIF_PROVIDER }}
          service_account:            ${{ secrets.WIF_SERVICE_ACCOUNT }}

      - name: Configure Docker for Artifact Registry
        run: gcloud auth configure-docker ${{ env.REGION }}-docker.pkg.dev --quiet

      - name: Build and push
        uses: docker/build-push-action@v5
        with:
          context: .
          push: true
          tags: |
            ${{ env.IMAGE }}:${{ github.sha }}
            ${{ env.IMAGE }}:latest
          cache-from: type=gha
          cache-to:   type=gha,mode=max

  # ── 3. Upload static data to GCS ─────────────────────────────────────────
  # amc_homepages.json is always overwritten (git is source of truth).
  # Scheme_reports/ PDFs use -n flag so existing files are never re-uploaded.
  upload-static:
    needs: build
    if: github.ref == 'refs/heads/main'
    runs-on: ubuntu-latest
    permissions:
      contents: read
      id-token: write

    steps:
      - uses: actions/checkout@v4
        with:
          lfs: true   # use Git LFS if Scheme_reports/ PDFs are large

      - uses: google-github-actions/auth@v2
        with:
          workload_identity_provider: ${{ secrets.WIF_PROVIDER }}
          service_account:            ${{ secrets.WIF_SERVICE_ACCOUNT }}

      - name: Upload static data
        run: |
          BUCKET="${{ secrets.GCS_BUCKET_NAME }}"
          gsutil cp data/amc_homepages.json gs://${BUCKET}/static_data/amc_homepages.json
          gsutil -m rsync -r -n Scheme_reports/ gs://${BUCKET}/static_data/Scheme_reports/

  # ── 4. Terraform apply ────────────────────────────────────────────────────
  terraform:
    needs: build
    if: github.ref == 'refs/heads/main'
    runs-on: ubuntu-latest
    permissions:
      contents: read
      id-token: write

    steps:
      - uses: actions/checkout@v4

      - uses: google-github-actions/auth@v2
        with:
          workload_identity_provider: ${{ secrets.WIF_PROVIDER }}
          service_account:            ${{ secrets.WIF_SERVICE_ACCOUNT }}

      - uses: hashicorp/setup-terraform@v3
        with:
          terraform_version: "1.7"

      - name: Terraform init + apply
        working-directory: terraform/
        run: |
          terraform init
          terraform apply -auto-approve \
            -var="project_id=${{ secrets.GCP_PROJECT_ID }}"

  # ── 5. Deploy to Cloud Run ────────────────────────────────────────────────
  deploy:
    needs: [build, terraform]
    if: github.ref == 'refs/heads/main'
    runs-on: ubuntu-latest
    permissions:
      contents: read
      id-token: write

    steps:
      - uses: google-github-actions/auth@v2
        with:
          workload_identity_provider: ${{ secrets.WIF_PROVIDER }}
          service_account:            ${{ secrets.WIF_SERVICE_ACCOUNT }}

      - uses: google-github-actions/deploy-cloudrun@v2
        with:
          service: amc-extraction-api
          region:  ${{ env.REGION }}
          image:   ${{ env.IMAGE }}:${{ github.sha }}
```

---

## 14. GitHub Secrets Required

| Secret | Value |
|---|---|
| `GCP_PROJECT_ID` | GCP project ID |
| `WIF_PROVIDER` | Workload Identity Federation provider resource name |
| `WIF_SERVICE_ACCOUNT` | CI/CD service account email (`github-ci@...`) |
| `GCS_BUCKET_NAME` | `${project_id}-amc-data` |

---

## 15. Manual Bootstrap (one-time, before first `terraform init`)

```bash
export PROJECT_ID=your-project-id

# 1. Enable required GCP APIs
gcloud services enable \
  run.googleapis.com \
  artifactregistry.googleapis.com \
  secretmanager.googleapis.com \
  storage.googleapis.com \
  cloudresourcemanager.googleapis.com \
  iam.googleapis.com \
  iamcredentials.googleapis.com \
  --project=$PROJECT_ID

# 2. Create Terraform state bucket FIRST (Terraform cannot bootstrap its own state bucket)
gsutil mb -l asia-south1 gs://${PROJECT_ID}-tf-state
gsutil versioning set on gs://${PROJECT_ID}-tf-state

# 3. Create CI/CD service account
gcloud iam service-accounts create github-ci \
  --display-name="GitHub Actions CI/CD" \
  --project=$PROJECT_ID

# 4. Grant CI/CD SA the roles it needs
for ROLE in \
  roles/run.admin \
  roles/artifactregistry.writer \
  roles/storage.admin \
  roles/secretmanager.admin \
  roles/iam.serviceAccountUser \
  roles/resourcemanager.projectIamAdmin; do
    gcloud projects add-iam-policy-binding $PROJECT_ID \
      --member="serviceAccount:github-ci@${PROJECT_ID}.iam.gserviceaccount.com" \
      --role="$ROLE"
done

# 5. Set up Workload Identity Federation (no stored service account JSON in GitHub)
export PROJECT_NUMBER=$(gcloud projects describe $PROJECT_ID --format='value(projectNumber)')

gcloud iam workload-identity-pools create "github-pool" \
  --location="global" --project=$PROJECT_ID

gcloud iam workload-identity-pools providers create-oidc "github-provider" \
  --location="global" \
  --workload-identity-pool="github-pool" \
  --issuer-uri="https://token.actions.githubusercontent.com" \
  --attribute-mapping="google.subject=assertion.sub,attribute.repository=assertion.repository" \
  --project=$PROJECT_ID

# 6. Bind WIF to CI service account — replace YOUR_ORG/YOUR_REPO
gcloud iam service-accounts add-iam-policy-binding \
  github-ci@${PROJECT_ID}.iam.gserviceaccount.com \
  --role="roles/iam.workloadIdentityUser" \
  --member="principalSet://iam.googleapis.com/projects/${PROJECT_NUMBER}/locations/global/workloadIdentityPools/github-pool/attribute.repository/YOUR_ORG/YOUR_REPO" \
  --project=$PROJECT_ID

# 7. After terraform apply creates the Secret Manager shells, add the actual values
#    GOOGLE_API_KEY is the Gemini key currently in your .env file
echo -n "YOUR_GEMINI_API_KEY" | \
  gcloud secrets versions add google-api-key --data-file=- --project=$PROJECT_ID

#    LANGSMITH_API_KEY is the LangSmith key currently in your .env file
echo -n "YOUR_LANGSMITH_API_KEY" | \
  gcloud secrets versions add langsmith-api-key --data-file=- --project=$PROJECT_ID
```

---

## 16. Unit Test Strategy (`tests/`)

Mock all `backend.gcs.*` calls. The agent tools (`read_pdf_text`, `load_nav_hints`, `save_nav_hints_tool`, `generate_xlsx`), `_stream_agent_to_json`, and the scheme extractor LLM call are tested independently with mocked GCS.

```python
# tests/test_gcs_integration.py
from unittest.mock import MagicMock, patch

@patch("backend.gcs.get_bucket")
def test_write_json_uploads_correct_blob(mock_get_bucket):
    mock_blob = MagicMock()
    mock_get_bucket.return_value.blob.return_value = mock_blob
    from backend.gcs import write_json
    # ExtractionResult uses _meta alias — verify it round-trips through write_json
    write_json("output_json/test-run.json", {"_meta": {"amc": "TestAMC"}, "_nav_hints": {}})
    mock_blob.upload_from_string.assert_called_once()
    payload = mock_blob.upload_from_string.call_args[0][0]
    assert b'"_meta"' in payload

@patch("backend.gcs.get_bucket")
def test_read_json_or_default_returns_default_when_blob_missing(mock_get_bucket):
    mock_blob = MagicMock()
    mock_blob.exists.return_value = False
    mock_get_bucket.return_value.blob.return_value = mock_blob
    from backend.gcs import read_json_or_default
    # registry.json starts empty on first deploy
    result = read_json_or_default("uploads/registry.json", default=[])
    assert result == []

@patch("backend.gcs.get_bucket")
def test_amc_cache_key_format(mock_get_bucket):
    # Verifies {amc_name}|||{year} key format survives write_json / read_json round-trip
    mock_blob = MagicMock()
    mock_blob.exists.return_value = True
    mock_blob.download_as_bytes.return_value = b'{"HDFC|||2024": {"status": "ok"}}'
    mock_get_bucket.return_value.blob.return_value = mock_blob
    from backend.gcs import read_json
    cache = read_json("static_data/amc_cache.json")
    assert "HDFC|||2024" in cache

@patch("backend.gcs.get_client")
def test_scheme_cache_gcs_fallback(mock_get_client):
    # Verifies (category_key, scheme_name) cache miss falls back to GCS blob scan
    mock_get_client.return_value.list_blobs.return_value = []
    from backend.agents.scheme_extractor import _get_cached
    result = _get_cached("equity", "Nippon India Large Cap Fund")
    assert result is None
```

---

## 17. Final File Structure After Refactor

```
.
├── backend/
│   ├── gcs.py                         ← NEW
│   ├── main.py                        ← MODIFIED (lifespan, SCHEME_PDF_MAP, all 10 routes)
│   ├── tools.py                       ← MODIFIED (generate_xlsx → tempfile → GCS)
│   ├── agent.py                       ← unchanged
│   ├── crawler_agent.py               ← unchanged (download_pdf still writes to /tmp)
│   ├── memory.py                      ← unchanged (InMemoryStore stays ephemeral)
│   ├── schema.py                      ← unchanged (ExtractionResult, _meta, _nav_hints)
│   ├── agents/
│   │   └── scheme_extractor.py        ← MODIFIED (GCS result persistence + cache)
│   └── utils/
│       └── scheme_xlsx_generator.py   ← MODIFIED (tempfile → GCS upload)
├── frontend/                          ← unchanged
├── .gemini/
│   └── skills/SKILL.md                ← unchanged (baked into Docker image)
├── terraform/
│   ├── main.tf                        ← NEW
│   ├── variables.tf                   ← NEW
│   └── versions.tf                    ← NEW
├── .github/
│   └── workflows/
│       └── deploy.yml                 ← NEW
├── tests/
│   └── test_gcs_integration.py        ← NEW
├── Dockerfile                         ← NEW
├── .dockerignore                      ← NEW
├── CLAUDE.md                          ← unchanged
└── deploy.md                          ← this file
```

---

## 18. Ordered Checklist for Claude Code

Follow in strict order. Do not skip ahead.

- [ ] 1. Read `CLAUDE.md` in full
- [ ] 2. Add `google-cloud-storage` to `backend/requirements.txt`
- [ ] 3. Create `backend/gcs.py` exactly as in Section 3
- [ ] 4. Refactor `backend/main.py`:
  - [ ] 4a. Add GCS import; declare `STATIC_LOCAL`, `_amc_cache`, `_scheme_pdf_local_cache`, `_load_amc_cache()`, `_save_amc_cache()`, `get_scheme_pdf_local_path()` at module level
  - [ ] 4b. Update `lifespan()` — GCS download of `amc_homepages.json`, call `_load_amc_cache()`, keep `seed_skill_into_store()` unchanged
  - [ ] 4c. Update `SCHEME_PDF_MAP` values: `Scheme_reports/X` → `static_data/Scheme_reports/X`
  - [ ] 4d. Update `POST /extract` — GCS upload for PDF + registry + JSON result
  - [ ] 4e. Update `POST /fetch-and-extract` — GCS upload after crawl + registry + cache update
  - [ ] 4f. Update `GET /result/{run_id}` — `gcs.read_json()`
  - [ ] 4g. Update `GET /download/{run_id}` — signed URL redirect
  - [ ] 4h. Update `GET /download-scheme/{run_id}` — signed URL redirect
  - [ ] 4i. Update `GET /uploads` — read `uploads/registry.json` from GCS
  - [ ] 4j. `GET /cached/{amc_name}` — no change
  - [ ] 4k. `GET /scheme-categories` — no change
  - [ ] 4l. `GET /scheme-names/{category_key}` — pass `get_scheme_pdf_local_path()` to PDF tools
  - [ ] 4m. `POST /extract-scheme` — pass `get_scheme_pdf_local_path()` to scheme extractor
- [ ] 5. Refactor `backend/tools.py` — `generate_xlsx` tempfile + GCS upload
- [ ] 6. Refactor `backend/agents/scheme_extractor.py` — `get_scheme_pdf_local_path()`, GCS result write, in-memory + GCS cache check
- [ ] 7. Refactor `backend/utils/scheme_xlsx_generator.py` — tempfile + GCS upload
- [ ] 8. Update `POST /fetch-and-extract` in `main.py` — GCS upload of crawled PDF post-extraction (crawler_agent.py itself is unchanged)
- [ ] 9. Create `Dockerfile` and `.dockerignore`
- [ ] 10. Create `terraform/main.tf`, `terraform/variables.tf`, `terraform/versions.tf`
- [ ] 11. Create `.github/workflows/deploy.yml`
- [ ] 12. Create `tests/test_gcs_integration.py`
- [ ] 13. **Verify with grep**: `grep -rn "open(" backend/` — only legitimate reads allowed (e.g. `open(tmp_pdf, "wb")` for transient /tmp writes). Zero `open()` calls pointing to `uploads/`, `output_json/`, `output_xlsx/`, `data/`, `Scheme_reports/`.
- [ ] 14. **Verify with grep**: `grep -rn "output_json\|output_xlsx\|data/amc_cache\|data/scheme_results\|uploads/" backend/` — every match must be a GCS blob path string passed to `gcs.*`, not an `open()` or `os.path` call.
