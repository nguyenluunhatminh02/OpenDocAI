'use client';

import { useEffect, useRef, useState } from 'react';

const API_BASE = process.env.NEXT_PUBLIC_API_BASE ?? 'http://localhost:8000';
const POLL_INTERVAL_MS = 1500;

/** Statuses after which the backend will not report further progress. */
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

export interface RunProgress {
  completed_pages: number;
  total_pages: number;
}

export interface RunStatus {
  processing_run_id: string;
  status: string;
  stage: string | null;
  progress: RunProgress | null;
  error_code: string | null;
}

export interface JobStatusProps {
  runId: string;
}

type StatusTone = 'pending' | 'active' | 'success' | 'error';

function isTerminal(status: string): boolean {
  return TERMINAL_STATUSES.has(status.toLowerCase());
}

function toneFor(status: string): StatusTone {
  const normalized = status.toLowerCase();
  if (['succeeded', 'completed', 'done'].includes(normalized)) return 'success';
  if (['review_required'].includes(normalized)) return 'active';
  if (['failed', 'error', 'cancelled', 'canceled'].includes(normalized)) return 'error';
  if (['running', 'processing', 'in_progress'].includes(normalized)) return 'active';
  return 'pending';
}

const TONE_CLASSES: Record<StatusTone, string> = {
  pending: 'bg-slate-100 text-slate-700 ring-slate-200',
  active: 'bg-blue-100 text-blue-700 ring-blue-200',
  success: 'bg-emerald-100 text-emerald-700 ring-emerald-200',
  error: 'bg-red-100 text-red-700 ring-red-200',
};

const BAR_CLASSES: Record<StatusTone, string> = {
  pending: 'bg-slate-400',
  active: 'bg-blue-500',
  success: 'bg-emerald-500',
  error: 'bg-red-500',
};

export default function JobStatus({ runId }: JobStatusProps) {
  const [status, setStatus] = useState<RunStatus | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState(true);

  const mountedRef = useRef(true);

  useEffect(() => {
    mountedRef.current = true;

    if (!runId) {
      setStatus(null);
      setError('Missing run id.');
      setLoading(false);
      return () => {
        mountedRef.current = false;
      };
    }

    const controller = new AbortController();
    let timer: ReturnType<typeof setTimeout> | null = null;
    let stopped = false;

    const clearTimer = () => {
      if (timer !== null) {
        clearTimeout(timer);
        timer = null;
      }
    };

    const poll = async () => {
      try {
        const response = await fetch(
          `${API_BASE}/api/v1/runs/${encodeURIComponent(runId)}`,
          { signal: controller.signal, cache: 'no-store' },
        );

        if (!response.ok) {
          throw new Error(`Request failed with status ${response.status}`);
        }

        const data = (await response.json()) as RunStatus;

        if (stopped || !mountedRef.current) return;

        setStatus(data);
        setError(null);
        setLoading(false);

        if (isTerminal(data.status)) {
          stopped = true;
          return;
        }
      } catch (err) {
        if (controller.signal.aborted || stopped || !mountedRef.current) return;

        setError(err instanceof Error ? err.message : 'Unable to reach the run status endpoint.');
        setLoading(false);
        // Keep polling: transient network errors may resolve on the next tick.
      }

      if (stopped || controller.signal.aborted || !mountedRef.current) return;

      timer = setTimeout(poll, POLL_INTERVAL_MS);
    };

    void poll();

    return () => {
      stopped = true;
      mountedRef.current = false;
      controller.abort();
      clearTimer();
    };
  }, [runId]);

  const tone = status ? toneFor(status.status) : 'pending';
  const total = status?.progress?.total_pages ?? 0;
  const completed = status?.progress?.completed_pages ?? 0;
  const percent = total > 0 ? Math.min(100, Math.round((completed / total) * 100)) : 0;

  return (
    <section
      aria-live="polite"
      aria-busy={loading && !status}
      className="w-full rounded-lg border border-slate-200 bg-white p-4 shadow-sm"
    >
      <div className="flex flex-wrap items-center justify-between gap-2">
        <h2 className="text-sm font-semibold text-slate-900">Processing status</h2>
        <span
          className={`inline-flex items-center rounded-full px-2.5 py-0.5 text-xs font-medium ring-1 ring-inset ${TONE_CLASSES[tone]}`}
        >
          {loading && !status ? 'Loading' : (status?.status ?? 'Unknown')}
        </span>
      </div>

      {status?.stage ? (
        <p className="mt-2 text-sm text-slate-600">
          Stage: <span className="font-medium text-slate-800">{status.stage}</span>
        </p>
      ) : null}

      <dl className="mt-3 grid grid-cols-2 gap-2 text-sm">
        <div>
          <dt className="text-slate-500">Completed pages</dt>
          <dd className="font-medium text-slate-900">{completed}</dd>
        </div>
        <div>
          <dt className="text-slate-500">Total pages</dt>
          <dd className="font-medium text-slate-900">{total}</dd>
        </div>
      </dl>

      <div className="mt-3">
        <div
          role="progressbar"
          aria-valuemin={0}
          aria-valuemax={100}
          aria-valuenow={percent}
          aria-label="Pages processed"
          className="h-2 w-full overflow-hidden rounded-full bg-slate-100"
        >
          <div
            className={`h-full rounded-full transition-all duration-300 ${BAR_CLASSES[tone]}`}
            style={{ width: `${percent}%` }}
          />
        </div>
        <p className="mt-1 text-right text-xs text-slate-500">{percent}%</p>
      </div>

      {status?.error_code ? (
        <p className="mt-3 rounded-md bg-red-50 p-2 text-sm text-red-700">
          Error code: <span className="font-mono font-medium">{status.error_code}</span>
        </p>
      ) : null}

      {error ? (
        <p className="mt-3 text-sm text-amber-700">
          {error} Retrying…
        </p>
      ) : null}
    </section>
  );
}
