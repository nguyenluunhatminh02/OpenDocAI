'use client';

import type { Warning } from '@/lib/types';

export interface WarningsPanelProps {
  warnings: Warning[];
  qualityStatus?: string;
}

export default function WarningsPanel({ warnings, qualityStatus }: WarningsPanelProps) {
  const reviewRequired = qualityStatus === 'review_required';

  if (warnings.length === 0 && !reviewRequired) return null;

  return (
    <div className="space-y-3">
      {reviewRequired && (
        <div
          role="alert"
          className="rounded-lg border border-[hsl(var(--color-warning))] bg-[hsl(var(--color-warning)/0.1)] p-3 text-sm"
        >
          <p className="font-medium text-[hsl(var(--color-warning))]">
            Review required
          </p>
          <p className="mt-1 text-xs text-[hsl(var(--color-muted-foreground))]">
            This run produced output that needs human review before it can be
            considered final. Check the warnings below and review the extracted
            elements.
          </p>
        </div>
      )}

      {warnings.length > 0 && (
        <div className="surface p-3">
          <h3 className="text-xs font-semibold text-[hsl(var(--color-warning))]">
            Warnings ({warnings.length})
          </h3>
          <ul className="mt-2 space-y-1">
            {warnings.map((warning, index) => (
              <li key={index} className="flex items-start gap-2 text-xs">
                <span className="mt-0.5 shrink-0 rounded bg-[hsl(var(--color-warning)/0.15)] px-1.5 py-0.5 font-mono font-medium text-[hsl(var(--color-warning))]">
                  {warning.code}
                </span>
                <span className="text-[hsl(var(--color-muted-foreground))]">
                  {warning.message}
                  {warning.page_number != null && (
                    <span className="ml-1">(page {warning.page_number})</span>
                  )}
                </span>
              </li>
            ))}
          </ul>
        </div>
      )}
    </div>
  );
}
