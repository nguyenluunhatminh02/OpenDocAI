'use client';

import { useCallback, useEffect, useMemo, useState } from 'react';
import Link from 'next/link';
import { useParams } from 'next/navigation';
import JobStatus from '@/components/JobStatus';
import PageViewer from '@/components/PageViewer';
import ElementInspector from '@/components/ElementInspector';
import ExportButtons from '@/components/ExportButtons';
import WarningsPanel from '@/components/WarningsPanel';
import TableReview, {
  type TableCellData,
  type TableElementData,
} from '@/components/TableReview';
import type {
  CanonicalDocument,
  Element,
  Page,
  Warning,
} from '@/lib/types';
import { API_BASE } from '@/lib/api';

const POLL_INTERVAL_MS = 1500;

const TERMINAL_STATUSES = new Set([
  'succeeded',
  'review_required',
  'completed',
  'done',
  'failed',
  'error',
  'cancelled',
  'canceled',
]);

const SUCCESS_STATUSES = new Set(['succeeded', 'review_required', 'completed', 'done']);

function isTerminal(status: string): boolean {
  return TERMINAL_STATUSES.has(status.toLowerCase());
}

function isSuccess(status: string): boolean {
  return SUCCESS_STATUSES.has(status.toLowerCase());
}

interface RunStatusResponse {
  processing_run_id: string;
  status: string;
  stage: string | null;
  progress: { completed_pages: number; total_pages: number } | null;
  error_code: string | null;
  error_message: string | null;
}

interface PageFetchState {
  page: Page | null;
  loading: boolean;
  error: string | null;
}

type ResultState = 'idle' | 'loading' | 'ready' | 'error';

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

function tablesForPage(page: Page): { key: string; element: TableElementData }[] {
  const entries: { key: string; element: TableElementData }[] = [];
  for (const el of page.elements) {
    if (el.type !== 'table') continue;
    const cells = normalizeCells(el.cells);
    if (cells.length === 0) continue;
    const tableElement: TableElementData = {
      id: el.id,
      type: el.type,
      cells,
    };
    if (el.text) tableElement.text = el.text;
    entries.push({ key: `${page.page_number}-${el.id}`, element: tableElement });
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

  const [result, setResult] = useState<CanonicalDocument | null>(null);
  const [resultState, setResultState] = useState<ResultState>('idle');
  const [resultError, setResultError] = useState<string | null>(null);

  const [reloadToken, setReloadToken] = useState(0);

  const [selectedPageNum, setSelectedPageNum] = useState(1);
  const [pageFetch, setPageFetch] = useState<PageFetchState>({
    page: null,
    loading: false,
    error: null,
  });

  const [selectedElement, setSelectedElement] = useState<Element | null>(null);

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
          throw new Error(`Result request failed with status ${response.status}`);
        }
        const data = (await response.json()) as CanonicalDocument;
        if (!data || !Array.isArray(data.pages)) {
          throw new Error('Malformed result payload: expected a pages array.');
        }
        if (signal?.aborted) return;
        setResult(data);
        setResultState('ready');
        if (data.pages.length > 0) {
          setSelectedPageNum(data.pages[0].page_number);
        }
      } catch (cause) {
        if (signal?.aborted) return;
        setResult(null);
        setResultError(
          cause instanceof Error ? cause.message : 'Unable to load the run result.',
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
          throw new Error(`Status request failed with status ${response.status}`);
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

  const fetchPage = useCallback(
    async (pageNum: number, signal?: AbortSignal) => {
      if (!runId) return;
      setPageFetch({ page: null, loading: true, error: null });
      try {
        const response = await fetch(
          `${API_BASE}/api/v1/runs/${encodeURIComponent(runId)}/pages/${pageNum}`,
          {
            signal,
            cache: 'no-store',
            headers: { 'X-Workspace': 'default' },
          },
        );
        if (!response.ok) {
          throw new Error(`Page request failed with status ${response.status}`);
        }
        const data = (await response.json()) as { page: Page };
        if (signal?.aborted) return;
        setPageFetch({ page: data.page, loading: false, error: null });
      } catch (cause) {
        if (signal?.aborted) return;
        setPageFetch({
          page: null,
          loading: false,
          error:
            cause instanceof Error ? cause.message : 'Unable to load page.',
        });
      }
    },
    [runId],
  );

  useEffect(() => {
    if (!runId || resultState !== 'ready') return;
    const controller = new AbortController();
    void fetchPage(selectedPageNum, controller.signal);
    setSelectedElement(null);
    return () => controller.abort();
  }, [runId, resultState, selectedPageNum, fetchPage]);

  const pageCount = result?.pages?.length ?? 0;
  const warnings: Warning[] = result?.warnings ?? [];
  const qualityStatus = status?.status ?? '';

  const currentPageTables = useMemo(() => {
    if (!pageFetch.page) return [];
    return tablesForPage(pageFetch.page);
  }, [pageFetch.page]);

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

  const handleSelectElement = useCallback((element: Element | null) => {
    setSelectedElement(element);
  }, []);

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

        {showResult && <ExportButtons runId={runId} />}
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
                <dd className="mt-1 break-all font-medium">
                  {result.document?.source_name ?? 'Unknown'}
                </dd>
              </div>
              <div className="surface p-3">
                <dt className="text-[hsl(var(--color-muted-foreground))]">
                  Pages
                </dt>
                <dd className="mt-1 font-medium">{pageCount}</dd>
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

          <WarningsPanel warnings={warnings} qualityStatus={qualityStatus} />

          <section aria-labelledby="result-pages">
            <div className="flex items-center justify-between">
              <h2 id="result-pages" className="text-lg font-semibold">
                Pages
              </h2>
              {pageCount > 1 && (
                <div className="flex items-center gap-2">
                  <button
                    type="button"
                    disabled={selectedPageNum <= 1}
                    onClick={() => setSelectedPageNum((p) => Math.max(1, p - 1))}
                    className="rounded border border-[hsl(var(--color-border))] px-2 py-1 text-xs font-medium hover:bg-[hsl(var(--color-surface-muted))] disabled:opacity-40"
                  >
                    &larr; Prev
                  </button>
                  <span className="text-xs text-[hsl(var(--color-muted-foreground))]">
                    Page {selectedPageNum} / {pageCount}
                  </span>
                  <button
                    type="button"
                    disabled={selectedPageNum >= pageCount}
                    onClick={() =>
                      setSelectedPageNum((p) => Math.min(pageCount, p + 1))
                    }
                    className="rounded border border-[hsl(var(--color-border))] px-2 py-1 text-xs font-medium hover:bg-[hsl(var(--color-surface-muted))] disabled:opacity-40"
                  >
                    Next &rarr;
                  </button>
                </div>
              )}
            </div>

            {pageFetch.loading ? (
              <p className="mt-4 text-sm text-[hsl(var(--color-muted-foreground))]">
                Loading page&hellip;
              </p>
            ) : pageFetch.error ? (
              <p className="mt-4 text-sm text-[hsl(var(--color-danger))]">
                {pageFetch.error}
              </p>
            ) : pageFetch.page ? (
              <div className="mt-4 grid gap-6 lg:grid-cols-[1fr_320px]">
                <PageViewer
                  page={pageFetch.page}
                  imageUrl={
                    pageFetch.page.rendered_image_key
                      ? `${API_BASE}/api/v1/runs/${encodeURIComponent(runId)}/pages/${selectedPageNum}/image`
                      : null
                  }
                  selectedElementId={selectedElement?.id ?? null}
                  onSelectElement={handleSelectElement}
                />
                <div className="space-y-4">
                  {selectedElement ? (
                    <ElementInspector
                      element={selectedElement}
                      runId={runId}
                      onClose={() => setSelectedElement(null)}
                    />
                  ) : (
                    <div className="surface p-4 text-sm text-[hsl(var(--color-muted-foreground))]">
                      Click an element on the page to inspect its text, type,
                      confidence, and provenance.
                    </div>
                  )}
                </div>
              </div>
            ) : (
              <p className="mt-4 text-sm text-[hsl(var(--color-muted-foreground))]">
                No pages were returned for this run.
              </p>
            )}
          </section>

          {currentPageTables.length > 0 ? (
            <section aria-labelledby="result-tables">
              <h2 id="result-tables" className="text-lg font-semibold">
                Tables
              </h2>
              <div className="mt-4 space-y-8">
                {currentPageTables.map((entry) => (
                  <div key={entry.key}>
                    <h3 className="mb-2 text-sm font-medium text-[hsl(var(--color-muted-foreground))]">
                      Table {entry.element.id} &middot; page {selectedPageNum}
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
