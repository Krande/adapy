// A select whose open list is a listbox as wide as its button (never wider than the panel it sits
// in) with rows of any layout: for options too long for one line. Positioning and dismissal
// (outside press, Escape) are AnchoredPopover's. Keyboard: Enter / Space / ArrowDown open; in the
// list ArrowUp / ArrowDown / Home / End move, Enter picks, Escape closes, Tab leaves.

import React, { useEffect, useRef, useState } from "react";

import { AnchoredPopover } from "./AnchoredPopover";

export interface ListboxOption {
  readonly value: string;
  /** The full text (the row's tooltip, and the button's when picked). */
  readonly title: string;
  /** The row in the list. */
  readonly row: React.ReactNode;
  /** The button's text when picked (truncated). */
  readonly label: string;
}

/** The highlighted row after a key in the list (clamped, no wrap), or null for a key it ignores. */
export function listboxMove(key: string, active: number, count: number): number | null {
  if (!count) return null;
  switch (key) {
    case "ArrowDown":
      return Math.min(count - 1, active + 1);
    case "ArrowUp":
      return Math.max(0, active - 1);
    case "Home":
      return 0;
    case "End":
      return count - 1;
    default:
      return null;
  }
}

export function ListboxSelect({
  options,
  value,
  onChange,
  placeholder,
  disabled,
  testId,
  className = "",
}: {
  options: readonly ListboxOption[];
  value: string | null;
  onChange: (value: string) => void;
  placeholder: string;
  disabled?: boolean;
  testId?: string;
  className?: string;
}) {
  const anchor = useRef<HTMLButtonElement>(null);
  const list = useRef<HTMLDivElement>(null);
  const [open, setOpen] = useState(false);
  const [active, setActive] = useState(0);
  const [width, setWidth] = useState<number | undefined>(undefined);
  const picked = options.find((o) => o.value === value) ?? null;

  const show = () => {
    if (disabled) return;
    setWidth(anchor.current?.offsetWidth || undefined);
    setActive(Math.max(0, options.findIndex((o) => o.value === value)));
    setOpen(true);
  };
  const close = () => {
    setOpen(false);
    anchor.current?.focus?.();
  };
  const pick = (i: number) => {
    const o = options[i];
    if (!o) return;
    setOpen(false);
    if (o.value !== value) onChange(o.value);
  };
  useEffect(() => {
    if (!open) return;
    // (after the popover is placed: it is hidden, so not focusable, until then)
    const t = setTimeout(() => list.current?.focus?.(), 0);
    return () => clearTimeout(t);
  }, [open]);

  return (
    <>
      <button
        ref={anchor}
        type="button"
        className={`flex min-w-0 items-center gap-1 text-left ${className}`}
        disabled={disabled}
        aria-haspopup="listbox"
        aria-expanded={open}
        title={picked?.title ?? placeholder}
        data-testid={testId}
        onClick={() => (open ? setOpen(false) : show())}
        onKeyDown={(e) => {
          if (e.key === "ArrowDown" || e.key === "Enter" || e.key === " ") {
            e.preventDefault();
            show();
          }
        }}
      >
        <span className="min-w-0 flex-1 truncate">{picked?.label ?? placeholder}</span>
        <span aria-hidden className="shrink-0 text-gray-400">▾</span>
      </button>
      {open ? (
        <AnchoredPopover anchorRef={anchor} onClose={() => setOpen(false)} role="presentation" className="rounded border border-gray-600 bg-gray-800 shadow-lg">
          <div
            ref={list}
            role="listbox"
            tabIndex={0}
            aria-activedescendant={options[active] ? `${testId ?? "lb"}-opt-${active}` : undefined}
            className="max-h-72 overflow-y-auto overflow-x-hidden py-0.5 outline-none"
            style={{ width }}
            data-testid={testId ? `${testId}-list` : undefined}
            onKeyDown={(e) => {
              const next = listboxMove(e.key, active, options.length);
              if (next !== null) {
                e.preventDefault();
                setActive(next);
                (list.current?.querySelector?.(`[id="${testId ?? "lb"}-opt-${next}"]`) as HTMLElement | null)?.scrollIntoView?.({ block: "nearest" });
              } else if (e.key === "Enter" || e.key === " ") {
                e.preventDefault();
                pick(active);
              } else if (e.key === "Escape") {
                e.preventDefault();
                close();
              } else if (e.key === "Tab") setOpen(false);
            }}
          >
            {options.map((o, i) => (
              <div
                key={o.value}
                id={`${testId ?? "lb"}-opt-${i}`}
                role="option"
                aria-selected={o.value === value}
                title={o.title}
                data-value={o.value}
                className={`cursor-pointer px-2 py-1 ${i === active ? "bg-gray-700" : ""} ${o.value === value ? "border-l-2 border-cyan-500" : "border-l-2 border-transparent"}`}
                onMouseEnter={() => setActive(i)}
                onClick={() => pick(i)}
              >
                {o.row}
              </div>
            ))}
          </div>
        </AnchoredPopover>
      ) : null}
    </>
  );
}
