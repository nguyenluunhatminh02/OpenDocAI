'use client';

import { useState } from 'react';

export interface BBox {
  x0: number;
  y0: number;
  x1: number;
  y1: number;
  coordinate_space?: string;
  origin?: string;
}

export interface PageElement {
  id: string;
  type: string;
  text?: string;
  reading_order?: number;
  bbox?: BBox;
  confidence?: number;
}

export interface Page {
  page_number: number;
  width: number;
  height: number;
  elements: PageElement[];
}

interface PageViewerProps {
  page: Page;
}

const TYPE_COLORS: Record<string, string> = {
  text: 'bg-blue-500/20 border-blue-500',
  heading: 'bg-purple-500/20 border-purple-500',
  paragraph: 'bg-green-500/20 border-green-500',
  table: 'bg-orange-500/20 border-orange-500',
  image: 'bg-pink-500/20 border-pink-500',
  figure: 'bg-pink-500/20 border-pink-500',
  list: 'bg-cyan-500/20 border-cyan-500',
  code: 'bg-yellow-500/20 border-yellow-500',
  formula: 'bg-red-500/20 border-red-500',
  default: 'bg-gray-500/20 border-gray-500',
};

function getColorForType(type: string): string {
  return TYPE_COLORS[type.toLowerCase()] || TYPE_COLORS.default;
}

function clamp(value: number, min = 0, max = 1): number {
  if (!Number.isFinite(value)) return min;
  return Math.min(max, Math.max(min, value));
}

export default function PageViewer({ page }: PageViewerProps) {
  const [hoveredElement, setHoveredElement] = useState<string | null>(null);
  const [selectedElement, setSelectedElement] = useState<string | null>(null);

  // Guard against missing/invalid dimensions; fall back to a 4:3 page.
  const width = page.width > 0 ? page.width : 3;
  const height = page.height > 0 ? page.height : 4;
  const paddingBottom = `${(height / width) * 100}%`;

  const positionedElements = page.elements.filter(
    (element): element is PageElement & { bbox: BBox } =>
      Boolean(
        element.bbox &&
          Number.isFinite(element.bbox.x0) &&
          Number.isFinite(element.bbox.y0) &&
          Number.isFinite(element.bbox.x1) &&
          Number.isFinite(element.bbox.y1),
      ),
  );
  const unpositionedCount = page.elements.length - positionedElements.length;

  const handleElementClick = (id: string) => {
    setSelectedElement(selectedElement === id ? null : id);
  };

  return (
    <div className="w-full max-w-4xl mx-auto">
      <div className="mb-4 text-sm text-[hsl(var(--color-muted-foreground))]">
        Page {page.page_number} &bull; {page.width} &times; {page.height} &bull;{' '}
        {page.elements.length} elements
        {unpositionedCount > 0 && (
          <span className="ml-2 text-[hsl(var(--color-warning))]">
            ({unpositionedCount} without position)
          </span>
        )}
      </div>

      <div
        className="relative w-full surface overflow-hidden"
        style={{ paddingBottom }}
      >
        {/* Page background */}
        <div className="absolute inset-0 bg-white dark:bg-gray-900" />

        {/* Elements overlay */}
        {positionedElements.map((element) => {
          const { bbox } = element;
          const x0 = clamp(bbox.x0);
          const y0 = clamp(bbox.y0);
          const x1 = clamp(bbox.x1);
          const y1 = clamp(bbox.y1);
          const left = `${x0 * 100}%`;
          const top = `${y0 * 100}%`;
          const boxWidth = `${Math.max(0, x1 - x0) * 100}%`;
          const boxHeight = `${Math.max(0, y1 - y0) * 100}%`;

          const isHovered = hoveredElement === element.id;
          const isSelected = selectedElement === element.id;
          const colorClass = getColorForType(element.type);
          const ringClass = isSelected
            ? 'ring-2 ring-[hsl(var(--color-primary))]'
            : isHovered
              ? 'ring-2 ring-[hsl(var(--color-accent))]'
              : '';

          return (
            <div
              key={element.id}
              className={`absolute border-2 rounded-sm cursor-pointer transition-shadow ${colorClass} ${ringClass}`}
              style={{
                left,
                top,
                width: boxWidth,
                height: boxHeight,
              }}
              onMouseEnter={() => setHoveredElement(element.id)}
              onMouseLeave={() => setHoveredElement(null)}
              onClick={() => handleElementClick(element.id)}
              role="button"
              tabIndex={0}
              aria-pressed={isSelected}
              aria-label={`${element.type} element${element.text ? ': ' + element.text.slice(0, 50) : ''}`}
              onKeyDown={(e) => {
                if (e.key === 'Enter' || e.key === ' ') {
                  e.preventDefault();
                  handleElementClick(element.id);
                }
              }}
            >
              {/* Tooltip on hover */}
              {(isHovered || isSelected) && element.text && (
                <div className="absolute left-0 bottom-full mb-2 px-3 py-2 bg-gray-900 dark:bg-gray-100 text-white dark:text-gray-900 text-xs rounded shadow-lg max-w-xs break-words z-10 pointer-events-none">
                  <div className="font-semibold mb-1">
                    {element.type}
                    {element.confidence !== undefined && (
                      <span className="ml-2 opacity-75">
                        ({(element.confidence * 100).toFixed(1)}%)
                      </span>
                    )}
                  </div>
                  <div className="line-clamp-3">{element.text}</div>
                </div>
              )}
            </div>
          );
        })}
      </div>

      {/* Selected element details */}
      {selectedElement && (
        <div className="mt-4 p-4 surface">
          {(() => {
            const element = page.elements.find((e) => e.id === selectedElement);
            if (!element) return null;
            return (
              <div>
                <h3 className="text-lg font-semibold mb-2">Element Details</h3>
                <div className="space-y-2 text-sm">
                  <div>
                    <span className="font-medium">Type:</span> {element.type}
                  </div>
                  {element.text && (
                    <div>
                      <span className="font-medium">Text:</span>
                      <p className="mt-1 p-2 bg-[hsl(var(--color-surface-muted))] rounded break-words">
                        {element.text}
                      </p>
                    </div>
                  )}
                  {element.confidence !== undefined &&
                    Number.isFinite(element.confidence) && (
                      <div>
                        <span className="font-medium">Confidence:</span>{' '}
                        {(element.confidence * 100).toFixed(1)}%
                      </div>
                    )}
                  {element.bbox && (
                    <div>
                      <span className="font-medium">BBox:</span> (
                      {element.bbox.x0.toFixed(3)}, {element.bbox.y0.toFixed(3)}) &rarr; (
                      {element.bbox.x1.toFixed(3)}, {element.bbox.y1.toFixed(3)})
                    </div>
                  )}
                  {element.reading_order !== undefined && (
                    <div>
                      <span className="font-medium">Reading Order:</span>{' '}
                      {element.reading_order}
                    </div>
                  )}
                </div>
              </div>
            );
          })()}
        </div>
      )}
    </div>
  );
}
