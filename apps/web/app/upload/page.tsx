'use client';

import { useCallback, useRef, useState } from 'react';
import type { ChangeEvent, DragEvent, KeyboardEvent } from 'react';
import Link from 'next/link';
import { useRouter } from 'next/navigation';

// Inline fetch calls against the resolved API base. The base itself comes
// from lib/api.ts: when NEXT_PUBLIC_API_PROXY is set it is the same-origin
// /api/proxy path (server-side X-API-Key injection), otherwise the direct
// API origin. Contract: python/opendoc_ai/api/app.py (§13.2 two-step upload).
import { API_BASE } from '@/lib/api';

const WORKSPACE = 'default';

// Mirrors python/opendoc_ai/config.py: max_upload_bytes default (50 MiB).
// The authoritative limit comes back on the session response (max_bytes).
const FALLBACK_MAX_BYTES = 50 * 1024 * 1024;

const ACCEPTED_EXTENSIONS = ['.pdf', '.png', '.jpg', '.jpeg'];
const ACCEPT_ATTR = '.pdf,.png,.jpg,.jpeg,application/pdf,image/png,image/jpeg';

type StepKey = 'session' | 'bytes' | 'complete';
type StepState = 'pending' | 'active' | 'done' | 'error';
type Phase = 'idle' | 'uploading' | 'success';

interface UploadSessionResponse {
  upload_id: string;
  upload_url: string;
  quarantine_key: string;
  expires_at: string;
  max_bytes: number;
}

interface PutBytesResponse {
  upload_id: string;
  size_bytes: number;
  sha256: string;
  status: string;
}

interface CompleteResponse {
  processing_run_id: string;
  document_id: string;
  status: string;
  status_url: string;
}

const STEP_LABELS: Record<StepKey, string> = {
  session: 'Tạo phiên tải',
  bytes: 'Tải bytes',
  complete: 'Hoàn tất',
};

const STEP_ORDER: StepKey[] = ['session', 'bytes', 'complete'];

const INITIAL_STEP_STATE: Record<StepKey, StepState> = {
  session: 'pending',
  bytes: 'pending',
  complete: 'pending',
};

function formatBytes(bytes: number): string {
  if (!Number.isFinite(bytes) || bytes < 0) return '—';
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
  return `${(bytes / (1024 * 1024)).toFixed(1)} MB`;
}

function hasExtension(name: string, extensions: string[]): boolean {
  const lower = name.toLowerCase();
  return extensions.some((ext) => lower.endsWith(ext));
}

function contentTypeFor(file: File): string {
  if (file.type) return file.type;
  const lower = file.name.toLowerCase();
  if (lower.endsWith('.pdf')) return 'application/pdf';
  if (lower.endsWith('.png')) return 'image/png';
  if (lower.endsWith('.jpg') || lower.endsWith('.jpeg')) return 'image/jpeg';
  return 'application/octet-stream';
}

/**
 * Normalise API failures: the backend envelope is {code, message} while raw
 * FastAPI HTTPException bodies are {detail} — both are surfaced to the user.
 */
function messageFromPayload(status: number, payload: unknown, fallback: string): string {
  if (payload && typeof payload === 'object') {
    const body = payload as Record<string, unknown>;
    if (typeof body.message === 'string' && body.message) {
      const code = typeof body.code === 'string' && body.code ? `${body.code}: ` : '';
      return `${code}${body.message}`;
    }
    if (typeof body.detail === 'string' && body.detail) {
      return body.detail;
    }
  }
  return `${fallback} (HTTP ${status})`;
}

async function errorFromResponse(res: Response, fallback: string): Promise<Error> {
  let payload: unknown;
  try {
    payload = await res.json();
  } catch {
    payload = undefined;
  }
  return new Error(messageFromPayload(res.status, payload, fallback));
}

async function createUploadSession(
  filename: string,
  contentType: string,
  signal?: AbortSignal,
): Promise<UploadSessionResponse> {
  const res = await fetch(`${API_BASE}/api/v1/documents/upload-session`, {
    method: 'POST',
    headers: {
      'X-Workspace': WORKSPACE,
      'Content-Type': 'application/json',
    },
    body: JSON.stringify({ filename, content_type: contentType }),
    cache: 'no-store',
    signal,
  });
  if (!res.ok) {
    throw await errorFromResponse(res, 'Không tạo được phiên tải');
  }
  return (await res.json()) as UploadSessionResponse;
}

/** PUT the raw bytes with XHR so we can report byte-level progress. */
function putUploadBytes(
  uploadUrl: string,
  file: File,
  contentType: string,
  onProgress: (loaded: number, total: number) => void,
  signal?: AbortSignal,
): Promise<PutBytesResponse> {
  return new Promise<PutBytesResponse>((resolve, reject) => {
    if (signal?.aborted) {
      reject(new DOMException('Đã hủy tải lên.', 'AbortError'));
      return;
    }

    const xhr = new XMLHttpRequest();
    const target = /^https?:\/\//i.test(uploadUrl)
      ? uploadUrl
      : `${API_BASE}${uploadUrl}`;
    xhr.open('PUT', target);
    xhr.setRequestHeader('X-Workspace', WORKSPACE);
    xhr.setRequestHeader('Content-Type', contentType);
    xhr.responseType = 'text';

    const onAbort = () => xhr.abort();
    signal?.addEventListener('abort', onAbort, { once: true });
    const cleanup = () => signal?.removeEventListener('abort', onAbort);

    xhr.upload.addEventListener('progress', (event) => {
      if (event.lengthComputable) {
        onProgress(event.loaded, event.total);
      }
    });

    xhr.addEventListener('load', () => {
      cleanup();
      if (xhr.status >= 200 && xhr.status < 300) {
        try {
          resolve(JSON.parse(xhr.responseText) as PutBytesResponse);
        } catch {
          reject(new Error('Phản hồi tải bytes không hợp lệ.'));
        }
        return;
      }
      let payload: unknown;
      try {
        payload = JSON.parse(xhr.responseText) as unknown;
      } catch {
        payload = undefined;
      }
      reject(
        new Error(
          messageFromPayload(xhr.status, payload, 'Không tải được bytes lên'),
        ),
      );
    });

    xhr.addEventListener('error', () => {
      cleanup();
      reject(new Error('Lỗi mạng trong lúc tải bytes.'));
    });

    xhr.addEventListener('abort', () => {
      cleanup();
      reject(new DOMException('Đã hủy tải lên.', 'AbortError'));
    });

    xhr.send(file);
  });
}

async function completeUpload(
  uploadId: string,
  signal?: AbortSignal,
): Promise<CompleteResponse> {
  const res = await fetch(
    `${API_BASE}/api/v1/uploads/${encodeURIComponent(uploadId)}/complete`,
    {
      method: 'POST',
      headers: { 'X-Workspace': WORKSPACE },
      cache: 'no-store',
      signal,
    },
  );
  if (!res.ok) {
    throw await errorFromResponse(res, 'Không hoàn tất được phiên tải');
  }
  return (await res.json()) as CompleteResponse;
}

function stepTone(state: StepState): string {
  switch (state) {
    case 'active':
      return 'border-[hsl(var(--color-primary))] bg-[hsl(var(--color-primary)/0.06)] text-[hsl(var(--color-foreground))]';
    case 'done':
      return 'border-[hsl(var(--color-success))] bg-[hsl(var(--color-success)/0.08)] text-[hsl(var(--color-foreground))]';
    case 'error':
      return 'border-[hsl(var(--color-danger))] bg-[hsl(var(--color-danger)/0.08)] text-[hsl(var(--color-foreground))]';
    default:
      return 'border-[hsl(var(--color-border))] bg-[hsl(var(--color-surface))] text-[hsl(var(--color-muted-foreground))]';
  }
}

function stepBadgeTone(state: StepState): string {
  switch (state) {
    case 'active':
      return 'bg-[hsl(var(--color-primary))] text-[hsl(var(--color-primary-foreground))]';
    case 'done':
      return 'bg-[hsl(var(--color-success))] text-[hsl(var(--color-success-foreground))]';
    case 'error':
      return 'bg-[hsl(var(--color-danger))] text-[hsl(var(--color-danger-foreground))]';
    default:
      return 'bg-[hsl(var(--color-surface-muted))] text-[hsl(var(--color-muted-foreground))]';
  }
}

function stepStatusText(state: StepState): string {
  switch (state) {
    case 'active':
      return 'Đang thực hiện…';
    case 'done':
      return 'Hoàn thành';
    case 'error':
      return 'Thất bại';
    default:
      return 'Chờ';
  }
}

export default function UploadPage() {
  const router = useRouter();
  const fileInputRef = useRef<HTMLInputElement>(null);
  const abortRef = useRef<AbortController | null>(null);
  const xhrAbortRef = useRef<(() => void) | null>(null);

  const [file, setFile] = useState<File | null>(null);
  const [isDragging, setIsDragging] = useState(false);
  const [phase, setPhase] = useState<Phase>('idle');
  const [stepState, setStepState] =
    useState<Record<StepKey, StepState>>(INITIAL_STEP_STATE);
  const [bytesLoaded, setBytesLoaded] = useState(0);
  const [bytesTotal, setBytesTotal] = useState(0);
  const [error, setError] = useState<string | null>(null);
  const [successRunId, setSuccessRunId] = useState<string | null>(null);

  const isUploading = phase === 'uploading';
  const maxBytesHint = FALLBACK_MAX_BYTES;

  const resetForNewFile = useCallback(() => {
    abortRef.current?.abort();
    abortRef.current = null;
    xhrAbortRef.current = null;
    setPhase('idle');
    setStepState(INITIAL_STEP_STATE);
    setBytesLoaded(0);
    setBytesTotal(0);
    setError(null);
    setSuccessRunId(null);
  }, []);

  const pickFile = useCallback(
    (selected: File | null | undefined) => {
      if (!selected) return;
      resetForNewFile();

      if (
        !hasExtension(selected.name, ACCEPTED_EXTENSIONS) &&
        selected.type !== 'application/pdf' &&
        selected.type !== 'image/png' &&
        selected.type !== 'image/jpeg'
      ) {
        setFile(null);
        setError(
          'Định dạng không được hỗ trợ. Vui lòng chọn tệp PDF, PNG hoặc JPEG.',
        );
        return;
      }
      if (selected.size === 0) {
        setFile(null);
        setError('Tệp rỗng. Vui lòng chọn một tệp khác.');
        return;
      }
      if (selected.size > FALLBACK_MAX_BYTES) {
        setFile(null);
        setError(
          `Tệp quá lớn (${formatBytes(selected.size)}). Giới hạn tối đa là ${formatBytes(
            FALLBACK_MAX_BYTES,
          )}.`,
        );
        return;
      }

      setFile(selected);
    },
    [resetForNewFile],
  );

  const handleInputChange = (event: ChangeEvent<HTMLInputElement>) => {
    pickFile(event.target.files?.[0]);
    // Allow re-selecting the same file after a failure.
    event.target.value = '';
  };

  const handleDragOver = (event: DragEvent<HTMLDivElement>) => {
    event.preventDefault();
    event.stopPropagation();
    if (!isUploading) setIsDragging(true);
  };

  const handleDragLeave = (event: DragEvent<HTMLDivElement>) => {
    event.preventDefault();
    event.stopPropagation();
    setIsDragging(false);
  };

  const handleDrop = (event: DragEvent<HTMLDivElement>) => {
    event.preventDefault();
    event.stopPropagation();
    setIsDragging(false);
    if (isUploading) return;
    pickFile(event.dataTransfer.files?.[0]);
  };

  const openPicker = () => {
    if (!isUploading) fileInputRef.current?.click();
  };

  const handleZoneKeyDown = (event: KeyboardEvent<HTMLDivElement>) => {
    if (event.key === 'Enter' || event.key === ' ') {
      event.preventDefault();
      openPicker();
    }
  };

  const cancelUpload = () => {
    abortRef.current?.abort();
    xhrAbortRef.current?.();
  };

  const runUpload = async () => {
    if (!file || isUploading) return;

    setError(null);
    setSuccessRunId(null);
    setBytesLoaded(0);
    setBytesTotal(file.size);
    setPhase('uploading');
    setStepState({
      session: 'active',
      bytes: 'pending',
      complete: 'pending',
    });

    const controller = new AbortController();
    abortRef.current = controller;
    const { signal } = controller;
    const contentType = contentTypeFor(file);

    try {
      // Step 1 — reserve a quarantine key.
      const session = await createUploadSession(file.name, contentType, signal);
      if (file.size > session.max_bytes) {
        throw new Error(
          `Tệp quá lớn (${formatBytes(file.size)}). Giới hạn tối đa là ${formatBytes(
            session.max_bytes,
          )}.`,
        );
      }
      setStepState((prev) => ({ ...prev, session: 'done', bytes: 'active' }));

      // Step 2 — PUT the raw bytes (progress reported from XHR).
      const putPromise = new Promise<PutBytesResponse>((resolve, reject) => {
        xhrAbortRef.current = () => {
          controller.abort();
        };
        putUploadBytes(
          session.upload_url,
          file,
          contentType,
          (loaded, total) => {
            setBytesLoaded(loaded);
            setBytesTotal(total || file.size);
          },
          signal,
        ).then(resolve, reject);
      });
      await putPromise;
      xhrAbortRef.current = null;
      setBytesLoaded(file.size);
      setStepState((prev) => ({ ...prev, bytes: 'done', complete: 'active' }));

      // Step 3 — validate + enqueue the processing run.
      const completed = await completeUpload(session.upload_id, signal);
      if (!completed.processing_run_id) {
        throw new Error('Phản hồi hoàn tất thiếu processing_run_id.');
      }
      setStepState((prev) => ({ ...prev, complete: 'done' }));
      setSuccessRunId(completed.processing_run_id);
      setPhase('success');
      router.push(
        `/runs/${encodeURIComponent(completed.processing_run_id)}`,
      );
    } catch (err) {
      xhrAbortRef.current = null;
      abortRef.current = null;

      const isAbort =
        (err instanceof DOMException && err.name === 'AbortError') ||
        (err instanceof Error && err.name === 'AbortError');

      setStepState((prev) => {
        const next: Record<StepKey, StepState> = { ...prev };
        for (const key of STEP_ORDER) {
          if (next[key] === 'active') next[key] = 'error';
        }
        return next;
      });

      if (isAbort) {
        setPhase('idle');
        setError('Đã hủy tải lên.');
      } else {
        setPhase('idle');
        setError(err instanceof Error ? err.message : 'Tải tài liệu thất bại.');
      }
    } finally {
      abortRef.current = null;
      xhrAbortRef.current = null;
    }
  };

  const overallPercent = (() => {
    if (phase === 'success') return 100;
    if (phase !== 'uploading') return 0;
    const sessionDone = stepState.session === 'done' ? 15 : 0;
    if (stepState.bytes === 'active') {
      const base = 15;
      const span = 75;
      const ratio =
        bytesTotal > 0 ? Math.min(bytesLoaded / bytesTotal, 1) : 0;
      return Math.round(base + span * ratio);
    }
    if (stepState.complete === 'active') return 95;
    if (stepState.complete === 'done') return 100;
    return sessionDone;
  })();

  return (
    <main className="mx-auto w-full max-w-5xl px-4 py-8 sm:px-6 lg:px-8">
      <Link href="/" className="text-sm font-medium">
        &larr; Quay lại tài liệu
      </Link>

      <header className="mt-3 mb-8">
        <h1 className="text-2xl font-semibold tracking-tight sm:text-3xl">
          Tải tài liệu lên
        </h1>
        <p className="mt-2 text-[hsl(var(--color-muted-foreground))]">
          Chọn tệp PDF, PNG hoặc JPEG. Tải lên gồm ba bước: tạo phiên tải, tải
          bytes và hoàn tất — sau đó bạn sẽ được chuyển tới trang theo dõi tiến
          trình.
        </p>
      </header>

      {/* File picker / dropzone */}
      <div
        role="button"
        tabIndex={isUploading ? -1 : 0}
        aria-label="Chọn tệp tài liệu để tải lên"
        aria-disabled={isUploading}
        onClick={openPicker}
        onKeyDown={handleZoneKeyDown}
        onDragOver={handleDragOver}
        onDragLeave={handleDragLeave}
        onDrop={handleDrop}
        className={`surface flex cursor-pointer flex-col items-center justify-center gap-3 border-2 border-dashed px-6 py-12 text-center transition-colors focus-visible:outline-none ${
          isDragging
            ? 'border-[hsl(var(--color-primary))] bg-[hsl(var(--color-primary)/0.06)]'
            : 'border-[hsl(var(--color-border-strong))] hover:border-[hsl(var(--color-primary))]'
        } ${isUploading ? 'cursor-not-allowed opacity-60' : ''}`}
      >
        <input
          ref={fileInputRef}
          type="file"
          className="hidden"
          accept={ACCEPT_ATTR}
          onChange={handleInputChange}
          disabled={isUploading}
        />
        <svg
          aria-hidden="true"
          className="h-10 w-10 text-[hsl(var(--color-muted-foreground))]"
          fill="none"
          viewBox="0 0 24 24"
          stroke="currentColor"
        >
          <path
            strokeLinecap="round"
            strokeLinejoin="round"
            strokeWidth={1.5}
            d="M7 16a4 4 0 01-.88-7.903A5 5 0 1115.9 6L16 6a5 5 0 011 9.9M15 13l-3-3m0 0l-3 3m3-3v12"
          />
        </svg>
        {file ? (
          <div className="flex flex-col items-center gap-1">
            <p className="max-w-full truncate font-medium text-[hsl(var(--color-foreground))]">
              {file.name}
            </p>
            <p className="text-sm text-[hsl(var(--color-muted-foreground))]">
              {formatBytes(file.size)} · Nhấn để chọn tệp khác
            </p>
          </div>
        ) : (
          <div className="flex flex-col items-center gap-1">
            <p className="font-medium text-[hsl(var(--color-foreground))]">
              Thả tệp vào đây hoặc nhấn để chọn
            </p>
            <p className="text-sm text-[hsl(var(--color-muted-foreground))]">
              Hỗ trợ PDF, PNG, JPEG · tối đa {formatBytes(maxBytesHint)}
            </p>
          </div>
        )}
      </div>

      {/* Actions */}
      <div className="mt-4 flex flex-wrap items-center gap-3">
        <button
          type="button"
          onClick={runUpload}
          disabled={!file || isUploading || phase === 'success'}
          className="inline-flex items-center rounded-md bg-[hsl(var(--color-primary))] px-4 py-2 text-sm font-medium text-[hsl(var(--color-primary-foreground))] transition-colors hover:bg-[hsl(var(--color-primary-hover))] disabled:cursor-not-allowed disabled:opacity-50"
        >
          {isUploading ? 'Đang tải lên…' : 'Tải lên'}
        </button>
        {isUploading ? (
          <button
            type="button"
            onClick={cancelUpload}
            className="inline-flex items-center rounded-md border border-[hsl(var(--color-border-strong))] bg-[hsl(var(--color-surface))] px-4 py-2 text-sm font-medium text-[hsl(var(--color-foreground))] transition-colors hover:bg-[hsl(var(--color-surface-muted))]"
          >
            Hủy
          </button>
        ) : null}
        {file && !isUploading ? (
          <button
            type="button"
            onClick={() => {
              resetForNewFile();
              setFile(null);
            }}
            className="inline-flex items-center rounded-md px-3 py-2 text-sm font-medium text-[hsl(var(--color-muted-foreground))] transition-colors hover:text-[hsl(var(--color-foreground))]"
          >
            Xóa tệp đã chọn
          </button>
        ) : null}
      </div>

      {/* Three-step progress */}
      <section aria-labelledby="upload-steps-heading" className="mt-8">
        <h2
          id="upload-steps-heading"
          className="mb-3 text-lg font-semibold tracking-tight"
        >
          Tiến trình tải lên
        </h2>

        <ol className="grid gap-3 sm:grid-cols-3">
          {STEP_ORDER.map((key, index) => {
            const state = stepState[key];
            return (
              <li
                key={key}
                className={`rounded-lg border p-4 transition-colors ${stepTone(
                  state,
                )}`}
                aria-current={state === 'active' ? 'step' : undefined}
              >
                <div className="flex items-center gap-3">
                  <span
                    className={`flex h-7 w-7 shrink-0 items-center justify-center rounded-full text-xs font-semibold ${stepBadgeTone(
                      state,
                    )}`}
                    aria-hidden="true"
                  >
                    {state === 'done' ? '✓' : index + 1}
                  </span>
                  <div className="min-w-0">
                    <p className="truncate text-sm font-medium">
                      {STEP_LABELS[key]}
                    </p>
                    <p className="text-xs text-[hsl(var(--color-muted-foreground))]">
                      {stepStatusText(state)}
                    </p>
                  </div>
                </div>
              </li>
            );
          })}
        </ol>

        {/* Byte-level progress bar (bytes step) */}
        {(isUploading || phase === 'success') && (
          <div
            className="mt-4 surface p-4"
            role="progressbar"
            aria-valuemin={0}
            aria-valuemax={100}
            aria-valuenow={overallPercent}
            aria-label="Tiến trình tải lên"
          >
            <div className="mb-2 flex items-baseline justify-between gap-3 text-sm">
              <span className="text-[hsl(var(--color-foreground))]">
                {phase === 'success'
                  ? 'Hoàn tất — đang chuyển hướng…'
                  : stepState.bytes === 'active'
                    ? 'Đang tải bytes…'
                    : stepState.complete === 'active'
                      ? 'Đang hoàn tất và khởi tạo tiến trình…'
                      : 'Đang tạo phiên tải…'}
              </span>
              <span className="font-mono text-xs text-[hsl(var(--color-muted-foreground))]">
                {overallPercent}%
                {stepState.bytes === 'active' && bytesTotal > 0
                  ? ` · ${formatBytes(bytesLoaded)} / ${formatBytes(bytesTotal)}`
                  : ''}
              </span>
            </div>
            <div className="h-2 w-full overflow-hidden rounded-full bg-[hsl(var(--color-surface-muted))]">
              <div
                className="h-2 rounded-full bg-[hsl(var(--color-primary))] transition-all duration-300"
                style={{ width: `${overallPercent}%` }}
              />
            </div>
            <p className="mt-2 text-xs text-[hsl(var(--color-muted-foreground))]" aria-live="polite">
              Bước {STEP_ORDER.findIndex((k) => stepState[k] === 'active') + 1 || 3}/3
            </p>
          </div>
        )}
      </section>

      {/* Error display */}
      {error ? (
        <div
          role="alert"
          className="mt-6 rounded-lg border border-[hsl(var(--color-danger))] bg-[hsl(var(--color-danger)/0.08)] p-4 text-sm"
        >
          <p className="font-medium text-[hsl(var(--color-danger))]">
            Tải tài liệu thất bại.
          </p>
          <p className="mt-1 text-[hsl(var(--color-muted-foreground))]">{error}</p>
          <p className="mt-2 text-xs text-[hsl(var(--color-muted-foreground))]">
            Kiểm tra kết nối tới API tại{' '}
            <code className="rounded bg-[hsl(var(--color-surface-muted))] px-1.5 py-0.5 font-mono text-xs">
              {API_BASE}
            </code>{' '}
            rồi thử lại.
          </p>
        </div>
      ) : null}

      {/* Success notice shown briefly before the redirect lands. */}
      {phase === 'success' && successRunId ? (
        <div
          role="status"
          className="mt-6 rounded-lg border border-[hsl(var(--color-success))] bg-[hsl(var(--color-success)/0.08)] p-4 text-sm"
        >
          <p className="font-medium text-[hsl(var(--color-success))]">
            Tải lên thành công — đang chuyển tới trang tiến trình.
          </p>
          <p className="mt-1 text-[hsl(var(--color-muted-foreground))]">
            Nếu bạn không được chuyển hướng tự động, mở{' '}
            <Link
              href={`/runs/${encodeURIComponent(successRunId)}`}
              className="font-medium underline"
            >
              tiến trình {successRunId}
            </Link>
            .
          </p>
        </div>
      ) : null}
    </main>
  );
}
