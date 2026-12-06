// Typed client for the OpenDoc AI FastAPI service (/api/v1).
//
// All document/run endpoints are workspace-scoped through the ``X-Workspace``
// header. Errors follow the backend envelope {code, message} (FastAPI
// HTTPException responses carry {detail}); both are normalised to ApiError.

import type {
  CanonicalDocument,
  DocumentDetail,
  DocumentSummary,
  ExportFormat,
  ProcessResponse,
  PutUploadResponse,
  ReviewPayload,
  RunPageResponse,
  RunStatus,
  UploadResponse,
  UploadSession,
} from './types';

/**
 * Same-origin proxy prefix (e.g. ``/api/proxy``) served by the server-only
 * route handler ``app/api/proxy/[...path]/route.ts``. When set, every API
 * call goes through that route so ``X-API-Key`` is attached server-side from
 * the server environment (``OPENDOC_API_KEY``) — the secret is never shipped
 * to the browser. Leave unset/empty to talk to ``NEXT_PUBLIC_API_BASE``
 * directly (legacy deployments without the proxy route).
 */
const RAW_PROXY_BASE = process.env.NEXT_PUBLIC_API_PROXY || '';

function stripTrailingSlash(value: string): string {
  return value.replace(/\/+$/, '');
}

/** Non-empty when the same-origin proxy is enabled, else ``''``. */
export function proxyBaseUrl(): string {
  return RAW_PROXY_BASE ? stripTrailingSlash(RAW_PROXY_BASE) : '';
}

/**
 * Base for all API requests: the same-origin proxy path when
 * ``NEXT_PUBLIC_API_PROXY`` is configured, otherwise the direct API origin.
 * Paths are always appended as ``${API_BASE}/api/v1/...``.
 */
export const API_BASE =
  proxyBaseUrl() ||
  stripTrailingSlash(process.env.NEXT_PUBLIC_API_BASE || 'http://localhost:8000');

const DEFAULT_WORKSPACE = 'default';

/** Body accepted by POST /api/v1/runs/{id}/review (openapi ReviewRequest). */
export interface ReviewRequest {
  element_id: string | null;
  before: Record<string, unknown>;
  after: Record<string, unknown>;
}

/** Error raised for any non-2xx response from the API. */
export class ApiError extends Error {
  readonly status: number;
  readonly code: string | undefined;

  constructor(status: number, message: string, code?: string) {
    super(message);
    this.name = 'ApiError';
    this.status = status;
    this.code = code;
  }
}

interface ErrorBody {
  code?: string;
  message?: string;
  detail?: unknown;
}

async function errorFromResponse(res: Response): Promise<ApiError> {
  let message = `Request failed with status ${res.status}`;
  let code: string | undefined;
  try {
    const body = (await res.json()) as ErrorBody;
    code = typeof body.code === 'string' ? body.code : undefined;
    if (typeof body.message === 'string' && body.message) {
      message = body.message;
    } else if (typeof body.detail === 'string' && body.detail) {
      // FastAPI HTTPException: {"detail": "run_not_found"}
      message = body.detail;
      code = code ?? body.detail;
    }
  } catch {
    // Non-JSON body: keep the status-based message.
  }
  return new ApiError(res.status, message, code);
}

async function request<T>(
  path: string,
  init: RequestInit = {},
  workspace: string = DEFAULT_WORKSPACE,
  signal?: AbortSignal,
): Promise<T> {
  const headers = new Headers(init.headers);
  headers.set('X-Workspace', workspace);
  if (init.body !== undefined && !headers.has('Content-Type')) {
    headers.set('Content-Type', 'application/json');
  }

  const res = await fetch(`${API_BASE}${path}`, {
    ...init,
    headers,
    cache: 'no-store',
    signal: signal ?? init.signal ?? undefined,
  });

  if (!res.ok) {
    throw await errorFromResponse(res);
  }

  return (await res.json()) as T;
}

/**
 * Upload a document. Returns the created processing run.
 * POST /api/v1/documents (multipart 'file', header X-Workspace).
 */
export async function uploadDocument(
  file: File,
  workspace: string = DEFAULT_WORKSPACE,
): Promise<UploadResponse> {
  const formData = new FormData();
  formData.append('file', file);

  const res = await fetch(`${API_BASE}/api/v1/documents`, {
    method: 'POST',
    headers: { 'X-Workspace': workspace },
    body: formData,
  });

  if (!res.ok) {
    throw await errorFromResponse(res);
  }

  return (await res.json()) as UploadResponse;
}

/** GET /api/v1/documents -> items[] */
export async function listDocuments(
  workspace: string = DEFAULT_WORKSPACE,
): Promise<DocumentSummary[]> {
  const data = await request<{ items: DocumentSummary[] }>(
    '/api/v1/documents',
    { method: 'GET' },
    workspace,
  );
  return data.items;
}

/** GET /api/v1/documents/{id} */
export async function getDocument(
  id: string,
  workspace: string = DEFAULT_WORKSPACE,
): Promise<DocumentDetail> {
  return request<DocumentDetail>(
    `/api/v1/documents/${encodeURIComponent(id)}`,
    { method: 'GET' },
    workspace,
  );
}

/** POST /api/v1/documents/{id}/process -> {processing_run_id} */
export async function processDocument(
  id: string,
  workspace: string = DEFAULT_WORKSPACE,
): Promise<ProcessResponse> {
  return request<ProcessResponse>(
    `/api/v1/documents/${encodeURIComponent(id)}/process`,
    { method: 'POST' },
    workspace,
  );
}

/** GET /api/v1/runs/{id} */
export async function getRun(
  id: string,
  workspace: string = DEFAULT_WORKSPACE,
  signal?: AbortSignal,
): Promise<RunStatus> {
  return request<RunStatus>(
    `/api/v1/runs/${encodeURIComponent(id)}`,
    { method: 'GET' },
    workspace,
    signal,
  );
}

/** GET /api/v1/runs/{id}/result -> canonical JSON */
export async function getResult(
  id: string,
  workspace: string = DEFAULT_WORKSPACE,
  signal?: AbortSignal,
): Promise<CanonicalDocument> {
  return request<CanonicalDocument>(
    `/api/v1/runs/${encodeURIComponent(id)}/result`,
    { method: 'GET' },
    workspace,
    signal,
  );
}

/**
 * GET /api/v1/runs/{id}/pages/{n} -> single page payload ({page} envelope).
 * Returns the canonical page (elements, bboxes, rendered_image_key) so the
 * viewer can overlay boxes and optionally load the rendered page image.
 */
export async function getRunPage(
  id: string,
  pageNumber: number,
  workspace: string = DEFAULT_WORKSPACE,
  signal?: AbortSignal,
): Promise<RunPageResponse> {
  return request<RunPageResponse>(
    `/api/v1/runs/${encodeURIComponent(id)}/pages/${encodeURIComponent(
      String(pageNumber),
    )}`,
    { method: 'GET' },
    workspace,
    signal,
  );
}

/**
 * Build the export URL for a run (openapi format enum: md|markdown|json|txt).
 * The API resolves X-Workspace from the request header, so callers must send
 * the same `X-Workspace` header when fetching this URL.
 */
export function getExportUrl(id: string, format: ExportFormat = 'md'): string {
  return `${API_BASE}/api/v1/runs/${encodeURIComponent(id)}/export?format=${format}`;
}

/** POST /api/v1/runs/{id}/review -> {review_event_id} */
export async function saveReview(
  id: string,
  payload: ReviewRequest,
  workspace: string = DEFAULT_WORKSPACE,
): Promise<ReviewPayload> {
  return request<ReviewPayload>(
    `/api/v1/runs/${encodeURIComponent(id)}/review`,
    { method: 'POST', body: JSON.stringify(payload) },
    workspace,
  );
}

/**
 * Reserve a two-step upload session (§13.2).
 * POST /api/v1/documents/upload-session with {filename, content_type}.
 * Returns an UploadSession containing the upload_id, the relative upload_url
 * (PUT raw bytes there), the quarantine_key, an ISO expires_at, and max_bytes.
 */
export async function createUploadSession(
  filename: string,
  contentType: string,
  workspace: string = DEFAULT_WORKSPACE,
): Promise<UploadSession> {
  return request<UploadSession>(
    '/api/v1/documents/upload-session',
    {
      method: 'POST',
      body: JSON.stringify({ filename, content_type: contentType }),
    },
    workspace,
  );
}

/**
 * Send the raw bytes for a previously reserved upload session.
 * PUT /api/v1/uploads/{upload_id} with the file's raw body and the same
 * X-Workspace header used when creating the session.
 */
export async function putUpload(
  uploadId: string,
  blob: Blob,
  contentType: string,
  workspace: string = DEFAULT_WORKSPACE,
): Promise<PutUploadResponse> {
  const res = await fetch(`${API_BASE}/api/v1/uploads/${encodeURIComponent(uploadId)}`, {
    method: 'PUT',
    headers: {
      'X-Workspace': workspace,
      'Content-Type': contentType,
    },
    body: blob,
  });

  if (!res.ok) {
    throw await errorFromResponse(res);
  }

  return (await res.json()) as PutUploadResponse;
}

/**
 * Finalise the two-step upload: validate bytes, promote from quarantine,
 * create the document/run rows, and enqueue processing.
 * POST /api/v1/uploads/{upload_id}/complete -> UploadResponse.
 */
export async function completeUpload(
  uploadId: string,
  workspace: string = DEFAULT_WORKSPACE,
): Promise<UploadResponse> {
  return request<UploadResponse>(
    `/api/v1/uploads/${encodeURIComponent(uploadId)}/complete`,
    { method: 'POST' },
    workspace,
  );
}
