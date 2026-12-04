'use client';

import { useCallback, useMemo, useState } from 'react';

const API_BASE = process.env.NEXT_PUBLIC_API_BASE ?? 'http://localhost:8000';

export interface TableCellData {
  id?: string;
  row: number;
  column: number;
  row_span?: number;
  column_span?: number;
  text?: string;
  is_header?: boolean;
}

export interface TableElementData {
  id: string;
  type: string;
  text?: string;
  cells?: TableCellData[];
  [key: string]: unknown;
}

export interface TableReviewProps {
  element: TableElementData;
  runId?: string;
}

interface PlacedCell {
  cell: TableCellData;
  key: string;
  row: number;
  column: number;
  rowSpan: number;
  columnSpan: number;
}

type CellStatus = 'saving' | 'saved' | 'error';

interface Grid {
  rows: PlacedCell[][];
  rowCount: number;
  columnCount: number;
}

function cellKey(cell: TableCellData): string {
  return cell.id ?? `${cell.row}:${cell.column}`;
}

/**
 * Places cells into a real grid, honouring row_span / column_span so that a
 * cell never overlaps another one. Cells are filled in reading order and moved
 * to the next free slot when their declared coordinates are already occupied.
 */
function buildGrid(cells: TableCellData[]): Grid {
  const maxColumn = cells.reduce(
    (max, cell) => Math.max(max, cell.column + Math.max(1, cell.column_span ?? 1)),
    0,
  );

  const sorted = [...cells].sort((a, b) => a.row - b.row || a.column - b.column);
  const occupied = new Set<string>();
  const placed: PlacedCell[] = [];
  let rowCount = 0;
  let columnCount = 0;

  for (const cell of sorted) {
    let row = Math.max(0, cell.row);
    let column = Math.max(0, cell.column);
    let guard = 0;

    while (occupied.has(`${row}:${column}`)) {
      column += 1;
      if (column >= maxColumn) {
        column = Math.max(0, cell.column);
        row += 1;
        guard += 1;
        if (guard > maxColumn + 1024) break;
      }
    }

    const rowSpan = Math.max(1, cell.row_span ?? 1);
    const columnSpan = Math.max(1, cell.column_span ?? 1);

    for (let r = 0; r < rowSpan; r += 1) {
      for (let c = 0; c < columnSpan; c += 1) {
        occupied.add(`${row + r}:${column + c}`);
      }
    }

    placed.push({ cell, key: cellKey(cell), row, column, rowSpan, columnSpan });
    rowCount = Math.max(rowCount, row + rowSpan);
    columnCount = Math.max(columnCount, column + columnSpan);
  }

  const rows: PlacedCell[][] = Array.from({ length: rowCount }, () => []);
  for (const item of placed) {
    rows[item.row].push(item);
  }
  for (const row of rows) {
    row.sort((a, b) => a.column - b.column);
  }

  return { rows, rowCount, columnCount };
}

export default function TableReview({ element, runId }: TableReviewProps) {
  const grid = useMemo(() => buildGrid(element.cells ?? []), [element.cells]);

  const [overrides, setOverrides] = useState<Record<string, string>>({});
  const [editingKey, setEditingKey] = useState<string | null>(null);
  const [draft, setDraft] = useState('');
  const [savingKey, setSavingKey] = useState<string | null>(null);
  const [status, setStatus] = useState<Record<string, CellStatus>>({});
  const [error, setError] = useState<string | null>(null);

  const editable = Boolean(runId);

  const displayText = useCallback(
    (key: string, fallback: string | undefined): string =>
      key in overrides ? overrides[key] : fallback ?? '',
    [overrides],
  );

  const startEdit = useCallback(
    (key: string, currentText: string) => {
      if (!editable || savingKey) return;
      setError(null);
      setEditingKey(key);
      setDraft(currentText);
    },
    [editable, savingKey],
  );

  const cancelEdit = useCallback(() => {
    setEditingKey(null);
    setDraft('');
  }, []);

  const saveEdit = useCallback(
    async (item: PlacedCell) => {
      if (!runId) return;

      const before = item.cell.text ?? '';
      const after = draft;

      if (after === before) {
        setEditingKey(null);
        setDraft('');
        return;
      }

      const key = item.key;
      setSavingKey(key);
      setError(null);
      setStatus((prev) => ({ ...prev, [key]: 'saving' }));

      try {
        const response = await fetch(
          `${API_BASE}/api/v1/runs/${encodeURIComponent(runId)}/review`,
          {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({
              element_id: element.id,
              before: { text: before },
              after: { text: after },
            }),
          },
        );

        if (!response.ok) {
          throw new Error(`Review request failed with status ${response.status}`);
        }

        setOverrides((prev) => ({ ...prev, [key]: after }));
        setStatus((prev) => ({ ...prev, [key]: 'saved' }));
        setEditingKey(null);
        setDraft('');
      } catch (cause) {
        const message =
          cause instanceof Error ? cause.message : 'Review request failed';
        setError(message);
        setStatus((prev) => ({ ...prev, [key]: 'error' }));
      } finally {
        setSavingKey(null);
      }
    },
    [draft, element.id, runId],
  );

  const cellCount = element.cells?.length ?? 0;

  if (cellCount === 0) {
    return (
      <div className="rounded-md border border-dashed border-gray-300 p-4 text-sm text-gray-500">
        No table cells available for this element.
      </div>
    );
  }

  return (
    <div className="w-full">
      <div className="w-full overflow-x-auto">
        <table className="w-full border-collapse text-left text-sm text-gray-800">
          <tbody>
            {grid.rows.map((row, rowIndex) => (
              <tr key={`row-${rowIndex}`} className="align-top">
                {row.map((item) => {
                  const key = item.key;
                  const text = displayText(key, item.cell.text);
                  const isEditing = editingKey === key;
                  const isSaving = savingKey === key;
                  const cellStatus = status[key];
                  const isHeader = item.cell.is_header === true;

                  const chrome = [
                    'border border-gray-300 p-2',
                    rowIndex === 0 ? 'bg-gray-50 font-medium' : '',
                    isEditing ? 'ring-2 ring-blue-500 ring-inset' : '',
                    cellStatus === 'saved' ? 'bg-green-50' : '',
                    cellStatus === 'error' ? 'bg-red-50' : '',
                  ]
                    .filter(Boolean)
                    .join(' ');

                  const content = isEditing ? (
                    <form
                      className="flex flex-col gap-2"
                      onSubmit={(event) => {
                        event.preventDefault();
                        void saveEdit(item);
                      }}
                    >
                      <input
                        type="text"
                        value={draft}
                        autoFocus
                        aria-label={`Edit cell at row ${item.row + 1}, column ${item.column + 1}`}
                        className="w-full rounded border border-gray-300 px-2 py-1 text-sm focus:border-blue-500 focus:outline-none focus:ring-1 focus:ring-blue-500"
                        onChange={(event) => setDraft(event.target.value)}
                        onKeyDown={(event) => {
                          if (event.key === 'Escape') {
                            event.preventDefault();
                            cancelEdit();
                          }
                        }}
                      />
                      <div className="flex gap-2">
                        <button
                          type="submit"
                          disabled={isSaving}
                          className="rounded bg-blue-600 px-2 py-1 text-xs font-medium text-white hover:bg-blue-700 disabled:cursor-not-allowed disabled:opacity-60"
                        >
                          {isSaving ? 'Saving…' : 'Save'}
                        </button>
                        <button
                          type="button"
                          onClick={cancelEdit}
                          disabled={isSaving}
                          className="rounded border border-gray-300 px-2 py-1 text-xs font-medium text-gray-700 hover:bg-gray-100 disabled:cursor-not-allowed disabled:opacity-60"
                        >
                          Cancel
                        </button>
                      </div>
                    </form>
                  ) : editable ? (
                    <button
                      type="button"
                      onClick={() => startEdit(key, text)}
                      className="-m-1 block w-full rounded p-1 text-left hover:bg-blue-50 focus:outline-none focus:ring-2 focus:ring-blue-500 focus:ring-inset"
                      title="Click to edit this cell"
                    >
                      {text.length > 0 ? (
                        <span className="whitespace-pre-wrap break-words">{text}</span>
                      ) : (
                        <span className="text-gray-400">(empty)</span>
                      )}
                    </button>
                  ) : (
                    <span className="whitespace-pre-wrap break-words">
                      {text.length > 0 ? text : ''}
                    </span>
                  );

                  if (isHeader) {
                    return (
                      <th
                        key={key}
                        scope={item.row === 0 ? 'col' : 'row'}
                        rowSpan={item.rowSpan}
                        colSpan={item.columnSpan}
                        className={chrome}
                      >
                        {content}
                      </th>
                    );
                  }

                  return (
                    <td
                      key={key}
                      rowSpan={item.rowSpan}
                      colSpan={item.columnSpan}
                      className={chrome}
                    >
                      {content}
                    </td>
                  );
                })}
              </tr>
            ))}
          </tbody>
        </table>
      </div>

      {error ? (
        <p role="alert" className="mt-2 text-sm text-red-600">
          {error}
        </p>
      ) : null}

      {!runId ? (
        <p className="mt-2 text-xs text-gray-500">
          Editing is unavailable because no processing run was provided.
        </p>
      ) : null}
    </div>
  );
}
