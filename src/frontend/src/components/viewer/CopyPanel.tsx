import React from "react";
import { createPortal } from "react-dom";

import type { CopyRiderKind } from "@/state/cellbuilder/copyRiders";
import { clampRect, type WindowRect } from "@/assets/floatingWindow";
import { usePointerDrag } from "@/components/ui/FloatingWindow";

// The window the builder's copy panels share (Mirror, Duplicate): non-modal and floating, dragged by
// its header (clamped to the viewport), closed by its X button -- NEVER by a click elsewhere, so the
// viewer behind it stays fully interactive. Mounted only while its panel is open: it is centred again
// the next time. Escape is the panel's own listener, by `shouldCancelOnEscape`.

const CloseIcon: React.FC = () => (
  <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" className="w-3.5 h-3.5" aria-hidden="true">
    <path d="M6 6l12 12M18 6L6 18" />
  </svg>
);

/**
 * Should Escape, pressed while this (non-modal) panel is open, cancel it: yes with focus inside
 * the panel itself, or on the canvas/page body generally -- no with focus in another
 * input/textarea/select/contenteditable OUTSIDE the panel, where Escape belongs to that field
 * (clearing it, closing ITS OWN dropdown, ...), not to a background dialog it has no idea is
 * open.
 */
export function shouldCancelOnEscape(target: Element | null, panel: Element | null): boolean {
  if (panel?.contains(target)) return true;
  if (!target) return true;
  if (target.tagName === "INPUT" || target.tagName === "TEXTAREA" || target.tagName === "SELECT") return false;
  if ((target as HTMLElement).isContentEditable) return false;
  return true;
}

interface CopyPanelProps {
  title: string;
  /** Its width, a Tailwind class. */
  width: string;
  boxRef: React.RefObject<HTMLDivElement | null>;
  onClose: () => void;
  children: React.ReactNode;
}

const CopyPanel: React.FC<CopyPanelProps> = ({ title, width, boxRef, onClose, children }) => {
  const [rect, setRect] = React.useState<WindowRect | null>(null);

  const move = usePointerDrag<WindowRect>((start, dx, dy) => {
    const viewport = { width: window.innerWidth, height: window.innerHeight };
    const moved = { x: start.x + dx, y: start.y + dy, width: start.width, height: start.height };
    setRect(clampRect(moved, viewport, { width: start.width, height: start.height }));
  });

  const onHeaderDown = (e: React.PointerEvent) => {
    const box = boxRef.current;
    if (!box) return;
    const r = box.getBoundingClientRect();
    const start: WindowRect = rect ?? { x: r.left, y: r.top, width: r.width, height: r.height };
    move.begin(e, start);
  };

  return createPortal(
    <div
      ref={boxRef}
      role="dialog"
      aria-label={title}
      className={
        `fixed z-[70] ${width} rounded-sm border border-gray-700 bg-gray-800 p-3 text-xs text-gray-100 shadow-lg` +
        (rect ? "" : " left-1/2 top-1/2 -translate-x-1/2 -translate-y-1/2")
      }
      style={rect ? { left: rect.x, top: rect.y } : undefined}
      onContextMenu={(e) => e.preventDefault()}
    >
      <div
        className="mb-2 flex items-center justify-between gap-2 font-medium text-gray-200 cursor-move select-none touch-none"
        onPointerDown={onHeaderDown}
        onPointerMove={move.onPointerMove}
        onPointerUp={move.onPointerUp}
        onPointerCancel={move.onPointerCancel}
      >
        <span>{title}</span>
        <button
          type="button"
          aria-label="Close"
          title="Close"
          className="rounded-sm p-0.5 text-gray-400 hover:bg-gray-700 hover:text-gray-100"
          // Stop the pointerdown here from reaching the header's own drag handler.
          onPointerDown={(e) => e.stopPropagation()}
          onClick={onClose}
        >
          <CloseIcon />
        </button>
      </div>
      {children}
    </div>,
    document.body,
  );
};

interface RiderChecksProps {
  heading: string;
  kinds: readonly CopyRiderKind[];
  onChange: (id: string, enabled: boolean) => void;
}

/** One checkbox per rider kind, with its count; nothing when there is none. */
export const RiderChecks: React.FC<RiderChecksProps> = ({ heading, kinds, onChange }) =>
  kinds.length > 0 && (
    <div className="mb-2 rounded-sm border border-gray-700 bg-gray-900 p-2">
      <div className="mb-1 text-gray-400">{heading}</div>
      {kinds.map((k) => (
        <label key={k.id} className="flex items-center gap-1.5 py-0.5">
          <input type="checkbox" checked={k.enabled} onChange={(e) => onChange(k.id, e.target.checked)} />
          <span className="text-gray-300">
            {k.label} <span className="text-gray-500">({k.count})</span>
          </span>
        </label>
      ))}
    </div>
  );

export default CopyPanel;
