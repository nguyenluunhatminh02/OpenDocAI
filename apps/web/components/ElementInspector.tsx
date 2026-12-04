'use client';

import { useState } from 'react';
import type { Element } from '@/lib/types';
import { saveReview } from '@/lib/api';

export interface ElementInspectorProps {
  element: Element;
  runId: string;
  onClose?: () => void;
}

export default function ElementInspector({
  element,
  runId,
  onClose,
}: ElementInspectorProps) {
  const [correctedText, setCorrectedText] = useState('');
  const [saving, setSaving] = useState(false);
  const [saved, setSaved] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const handleReviewSubmit = async () => {
    if (!correctedText.trim() || correctedText === element.text) return;
    setSaving(true);
    setError(null);
    setSaved(false);
    try {
      await saveReview(runId, {
        element_id: element.id,
        before: { text: element.text },
        after: { text: correctedText },
      });
      setSaved(true);
    } catch (cause) {
      setError(
        cause instanceof Error ? cause.message : 'Review request failed',
      );
    } finally {
      setSaving(false);
    }
  };

  return (
    <div className="surface p-4">
      <div className="flex items-start justify-between gap-2">
        <h3 className="text-sm font-semibold">Element Inspector</h3>
        {onClose && (
          <button
            type="button"
            onClick={onClose}
            className="rounded p-1 text-[hsl(var(--color-muted-foreground))] hover:bg-[hsl(var(--color-surface-muted))]"
            aria-label="Close inspector"
          >
            &times;
          </button>
        )}
      </div>

      <dl className="mt-3 space-y-2 text-sm">
        <div>
          <dt className="font-medium text-[hsl(var(--color-muted-foreground))]">ID</dt>
          <dd className="mt-0.5 font-mono text-xs">{element.id}</dd>
        </div>

        <div>
          <dt className="font-medium text-[hsl(var(--color-muted-foreground))]">Type</dt>
          <dd className="mt-0.5">{element.type}</dd>
        </div>

        {element.text && (
          <div>
            <dt className="font-medium text-[hsl(var(--color-muted-foreground))]">Text</dt>
            <dd className="mt-0.5 whitespace-pre-wrap break-words rounded bg-[hsl(var(--color-surface-muted))] p-2 text-xs">
              {element.text}
            </dd>
          </div>
        )}

        {element.confidence && (
          <div>
            <dt className="font-medium text-[hsl(var(--color-muted-foreground))]">Confidence</dt>
            <dd className="mt-0.5">
              {element.confidence.value != null
                ? `${(element.confidence.value * 100).toFixed(1)}%`
                : 'N/A'}
              <span className="ml-2 text-xs text-[hsl(var(--color-muted-foreground))]">
                ({element.confidence.kind}
                {element.confidence.calibrated ? ', calibrated' : ''})
              </span>
            </dd>
          </div>
        )}

        <div>
          <dt className="font-medium text-[hsl(var(--color-muted-foreground))]">Provenance</dt>
          <dd className="mt-0.5 text-xs">
            <span>engine: {element.provenance.engine}</span>
            {element.provenance.model && (
              <span className="ml-2">model: {element.provenance.model}</span>
            )}
            <span className="ml-2">page: {element.provenance.page_number}</span>
            {element.provenance.source_region_id && (
              <span className="ml-2">region: {element.provenance.source_region_id}</span>
            )}
          </dd>
        </div>

        {element.bbox && (
          <div>
            <dt className="font-medium text-[hsl(var(--color-muted-foreground))]">BBox</dt>
            <dd className="mt-0.5 font-mono text-xs">
              ({element.bbox.x0.toFixed(3)}, {element.bbox.y0.toFixed(3)}) &rarr; (
              {element.bbox.x1.toFixed(3)}, {element.bbox.y1.toFixed(3)})
              <span className="ml-1 text-[hsl(var(--color-muted-foreground))]">
                [{element.bbox.coordinate_space}]
              </span>
            </dd>
          </div>
        )}

        {element.reading_order != null && (
          <div>
            <dt className="font-medium text-[hsl(var(--color-muted-foreground))]">Reading order</dt>
            <dd className="mt-0.5">{element.reading_order}</dd>
          </div>
        )}

        {element.parent_id && (
          <div>
            <dt className="font-medium text-[hsl(var(--color-muted-foreground))]">Parent</dt>
            <dd className="mt-0.5 font-mono text-xs">{element.parent_id}</dd>
          </div>
        )}

        {element.children.length > 0 && (
          <div>
            <dt className="font-medium text-[hsl(var(--color-muted-foreground))]">Children</dt>
            <dd className="mt-0.5 font-mono text-xs">{element.children.join(', ')}</dd>
          </div>
        )}
      </dl>

      <div className="mt-4 border-t border-[hsl(var(--color-border))] pt-3">
        <h4 className="text-xs font-semibold text-[hsl(var(--color-muted-foreground))]">
          Review correction
        </h4>
        <textarea
          value={correctedText}
          onChange={(e) => setCorrectedText(e.target.value)}
          placeholder="Corrected text (leave empty to skip)"
          rows={3}
          className="mt-2 w-full rounded border border-[hsl(var(--color-border))] bg-[hsl(var(--color-surface))] p-2 text-xs focus:border-[hsl(var(--color-primary))] focus:outline-none focus:ring-1 focus:ring-[hsl(var(--color-primary))]"
        />
        <div className="mt-2 flex items-center gap-2">
          <button
            type="button"
            onClick={handleReviewSubmit}
            disabled={saving || !correctedText.trim() || correctedText === element.text}
            className="rounded bg-[hsl(var(--color-primary))] px-3 py-1.5 text-xs font-medium text-[hsl(var(--color-primary-foreground))] hover:bg-[hsl(var(--color-primary-hover))] disabled:cursor-not-allowed disabled:opacity-50"
          >
            {saving ? 'Saving…' : 'Submit review'}
          </button>
          {saved && (
            <span className="text-xs text-[hsl(var(--color-success))]">Saved</span>
          )}
        </div>
        {error && (
          <p className="mt-1 text-xs text-[hsl(var(--color-danger))]">{error}</p>
        )}
      </div>
    </div>
  );
}
