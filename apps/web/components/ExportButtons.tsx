'use client';

import { useState } from 'react';
import { API_BASE } from '@/lib/api';
import type { ExportFormat } from '@/lib/types';

export interface ExportButtonsProps {
  runId: string;
}

const FORMATS: { format: ExportFormat; label: string; ext: string; mime: string }[] = [
  { format: 'json', label: 'JSON', ext: 'json', mime: 'application/json' },
  { format: 'md', label: 'Markdown', ext: 'md', mime: 'text/markdown' },
  { format: 'txt', label: 'Text', ext: 'txt', mime: 'text/plain' },
];

export default function ExportButtons({ runId }: ExportButtonsProps) {
  const [downloading, setDownloading] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);

  const handleExport = async (format: ExportFormat, ext: string, mime: string) => {
    setDownloading(format);
    setError(null);
    try {
      const url = `${API_BASE}/api/v1/runs/${encodeURIComponent(runId)}/export?format=${format}`;
      const res = await fetch(url, {
        headers: { 'X-Workspace': 'default' },
        cache: 'no-store',
      });
      if (!res.ok) {
        throw new Error(`Export failed (HTTP ${res.status})`);
      }
      const blob = await res.blob();
      const downloadUrl = URL.createObjectURL(new Blob([blob], { type: mime }));
      const anchor = document.createElement('a');
      anchor.href = downloadUrl;
      anchor.download = `run-${runId}.${ext}`;
      document.body.appendChild(anchor);
      anchor.click();
      document.body.removeChild(anchor);
      URL.revokeObjectURL(downloadUrl);
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : 'Export failed');
    } finally {
      setDownloading(null);
    }
  };

  return (
    <div className="flex flex-wrap items-center gap-2">
      {FORMATS.map(({ format, label, ext, mime }) => (
        <button
          key={format}
          type="button"
          onClick={() => handleExport(format, ext, mime)}
          disabled={downloading !== null}
          className="inline-flex items-center rounded-md border border-[hsl(var(--color-border))] px-3 py-1.5 text-xs font-medium text-[hsl(var(--color-foreground))] transition-colors hover:bg-[hsl(var(--color-surface-muted))] disabled:cursor-not-allowed disabled:opacity-50"
        >
          {downloading === format ? '…' : `Export ${label}`}
        </button>
      ))}
      {error && (
        <span className="text-xs text-[hsl(var(--color-danger))]">{error}</span>
      )}
    </div>
  );
}
