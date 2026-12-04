/**
 * @opendoc/api-client — framework-agnostic TypeScript client for the
 * OpenDoc AI control-plane API.
 *
 * No React, no DOM globals required beyond the standard `fetch` / `FormData`
 * (available in browsers, Node >= 18, Deno, Bun and workers). Field names stay
 * snake_case to mirror the FastAPI responses byte-for-byte.
 *
 * Contract sources:
 *   - python/opendoc_ai/api/app.py
 *   - python/opendoc_ai/schemas/document.py (v1.0)
 *   - packages/contracts/openapi.yaml
 *   - apps/web/lib/types.ts
 */

// ---------------------------------------------------------------------------
// Canonical document types (schema v1.0)
// ---------------------------------------------------------------------------

export type ElementType =
  | "title"
  | "section_heading"
  | "paragraph"
  | "list"
  | "list_item"
  | "table"
  | "table_row"
  | "table_cell"
  | "figure"
  | "image"
  | "caption"
  | "formula"
  | "header"
  | "footer"
  | "footnote"
  | "page_number"
  | "key_value"
  | "unknown";

export type CoordinateSpace = "normalized_0_1" | "page_points_top_left";
export type Origin = "top_left";

export interface BBox {
  x0: number;
  y0: number;
  x1: number;
  y1: number;
  coordinate_space: CoordinateSpace;
  origin: Origin;
}

export interface Confidence {
  value: number | null;
  kind: string;
  calibrated: boolean;
}

export interface Provenance {
  engine: string;
  model: string | null;
  page_number: number;
  source_region_id: string | null;
}

export interface TableCell {
  row: number;
  column: number;
  row_span: number;
  column_span: number;
  text: string;
  bbox: BBox | null;
}

export interface Element {
  id: string;
  type: ElementType;
  text: string;
  reading_order: number;
  bbox: BBox;
  confidence: Confidence | null;
  provenance: Provenance;
  parent_id: string | null;
  children: string[];
  attributes: Record<string, unknown>;
  row_count: number | null;
  column_count: number | null;
  cells: TableCell[] | null;
  header_rows: number[] | null;
  structure_status: string | null;
  html_artifact: string | null;
}

export interface Page {
  page_number: number;
  width: number;
  height: number;
  bbox_reference: string;
  coordinate_space: CoordinateSpace;
  rendered_image_key: string | null;
  render_dpi: number | null;
  applied_rotation_deg: number;
  deskew_angle_deg: number;
  elements: Element[];
}

export interface DocumentMeta {
  id: string;
  source_name: string;
  mime_type: string;
  sha256: string;
  page_count: number;
  languages: string[];
}

export interface Processing {
  processing_run_id: string;
  engine: string;
  engine_version: string;
  pipeline_profile: string;
  model_versions: Record<string, string>;
  started_at: string;
  completed_at: string | null;
}

export interface Warning {
  code: string;
  message: string;
  page_number: number | null;
}

export interface Artifact {
  artifact_type: string;
  object_key: string;
  mime_type: string;
  size_bytes?: number | null;
  checksum?: string | null;
}

export interface CanonicalDocument {
  schema_version: string;
  document: DocumentMeta;
  processing: Processing;
  pages: Page[];
  warnings: Warning[];
  artifacts: Artifact[];
}

// ---------------------------------------------------------------------------
// API request/response types
// ---------------------------------------------------------------------------

export interface DocumentSummary {
  document_id: string;
  display_name: string;
  status: string;
  created_at: string;
}

export interface RunSummary {
  processing_run_id: string;
  status: string;
}

export interface DocumentDetail {
  document_id: string;
  display_name: string;
  mime_type: string;
  sha256: string;
  status: string;
  runs: RunSummary[];
}

export interface Progress {
  completed_pages: number;
  total_pages: number;
}

export interface RunStatus {
  processing_run_id: string;
  status: string;
  stage: string | null;
  progress: Progress;
  attempt: number;
  error_code: string | null;
  error_message: string | null;
  updated_at: string;
}

export interface UploadResponse {
  processing_run_id: string;
  document_id: string;
  status: string;
  status_url: string;
}

export interface ProcessResponse {
  processing_run_id: string;
  status: string;
  status_url: string;
}

export interface DocumentListResponse {
  items: DocumentSummary[];
  limit: number;
  offset: number;
}

export interface ArtifactListResponse {
  items: Artifact[];
}

export interface ReviewRequest {
  element_id: string | null;
  before: Record<string, unknown>;
  after: Record<string, unknown>;
}

export interface ReviewPayload {
  review_event_id: string;
}

export type ExportFormat = "md" | "markdown" | "json" | "txt";

export interface ExportResult {
  data: string;
  contentType: string;
  status: number;
}

export interface ListDocumentsParams {
  limit?: number;
  offset?: number;
}

// ---------------------------------------------------------------------------
// Errors
// ---------------------------------------------------------------------------

/** Structured upload-validation error: `{code, message, request_id, details}`. */
export interface ErrorEnvelope {
  code: string;
  message: string;
  request_id: string;
  details: Record<string, unknown>;
}

/**
 * Raised for any non-2xx response. `detail` carries the FastAPI `{detail}`
 * string when present, or `message` from the structured ErrorEnvelope.
 */
export class OpenDocApiError extends Error {
  readonly status: number;
  readonly code: string | null;
  readonly detail: string | null;
  readonly requestId: string | null;
  readonly details: Record<string, unknown> | null;
  readonly body: unknown;

  constructor(
    message: string,
    options: {
      status: number;
      code?: string | null;
      detail?: string | null;
      requestId?: string | null;
      details?: Record<string, unknown> | null;
      body?: unknown;
    },
  ) {
    super(message);
    this.name = "OpenDocApiError";
    this.status = options.status;
    this.code = options.code ?? null;
    this.detail = options.detail ?? null;
    this.requestId = options.requestId ?? null;
    this.details = options.details ?? null;
    this.body = options.body ?? null;
    Object.setPrototypeOf(this, OpenDocApiError.prototype);
  }
}

// ---------------------------------------------------------------------------
// Client configuration
// ---------------------------------------------------------------------------

export interface OpenDocClientOptions {
  /** Base URL of the API, e.g. `http://localhost:8000`. Trailing slash ok. */
  baseUrl: string;
  /** Workspace sent via `X-Workspace`. Defaults to `"default"`. */
  workspace?: string;
  /** Optional bearer-style API key sent as `Authorization: Bearer <key>`. */
  apiKey?: string;
  /** Optional custom fetch implementation (tests, proxies, SSR). */
  fetch?: typeof fetch;
}

interface RequestOptions {
  method?: string;
  body?: BodyInit | null;
  headers?: Record<string, string>;
  query?: Record<string, string | number | boolean | undefined>;
  signal?: AbortSignal;
  /** Expected response mode. Defaults to JSON. */
  responseType?: "json" | "text" | "raw";
}

/** Anything acceptable as an upload payload. */
export type UploadInput = Blob | File | Uint8Array | ArrayBuffer;

// ---------------------------------------------------------------------------
// Client
// ---------------------------------------------------------------------------

export class OpenDocClient {
  readonly baseUrl: string;
  readonly workspace: string;
  readonly apiKey: string | undefined;

  private readonly fetchImpl: typeof fetch;

  constructor(options: OpenDocClientOptions) {
    if (!options || typeof options.baseUrl !== "string" || !options.baseUrl) {
      throw new Error("OpenDocClient requires a non-empty `baseUrl`.");
    }
    this.baseUrl = options.baseUrl.replace(/\/+$/, "");
    this.workspace = options.workspace || "default";
    this.apiKey = options.apiKey;
    const impl = options.fetch ?? globalThis.fetch;
    if (typeof impl !== "function") {
      throw new Error(
        "No fetch implementation available; pass `fetch` in OpenDocClient options.",
      );
    }
    // Preserve the global receiver when using the ambient fetch.
    this.fetchImpl = impl === globalThis.fetch ? impl.bind(globalThis) : impl;
  }

  // -- low-level helpers ----------------------------------------------------

  private buildUrl(
    path: string,
    query?: Record<string, string | number | boolean | undefined>,
  ): string {
    const url = new URL(
      path.startsWith("/") ? path : `/${path}`,
      `${this.baseUrl}/`,
    );
    if (query) {
      for (const [key, value] of Object.entries(query)) {
        if (value !== undefined && value !== null) {
          url.searchParams.set(key, String(value));
        }
      }
    }
    return url.toString();
  }

  private defaultHeaders(extra?: Record<string, string>): Record<string, string> {
    const headers: Record<string, string> = {
      Accept: "application/json",
      "X-Workspace": this.workspace,
    };
    if (this.apiKey) headers.Authorization = `Bearer ${this.apiKey}`;
    return { ...headers, ...(extra ?? {}) };
  }

  private async parseError(response: Response): Promise<OpenDocApiError> {
    const status = response.status;
    let body: unknown = null;
    try {
      const text = await response.text();
      body = text ? JSON.parse(text) : null;
    } catch {
      body = null;
    }
    const obj = (body ?? {}) as Record<string, unknown>;
    const code =
      typeof obj.code === "string" ? obj.code : null;
    const detail = typeof obj.detail === "string" ? obj.detail : null;
    const message =
      (typeof obj.message === "string" && obj.message) ||
      detail ||
      `Request failed with status ${status}`;
    const requestId =
      typeof obj.request_id === "string" ? obj.request_id : null;
    const details =
      obj.details && typeof obj.details === "object"
        ? (obj.details as Record<string, unknown>)
        : null;
    return new OpenDocApiError(message, {
      status,
      code,
      detail,
      requestId,
      details,
      body,
    });
  }

  private async request<T>(
    path: string,
    options: RequestOptions = {},
  ): Promise<T> {
    const { method = "GET", body, headers, query, signal, responseType = "json" } =
      options;

    const response = await this.fetchImpl(this.buildUrl(path, query), {
      method,
      body,
      headers: this.defaultHeaders(headers),
      signal,
      cache: "no-store",
    });

    if (!response.ok) throw await this.parseError(response);

    if (responseType === "raw") return response as unknown as T;
    const text = await response.text();
    if (responseType === "text") return text as unknown as T;
    if (!text) return undefined as unknown as T;
    return JSON.parse(text) as T;
  }

  // -- health ---------------------------------------------------------------

  /** GET /healthz */
  async healthz(signal?: AbortSignal): Promise<{ status: string }> {
    return this.request<{ status: string }>("/healthz", { signal });
  }

  // -- documents ------------------------------------------------------------

  /**
   * POST /api/v1/documents — upload a document and enqueue processing.
   * Returns HTTP 202 body with the run id used for polling.
   */
  async uploadDocument(
    file: UploadInput,
    options: { filename?: string; type?: string; signal?: AbortSignal } = {},
  ): Promise<UploadResponse> {
    const form = new FormData();
    const filename =
      options.filename ||
      (typeof File !== "undefined" && file instanceof File ? file.name : "upload");
    const type =
      options.type ||
      (typeof Blob !== "undefined" && file instanceof Blob ? file.type : "");

    if (file instanceof Uint8Array || file instanceof ArrayBuffer) {
      const bytes = file instanceof Uint8Array ? file : new Uint8Array(file);
      form.append("file", new Blob([bytes], { type: type || "application/pdf" }), filename);
    } else {
      form.append("file", file as Blob, filename);
    }

    // Do NOT set Content-Type: the runtime adds the multipart boundary.
    return this.request<UploadResponse>("/api/v1/documents", {
      method: "POST",
      body: form,
      signal: options.signal,
    });
  }

  /** GET /api/v1/documents */
  async listDocuments(
    params: ListDocumentsParams = {},
    signal?: AbortSignal,
  ): Promise<DocumentListResponse> {
    return this.request<DocumentListResponse>("/api/v1/documents", {
      query: { limit: params.limit, offset: params.offset },
      signal,
    });
  }

  /** GET /api/v1/documents/{document_id} */
  async getDocument(
    documentId: string,
    signal?: AbortSignal,
  ): Promise<DocumentDetail> {
    return this.request<DocumentDetail>(
      `/api/v1/documents/${encodeURIComponent(documentId)}`,
      { signal },
    );
  }

  /** POST /api/v1/documents/{document_id}/process */
  async processDocument(
    documentId: string,
    signal?: AbortSignal,
  ): Promise<ProcessResponse> {
    return this.request<ProcessResponse>(
      `/api/v1/documents/${encodeURIComponent(documentId)}/process`,
      { method: "POST", signal },
    );
  }

  // -- runs -----------------------------------------------------------------

  /** GET /api/v1/runs/{run_id} */
  async getRunStatus(runId: string, signal?: AbortSignal): Promise<RunStatus> {
    return this.request<RunStatus>(
      `/api/v1/runs/${encodeURIComponent(runId)}`,
      { signal },
    );
  }

  /** GET /api/v1/runs/{run_id}/result */
  async getRunResult(
    runId: string,
    signal?: AbortSignal,
  ): Promise<CanonicalDocument> {
    return this.request<CanonicalDocument>(
      `/api/v1/runs/${encodeURIComponent(runId)}/result`,
      { signal },
    );
  }

  /**
   * GET /api/v1/runs/{run_id}/export
   * Returns raw text plus its content type (markdown, JSON text or plain text).
   */
  async exportRun(
    runId: string,
    format: ExportFormat = "md",
    signal?: AbortSignal,
  ): Promise<ExportResult> {
    const response = await this.request<Response>(
      `/api/v1/runs/${encodeURIComponent(runId)}/export`,
      { query: { format }, responseType: "raw", signal },
    );
    return {
      data: await response.text(),
      contentType: response.headers.get("content-type") || "",
      status: response.status,
    };
  }

  /** GET /api/v1/runs/{run_id}/artifacts */
  async listRunArtifacts(
    runId: string,
    signal?: AbortSignal,
  ): Promise<ArtifactListResponse> {
    return this.request<ArtifactListResponse>(
      `/api/v1/runs/${encodeURIComponent(runId)}/artifacts`,
      { signal },
    );
  }

  /** POST /api/v1/runs/{run_id}/review */
  async saveReview(
    runId: string,
    review: ReviewRequest,
    signal?: AbortSignal,
  ): Promise<ReviewPayload> {
    return this.request<ReviewPayload>(
      `/api/v1/runs/${encodeURIComponent(runId)}/review`,
      {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(review),
        signal,
      },
    );
  }

  // -- polling helper -------------------------------------------------------

  /**
   * Poll `getRunStatus` until the run reaches a terminal state
   * (`succeeded`, `failed`, `cancelled`) or the timeout elapses.
   */
  async waitForRun(
    runId: string,
    options: {
      intervalMs?: number;
      timeoutMs?: number;
      signal?: AbortSignal;
      onStatus?: (status: RunStatus) => void;
    } = {},
  ): Promise<RunStatus> {
    const intervalMs = options.intervalMs ?? 1500;
    const timeoutMs = options.timeoutMs ?? 5 * 60 * 1000;
    const terminal = new Set(["succeeded", "failed", "cancelled"]);
    const started = Date.now();

    for (;;) {
      if (options.signal?.aborted) {
        throw new DOMException("Aborted", "AbortError");
      }
      const status = await this.getRunStatus(runId, options.signal);
      options.onStatus?.(status);
      if (terminal.has(status.status)) return status;
      if (Date.now() - started >= timeoutMs) {
        throw new Error(`Timed out waiting for run ${runId}`);
      }
      await new Promise<void>((resolve, reject) => {
        const timer = setTimeout(resolve, intervalMs);
        if (options.signal) {
          options.signal.addEventListener(
            "abort",
            () => {
              clearTimeout(timer);
              reject(new DOMException("Aborted", "AbortError"));
            },
            { once: true },
          );
        }
      });
    }
  }
}

export default OpenDocClient;
