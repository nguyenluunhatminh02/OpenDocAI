// TypeScript types mirroring the OpenDocAI canonical schema and API responses.
// Field names use snake_case to match the backend API exactly.
//
// Canonical schema source: python/opendoc_ai/schemas/document.py (v1.0)
// API responses: python/opendoc_ai/api/app.py

// ---------------------------------------------------------------------------
// Canonical document schema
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

  // Table-specific fields (only set when type === "table").
  row_count: number | null;
  column_count: number | null;
  cells: TableCell[] | null;
  header_rows: number[] | null;
  structure_status: string | null; // "full" | "partial" | "none"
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
  started_at: string; // ISO 8601 datetime
  completed_at: string | null; // ISO 8601 datetime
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
  size_bytes: number | null;
  checksum: string | null;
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
// API response types (FastAPI service at /api/v1)
// ---------------------------------------------------------------------------

/** Item returned by GET /api/v1/documents */
export interface DocumentSummary {
  document_id: string;
  display_name: string;
  status: string;
  created_at: string; // ISO 8601 datetime
}

/** A single run entry nested under DocumentDetail.runs */
export interface RunSummary {
  processing_run_id: string;
  status: string;
}

/** Response from GET /api/v1/documents/{id} (openapi DocumentDetail) */
export interface DocumentDetail {
  document_id: string;
  display_name: string;
  mime_type: string;
  sha256: string;
  status: string;
  runs: RunSummary[];
}

/** Page-progress counters reported by GET /api/v1/runs/{id} */
export interface Progress {
  completed_pages: number;
  total_pages: number;
}

/** Response from GET /api/v1/runs/{id} (openapi RunStatus) */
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

/** Response from GET /api/v1/runs/{id}/pages/{n} */
export interface RunPageResponse {
  page: Page;
}

/** Export format accepted by GET /api/v1/runs/{id}/export */
export type ExportFormat = "md" | "markdown" | "json" | "txt";

/** Response from POST /api/v1/runs/{id}/review */
export interface ReviewPayload {
  review_event_id: string;
}

/** Response from POST /api/v1/documents */
export interface UploadResponse {
  processing_run_id: string;
  document_id: string;
  status: string;
  status_url: string;
}

/** Response from POST /api/v1/documents/{id}/process */
export interface ProcessResponse {
  processing_run_id: string;
}

/**
 * Response from POST /api/v1/documents/upload-session (§13.2 two-step upload).
 * `upload_url` is relative to API_BASE (e.g. "/api/v1/uploads/{upload_id}");
 * PUT the raw bytes there with the same X-Workspace, then POST
 * /api/v1/uploads/{upload_id}/complete.
 */
export interface UploadSession {
  upload_id: string;
  upload_url: string;
  quarantine_key: string;
  expires_at: string; // ISO 8601 datetime (UTC)
  max_bytes: number;
}

/** Response from PUT /api/v1/uploads/{upload_id} (raw bytes accepted). */
export interface PutUploadResponse {
  upload_id: string;
  size_bytes: number;
  sha256: string;
  status: string; // "uploaded"
}

/** Envelope returned by GET /api/v1/documents */
export interface DocumentListResponse {
  items: DocumentSummary[];
}
