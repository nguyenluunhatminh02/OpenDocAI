# OpenDoc AI — Web UI

Next.js 14 (App Router) + React 18 + Tailwind CSS front end for the OpenDoc AI
control plane. Upload a document, watch its processing run, view extracted pages
with bounding-box overlays, inspect elements, review corrections, and export the
result.

> **Status: functional scaffold with review features.** Upload, document list,
document detail (runs list), run detail (status polling, page image viewer,
bbox overlay, element inspector, export, warnings, table review) are
implemented. A thin client over the FastAPI service — all document state lives
in the backend.

---

## Prerequisites

- **Node 20** (matches CI). Node 18 works for local dev.
- The **FastAPI API** running and reachable (default `http://localhost:8000`).
- The **worker** running, otherwise uploads stay `queued` and never produce a
  result. See the root [`README.md`](../README.md#3-run-the-worker-separate-terminal).

---

## Run it

```bash
cd apps/web
npm install
npm run dev
```

Open http://localhost:3000.

### Point the UI at the API

The UI reads `NEXT_PUBLIC_API_BASE` (default `http://localhost:8000`):

```bash
NEXT_PUBLIC_API_BASE=http://localhost:8000 npm run dev
```

Or copy the template:

```bash
cp .env.example .env.local   # NEXT_PUBLIC_API_BASE=http://localhost:8000
```

Because the value is `NEXT_PUBLIC_*`, it is baked in at build time. For a
production build, set it **before** `npm run build`:

```bash
NEXT_PUBLIC_API_BASE=https://api.example.com npm run build
npm run start
```

### Scripts

| Command | Purpose |
|---|---|
| `npm run dev` | Dev server with hot reload (port 3000) |
| `npm run build` | Production build |
| `npm run start` | Serve the production build |
| `npm run lint` | Next.js lint |
| `npm run typecheck` | `tsc --noEmit` (run this in CI) |

---

## Screens and routes

| Route | File | What it does |
|---|---|---|
| `/` | `app/page.tsx` | Server-rendered document list + upload dropzone |
| `/documents/[id]` | `app/documents/[id]/page.tsx` | Document detail: metadata, runs list, re-process |
| `/runs/[id]` | `app/runs/[id]/page.tsx` | Run status, page viewer with bbox overlays, element inspector, table review, export, warnings |

### Components (`components/`)

- **`UploadDropzone.tsx`** — drag-and-drop / file-picker upload via
  `XMLHttpRequest` (real progress bar), posts multipart `file` to
  `POST /api/v1/documents`, then navigates to `/runs/{processing_run_id}`.
- **`JobStatus.tsx`** — polls `GET /api/v1/runs/{id}` every ~1.5 s until a
  terminal status (including `review_required`), showing status, stage, and
  page progress.
- **`PageViewer.tsx`** — renders one page with optional background image and
  positions each element's bbox as fractions of the page (0..1), color-coded
  by element type. Supports element selection callbacks.
- **`ElementInspector.tsx`** — shows text, type, confidence, provenance, bbox,
  and reading order for a selected element. Includes a review correction form
  that POSTs to `/api/v1/runs/{id}/review`.
- **`ExportButtons.tsx`** — download buttons for JSON, Markdown, and TXT
  exports via `GET /api/v1/runs/{id}/export?format=...`.
- **`WarningsPanel.tsx`** — displays run warnings and `review_required`
  quality status banner.
- **`TableReview.tsx`** — renders a table element's cells into a real grid
  (honouring `row_span` / `column_span`) and can save a cell correction via
  `POST /api/v1/runs/{id}/review`.

### Types (`lib/types.ts`)

TypeScript mirrors of the canonical schema (v1.0) and the API responses, in
`snake_case` to match the backend exactly. Source of truth:
`python/opendoc_ai/schemas/document.py` and `python/opendoc_ai/api/app.py`.

---

## Data flow

```text
UploadDropzone ──POST /api/v1/documents──▶ API ──queue──▶ worker
      │                                                      │
      └─▶ router.push(`/runs/${run_id}`)                     ▼
                                            artifacts in object store
/runs/[id] page
  ├─ JobStatus        → GET /api/v1/runs/{id}              (poll)
  ├─ result fetch     → GET /api/v1/runs/{id}/result       (canonical JSON)
  ├─ page fetch       → GET /api/v1/runs/{id}/pages/{n}    (per-page viewer)
  ├─ ElementInspector → POST /api/v1/runs/{id}/review      (corrections)
  ├─ TableReview      → POST /api/v1/runs/{id}/review      (cell edits)
  └─ ExportButtons    → GET /api/v1/runs/{id}/export?format=md|json|txt
```

The bbox overlay normalizes coordinates: `normalized_0_1` values are used
directly; `page_points_top_left` values are divided by `Page.width` /
`Page.height` before rendering (see the coordinate rules in the root README).

---

## Docker

`infra/docker/Dockerfile.web` builds a multi-stage production image (deps →
build → non-root runner, `next start` on port 3000). Build from the **repo
root** so the context contains `apps/web/`:

```bash
docker build -f infra/docker/Dockerfile.web -t opendoc-web:local .
docker run --rm -p 3000:3000 \
  -e NEXT_PUBLIC_API_BASE=http://localhost:8000 \
  opendoc-web:local
```

`docker compose up --build` wires the `web` service to the `api` service
automatically (see the root `docker-compose.yml`).

---

## Known limitations

- **Page images are not persisted by the pipeline.** The `PageViewer` supports
  a background image via `imageUrl` prop, but the current pipeline does not
  write rendered page PNGs to the object store, so pages render as blank
  surfaces with bbox overlays only.
- **Export `txt` uses Markdown renderer.** The backend `txt` format currently
  calls `to_markdown()` and returns it as `text/plain`; a dedicated plain-text
  renderer exists but is not yet wired into the endpoint.

---

## Troubleshooting

- **"Khong the ket noi den may chu"** (cannot reach server): the API is not
  running or `NEXT_PUBLIC_API_BASE` is wrong. Check
  `curl http://localhost:8000/healthz`.
- **Upload succeeds but the run never finishes**: the **worker** is not running,
  or no OCR engine is installed for scanned pages (check run `warnings`).
- **Bbox overlays look misplaced**: verify the document is `normalized_0_1`
  and that `Page.width`/`Page.height` are present and non-zero.
