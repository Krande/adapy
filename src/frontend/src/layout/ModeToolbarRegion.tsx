// The region of a header a mode's toolbars live in. Core owns it so every composed shell gets the
// same behaviour: the region takes the room that is left (`flex: 1`, `min-width: 0`), the toolbars
// sit left-aligned in it, and when they do not fit, ONLY the overflowing trailing toolbars fold
// behind a "»" button into a wrapping popover -- never duplicating items already visible in the
// main row, and never pushing what sits beside the region. What a mode wants at the far right
// (`end`) sits outside the clip.

import React from "react";

/** The "more" popover's look (also OverflowRow's panel). */
export const MORE_POPOVER =
  "absolute right-0 top-full z-50 flex max-w-[90vw] flex-wrap items-center gap-1 rounded-sm border p-1 shadow-lg " +
  "border-[var(--ada-window-border,#374151)] bg-[var(--ada-window-header-bg,#1f2937)] text-[var(--ada-window-header-text,#f3f4f6)]";

/** Does `el` hold more than it shows (sideways)? */
export const overflows = (el: {scrollWidth: number; clientWidth: number}): boolean => el.scrollWidth > el.clientWidth + 1;

export interface ModeToolbarItem {
  readonly id: string;
  readonly content: React.ReactNode;
}

/** How many leading toolbar items fit completely inside `availableWidth` (px). When all items fit,
 *  returns `widths.length` (no "»" button needed); otherwise reserves `moreWidth` px so the "»"
 *  button never clips, and every item from the returned index onward moves into the popover.
 *  Always keeps at least 1 item visible when `widths` is non-empty so a monolithic toolbar never
 *  unmounts or collapses a shrink-to-fit host container to zero width. */
export function fitToolbarPrefix(
  widths: readonly number[],
  availableWidth: number,
  gap = 12,
  moreWidth = 28,
): number {
  if (!widths.length) return 0;
  if (widths.length === 1) return 1;
  let total = 0;
  for (let i = 0; i < widths.length; i++) total += widths[i] + (i > 0 ? gap : 0);
  if (total <= availableWidth + 1) return widths.length;
  const budget = Math.max(0, availableWidth - moreWidth - gap);
  let used = 0;
  let count = 0;
  for (let i = 0; i < widths.length; i++) {
    const need = widths[i] + (count > 0 ? gap : 0);
    if (used + need > budget + 1) break;
    used += need;
    count++;
  }
  return Math.max(1, count);
}

const DIVIDER = <span aria-hidden="true" className="mx-0.5 h-4 w-px shrink-0 bg-white/20" />;

export const ModeToolbarRegion: React.FC<{
  children?: React.ReactNode;
  /** Discrete toolbar groups in display order. When provided, only items that do not fit in the
   *  main row move into the "More tools" popover (zero duplicates, zero clipped halves). */
  items?: readonly ModeToolbarItem[];
  /** Drawn at the region's far right, outside the clip: never folded into the "»" popover. */
  end?: React.ReactNode;
  className?: string;
}> = ({children, items, end, className = ""}) => {
  const regionRef = React.useRef<HTMLDivElement>(null);
  const clip = React.useRef<HTMLDivElement>(null);
  const rowRef = React.useRef<HTMLDivElement>(null);
  const popoverRef = React.useRef<HTMLDivElement>(null);
  const widthsRef = React.useRef(new Map<string, number>());

  const [over, setOver] = React.useState(false);
  const [visibleCount, setVisibleCount] = React.useState<number>(items ? items.length : 0);
  const [open, setOpen] = React.useState(false);

  const itemKey = items ? items.map((x) => x.id).join("\u0000") : "";

  // Reset visible count when the set of toolbar items changes (mode switch) so every new item
  // gets measured in the row on its first layout pass.
  React.useLayoutEffect(() => {
    if (items) setVisibleCount(items.length);
  }, [itemKey]);

  const useItems = !!(items && items.length > 1);
  const fallbackContent = items && items.length === 1 ? items[0].content : children;

  const measureRef = React.useRef<() => void>(() => {});
  measureRef.current = () => {
    const el = clip.current;
    if (!el) return;
    if (useItems && rowRef.current) {
      for (const node of rowRef.current.querySelectorAll<HTMLElement>(":scope > [data-toolbar-item-id]")) {
        const id = node.getAttribute("data-toolbar-item-id");
        if (id && node.offsetWidth > 0) widthsRef.current.set(id, node.offsetWidth);
      }
      if (popoverRef.current) {
        for (const node of popoverRef.current.querySelectorAll<HTMLElement>(":scope > [data-toolbar-item-id]")) {
          const id = node.getAttribute("data-toolbar-item-id");
          if (id && node.offsetWidth > 0) widthsRef.current.set(id, node.offsetWidth);
        }
      }
      if (el.clientWidth <= 0) return;
      const widths = items!.map((it) => widthsRef.current.get(it.id) ?? 0);
      const fit = fitToolbarPrefix(widths, el.clientWidth, 14, 28);
      setVisibleCount((prev) => (prev === fit ? prev : fit));
      setOver(fit < items!.length);
      return;
    }
    setOver(overflows(el));
  };

  React.useLayoutEffect(() => {
    measureRef.current();
  });

  React.useEffect(() => {
    const el = clip.current;
    if (!el || typeof ResizeObserver === "undefined") return;
    const ro = new ResizeObserver(() => measureRef.current());
    ro.observe(el);
    if (rowRef.current) {
      ro.observe(rowRef.current);
      for (const c of Array.from(rowRef.current.children)) ro.observe(c);
    } else if (el.firstElementChild) {
      ro.observe(el.firstElementChild);
    }
    return () => ro.disconnect();
  }, [itemKey, visibleCount]);

  React.useEffect(() => {
    if (!over) setOpen(false);
  }, [over]);

  // Close the "More tools" popover on outside click or Escape.
  React.useEffect(() => {
    if (!open) return;
    const onDown = (e: PointerEvent) => {
      if (!regionRef.current?.contains(e.target as Node)) setOpen(false);
    };
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") setOpen(false);
    };
    window.addEventListener("pointerdown", onDown, true);
    window.addEventListener("keydown", onKey);
    return () => {
      window.removeEventListener("pointerdown", onDown, true);
      window.removeEventListener("keydown", onKey);
    };
  }, [open]);

  const clampedCount = useItems ? Math.min(visibleCount, items!.length) : 0;
  const shownItems = useItems ? items!.slice(0, clampedCount) : null;
  const hiddenItems = useItems ? items!.slice(clampedCount) : null;

  return (
    <div ref={regionRef} className={`relative flex min-w-0 flex-1 items-center ${className}`} data-mode-toolbar-region="">
      <div ref={clip} className="flex min-w-0 flex-1 items-center gap-2 overflow-hidden" data-mode-toolbar-clip="">
        {useItems ? (
          <div ref={rowRef} className="flex shrink-0 items-center gap-1" data-mode-toolbars="">
            {shownItems!.map((it, i) => (
              <React.Fragment key={it.id}>
                {i > 0 && DIVIDER}
                <div className="flex shrink-0 items-center" data-toolbar-item-id={it.id}>
                  {it.content}
                </div>
              </React.Fragment>
            ))}
          </div>
        ) : (
          <div className="flex shrink-0 items-center gap-2">{fallbackContent}</div>
        )}
      </div>

      {over && (
        <button
          type="button"
          className="ml-1 shrink-0 rounded-sm px-1.5 py-0.5 text-xs hover:bg-white/10"
          aria-label="More tools"
          title="More tools"
          aria-expanded={open}
          data-mode-toolbar-more=""
          onClick={() => setOpen((v) => !v)}
        >
          »
        </button>
      )}
      {over && open && (
        <div ref={popoverRef} className={MORE_POPOVER} role="group" aria-label="More tools" data-mode-toolbar-popover="">
          {useItems
            ? hiddenItems!.map((it, i) => (
                <React.Fragment key={it.id}>
                  {i > 0 && DIVIDER}
                  <div className="flex shrink-0 items-center" data-toolbar-item-id={it.id}>
                    {it.content}
                  </div>
                </React.Fragment>
              ))
            : fallbackContent}
        </div>
      )}
      {end != null && end !== false && (
        <div className="ml-auto flex shrink-0 items-center gap-2 pl-2" data-mode-toolbar-end="">
          {end}
        </div>
      )}
    </div>
  );
};
