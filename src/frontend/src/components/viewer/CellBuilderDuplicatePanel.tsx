import React from "react";
import { createPortal } from "react-dom";

import { useCellBuilderStore } from "@/state/cellBuilderStore";
import { clampRect, type WindowRect } from "@/assets/floatingWindow";
import { usePointerDrag } from "@/components/ui/FloatingWindow";
import { shouldCancelMirrorOnEscape } from "./CellBuilderMirrorPanel";

const CloseIcon: React.FC = () => (
  <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" className="w-3.5 h-3.5" aria-hidden="true">
    <path d="M6 6l12 12M18 6L6 18" />
  </svg>
);

// The Duplicate window: shown when duplicating space(s) that carry riders (equipments, openings,
// modifications, supports, loads). Mirrors CellBuilderMirrorPanel's floating non-modal window and
// "Also copy" checkbox list: tick on/off what comes along with the duplicated space, then Duplicate
// (copies in place, selected and armed to Move) or Cancel/Escape (no change).
const CellBuilderDuplicatePanel: React.FC = () => {
  const draft = useCellBuilderStore((s) => s.duplicateDraft);
  const cells = useCellBuilderStore((s) => s.cells);
  const docExtras = useCellBuilderStore((s) => s.docExtras);
  const setRiderEnabled = useCellBuilderStore((s) => s.setDuplicateRiderEnabled);
  const boxRef = React.useRef<HTMLDivElement>(null);
  const [rect, setRect] = React.useState<WindowRect | null>(null);

  React.useEffect(() => {
    if (!draft) {
      setRect(null);
      return;
    }
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") {
        if (!shouldCancelMirrorOnEscape(e.target as Element | null, boxRef.current)) return;
        e.preventDefault();
        e.stopPropagation();
        useCellBuilderStore.getState().cancelDuplicate();
        return;
      }
      if (e.key === "Enter") {
        const target = e.target as Element | null;
        if (target && !boxRef.current?.contains(target)) return;
        e.preventDefault();
        e.stopPropagation();
        useCellBuilderStore.getState().applyDuplicate();
      }
    };
    window.addEventListener("keydown", onKey, true);
    return () => window.removeEventListener("keydown", onKey, true);
  }, [draft]);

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

  if (!draft) return null;

  void cells;
  void docExtras;
  const riderKinds = useCellBuilderStore.getState().duplicateRiderKinds();

  return createPortal(
    <div
      ref={boxRef}
      role="dialog"
      aria-label="Duplicate"
      className={
        "fixed z-[70] w-72 rounded-sm border border-gray-700 bg-gray-800 p-3 text-xs text-gray-100 shadow-lg" +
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
        <span>Duplicate</span>
        <button
          type="button"
          aria-label="Close"
          title="Close"
          className="rounded-sm p-0.5 text-gray-400 hover:bg-gray-700 hover:text-gray-100"
          onPointerDown={(e) => e.stopPropagation()}
          onClick={() => useCellBuilderStore.getState().cancelDuplicate()}
        >
          <CloseIcon />
        </button>
      </div>
      {riderKinds.length > 0 && (
        <div className="mb-3 rounded-sm border border-gray-700 bg-gray-900 p-2">
          <div className="mb-1 text-gray-400">Also copy</div>
          {riderKinds.map((k) => (
            <label key={k.id} className="flex items-center gap-1.5 py-0.5">
              <input
                type="checkbox"
                checked={k.enabled}
                onChange={(e) => setRiderEnabled(k.id, e.target.checked)}
              />
              <span className="text-gray-300">
                {k.label} <span className="text-gray-500">({k.count})</span>
              </span>
            </label>
          ))}
        </div>
      )}
      <div className="flex justify-end gap-2">
        <button
          type="button"
          className="rounded-sm bg-gray-700 px-2 py-1 text-gray-200 hover:bg-gray-600"
          onClick={() => useCellBuilderStore.getState().cancelDuplicate()}
        >
          Cancel
        </button>
        <button
          type="button"
          className="rounded-sm bg-blue-600 px-2 py-1 text-white hover:bg-blue-500"
          onClick={() => useCellBuilderStore.getState().applyDuplicate()}
        >
          Duplicate
        </button>
      </div>
    </div>,
    document.body,
  );
};

export default CellBuilderDuplicatePanel;
