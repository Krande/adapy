// A virtualised, sortable table of topology entities: hovering a row pre-highlights it, a click
// selects it (Shift / Ctrl toggle, as in the view), a double click frames it. Shared by the
// partition mode's Cells and Faces tabs and its unmeshed-cells list, and meant for the
// mesh-quality inspector's worst-N table too. Only the rows in view are rendered (thousands of
// cells or faces stay cheap).

import React, { useMemo, useRef, useState } from "react";

export interface EntityColumn<R> {
  readonly key: string;
  readonly label: string;
  /** CSS grid track, e.g. "3rem" or "1fr". */
  readonly width: string;
  readonly render: (row: R) => React.ReactNode;
  /** A sort value; a column without one is not sortable. */
  readonly sort?: (row: R) => number | string;
  readonly align?: "left" | "right";
}

export interface EntityTableProps<R> {
  readonly rows: readonly R[];
  readonly columns: readonly EntityColumn<R>[];
  readonly rowKey: (row: R) => string;
  readonly selected?: ReadonlySet<string>;
  readonly onHover?: (row: R | null) => void;
  readonly onSelect?: (row: R, e: React.MouseEvent) => void;
  readonly onFrame?: (row: R) => void;
  /** Px. */
  readonly height?: number;
  readonly empty?: string;
  readonly testId?: string;
}

const ROW = 22;

export function EntityTable<R>({ rows, columns, rowKey, selected, onHover, onSelect, onFrame, height = 260, empty = "Nothing to list", testId }: EntityTableProps<R>) {
  const [scroll, setScroll] = useState(0);
  const [sort, setSort] = useState<{ key: string; dir: 1 | -1 } | null>(null);
  const ref = useRef<HTMLDivElement>(null);
  const sorted = useMemo(() => {
    const col = sort && columns.find((c) => c.key === sort.key);
    if (!col?.sort) return rows;
    const by = col.sort;
    return [...rows].sort((a, b) => {
      const x = by(a);
      const y = by(b);
      return (x < y ? -1 : x > y ? 1 : 0) * sort!.dir;
    });
  }, [rows, columns, sort]);
  const grid = columns.map((c) => c.width).join(" ");
  const first = Math.max(0, Math.floor(scroll / ROW) - 4);
  const last = Math.min(sorted.length, Math.ceil((scroll + height) / ROW) + 4);
  return (
    <div className="flex flex-col min-h-0 text-xs" data-testid={testId}>
      <div className="grid gap-x-2 px-2 py-1 border-b border-gray-700 text-gray-400 select-none" style={{ gridTemplateColumns: grid }}>
        {columns.map((c) => (
          <button
            key={c.key}
            type="button"
            className={`truncate ${c.align === "right" ? "text-right" : "text-left"} ${c.sort ? "hover:text-white" : "cursor-default"}`}
            onClick={() => c.sort && setSort((s) => (s?.key === c.key ? { key: c.key, dir: s.dir === 1 ? -1 : 1 } : { key: c.key, dir: 1 }))}
            title={c.sort ? `Sort by ${c.label}` : c.label}
          >
            {c.label}
            {sort?.key === c.key ? (sort.dir === 1 ? " ▲" : " ▼") : ""}
          </button>
        ))}
      </div>
      {sorted.length === 0 ? (
        <div className="px-2 py-3 text-gray-500">{empty}</div>
      ) : (
        <div ref={ref} className="overflow-y-auto" style={{ height }} onScroll={(e) => setScroll(e.currentTarget.scrollTop)} onMouseLeave={() => onHover?.(null)}>
          <div style={{ height: sorted.length * ROW, position: "relative" }}>
            {sorted.slice(first, last).map((row, i) => {
              const key = rowKey(row);
              const on = selected?.has(key);
              return (
                <div
                  key={key}
                  role="row"
                  aria-selected={on}
                  className={`grid gap-x-2 px-2 items-center cursor-pointer select-none ${on ? "bg-cyan-900/60 text-white" : "hover:bg-gray-700/60"}`}
                  style={{ gridTemplateColumns: grid, position: "absolute", top: (first + i) * ROW, left: 0, right: 0, height: ROW }}
                  onMouseEnter={() => onHover?.(row)}
                  onClick={(e) => onSelect?.(row, e)}
                  onDoubleClick={() => onFrame?.(row)}
                >
                  {columns.map((c) => (
                    <div key={c.key} className={`truncate ${c.align === "right" ? "text-right tabular-nums" : ""}`}>
                      {c.render(row)}
                    </div>
                  ))}
                </div>
              );
            })}
          </div>
        </div>
      )}
    </div>
  );
}

export default EntityTable;
