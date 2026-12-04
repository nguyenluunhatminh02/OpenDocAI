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
  ReviewPayload,
  RunPageResponse,
  RunStatus,
  UploadResponse,
} from './types';

export const API_BASE =
  process.env.NEXT_PUBLIC_API_BASE || 'http://localhost:8000';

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
