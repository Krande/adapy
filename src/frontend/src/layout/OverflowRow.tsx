// A one-line toolbar row that never scrolls: the items that do not fit move, lowest priority first,
// into a "More" panel under a button at the row's end. The button is there only while something is
// moved. Each item is rendered in ONE place at a time (the row or the panel), with the same
// handlers and store state, told where it is (`render(place)`) so it can lay itself out for it.
//
// `ModeToolbarRegion` clips its toolbars as a whole; this one folds item by item, by priority.

import React from "react";

import { MORE_POPOVER } from "./ModeToolbarRegion";

export interface OverflowItem {
  readonly id: string;
  /** Higher stays in the row longer. */
  readonly priority: number;
  readonly render: (place: "row" | "panel") => React.ReactNode;
}

/** The ids that do not fit in `available` px: lowest priority first, trailing first among equals.
 *  `widths` in item order (gaps between items included by `gap`); room for the More button is kept
 *  only when something moves. */
export function fitRow(items: readonly { id: string; priority: number; width: number }[], available: number, gap: number, moreWidth: number): Set<string> {
  const total = (xs: readonly { width: number }[]) => xs.reduce((n, x) => n + x.width, 0) + Math.max(0, xs.length - 1) * gap;
  const out = new Set<string>();
  if (total(items) <= available) return out;
  const order = items.map((x, i) => ({ ...x, i })).sort((a, b) => a.priority - b.priority || b.i - a.i);
  let kept = [...items];
  for (const x of order) {
    if (kept.length && total(kept) + gap + moreWidth <= available) break;
    out.add(x.id);
    kept = kept.filter((k) => k.id !== x.id);
  }
  return out;
}

/** The controls under `root` that take focus, in order. */
function focusables(root: Element | null): HTMLElement[] {
  const out: HTMLElement[] = [];
  const walk = (n: Element) => {
    for (const c of Array.from(n.childNodes)) {
      if (c.nodeType !== 1) continue;
      const el = c as HTMLElement;
      if (["BUTTON", "SELECT", "INPUT", "TEXTAREA"].includes(el.tagName) && !(el as HTMLButtonElement).disabled) out.push(el);
      walk(el);
    }
  };
  if (root) walk(root);
  return out;
}

export function OverflowRow({
  items,
  gap = 8,
  className = "",
  buttonClassName = "",
  testId,
}: {
  items: readonly OverflowItem[];
  gap?: number;
  className?: string;
  buttonClassName?: string;
  testId?: string;
}) {
  const row = React.useRef<HTMLDivElement>(null);
  const moreBtn = React.useRef<HTMLButtonElement>(null);
  const panel = React.useRef<HTMLDivElement>(null);
  const widths = React.useRef(new Map<string, number>());
  const [moved, setMoved] = React.useState<Set<string>>(new Set());
  const [open, setOpen] = React.useState(false);

  const measure = React.useCallback(() => {
    const el = row.current;
    if (!el) return;
    for (const c of Array.from(el.childNodes) as HTMLElement[]) {
      const id = c.getAttribute?.("data-overflow-id");
      if (id && c.offsetWidth) widths.current.set(id, c.offsetWidth);
    }
    const style = typeof getComputedStyle === "function" ? getComputedStyle(el) : null;
    const available = el.clientWidth - (parseFloat(style?.paddingLeft ?? "") || 0) - (parseFloat(style?.paddingRight ?? "") || 0);
    const list = items.map((x) => ({ id: x.id, priority: x.priority, width: widths.current.get(x.id) ?? 0 }));
    const next = fitRow(list, available, gap, (moreBtn.current?.offsetWidth || 48) + 4);
    setMoved((prev) => (prev.size === next.size && [...next].every((x) => prev.has(x)) ? prev : next));
  }, [items, gap]);

  // Measure after every render (item widths change with their content) and on resize.
  const latest = React.useRef(measure);
  latest.current = measure;
  React.useLayoutEffect(() => measure());
  React.useEffect(() => {
    const el = row.current;
    if (!el || typeof ResizeObserver === "undefined") return;
    const ro = new ResizeObserver(() => latest.current());
    ro.observe(el);
    for (const c of Array.from(el.childNodes)) if (c.nodeType === 1) ro.observe(c as Element);
    return () => ro.disconnect();
  }, [moved, items.length]);

  React.useEffect(() => {
    if (!moved.size) setOpen(false);
  }, [moved]);

  // Open: focus the first control, keep Tab inside, Escape / an outside press close.
  React.useEffect(() => {
    if (!open) return;
    focusables(panel.current)[0]?.focus();
    const onDown = (e: PointerEvent) => {
      const t = e.target as Node;
      if (!panel.current?.contains(t) && !moreBtn.current?.contains(t)) setOpen(false);
    };
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") {
        e.stopPropagation();
        setOpen(false);
        moreBtn.current?.focus();
      } else if (e.key === "Tab" && panel.current) {
        const f = focusables(panel.current);
        if (!f.length) return;
        const i = f.indexOf(document.activeElement as HTMLElement);
        if (e.shiftKey && i <= 0) {
          e.preventDefault();
          f[f.length - 1].focus();
        } else if (!e.shiftKey && i === f.length - 1) {
          e.preventDefault();
          f[0].focus();
        }
      }
    };
    window.addEventListener("pointerdown", onDown, { capture: true });
    window.addEventListener("keydown", onKey, { capture: true });
    return () => {
      window.removeEventListener("pointerdown", onDown, { capture: true });
      window.removeEventListener("keydown", onKey, { capture: true });
    };
  }, [open]);

  return (
    <div className={`relative flex min-w-0 items-center ${className}`} data-testid={testId}>
      <div ref={row} className="flex min-w-0 flex-1 flex-nowrap items-center overflow-hidden whitespace-nowrap" style={{ gap }} data-overflow-row="">
        {items.map((x) =>
          moved.has(x.id) ? null : (
            <div key={x.id} className="flex shrink-0 items-center" data-overflow-id={x.id}>
              {x.render("row")}
            </div>
          ),
        )}
      </div>
      {moved.size ? (
        <button
          ref={moreBtn}
          type="button"
          className={`ml-1 shrink-0 ${buttonClassName}`}
          aria-haspopup="true"
          aria-expanded={open}
          onClick={() => setOpen((v) => !v)}
          data-testid="overflow-more"
          title={`${moved.size} more`}
        >
          More ▾
        </button>
      ) : null}
      {open && moved.size ? (
        <div
          ref={panel}
          className={`${MORE_POPOVER} mt-1 flex-col !items-stretch`}
          role="dialog"
          aria-label="More tools"
          data-testid="overflow-panel"
          // A button's action closes the panel; fields (select, input, checkbox) keep it open.
          onClick={(e) => {
            const up = (pred: (el: HTMLElement) => boolean) => {
              for (let n = e.target as HTMLElement | null; n && n !== e.currentTarget; n = n.parentNode as HTMLElement | null) if (pred(n)) return true;
              return false;
            };
            if (up((n) => n.tagName === "BUTTON") && !up((n) => n.getAttribute?.("data-keep-open") != null)) setOpen(false);
          }}
        >
          {items
            .filter((x) => moved.has(x.id))
            .map((x) => (
              <div key={x.id} className="flex flex-wrap items-center gap-1" data-overflow-id={x.id}>
                {x.render("panel")}
              </div>
            ))}
        </div>
      ) : null}
    </div>
  );
}
