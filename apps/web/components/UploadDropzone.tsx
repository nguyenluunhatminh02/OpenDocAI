'use client';

import { useState, useRef } from 'react';
import type { DragEvent, ChangeEvent } from 'react';
import { useRouter } from 'next/navigation';
import { API_BASE } from '@/lib/api';

interface UploadDropzoneProps {
  workspace?: string;
  onUploadStart?: () => void;
  onUploadComplete?: (processingRunId: string) => void;
  onError?: (error: string) => void;
}

interface UploadSessionResponse {
  upload_id: string;
  upload_url: string;
  quarantine_key: string;
  expires_at: string;
  max_bytes: number;
}

interface CompleteResponse {
  processing_run_id: string;
  document_id: string;
  status: string;
  status_url: string;
}

// Mirrors python/opendoc_ai/config.py: max_upload_bytes default (50 MiB).
// The authoritative limit comes back on the session response (max_bytes).
const FALLBACK_MAX_BYTES = 50 * 1024 * 1024;

function contentTypeFor(file: File): string {
  if (file.type) return file.type;
  const lower = file.name.toLowerCase();
  if (lower.endsWith('.pdf')) return 'application/pdf';
  if (lower.endsWith('.doc')) return 'application/msword';
  if (lower.endsWith('.docx')) {
    return 'application/vnd.openxmlformats-officedocument.wordprocessingml.document';
  }
  if (lower.endsWith('.txt')) return 'text/plain';
  if (lower.endsWith('.md')) return 'text/markdown';
  return 'application/octet-stream';
}

function formatBytes(bytes: number): string {
  if (!Number.isFinite(bytes) || bytes < 0) return 'unknown size';
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
  return `${(bytes / (1024 * 1024)).toFixed(1)} MB`;
}

/**
 * Normalise API failures: the backend envelope is {code, message} while raw
 * FastAPI HTTPException bodies are {detail} — both are surfaced to the user.
 */
function messageFromPayload(
  status: number,
  payload: unknown,
  fallback: string,
): string {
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

export default function UploadDropzone({
  workspace = 'default',
  onUploadStart,
  onUploadComplete,
  onError,
}: UploadDropzoneProps) {
  const [isDragging, setIsDragging] = useState(false);
  const [isUploading, setIsUploading] = useState(false);
  const [progress, setProgress] = useState(0);
  const [error, setError] = useState<string | null>(null);
  const fileInputRef = useRef<HTMLInputElement>(null);
  const router = useRouter();

  const handleDragOver = (e: DragEvent<HTMLDivElement>) => {
    e.preventDefault();
    e.stopPropagation();
    setIsDragging(true);
  };

  const handleDragLeave = (e: DragEvent<HTMLDivElement>) => {
    e.preventDefault();
    e.stopPropagation();
    setIsDragging(false);
  };

  const handleDrop = (e: DragEvent<HTMLDivElement>) => {
    e.preventDefault();
    e.stopPropagation();
    setIsDragging(false);

    const files = Array.from(e.dataTransfer.files);
    if (files.length > 0) {
      handleFileUpload(files[0]);
    }
  };

  const handleFileSelect = (e: ChangeEvent<HTMLInputElement>) => {
    const files = e.target.files;
    if (files && files.length > 0) {
      handleFileUpload(files[0]);
    }
  };

  const handleFileUpload = async (file: File) => {
    setError(null);
    setIsUploading(true);
    setProgress(0);
    onUploadStart?.();

    const contentType = contentTypeFor(file);

    try {
      // Step 1 — reserve a quarantine key (POST /documents/upload-session).
      setProgress(5);
      const sessionRes = await fetch(
        `${API_BASE}/api/v1/documents/upload-session`,
        {
          method: 'POST',
          headers: {
            'X-Workspace': workspace,
            'Content-Type': 'application/json',
          },
          body: JSON.stringify({ filename: file.name, content_type: contentType }),
          cache: 'no-store',
        },
      );
      if (!sessionRes.ok) {
        throw await errorFromResponse(sessionRes, 'Could not create upload session');
      }
      const session = (await sessionRes.json()) as UploadSessionResponse;
      if (!session.upload_id || !session.upload_url) {
        throw new Error('Invalid response: missing upload_id/upload_url');
      }
      if (file.size > session.max_bytes) {
        throw new Error(
          `File is too large (${formatBytes(file.size)}). ` +
            `Maximum allowed is ${formatBytes(session.max_bytes)}.`,
        );
      }
      if (file.size > FALLBACK_MAX_BYTES) {
        throw new Error(
          `File is too large (${formatBytes(file.size)}). ` +
            `Maximum allowed is ${formatBytes(FALLBACK_MAX_BYTES)}.`,
        );
      }
      setProgress(15);

      // Step 2 — PUT the raw bytes (XHR so we get byte-level progress).
      await new Promise<void>((resolve, reject) => {
        const xhr = new XMLHttpRequest();
        const target = /^https?:\/\//i.test(session.upload_url)
          ? session.upload_url
          : `${API_BASE}${session.upload_url}`;
        xhr.open('PUT', target);
        xhr.setRequestHeader('X-Workspace', workspace);
        xhr.setRequestHeader('Content-Type', contentType);
        xhr.responseType = 'text';

        xhr.upload.addEventListener('progress', (e) => {
          if (e.lengthComputable && e.total > 0) {
            // Bytes phase maps to 15–90% of the overall progress.
            const ratio = Math.min(e.loaded / e.total, 1);
            setProgress(Math.round(15 + 75 * ratio));
          }
        });

        xhr.addEventListener('load', () => {
          if (xhr.status >= 200 && xhr.status < 300) {
            setProgress(90);
            resolve();
            return;
          }
          let payload: unknown;
          try {
            payload = JSON.parse(xhr.responseText) as unknown;
          } catch {
            payload = undefined;
          }
          reject(
            new Error(messageFromPayload(xhr.status, payload, 'Failed to upload bytes')),
          );
        });

        xhr.addEventListener('error', () => {
          reject(new Error('Network error during byte upload'));
        });

        xhr.addEventListener('abort', () => {
          reject(new Error('Upload cancelled'));
        });

        xhr.send(file);
      });

      // Step 3 — validate bytes, promote from quarantine, enqueue the run.
      const completeRes = await fetch(
        `${API_BASE}/api/v1/uploads/${encodeURIComponent(session.upload_id)}/complete`,
        {
          method: 'POST',
          headers: { 'X-Workspace': workspace },
          cache: 'no-store',
        },
      );
      if (!completeRes.ok) {
        throw await errorFromResponse(completeRes, 'Could not complete upload');
      }
      const completed = (await completeRes.json()) as CompleteResponse;
      if (!completed.processing_run_id) {
        throw new Error('Invalid response: missing processing_run_id');
      }

      setProgress(100);
      onUploadComplete?.(completed.processing_run_id);
      router.push(`/runs/${encodeURIComponent(completed.processing_run_id)}`);
    } catch (err) {
      const errorMsg = err instanceof Error ? err.message : 'Upload failed';
      setError(errorMsg);
      onError?.(errorMsg);
    } finally {
      setIsUploading(false);
    }
  };

  const handleClick = () => {
    fileInputRef.current?.click();
  };

  return (
    <div className="w-full max-w-2xl mx-auto">
      <div
        onClick={handleClick}
        onDragOver={handleDragOver}
        onDragLeave={handleDragLeave}
        onDrop={handleDrop}
        className={`
          relative border-2 border-dashed rounded-lg p-12 text-center cursor-pointer
          transition-all duration-200 ease-in-out
          ${isDragging ? 'border-blue-500 bg-blue-50' : 'border-gray-300 hover:border-gray-400'}
          ${isUploading ? 'cursor-not-allowed opacity-60' : ''}
        `}
      >
        <input
          ref={fileInputRef}
          type="file"
          onChange={handleFileSelect}
          className="hidden"
          accept=".pdf,.doc,.docx,.txt,.md"
          disabled={isUploading}
        />

        {isUploading ? (
          <div className="space-y-4">
            <div className="text-lg font-medium text-gray-700">
              Uploading...
            </div>
            <div className="w-full bg-gray-200 rounded-full h-2">
              <div
                className="bg-blue-600 h-2 rounded-full transition-all duration-300"
                style={{ width: `${progress}%` }}
              />
            </div>
            <div className="text-sm text-gray-500">
              {Math.round(progress)}%
            </div>
          </div>
        ) : (
          <div className="space-y-4">
            <div className="text-4xl text-gray-400">
              <svg
                className="mx-auto h-12 w-12"
                fill="none"
                viewBox="0 0 24 24"
                stroke="currentColor"
              >
                <path
                  strokeLinecap="round"
                  strokeLinejoin="round"
                  strokeWidth={2}
                  d="M7 16a4 4 0 01-.88-7.903A5 5 0 1115.9 6L16 6a5 5 0 011 9.9M15 13l-3-3m0 0l-3 3m3-3v12"
                />
              </svg>
            </div>
            <div className="text-lg font-medium text-gray-700">
              Drop your file here or click to browse
            </div>
            <div className="text-sm text-gray-500">
              Supported formats: PDF, DOC, DOCX, TXT, MD
            </div>
          </div>
        )}
      </div>

      {error && (
        <div className="mt-4 p-4 bg-red-50 border border-red-200 rounded-lg">
          <div className="text-sm text-red-800">{error}</div>
        </div>
      )}
    </div>
  );
}
