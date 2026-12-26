// The Minimal preset's scope picker: a pill at the top-left of the canvas ("Scope: My files ▾"), and
// a row at the top of the phone's More sheet. The scopes, the current one and the switch are the
// Options drawer's (`useScopeChoice`). Drawn only in a viewer with a server (REST mode) that lists
// scopes; with one scope it is a label, not a button.

import React from "react";

import {scopeUrlPart, type ScopeOption} from "@/state/scopeStore";
import {SCOPE_KIND_LABEL, useScopeChoice} from "@/utils/scope/useScopeChoice";

const OPTION =
  "flex w-full items-center gap-2 rounded px-3 py-2 text-left text-sm text-[#e5e7eb] hover:bg-white/10 focus-visible:bg-white/10 focus-visible:outline-none";

/**
 * The scopes as a list: the kind as a muted prefix, the current one checked. Arrow keys, Home and
 * End move between them (one is in the tab order at a time), Enter or Space picks, Escape closes.
 */
function ScopeList({
  available,
  value,
  onPick,
  onClose,
  className,
}: {
  available: ScopeOption[];
  value: string;
  onPick: (key: string) => void;
  onClose: () => void;
  className: string;
}) {
  const start = Math.max(0, available.findIndex((s) => scopeUrlPart(s) === value));
  const [active, setActive] = React.useState(start);
  const refs = React.useRef<(HTMLButtonElement | null)[]>([]);
  React.useEffect(() => refs.current[active]?.focus(), [active]);
  const move = (to: number) => setActive((to + available.length) % available.length);
  const onKeyDown = (e: React.KeyboardEvent) => {
    if (e.key === "ArrowDown") move(active + 1);
    else if (e.key === "ArrowUp") move(active - 1);
    else if (e.key === "Home") move(0);
    else if (e.key === "End") move(available.length - 1);
    else if (e.key === "Escape" || e.key === "Tab") {
      if (e.key === "Escape") e.stopPropagation();
      onClose();
      if (e.key === "Tab") return;
    } else return;
    e.preventDefault();
  };
  return (
    <div role="listbox" aria-label="Scopes" className={className} onKeyDown={onKeyDown} data-testid="minimal-scope-list">
      {available.map((s, i) => {
        const key = scopeUrlPart(s);
        const selected = key === value;
        return (
          <button
            key={key}
            ref={(el) => void (refs.current[i] = el)}
            type="button"
            role="option"
            aria-selected={selected}
            tabIndex={i === active ? 0 : -1}
            className={OPTION}
            data-testid={`minimal-scope-option-${key}`}
            onClick={() => onPick(key)}
          >
            <span className="w-4 shrink-0 text-center" aria-hidden="true">
              {selected ? "✓" : ""}
            </span>
            <span className="shrink-0 text-xs text-[#9ca3af]">{SCOPE_KIND_LABEL[s.kind] ?? s.kind}</span>
            <span className="min-w-0 truncate">{s.name}</span>
          </button>
        );
      })}
    </div>
  );
}

const PILL =
  "inline-flex max-w-[14rem] items-center gap-1 rounded-full border border-white/15 bg-[#111827]/90 px-3 py-1 text-xs text-[#e5e7eb] shadow max-sm:max-w-[55vw]";

/** The pill at the top-left of the canvas. Nothing outside REST mode or without scopes. */
export function ScopePill({restMode}: {restMode: boolean}) {
  const {current, available, value, pick} = useScopeChoice();
  const [open, setOpen] = React.useState(false);
  const boxRef = React.useRef<HTMLDivElement>(null);
  const buttonRef = React.useRef<HTMLButtonElement>(null);
  React.useEffect(() => {
    if (!open) return;
    const onDown = (ev: PointerEvent) => {
      if (boxRef.current && !boxRef.current.contains(ev.target as Node)) setOpen(false);
    };
    window.addEventListener("pointerdown", onDown, true);
    return () => window.removeEventListener("pointerdown", onDown, true);
  }, [open]);
  if (!restMode || !available.length) return null;
  const name = current?.name ?? "None";
  if (available.length === 1) {
    return (
      <span className={PILL} data-testid="minimal-scope" title={`Scope: ${name}`}>
        <span className="text-[#9ca3af]">Scope:</span>
        <span className="min-w-0 truncate">{name}</span>
      </span>
    );
  }
  const close = () => {
    setOpen(false);
    buttonRef.current?.focus();
  };
  return (
    <div ref={boxRef} className="relative">
      <button
        ref={buttonRef}
        type="button"
        className={`${PILL} hover:bg-[#1f2937] focus-visible:outline focus-visible:outline-2 focus-visible:outline-sky-400`}
        data-testid="minimal-scope"
        aria-haspopup="listbox"
        aria-expanded={open}
        aria-label={`Scope: ${name}. Change scope`}
        title={`Scope: ${name}`}
        onClick={() => setOpen((o) => !o)}
        onKeyDown={(e) => {
          if (e.key === "ArrowDown" || e.key === "ArrowUp") {
            e.preventDefault();
            setOpen(true);
          }
        }}
      >
        <span className="text-[#9ca3af]">Scope:</span>
        <span className="min-w-0 truncate">{name}</span>
        <span aria-hidden="true">▾</span>
      </button>
      {open && (
        <ScopeList
          available={available}
          value={value}
          onPick={(key) => {
            pick(key);
            close();
          }}
          onClose={close}
          className="absolute left-0 top-full z-40 mt-1 max-h-[60vh] w-64 max-w-[calc(100vw-1rem)] overflow-y-auto rounded-lg border border-white/10 bg-[#111827] p-1 shadow-xl"
        />
      )}
    </div>
  );
}

/** The More sheet's first row: the scope, unfolding the list in place. Nothing outside REST mode or without scopes. */
export function ScopeRow({restMode, onPicked}: {restMode: boolean; onPicked: () => void}) {
  const {current, available, value, pick} = useScopeChoice();
  const [open, setOpen] = React.useState(false);
  if (!restMode || !available.length) return null;
  const name = current?.name ?? "None";
  const many = available.length > 1;
  return (
    <>
      <button
        type="button"
        role="menuitem"
        className={`${OPTION} disabled:opacity-100`}
        data-testid="minimal-more-scope"
        aria-haspopup={many ? "listbox" : undefined}
        aria-expanded={many ? open : undefined}
        disabled={!many}
        onClick={() => setOpen((o) => !o)}
      >
        <span className="text-[#9ca3af]">Scope:</span>
        <span className="min-w-0 truncate">{name}</span>
        {many && <span aria-hidden="true">{open ? "▴" : "▾"}</span>}
      </button>
      {many && open && (
        <ScopeList
          available={available}
          value={value}
          onPick={(key) => {
            pick(key);
            setOpen(false);
            onPicked();
          }}
          onClose={() => setOpen(false)}
          className="pl-4"
        />
      )}
      <div role="separator" className="mx-2 my-1 h-px bg-white/15" />
    </>
  );
}
