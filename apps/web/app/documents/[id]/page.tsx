import Link from 'next/link';
import { notFound, redirect } from 'next/navigation';
import {
  ApiError,
  getDocument,
  processDocument,
} from '@/lib/api';
import type { DocumentDetail, RunSummary } from '@/lib/types';

// The document detail is always fetched fresh from the API, so render it
// dynamically instead of trying to cache it at build time.
export const dynamic = 'force-dynamic';

interface DocumentPageProps {
  params: { id: string };
  searchParams: { error?: string | string[] };
}

type LoadResult =
  | { ok: true; document: DocumentDetail }
  | { ok: false; status: number; message: string };

/**
 * Load the document, letting a 404 fall through to the segment's not-found
 * boundary while surfacing other failures as an inline error card.
 */
async function loadDocument(id: string): Promise<LoadResult> {
  try {
    const document = await getDocument(id);
    return { ok: true, document };
  } catch (error) {
    if (error instanceof ApiError) {
      if (error.status === 404) notFound();
      return { ok: false, status: error.status, message: error.message };
    }
    return {
      ok: false,
      status: 0,
      message:
        error instanceof Error
          ? error.message
          : 'Could not reach the documents API.',
    };
  }
}

/**
 * Server Action bound to the "process" form. Starts a new processing run and
 * navigates straight to the run status page; failures bounce back here with an
 * error flag so the page can explain what happened.
 */
async function startProcessing(formData: FormData): Promise<void> {
  'use server';

  const documentId = String(formData.get('documentId') ?? '').trim();
  if (!documentId) {
    redirect('/');
  }

  try {
    const started = await processDocument(documentId);
    redirect(`/runs/${encodeURIComponent(started.processing_run_id)}`);
  } catch (error) {
    // `redirect` throws a control-flow error that must not be swallowed.
    if (isRedirectError(error)) throw error;
    redirect(`/documents/${encodeURIComponent(documentId)}?error=process`);
  }
}

/** Next.js signals `redirect()` by throwing an object with a digest. */
function isRedirectError(error: unknown): boolean {
  return (
    typeof error === 'object' &&
    error !== null &&
    'digest' in error &&
    typeof (error as { digest?: unknown }).digest === 'string' &&
    (error as { digest: string }).digest.startsWith('NEXT_REDIRECT')
  );
}

const STATUS_LABELS: Record<string, string> = {
  processed: 'Processed',
  processing: 'Processing',
  queued: 'Queued',
  running: 'Running',
  uploaded: 'Uploaded',
  succeeded: 'Succeeded',
  review_required: 'Review required',
  completed: 'Completed',
  failed: 'Failed',
  error: 'Error',
  cancelled: 'Cancelled',
};

function statusLabel(status: string): string {
  return STATUS_LABELS[status.toLowerCase()] ?? status;
}

function statusTone(status: string): string {
  switch (status.toLowerCase()) {
    case 'processed':
    case 'succeeded':
    case 'completed':
      return 'bg-[hsl(var(--color-success)/0.12)] text-[hsl(var(--color-success))]';
    case 'review_required':
      return 'bg-[hsl(var(--color-warning)/0.15)] text-[hsl(var(--color-warning))]';
    case 'processing':
    case 'running':
    case 'queued':
      return 'bg-[hsl(var(--color-warning)/0.15)] text-[hsl(var(--color-warning))]';
    case 'failed':
    case 'error':
    case 'cancelled':
      return 'bg-[hsl(var(--color-danger)/0.12)] text-[hsl(var(--color-danger))]';
    default:
      return 'bg-[hsl(var(--color-surface-muted))] text-[hsl(var(--color-muted-foreground))]';
  }
}

function RunRow({ run }: { run: RunSummary }) {
  return (
    <li>
      <Link
        href={`/runs/${encodeURIComponent(run.processing_run_id)}`}
        className="surface group flex flex-wrap items-center justify-between gap-3 p-4 transition hover:border-[hsl(var(--color-border-strong))] hover:shadow-[var(--shadow-md)]"
      >
        <div className="min-w-0 flex-1">
          <p className="truncate font-mono text-sm font-medium text-[hsl(var(--color-foreground))] group-hover:text-[hsl(var(--color-primary))]">
            {run.processing_run_id}
          </p>
          <p className="mt-1 text-xs text-[hsl(var(--color-muted-foreground))]">
            Open run status, page viewer and result
          </p>
        </div>
        <span
          className={`shrink-0 rounded-full px-2.5 py-0.5 text-xs font-medium ${statusTone(
            run.status,
          )}`}
        >
          {statusLabel(run.status)}
        </span>
      </Link>
    </li>
  );
}

export default async function DocumentPage({
  params,
  searchParams,
}: DocumentPageProps) {
  const documentId = params.id;
  const load = await loadDocument(documentId);
  const processFailed = searchParams.error === 'process';

  if (!load.ok) {
    return (
      <main className="mx-auto w-full max-w-5xl px-4 py-8 sm:px-6 lg:px-8">
        <Link href="/" className="text-sm font-medium">
          &larr; Back to documents
        </Link>
        <div
          role="alert"
          className="mt-6 rounded-lg border border-[hsl(var(--color-danger))] bg-[hsl(var(--color-danger)/0.08)] p-4 text-sm"
        >
          <p className="font-medium text-[hsl(var(--color-danger))]">
            Could not load this document.
          </p>
          <p className="mt-1 text-[hsl(var(--color-muted-foreground))]">
            {load.message}
          </p>
          <p className="mt-2 text-xs text-[hsl(var(--color-muted-foreground))]">
            Document ID: <span className="font-mono">{documentId}</span>
            {load.status > 0 ? ` (HTTP ${load.status})` : null}
          </p>
        </div>
      </main>
    );
  }

  const document = load.document;
  const runs = Array.isArray(document.runs) ? document.runs : [];

  return (
    <main className="mx-auto w-full max-w-5xl px-4 py-8 sm:px-6 lg:px-8">
      <Link href="/" className="text-sm font-medium">
        &larr; Back to documents
      </Link>

      <header className="mt-3 flex flex-wrap items-start justify-between gap-4">
        <div className="min-w-0">
          <h1 className="break-words text-2xl font-semibold tracking-tight sm:text-3xl">
            {document.display_name || document.document_id}
          </h1>
          <p className="mt-1 break-all text-sm text-[hsl(var(--color-muted-foreground))]">
            Document ID:{' '}
            <span className="font-mono">{document.document_id}</span>
          </p>
          <dl className="mt-2 flex flex-wrap gap-x-6 gap-y-1 text-xs text-[hsl(var(--color-muted-foreground))]">
            <div>
              <dt className="inline font-medium">MIME:</dt>{' '}
              <dd className="inline">{document.mime_type || '—'}</dd>
            </div>
            <div>
              <dt className="inline font-medium">SHA-256:</dt>{' '}
              <dd className="inline font-mono">
                {document.sha256
                  ? `${document.sha256.slice(0, 16)}…`
                  : '—'}
              </dd>
            </div>
          </dl>
          <span
            className={`mt-3 inline-flex rounded-full px-2.5 py-0.5 text-xs font-medium ${statusTone(
              document.status,
            )}`}
          >
            {statusLabel(document.status)}
          </span>
        </div>

        <form action={startProcessing}>
          <input type="hidden" name="documentId" value={document.document_id} />
          <button
            type="submit"
            className="inline-flex items-center rounded-md bg-[hsl(var(--color-primary))] px-4 py-2 text-sm font-medium text-[hsl(var(--color-primary-foreground))] transition-colors hover:bg-[hsl(var(--color-primary-hover))]"
          >
            Process document
          </button>
        </form>
      </header>

      {processFailed ? (
        <div
          role="alert"
          className="mt-6 rounded-lg border border-[hsl(var(--color-danger))] bg-[hsl(var(--color-danger)/0.08)] p-4 text-sm"
        >
          <p className="font-medium text-[hsl(var(--color-danger))]">
            Could not start processing.
          </p>
          <p className="mt-1 text-[hsl(var(--color-muted-foreground))]">
            The request to start a processing run failed. Check the API and try
            again.
          </p>
        </div>
      ) : null}

      <section aria-labelledby="runs-heading" className="mt-8">
        <div className="mb-3 flex items-baseline justify-between gap-3">
          <h2 id="runs-heading" className="text-lg font-semibold tracking-tight">
            Processing runs
          </h2>
          {runs.length > 0 ? (
            <span className="text-sm text-[hsl(var(--color-muted-foreground))]">
              {runs.length} {runs.length === 1 ? 'run' : 'runs'}
            </span>
          ) : null}
        </div>

        {runs.length === 0 ? (
          <div className="surface flex flex-col items-center gap-2 p-8 text-center">
            <p className="font-medium">No processing runs yet.</p>
            <p className="text-sm text-[hsl(var(--color-muted-foreground))]">
              Use &ldquo;Process document&rdquo; above to start the first run.
            </p>
          </div>
        ) : (
          <ul className="grid gap-3 sm:grid-cols-2">
            {runs.map((run) => (
              <RunRow key={run.processing_run_id} run={run} />
            ))}
          </ul>
        )}
      </section>
    </main>
  );
}
