'use client';

import { useState } from 'react';
import type { Page, Element } from '@/lib/types';

export interface PageViewerProps {
  page: Page;
  imageUrl?: string | null;
  selectedElementId?: string | null;
  onSelectElement?: (element: Element | null) => void;
}

const TYPE_COLORS: Record<string, string> = {
  title: 'bg-purple-500/20 border-purple-500',
  section_heading: 'bg-purple-400/20 border-purple-400',
  paragraph: 'bg-green-500/20 border-green-500',
  list: 'bg-cyan-500/20 border-cyan-500',
  list_item: 'bg-cyan-400/20 border-cyan-400',
  table: 'bg-orange-500/20 border-orange-500',
  table_row: 'bg-orange-400/15 border-orange-400',
  table_cell: 'bg-orange-300/15 border-orange-300',
  figure: 'bg-pink-500/20 border-pink-500',
  image: 'bg-pink-400/20 border-pink-400',
  caption: 'bg-indigo-400/20 border-indigo-400',
  formula: 'bg-red-500/20 border-red-500',
  header: 'bg-gray-400/20 border-gray-400',
  footer: 'bg-gray-400/20 border-gray-400',
  footnote: 'bg-yellow-500/20 border-yellow-500',
  page_number: 'bg-gray-300/20 border-gray-300',
  key_value: 'bg-teal-500/20 border-teal-500',
  unknown: 'bg-gray-500/20 border-gray-500',
};

function getColorForType(type: string): string {
  return TYPE_COLORS[type] ?? TYPE_COLORS.unknown;
}

function clamp(value: number, min = 0, max = 1): number {
  if (!Number.isFinite(value)) return min;
  return Math.min(max, Math.max(min, value));
}

export default function PageViewer({
  page,
  imageUrl,
  selectedElementId,
  onSelectElement,
}: PageViewerProps) {
  const [hoveredId, setHoveredId] = useState<string | null>(null);

  const width = page.width > 0 ? page.width : 3;
  const height = page.height > 0 ? page.height : 4;
  const paddingBottom = `${(height / width) * 100}%`;

  const positionedElements = page.elements.filter(
    (el): el is Element =>
      Boolean(
        el.bbox &&
          Number.isFinite(el.bbox.x0) &&
          Number.isFinite(el.bbox.y0) &&
          Number.isFinite(el.bbox.x1) &&
          Number.isFinite(el.bbox.y1),
      ),
  );
  const unpositionedCount = page.elements.length - positionedElements.length;

  const handleClick = (element: Element) => {
    if (selectedElementId === element.id) {
      onSelectElement?.(null);
    } else {
      onSelectElement?.(element);
    }
  };

  return (
    <div className="w-full">
      <div className="mb-2 text-xs text-[hsl(var(--color-muted-foreground))]">
        Page {page.page_number} &bull; {page.width} &times; {page.height} &bull;{' '}
        {page.elements.length} elements
        {unpositionedCount > 0 && (
          <span className="ml-2 text-[hsl(var(--color-warning))]">
            ({unpositionedCount} without position)
          </span>
        )}
      </div>

      <div
        className="relative w-full overflow-hidden rounded-lg border border-[hsl(var(--color-border))] bg-white shadow-sm"
        style={{ paddingBottom }}
      >
        {imageUrl ? (
          <img
            src={imageUrl}
            alt={`Page ${page.page_number}`}
            className="absolute inset-0 h-full w-full object-contain"
          />
        ) : (
          <div className="absolute inset-0 bg-white" />
        )}

        {positionedElements.map((element) => {
          const { bbox } = element;
          const isNormalized =
            bbox.coordinate_space === 'normalized_0_1' ||
            !bbox.coordinate_space;

          let x0: number, y0: number, x1: number, y1: number;
          if (isNormalized) {
            x0 = clamp(bbox.x0);
            y0 = clamp(bbox.y0);
            x1 = clamp(bbox.x1);
            y1 = clamp(bbox.y1);
          } else {
            x0 = clamp(bbox.x0 / width);
            y0 = clamp(bbox.y0 / height);
            x1 = clamp(bbox.x1 / width);
            y1 = clamp(bbox.y1 / height);
          }

          const left = `${x0 * 100}%`;
          const top = `${y0 * 100}%`;
          const boxWidth = `${Math.max(0, x1 - x0) * 100}%`;
          const boxHeight = `${Math.max(0, y1 - y0) * 100}%`;

          const isHovered = hoveredId === element.id;
          const isSelected = selectedElementId === element.id;
          const colorClass = getColorForType(element.type);
          const ringClass = isSelected
            ? 'ring-2 ring-[hsl(var(--color-primary))]'
            : isHovered
              ? 'ring-2 ring-[hsl(var(--color-accent))]'
              : '';

          return (
            <div
              key={element.id}
              className={`absolute cursor-pointer rounded-sm border-2 transition-shadow ${colorClass} ${ringClass}`}
              style={{ left, top, width: boxWidth, height: boxHeight }}
              onMouseEnter={() => setHoveredId(element.id)}
              onMouseLeave={() => setHoveredId(null)}
              onClick={() => handleClick(element)}
              role="button"
              tabIndex={0}
              aria-pressed={isSelected}
              aria-label={`${element.type} element${element.text ? ': ' + element.text.slice(0, 50) : ''}`}
              onKeyDown={(e) => {
                if (e.key === 'Enter' || e.key === ' ') {
                  e.preventDefault();
                  handleClick(element);
                }
              }}
            >
              {(isHovered || isSelected) && element.text && (
                <div className="pointer-events-none absolute bottom-full left-0 z-10 mb-1 max-w-xs rounded bg-gray-900 px-2 py-1 text-xs text-white shadow-lg">
                  <span className="font-semibold">{element.type}</span>
                  {element.confidence?.value != null && (
                    <span className="ml-1 opacity-75">
                      ({(element.confidence.value * 100).toFixed(0)}%)
                    </span>
                  )}
                  <div className="mt-0.5 line-clamp-2">{element.text}</div>
                </div>
              )}
            </div>
          );
        })}
      </div>
    </div>
  );
}
