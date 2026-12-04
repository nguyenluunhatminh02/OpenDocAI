# Quickstart

Get OpenDoc AI running end-to-end in under ten minutes: install, start the API
and the worker, upload a PDF with `curl`, poll the run, fetch the canonical
JSON and the Markdown export, then bring up the Next.js web UI.

Everything below assumes you are at the repository root
(`/home/kronosss2002/Desktop/AI_APPLIED/OpenDocAI`) and that you have already
cloned the project.

---

## 1. Prerequisites

| Tool | Minimum version | Notes |
|---|---|---|
| Python | 3.12 | 3.11 also works; 3.12 is what the Dockerfile pins. |
| pip / venv | any recent | Ships with CPython. `uv` works too. |
| Node.js | 18.17+ | Next.js 14 requirement; 20 LTS recommended. Only needed for the web UI (`apps/web`). |
| npm | 10+ | Comes with Node 20. |
| curl | any | Used in the upload examples. |
| (optional) Docker + Compose | 24+ | For the containerised stack. |

Optional heavy dependencies (installed separately, import-guarded):

- `pytesseract` + system `tesseract-ocr` -- OCR fallback.
- `paddleocr` -- higher-accuracy Vietnamese OCR.
- `docling` -- alternative engine behind the same Protocol.
- `boto3` -- S3-compatible object storage.

None of these are required for the quickstart. The native PDF engine works
without any of them.

---

## 2. Python virtualenv + package install

```bash
# Create the venv (the Makefile does this for you if it is missing).
python3 -m venv .venv

# Activate it for the current shell.
source .venv/bin/activate

# Upgrade the basics, then install the project in editable mode with dev deps.
python -m pip install -U pip setuptools wheel
python -m pip install -e ".[dev]"
```

Or in one line via the Makefile:

```bash
make install
```

Verify the install:

```bash
PYTHONPATH=python python -m opendoc_ai.cli --help
```

Expected: the CLI usage banner with the `parse`, `batch`, `validate`, `info`
subcommands.

---

## 3. Configure the environment (optional)

All runtime settings are read from environment variables with the `OPENDOC_`
prefix (see `python/opendoc_ai/config.py`). Sensible defaults are baked in, so
you can skip this step for a local run. To customise:

```bash
cp .env.example .env
# edit .env -- common knobs:
#   OPENDOC_DATA_DIR=./data
#   OPENDOC_DATABASE_URL=sqlite:///./data/opendoc.db
#   OPENDOC_MAX_UPLOAD_BYTES=52428800
#   OPENDOC_ENABLE_OCR=true
#   OPENDOC_OCR_LANGUAGE=vie+eng
```

For a first run, leave `.env` untouched -- SQLite under `./data` and the local
object store are zero-config.

---

## 4. Start the API

Open a terminal and run:

```bash
make run-api
```

Under the hood this is:

```bash
source .venv/bin/activate
export PYTHONPATH=python
python -m uvicorn opendoc_ai.api.app:app \
  --host 127.0.0.1 --port 8000 --reload
```

You should see:

```
INFO:     Uvicorn running on http://127.0.0.1:8000 (Press CTRL+C to quit)
```

Verify the health endpoint from another shell:

```bash
curl -s http://127.0.0.1:8000/healthz
# {"status":"ok"}
```

Leave this terminal running.

---

## 5. Start the worker

Open a second terminal. The worker claims queued runs from the database,
executes the pipeline, writes the artifacts, and updates the run state.

```bash
make run-worker
```

Which expands to:

```bash
source .venv/bin/activate
export PYTHONPATH=python
python -m opendoc_ai.workers.worker
```

The worker polls every `OPENDOC_WORKER_POLL_INTERVAL_SECONDS` (default `0.5`)
and re-queues stale `processing` runs on startup. Leave it running alongside
the API.

---

## 6. Upload a document with `curl`

Use one of the bundled fixtures, or any PDF under 50 MiB / 300 pages:

```bash
curl -s -X POST http://127.0.0.1:8000/api/v1/documents \
  -H "X-Workspace: default" \
  -F "file=@tests/fixtures/simple.pdf;type=application/pdf"
```

Response (HTTP 202):

```json
{
  "processing_run_id": "run_0123456789abcdef",
  "document_id": "doc_fedcba9876543210",
  "status": "queued",
  "status_url": "/api/v1/runs/run_0123456789abcdef"
}
```

Save the `processing_run_id` for the next steps:

```bash
RUN_ID="run_0123456789abcdef"   # paste the value you got
```

Notes:

- `X-Workspace` is optional; it defaults to `"default"`. Different values give
  you tenant isolation -- a run created in workspace `ws_a` is invisible from
  `ws_b`.
- The upload guard checks magic bytes, not just the declared MIME type. A file
  named `evil.pdf` whose contents are not a PDF will be rejected with
  `UNSUPPORTED_FORMAT` or `INVALID_FILE`.
- Password-protected PDFs are rejected with `PASSWORD_PROTECTED`.

---

## 7. Poll the run status

The worker usually finishes a small fixture in well under a second. Poll until
`status` is `succeeded` (or `failed` / `review_required`):

```bash
curl -s http://127.0.0.1:8000/api/v1/runs/${RUN_ID} \
  -H "X-Workspace: default" | python -m json.tool
```

Typical terminal response:

```json
{
  "processing_run_id": "run_0123456789abcdef",
  "status": "succeeded",
  "stage": "done",
  "progress": {
    "completed_pages": 1,
    "total_pages": 1
  },
  "attempt": 1,
  "error_code": null,
  "error_message": null,
  "updated_at": "2026-12-04T10:00:00+00:00"
}
```

For a one-liner that waits for a terminal status:

```bash
while true; do
  STATUS=$(curl -s http://127.0.0.1:8000/api/v1/runs/${RUN_ID} \
    -H "X-Workspace: default" | python -c "import sys,json;print(json.load(sys.stdin)['status'])")
  echo "$(date +%H:%M:%S) status=${STATUS}"
  case "$STATUS" in succeeded|failed|cancelled|review_required) break ;; esac
  sleep 1
done
```

There is also a Server-Sent Events router for live updates
(`python/opendoc_ai/api/sse.py`, `GET /api/v1/runs/{run_id}/events`). It
streams `event: status` frames until the run is terminal. Note that this
router is *not* mounted on the default app in `api/app.py`; include it from a
custom app factory:

```python
from opendoc_ai.api.app import app
from opendoc_ai.api.sse import router as sse_router

app.include_router(sse_router)
```

The Next.js UI (`apps/web`) polls `/api/v1/runs/{id}` instead, so you do not
need SSE for the quickstart.

---

## 8. Fetch the result and exports

Once the run is `succeeded`:

### Canonical JSON (loss-preserving source of truth)

```bash
curl -s http://127.0.0.1:8000/api/v1/runs/${RUN_ID}/result \
  -H "X-Workspace: default" | python -m json.tool | head -40
```

The payload is a `CanonicalDocument` (schema version `"1.0"`) with `document`,
`processing`, `pages[]`, `warnings[]`, and `artifacts[]`. Every element
carries a `bbox` in the CropBox-relative coordinate frame.

### Markdown export

```bash
curl -s "http://127.0.0.1:8000/api/v1/runs/${RUN_ID}/export?format=md" \
  -H "X-Workspace: default"
```

### Other export formats

The `format` query parameter accepts `md`, `markdown`, `json`, `txt`:

```bash
curl -s "http://127.0.0.1:8000/api/v1/runs/${RUN_ID}/export?format=json" \
  -H "X-Workspace: default" -o result.json

curl -s "http://127.0.0.1:8000/api/v1/runs/${RUN_ID}/export?format=txt" \
  -H "X-Workspace: default"
```

### List artifacts produced by the run

```bash
curl -s http://127.0.0.1:8000/api/v1/runs/${RUN_ID}/artifacts \
  -H "X-Workspace: default" | python -m json.tool
```

You will see at least `canonical_document`, `markdown`, and `manifest`.

---

## 9. CLI shortcuts (no server needed)

The same pipeline is available as a CLI for one-off files and batch jobs.

```bash
# Parse a single PDF to JSON + Markdown.
PYTHONPATH=python python -m opendoc_ai.cli parse tests/fixtures/simple.pdf \
  --json /tmp/simple.json --md /tmp/simple.md

# Parse every PDF in a directory.
PYTHONPATH=python python -m opendoc_ai.cli batch ./pdfs --out ./out

# Validate an upload without processing it.
PYTHONPATH=python python -m opendoc_ai.cli validate tests/fixtures/simple.pdf

# Print page count, size, sha256.
PYTHONPATH=python python -m opendoc_ai.cli info tests/fixtures/simple.pdf
```

---

## 10. Run the web UI

Open a third terminal:

```bash
# Install Next.js deps (first time only).
cd apps/web && npm install && cd ../..

# Start the dev server.
make run-web
```

Then open <http://localhost:3000>. The UI talks to the API at
`NEXT_PUBLIC_API_BASE` (default `http://localhost:8000`). Upload a PDF through
the dropzone -- the browser is redirected to `/runs/{run_id}` where status and
result are rendered live.

To change the API base:

```bash
cp apps/web/.env.example apps/web/.env
# edit NEXT_PUBLIC_API_BASE, then restart `make run-web`.
```

---

## 11. Docker Compose (alternative)

If you prefer containers over a local venv:

```bash
cp .env.example .env
docker compose up --build
```

This brings up `api` (port 8000), `worker`, and `web` (port 3000), all backed
by SQLite under `./data`. Optional profiles:

```bash
# Postgres instead of SQLite.
docker compose --profile postgres up --build

# SeaweedFS S3 gateway instead of the local object store.
docker compose --profile s3 up --build
```

Tear down with `docker compose down`. Add `-v` to also remove the `pgdata` and
`s3data` volumes.

---

## 12. Troubleshooting

### `ModuleNotFoundError: No module named 'opendoc_ai'`

You forgot `PYTHONPATH=python` or the editable install. Either:

```bash
source .venv/bin/activate
export PYTHONPATH=python
```

or reinstall:

```bash
python -m pip install -e ".[dev]"
```

### `Address already in use` on port 8000 / 3000

Another process is bound to the port. Find it with:

```bash
lsof -i :8000
# or
ss -ltnp | grep 8000
```

Then kill the stray process, or change the port:

```bash
# API
python -m uvicorn opendoc_ai.api.app:app --host 127.0.0.1 --port 8001 --reload

# Web
NEXT_PUBLIC_API_BASE=http://127.0.0.1:8001 PORT=3001 npm run dev --prefix apps/web
```

### Upload returns `415 UNSUPPORTED_FORMAT` or `422 INVALID_FILE`

The upload guard checks magic bytes, not the filename. Common causes:

- Uploading a Word `.docx` renamed to `.pdf`. The signature will not match.
- Declaring `Content-Type: image/png` for a PDF. The guard rejects the
  mismatch.
- Empty file (0 bytes) -> `INVALID_FILE`.

Only `application/pdf`, `image/png`, `image/jpeg` are accepted by default.
Override with `OPENDOC_ALLOWED_MIME_TYPES` (JSON array).

### Upload returns `413 FILE_TOO_LARGE`

Default limit is 50 MiB. Raise it:

```bash
export OPENDOC_MAX_UPLOAD_BYTES=104857600   # 100 MiB
```

### Upload returns `422 PAGE_LIMIT_EXCEEDED`

Default limit is 300 pages. Raise it:

```bash
export OPENDOC_MAX_PAGES=1000
```

### Upload returns `422 PASSWORD_PROTECTED`

Encrypted PDFs are not supported in this slice. Strip the password with an
external tool (e.g. `qpdf --decrypt`) before uploading.

### Run stays in `queued` forever

The worker is not running, or it crashed. Check the worker terminal for
tracebacks. The worker re-queues stale `processing` runs on startup, but a run
stuck in `queued` just needs a live worker to pick it up.

### Run ends in `failed` with `error_code: VALUEERROR`

The pipeline raised an unexpected exception. The safe error message (truncated
to 500 chars) is in `error_message`. Common causes:

- Corrupt PDF that passed magic-byte validation but fails to parse.
- Missing optional dependency for the routed engine (e.g. OCR engine raised).

Inspect the run:

```bash
curl -s http://127.0.0.1:8000/api/v1/runs/${RUN_ID} -H "X-Workspace: default"
```

### Web UI shows "Khong the ket noi den may chu"

The Next.js home page fetches `/api/v1/documents` server-side, so a failure here
usually means the API itself is unreachable rather than a browser CORS issue.
Check:

1. The API is running on `http://localhost:8000` (or whatever
   `NEXT_PUBLIC_API_BASE` says).
2. `curl -s http://127.0.0.1:8000/healthz` returns `{"status":"ok"}` from the
   same machine.
3. The terminal running `make run-web` for the actual error (the server-side
   fetch failure is logged there, not only in the browser console).

### Browser uploads / status polling are blocked by CORS

The API in `python/opendoc_ai/api/app.py` does not install
`CORSMiddleware` by default. The home-page document list is fetched
server-side (Next.js server -> API), so it is unaffected, but browser-initiated
uploads from `apps/web/components/UploadDropzone.tsx` and the client-side
status polling go directly from the browser to `http://localhost:8000`. If your
browser blocks those, add CORS in a custom app module (do not edit `app.py` if
you are working in parallel):

```python
from fastapi.middleware.cors import CORSMiddleware
from opendoc_ai.api.app import app

app.add_middleware(
    CORSMiddleware,
    allow_origins=["http://localhost:3000"],
    allow_methods=["*"],
    allow_headers=["*"],
)
```

Then serve that module with uvicorn instead of `opendoc_ai.api.app:app`.

### `sqlite3.OperationalError: database is locked`

Two writers hit the SQLite file at once (e.g. two workers against the same
`./data/opendoc.db`). For production, switch to Postgres:

```bash
export OPENDOC_DATABASE_URL=postgresql+psycopg://user:pass@host:5432/opendoc
```

Or make sure only one worker process is running against a given database file.

### Tests fail after a fresh clone

```bash
source .venv/bin/activate
export PYTHONPATH=python
python -m pytest -q
```

All tests should pass. If one fails, check `docs/errors.md` -- every real
error is logged there with symptom, cause, and fix.

---

## 13. Where to go next

- `README.md` -- project layout and design rules.
- `OpenDoc_AI_Master_Plan.md` -- the full blueprint (sections referenced
  throughout the code as e.g. "Master Plan S10.2").
- `docs/decisions/` -- Architecture Decision Records.
- `docs/errors.md` -- the running error log.
- `docs/learning-log.md` -- three-line daily journal.
- `apps/web/` -- the Next.js UI source.
- `python/opendoc_ai/` -- the Python package.

Happy parsing.
