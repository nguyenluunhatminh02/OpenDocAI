'use client';

import { useCallback, useEffect, useMemo, useState } from 'react';
import Link from 'next/link';
import { useParams } from 'next/navigation';
import JobStatus from '@/components/JobStatus';
import PageViewer from '@/components/PageViewer';
import TableReview, {
  type TableCellData,
  type TableElementData,
} from '@/components/TableReview';

const API_BASE = process.env.NEXT_PUBLIC_API_BASE ?? 'http://localhost:8000';
const POLL_INTERVAL_MS = 1500;

/** Statuses after which the backend will not report further progress. */
const TERMINAL_STATUSES = new Set([
  'succeeded',
  'completed',
  'done',
  'failed',
  'error',
  'cancelled',
  'canceled',
]);

const SUCCESS_STATUSES = new Set(['succeeded', 'completed', 'done']);

function isTerminal(status: string): boolean {
  return TERMINAL_STATUSES.has(status.toLowerCase());
}

function isSuccess(status: string): boolean {
  return SUCCESS_STATUSES.has(status.toLowerCase());
}

interface RunProgress {
  completed_pages: number;
  total_pages: number;
}

interface RunStatusResponse {
  processing_run_id: string;
  status: string;
  stage: string | null;
  progress: RunProgress | null;
  error_code: string | null;
}

interface ResultBBox {
  x0: number;
  y0: number;
  x1: number;
  y1: number;
  coordinate_space?: string;
  origin?: string;
}

interface ResultElement {
  id: string;
  type: string;
  text?: string;
  reading_order?: number;
  bbox?: ResultBBox | null;
  confidence?: number | { value?: number | null } | null;
  cells?: unknown;
}

interface ResultPage {
  page_number: number;
  width: number;
  height: number;
  elements?: ResultElement[] | null;
}

interface RunResult {
  schema_version: string;
  document?: { source_name?: string; page_count?: number } | null;
  processing?: { processing_run_id?: string; engine?: string } | null;
  pages?: ResultPage[] | null;
}

/** Shape expected by <PageViewer />. */
interface ViewerElement {
  id: string;
  type: string;
  text?: string;
  reading_order?: number;
  bbox?: ResultBBox;
  confidence?: number;
}

interface ViewerPage {
  page_number: number;
  width: number;
  height: number;
  elements: ViewerElement[];
}

interface TableEntry {
  key: string;
  pageNumber: number;
  element: TableElementData;
}

type ResultState = 'idle' | 'loading' | 'ready' | 'error';

function normalizeConfidence(value: unknown): number | undefined {
  if (typeof value === 'number' && Number.isFinite(value)) return value;
  if (value && typeof value === 'object' && 'value' in value) {
    const inner = (value as { value?: unknown }).value;
    if (typeof inner === 'number' && Number.isFinite(inner)) return inner;
  }
  return undefined;
}

function normalizeCells(value: unknown): TableCellData[] {
  if (!Array.isArray(value)) return [];
  const cells: TableCellData[] = [];
  for (const raw of value) {
    if (!raw || typeof raw !== 'object') continue;
    const cell = raw as Record<string, unknown>;
    const row =
      typeof cell.row === 'number' && Number.isFinite(cell.row) ? cell.row : 0;
    const column =
      typeof cell.column === 'number' && Number.isFinite(cell.column)
        ? cell.column
        : 0;
    const normalized: TableCellData = { row, column };
    if (typeof cell.id === 'string') normalized.id = cell.id;
    if (typeof cell.text === 'string') normalized.text = cell.text;
    if (typeof cell.row_span === 'number') normalized.row_span = cell.row_span;
    if (typeof cell.column_span === 'number') {
      normalized.column_span = cell.column_span;
    }
    if (typeof cell.is_header === 'boolean') {
      normalized.is_header = cell.is_header;
    }
    cells.push(normalized);
  }
  return cells;
}

/**
 * <PageViewer /> positions boxes as fractions of the page (0..1). Bboxes that
 * declare a point/pixel coordinate space are scaled down using the page size so
 * they land in the same space; anything else is passed through.
 */
function normalizeBBox(
  value: ResultBBox | null | undefined,
  width: number,
  height: number,
): ResultBBox | undefined {
  if (!value) return undefined;
  const { x0, y0, x1, y1 } = value;
  if (
    !Number.isFinite(x0) ||
    !Number.isFinite(y0) ||
    !Number.isFinite(x1) ||
    !Number.isFinite(y1)
  ) {
    return undefined;
  }

  const space = (value.coordinate_space ?? '').toLowerCase();
  const isFractional = space === '' || space.includes('normalized_0_1');
  if (!isFractional && width > 0 && height > 0) {
    const scaleX = 1 / width;
    const scaleY = 1 / height;
    return {
      x0: x0 * scaleX,
      y0: y0 * scaleY,
      x1: x1 * scaleX,
      y1: y1 * scaleY,
      coordinate_space: value.coordinate_space,
      origin: value.origin,
    };
  }

  return { ...value };
}

function toViewerPage(page: ResultPage): ViewerPage {
  const width = Number.isFinite(page.width) ? page.width : 0;
  const height = Number.isFinite(page.height) ? page.height : 0;
  const sourceElements = Array.isArray(page.elements) ? page.elements : [];

  const elements: ViewerElement[] = sourceElements.map((element) => {
    const viewerElement: ViewerElement = {
      id: element.id,
      type: element.type,
    };
    if (typeof element.text === 'string') viewerElement.text = element.text;
    if (typeof element.reading_order === 'number') {
      viewerElement.reading_order = element.reading_order;
    }
    const bbox = normalizeBBox(element.bbox, width, height);
    if (bbox) viewerElement.bbox = bbox;
    const confidence = normalizeConfidence(element.confidence);
    if (confidence !== undefined) viewerElement.confidence = confidence;
    return viewerElement;
  });

  return {
    page_number: page.page_number,
    width,
    height,
    elements,
  };
}

function tablesForPage(page: ResultPage): TableEntry[] {
  const sourceElements = Array.isArray(page.elements) ? page.elements : [];
  const entries: TableEntry[] = [];

  for (const element of sourceElements) {
    if (element.type.toLowerCase() !== 'table') continue;
    const cells = normalizeCells(element.cells);
    if (cells.length === 0) continue;

    const tableElement: TableElementData = {
      id: element.id,
      type: element.type,
      cells,
    };
    if (typeof element.text === 'string') tableElement.text = element.text;

    entries.push({
      key: `${page.page_number}-${element.id}`,
      pageNumber: page.page_number,
      element: tableElement,
    });
  }

  return entries;
}

export default function RunPage() {
  const params = useParams<{ id: string }>();
  const rawId = params?.id;
  const runId = Array.isArray(rawId) ? rawId[0] : (rawId ?? '');

  const [status, setStatus] = useState<RunStatusResponse | null>(null);
  const [statusLoading, setStatusLoading] = useState(true);
  const [statusError, setStatusError] = useState<string | null>(null);

  const [result, setResult] = useState<RunResult | null>(null);
  const [resultState, setResultState] = useState<ResultState>('idle');
  const [resultError, setResultError] = useState<string | null>(null);

  /** Incremented by the retry action to restart the status poll. */
  const [reloadToken, setReloadToken] = useState(0);

  const fetchResult = useCallback(
    async (signal?: AbortSignal) => {
      if (!runId) return;
      setResultState('loading');
      setResultError(null);

      try {
        const response = await fetch(
          `${API_BASE}/api/v1/runs/${encodeURIComponent(runId)}/result`,
          { signal, cache: 'no-store' },
        );

        if (!response.ok) {
          throw new Error(
            `Result request failed with status ${response.status}`,
          );
        }

        const data = (await response.json()) as RunResult;
        if (!data || !Array.isArray(data.pages)) {
          throw new Error('Malformed result payload: expected a pages array.');
        }

        if (signal?.aborted) return;
        setResult(data);
        setResultState('ready');
      } catch (cause) {
        if (signal?.aborted) return;
        setResult(null);
        setResultError(
          cause instanceof Error
            ? cause.message
            : 'Unable to load the run result.',
        );
        setResultState('error');
      }
    },
    [runId],
  );

  useEffect(() => {
    if (!runId) {
      setStatus(null);
      setStatusError('Missing run id.');
      setStatusLoading(false);
      return;
    }

    const controller = new AbortController();
    let timer: ReturnType<typeof setTimeout> | null = null;
    let stopped = false;

    setStatusLoading(true);

    const poll = async () => {
      try {
        const response = await fetch(
          `${API_BASE}/api/v1/runs/${encodeURIComponent(runId)}`,
          { signal: controller.signal, cache: 'no-store' },
        );

        if (!response.ok) {
          throw new Error(
            `Status request failed with status ${response.status}`,
          );
        }

        const data = (await response.json()) as RunStatusResponse;
        if (stopped || controller.signal.aborted) return;

        setStatus(data);
        setStatusError(null);
        setStatusLoading(false);

        if (isTerminal(data.status)) {
          stopped = true;
          if (isSuccess(data.status)) {
            void fetchResult(controller.signal);
          } else {
            setResult(null);
            setResultState('error');
            setResultError(
              data.error_code
                ? `Processing ended with status "${data.status}" (${data.error_code}).`
                : `Processing ended with status "${data.status}".`,
            );
          }
          return;
        }
      } catch (cause) {
        if (controller.signal.aborted || stopped) return;
        setStatusError(
          cause instanceof Error
            ? cause.message
            : 'Unable to reach the run status endpoint.',
        );
        setStatusLoading(false);
        // Keep polling: transient errors may resolve on the next tick.
      }

      if (stopped || controller.signal.aborted) return;
      timer = setTimeout(poll, POLL_INTERVAL_MS);
    };

    void poll();

    return () => {
      stopped = true;
      controller.abort();
      if (timer !== null) clearTimeout(timer);
    };
  }, [runId, fetchResult, reloadToken]);

  const viewerPages = useMemo(
    () => (Array.isArray(result?.pages) ? result!.pages!.map(toViewerPage) : []),
    [result],
  );

  const tables = useMemo(
    () =>
      Array.isArray(result?.pages)
        ? result!.pages!.flatMap(tablesForPage)
        : [],
    [result],
  );

  const exportUrl = `${API_BASE}/api/v1/runs/${encodeURIComponent(runId)}/export?format=md`;

  const terminal = status !== null && isTerminal(status.status);
  const succeeded = status !== null && isSuccess(status.status);
  const failed = terminal && !succeeded;
  const showResult = resultState === 'ready' && result !== null;

  const handleRetryStatus = useCallback(() => {
    setStatusError(null);
    setReloadToken((token) => token + 1);
  }, []);

  const handleRetryResult = useCallback(() => {
    void fetchResult();
  }, [fetchResult]);

  return (
    <main className="mx-auto w-full max-w-5xl px-4 py-8 sm:px-6 lg:px-8">
      <div className="mb-6 flex flex-wrap items-start justify-between gap-4">
        <div>
          <Link href="/" className="text-sm font-medium">
            &larr; Back to documents
          </Link>
          <h1 className="mt-2 text-2xl font-semibold tracking-tight">
            Processing run
          </h1>
          <p className="mt-1 break-all text-sm text-[hsl(var(--color-muted-foreground))]">
            Run ID: <span className="font-mono">{runId || 'unknown'}</span>
          </p>
        </div>

        {showResult ? (
          <a
            href={exportUrl}
            download={`run-${runId}.md`}
            target="_blank"
            rel="noopener noreferrer"
            className="inline-flex items-center rounded-md bg-[hsl(var(--color-primary))] px-4 py-2 text-sm font-medium text-[hsl(var(--color-primary-foreground))] transition-colors hover:bg-[hsl(var(--color-primary-hover))]"
          >
            Download Markdown
          </a>
        ) : null}
      </div>

      {!runId ? (
        <div
          role="alert"
          className="rounded-lg border border-[hsl(var(--color-danger))] bg-[hsl(var(--color-danger)/0.08)] p-4 text-sm"
        >
          This page needs a processing run id in the URL.
        </div>
      ) : null}

      {runId && statusError && !status ? (
        <div
          role="alert"
          className="mb-6 rounded-lg border border-[hsl(var(--color-danger))] bg-[hsl(var(--color-danger)/0.08)] p-4 text-sm"
        >
          <p className="font-medium text-[hsl(var(--color-danger))]">
            Could not load run status.
          </p>
          <p className="mt-1 text-[hsl(var(--color-muted-foreground))]">
            {statusError}
          </p>
          <button
            type="button"
            onClick={handleRetryStatus}
            className="mt-3 rounded-md border border-[hsl(var(--color-border-strong))] px-3 py-1.5 text-sm font-medium hover:bg-[hsl(var(--color-surface-muted))]"
          >
            Retry
          </button>
        </div>
      ) : null}

      {runId ? <JobStatus runId={runId} /> : null}

      {runId && statusError && status ? (
        <p className="mt-3 text-sm text-[hsl(var(--color-warning))]">
          {statusError} Retrying&hellip;
        </p>
      ) : null}

      {runId && statusLoading && !status ? (
        <p className="mt-6 text-sm text-[hsl(var(--color-muted-foreground))]">
          Loading run status&hellip;
        </p>
      ) : null}

      {failed ? (
        <section
          role="alert"
          className="mt-6 rounded-lg border border-[hsl(var(--color-danger))] bg-[hsl(var(--color-danger)/0.08)] p-4 text-sm"
        >
          <p className="font-medium text-[hsl(var(--color-danger))]">
            Processing did not complete successfully.
          </p>
          <p className="mt-1 text-[hsl(var(--color-muted-foreground))]">
            {resultError ?? 'No result is available for this run.'}
          </p>
        </section>
      ) : null}

      {resultState === 'loading' ? (
        <p
          aria-live="polite"
          className="mt-6 text-sm text-[hsl(var(--color-muted-foreground))]"
        >
          Loading extracted document&hellip;
        </p>
      ) : null}

      {resultState === 'error' && succeeded ? (
        <section
          role="alert"
          className="mt-6 rounded-lg border border-[hsl(var(--color-danger))] bg-[hsl(var(--color-danger)/0.08)] p-4 text-sm"
        >
          <p className="font-medium text-[hsl(var(--color-danger))]">
            Could not load the run result.
          </p>
          <p className="mt-1 text-[hsl(var(--color-muted-foreground))]">
            {resultError ?? 'Unknown error.'}
          </p>
          <button
            type="button"
            onClick={handleRetryResult}
            className="mt-3 rounded-md border border-[hsl(var(--color-border-strong))] px-3 py-1.5 text-sm font-medium hover:bg-[hsl(var(--color-surface-muted))]"
          >
            Retry
          </button>
        </section>
      ) : null}

      {showResult && result ? (
        <div className="mt-8 space-y-8">
          <section aria-labelledby="result-summary">
            <h2 id="result-summary" className="text-lg font-semibold">
              Result
            </h2>
            <dl className="mt-3 grid grid-cols-1 gap-3 text-sm sm:grid-cols-3">
              <div className="surface p-3">
                <dt className="text-[hsl(var(--color-muted-foreground))]">
                  Document
                </dt>
                <dd className="mt-1 font-medium break-all">
                  {result.document?.source_name ?? 'Unknown'}
                </dd>
              </div>
              <div className="surface p-3">
                <dt className="text-[hsl(var(--color-muted-foreground))]">
                  Pages
                </dt>
                <dd className="mt-1 font-medium">{viewerPages.length}</dd>
              </div>
              <div className="surface p-3">
                <dt className="text-[hsl(var(--color-muted-foreground))]">
                  Schema version
                </dt>
                <dd className="mt-1 font-mono font-medium">
                  {result.schema_version ?? 'unknown'}
                </dd>
              </div>
            </dl>
          </section>

          <section aria-labelledby="result-pages">
            <h2 id="result-pages" className="text-lg font-semibold">
              Pages
            </h2>
            {viewerPages.length === 0 ? (
              <p className="mt-3 text-sm text-[hsl(var(--color-muted-foreground))]">
                No pages were returned for this run.
              </p>
            ) : (
              <div className="mt-4 space-y-10">
                {viewerPages.map((page) => (
                  <PageViewer key={page.page_number} page={page} />
                ))}
              </div>
            )}
          </section>

          {tables.length > 0 ? (
            <section aria-labelledby="result-tables">
              <h2 id="result-tables" className="text-lg font-semibold">
                Tables
              </h2>
              <div className="mt-4 space-y-8">
                {tables.map((entry) => (
                  <div key={entry.key}>
                    <h3 className="mb-2 text-sm font-medium text-[hsl(var(--color-muted-foreground))]">
                      Table {entry.element.id} &middot; page {entry.pageNumber}
                    </h3>
                    <TableReview element={entry.element} runId={runId} />
                  </div>
                ))}
              </div>
            </section>
          ) : null}
        </div>
      ) : null}
    </main>
  );
}
