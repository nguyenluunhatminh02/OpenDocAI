# OpenDoc AI — Web UI

Next.js 14 (App Router) + React 18 + Tailwind CSS front end for the OpenDoc AI
control plane. It lets a user upload a document, watch its processing run, view
extracted pages with bounding-box overlays, review table cells, and export the
result. It is a thin client over the FastAPI service — all document state lives
in the backend.

> **Status: functional scaffold.** Upload, document list, and the run-detail
> view (status polling, bbox overlay, table review, export link) are implemented.
> A dedicated document-detail route is not; see [Known gaps](#known-gaps).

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
| `/runs/[id]` | `app/runs/[id]/page.tsx` | Run status, page browser with bbox overlays, table review, export |

> The home page currently links each document to `/documents/{id}`, but only
> the `/runs/[id]` route exists. See [Known gaps](#known-gaps).

### Components (`components/`)

- **`UploadDropzone.tsx`** — drag-and-drop / file-picker upload via
  `XMLHttpRequest` (real progress bar), posts multipart `file` to
  `POST /api/v1/documents`, then navigates to `/runs/{processing_run_id}`.
- **`JobStatus.tsx`** — polls `GET /api/v1/runs/{id}` every ~1.5 s until a
  terminal status, showing status, stage, and page progress.
- **`PageViewer.tsx`** — renders one page and positions each element's bbox as
  fractions of the page (0..1), color-coded by element type. Bboxes are treated
  as normalized coordinates.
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
  ├─ JobStatus    → GET /api/v1/runs/{id}          (poll)
  ├─ result fetch → GET /api/v1/runs/{id}/result   (canonical JSON)
  ├─ TableReview  → POST /api/v1/runs/{id}/review  (cell edits)
  └─ export link  → GET /api/v1/runs/{id}/export?format=md
```

The bbox overlay assumes `normalized_0_1` coordinates, which is what the
pipeline emits. If you switch an engine to `page_points_top_left`, denormalize
with each `Page.width` / `Page.height` before rendering (see the coordinate
rules in the root README).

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

## Known gaps

These are honest limitations of the current scaffold, not bugs to work around:

- **Document detail route missing.** `app/page.tsx` links to
  `/documents/{document_id}`, but there is no `app/documents/[id]` route; the
  implemented detail view lives at `/runs/[id]`. Either add the documents route
  or change the link to the document's latest run.
- **Overlay needs rendered page images.** `PageViewer` draws boxes on a blank
  page surface. Wiring `Page.rendered_image_key` to a served page image is a
  follow-up (the pipeline does not yet persist page PNGs).
- **Export is markdown only from the UI.** The API also supports
  `format=json` and `format=txt`; the run page exposes `format=md`.

---

## Troubleshooting

- **"Khong the ket noi den may chu"** (cannot reach server): the API is not
  running or `NEXT_PUBLIC_API_BASE` is wrong. Check
  `curl http://localhost:8000/healthz`.
- **Upload succeeds but the run never finishes**: the **worker** is not running,
  or no OCR engine is installed for scanned pages (check run `warnings`).
- **Bbox overlays look misplaced**: verify the document is `normalized_0_1`
  and that `Page.width`/`Page.height` are present and non-zero.
