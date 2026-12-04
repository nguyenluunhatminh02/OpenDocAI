# @opendoc/api-client

Framework-agnostic TypeScript client for the **OpenDoc AI** control-plane API.
No React, no framework bindings — works in browsers, Node.js >= 18, Deno, Bun,
workers and server-side rendering. Ships as native ESM (`"type": "module"`) with
bundled `.d.ts` types.

It mirrors the API surface of `apps/web/lib/api.ts` and the contract in
`packages/contracts/openapi.yaml`. All field names stay `snake_case` to match
the FastAPI responses exactly:

```
GET    /healthz
POST   /api/v1/documents                    uploadDocument()
GET    /api/v1/documents                    listDocuments()
GET    /api/v1/documents/{id}               getDocument()
POST   /api/v1/documents/{id}/process       processDocument()
GET    /api/v1/runs/{id}                    getRunStatus()
GET    /api/v1/runs/{id}/result             getRunResult()
GET    /api/v1/runs/{id}/export             exportRun()
GET    /api/v1/runs/{id}/artifacts          listRunArtifacts()
POST   /api/v1/runs/{id}/review             saveReview()
```

## Install

```bash
# from the monorepo root
npm install ./packages/api-client
# or with a workspace
npm install @opendoc/api-client
```

## Quick start

```ts
import { OpenDocClient } from "@opendoc/api-client";

const client = new OpenDocClient({
  baseUrl: "http://localhost:8000",
  workspace: "default", // optional, sent as X-Workspace
  apiKey: "…",          // optional, sent as Authorization: Bearer …
});

// Upload a document (Browser: File / Blob; Node: Uint8Array / ArrayBuffer)
const accepted = await client.uploadDocument(file);
console.log(accepted.processing_run_id, accepted.status_url);

// Poll until the run finishes
const status = await client.waitForRun(accepted.processing_run_id, {
  intervalMs: 1500,
  onStatus: (s) =>
    console.log(`${s.status} ${s.progress.completed_pages}/${s.progress.total_pages}`),
});

if (status.status === "succeeded") {
  const doc = await client.getRunResult(accepted.processing_run_id);
  console.log(doc.pages.length, "pages");
}
```

## Constructor

```ts
new OpenDocClient({ baseUrl, workspace?, apiKey?, fetch? })
```

| Option      | Type       | Default      | Notes                                    |
| ----------- | ---------- | ------------ | ---------------------------------------- |
| `baseUrl`   | `string`   | — (required) | `http://localhost:8000` locally.         |
| `workspace` | `string`   | `"default"`  | Sent as `X-Workspace` on every request.  |
| `apiKey`    | `string`   | `undefined`  | Sent as `Authorization: Bearer <key>`.   |
| `fetch`     | `typeof fetch` | `globalThis.fetch` | Override for tests / custom transports. |

## Methods

| Method | HTTP | Returns |
| --- | --- | --- |
| `healthz(signal?)` | `GET /healthz` | `{ status }` |
| `uploadDocument(file, {filename?, type?, signal?})` | `POST /api/v1/documents` | `UploadResponse` |
| `listDocuments({limit?, offset?}, signal?)` | `GET /api/v1/documents` | `DocumentListResponse` |
| `getDocument(id, signal?)` | `GET /api/v1/documents/{id}` | `DocumentDetail` |
| `processDocument(id, signal?)` | `POST /api/v1/documents/{id}/process` | `ProcessResponse` |
| `getRunStatus(id, signal?)` | `GET /api/v1/runs/{id}` | `RunStatus` |
| `getRunResult(id, signal?)` | `GET /api/v1/runs/{id}/result` | `CanonicalDocument` |
| `exportRun(id, format?, signal?)` | `GET /api/v1/runs/{id}/export` | `{ data, contentType, status }` |
| `listRunArtifacts(id, signal?)` | `GET /api/v1/runs/{id}/artifacts` | `{ items }` |
| `saveReview(id, review, signal?)` | `POST /api/v1/runs/{id}/review` | `{ review_event_id }` |
| `waitForRun(id, {intervalMs?, timeoutMs?, signal?, onStatus?})` | polls status | terminal `RunStatus` |

Every method accepts an optional `AbortSignal` for cancellation.

### Export a run

```ts
const md = await client.exportRun(runId, "md");
// md.contentType === "text/markdown"
const json = await client.exportRun(runId, "json"); // pretty canonical JSON text
const txt = await client.exportRun(runId, "txt");
```

### Save a review correction

```ts
await client.saveReview(runId, {
  element_id: "el_0001",
  before: { text: "Tông công" },
  after: { text: "Tổng cộng" },
});
```

## Errors

Non-2xx responses throw `OpenDocApiError`, which normalises both error shapes
used by the API:

- structured upload-validation errors `{ code, message, request_id, details }`
- FastAPI lookup/state errors `{ detail }`

```ts
import { OpenDocApiError } from "@opendoc/api-client";

try {
  await client.getDocument("doc_missing");
} catch (err) {
  if (err instanceof OpenDocApiError) {
    console.error(err.status, err.code, err.detail); // 404 document_not_found
  }
}
```

| Property | Type | Notes |
| --- | --- | --- |
| `status` | `number` | HTTP status code. |
| `code` | `string \| null` | Structured `code` (e.g. `FILE_TOO_LARGE`). |
| `detail` | `string \| null` | FastAPI `detail` (e.g. `run_not_found`). |
| `requestId` | `string \| null` | Echoed `X-Request-Id`. |
| `details` | `object \| null` | Validation detail payload. |
| `body` | `unknown` | Raw parsed response body. |

## Types

The package exports all contract types: `CanonicalDocument`, `Page`, `Element`,
`BBox`, `TableCell`, `Provenance`, `RunStatus`, `DocumentSummary`,
`DocumentDetail`, `UploadResponse`, `ReviewRequest`, `ExportFormat`, and more.
They mirror `apps/web/lib/types.ts` and
`python/opendoc_ai/schemas/document.py` (v1.0).

## Type-checking

```bash
npm run typecheck --workspace @opendoc/api-client
```
