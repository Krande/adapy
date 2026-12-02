// The value box of an attribute filter: a text input with a dropdown of the key's values, a page at
// a time (`assets/valueSuggestions.ts`). The list is virtualised, so a key with thousands of values
// scrolls as smoothly as one with five, and only the rows on screen exist in the DOM.
//
// Keyboard: ArrowDown opens the list and moves down, ArrowUp moves up (back to the input from the
// first row), PageDown / PageUp move ten rows, Enter picks the highlighted value (or, with none
// highlighted, runs the search), Escape closes the list, Tab leaves it.

import React, { useEffect, useRef, useState, useSyncExternalStore } from "react";
import { useVirtualizer } from "@tanstack/react-virtual";

import type { SearchValueCount } from "@/services/api/attributeSearch";
import {
  dropdownNotice,
  EMPTY_PAGER_STATE,
  moveActive,
  type ValuePager,
  type ValuePagerState,
} from "@/assets/valueSuggestions";

const ROW_PX = 24;
const LIST_MAX_PX = 240;
const PAGE_ROWS = 10;

const valueText = (v: SearchValueCount["value"]) => (typeof v === "string" ? v : String(v));

/** The line under the rows: why the list is empty, still loading, or only a sample. Exported for
 *  tests (the virtual rows need a real layout; this does not). */
export const ValueListFooter: React.FC<{ state: ValuePagerState }> = ({ state }) => {
  const notice = dropdownNotice(state);
  const tone = notice?.kind === "error" ? "text-red-300" : "text-gray-400";
  return (
    <>
      {notice && (
        <div className={`px-2 py-1 text-xs ${tone}`} data-value-notice={notice.kind}>
          {notice.text}
        </div>
      )}
      {state.loaded && state.loading && state.items.length > 0 && (
        <div className="px-2 py-1 text-[11px] text-gray-500" data-value-notice="more">
          Loading more…
        </div>
      )}
      {state.loaded && state.partial && (
        <div className="px-2 py-1 text-[11px] text-amber-300" data-value-notice="partial" title="Some large collections were not read in time">
          Sampled: some values may be missing
        </div>
      )}
    </>
  );
};

export const ValueCombobox: React.FC<{
  id: string;
  pager: ValuePager | null;
  /** The whole text of the box. */
  value: string;
  /** The part of it the list is for (a list operator's last item). */
  query: string;
  placeholder?: string;
  onInput: (text: string) => void;
  onPick: (picked: SearchValueCount) => void;
  onSubmit: () => void;
  className?: string;
}> = ({ id, pager, value, query, placeholder, onInput, onPick, onSubmit, className }) => {
  const state = useSyncExternalStore(
    pager?.subscribe ?? noopSubscribe,
    pager?.getSnapshot ?? emptySnapshot,
    pager?.getSnapshot ?? emptySnapshot,
  );
  const [open, setOpen] = useState(false);
  const [active, setActive] = useState(-1);
  const listRef = useRef<HTMLDivElement | null>(null);
  const items = state.items;

  useEffect(() => {
    pager?.setPrefix(query);
    setActive(-1);
  }, [pager, query]);

  const virtualizer = useVirtualizer({
    count: items.length,
    getScrollElement: () => listRef.current,
    estimateSize: () => ROW_PX,
    overscan: 8,
    initialRect: { width: 0, height: LIST_MAX_PX },
  });
  const rows = virtualizer.getVirtualItems();
  const lastShown = rows.length ? rows[rows.length - 1].index : -1;
  // Near the end of what is loaded: the next page.
  useEffect(() => {
    if (open && lastShown >= 0) pager?.maybeLoadMore(lastShown);
  }, [open, lastShown, items.length, pager]);

  const show = () => {
    if (!pager) return;
    pager.open();
    setOpen(true);
  };
  const hide = () => {
    pager?.close();
    setOpen(false);
    setActive(-1);
  };
  const pick = (s: SearchValueCount) => {
    onPick(s);
    hide();
  };
  const move = (delta: number) => {
    const next = moveActive(active, delta, items.length);
    setActive(next);
    if (next >= 0) virtualizer.scrollToIndex(next, { align: "auto" });
  };

  const onKeyDown = (e: React.KeyboardEvent<HTMLInputElement>) => {
    switch (e.key) {
      case "ArrowDown":
      case "PageDown":
        e.preventDefault();
        if (!open) show();
        else move(e.key === "PageDown" ? PAGE_ROWS : 1);
        return;
      case "ArrowUp":
      case "PageUp":
        if (!open) return;
        e.preventDefault();
        move(e.key === "PageUp" ? -PAGE_ROWS : -1);
        return;
      case "Enter":
        e.preventDefault();
        if (open && active >= 0 && items[active]) pick(items[active]);
        else {
          hide();
          onSubmit();
        }
        return;
      case "Escape":
        if (open) {
          e.preventDefault();
          e.stopPropagation();
          hide();
        }
        return;
      case "Tab":
        hide();
        return;
    }
  };

  const listId = `${id}-list`;
  const optionId = (i: number) => `${id}-opt-${i}`;
  return (
    <div className="relative flex-1 min-w-0">
      <input
        aria-label="Value"
        role="combobox"
        aria-autocomplete="list"
        aria-expanded={open}
        aria-controls={listId}
        aria-activedescendant={open && active >= 0 ? optionId(active) : undefined}
        autoComplete="off"
        className={className}
        placeholder={placeholder}
        value={value}
        onChange={(e) => {
          onInput(e.target.value);
          if (!open) show();
        }}
        onFocus={show}
        onClick={show}
        onBlur={hide}
        onKeyDown={onKeyDown}
      />
      {open && pager && (
        <div
          className="absolute left-0 right-0 z-30 mt-1 rounded-md border border-gray-700 bg-gray-900 shadow-xl"
          // Dragging the scrollbar must not take the focus from the input (its blur closes the list).
          onMouseDown={(e) => e.preventDefault()}
        >
          <div
            ref={listRef}
            id={listId}
            role="listbox"
            aria-label="Values"
            className="overflow-auto"
            style={{ maxHeight: LIST_MAX_PX, height: items.length ? Math.min(LIST_MAX_PX, items.length * ROW_PX) : undefined }}
          >
            <div style={{ height: virtualizer.getTotalSize(), position: "relative" }}>
              {rows.map((r) => {
                const s = items[r.index];
                const text = valueText(s.value);
                return (
                  <div
                    key={r.key}
                    id={optionId(r.index)}
                    role="option"
                    aria-selected={r.index === active}
                    title={text}
                    className={`absolute left-0 right-0 flex items-center gap-2 px-2 text-xs cursor-pointer ${
                      r.index === active ? "bg-blue-500/30 text-white" : "text-gray-100 hover:bg-gray-800"
                    }`}
                    style={{ top: r.start, height: ROW_PX }}
                    // mousedown, not click: the input keeps its focus, so it does not blur and close first.
                    onMouseDown={(e) => {
                      e.preventDefault();
                      pick(s);
                    }}
                    onMouseEnter={() => setActive(r.index)}
                  >
                    <span className="truncate flex-1">{text}</span>
                    <span className="shrink-0 text-[10px] text-gray-500">{s.count.toLocaleString()}</span>
                  </div>
                );
              })}
            </div>
          </div>
          <ValueListFooter state={state} />
        </div>
      )}
    </div>
  );
};

const noopSubscribe = () => () => {};
const emptySnapshot = () => EMPTY_PAGER_STATE;

export default ValueCombobox;
