import React from "react";
import { createPortal } from "react-dom";

import { useCellBuilderStore } from "@/state/cellBuilderStore";
import { mirrorPreview } from "./cellbuilder/mirrorPreview";
import { axisLabel } from "@/utils/cellbuilder/snap";
import type { MirrorPlaneMode } from "@/utils/cellbuilder/mirror";
import { clampRect, type WindowRect } from "@/assets/floatingWindow";
import { usePointerDrag } from "@/components/ui/FloatingWindow";

const MODES: { value: MirrorPlaneMode; label: string; offsetLabel: string }[] = [
  { value: "centre", label: "Through the centre", offsetLabel: "Offset" },
  { value: "min", label: "Through the near face", offsetLabel: "Offset" },
  { value: "max", label: "Through the far face", offsetLabel: "Offset" },
  { value: "grid", label: "Nearest grid line", offsetLabel: "Offset" },
  { value: "custom", label: "Custom coordinate", offsetLabel: "Coordinate" },
];

/** "6.875" / "-3": at most three decimals, no trailing zeros (the same convention as the
 * resize/move dimension labels, cellDimensions.ts's `formatLength`). */
function fmt(v: number): string {
  const r = Math.round(v * 1000) / 1000;
  return `${Object.is(r, -0) ? 0 : r}`;
}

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
 * open. The panel's own capture-phase listener used to cancel on every Escape anywhere on the
 * page, stealing the key from whatever the user was actually typing into elsewhere.
 */
export function shouldCancelMirrorOnEscape(target: Element | null, panel: Element | null): boolean {
  if (panel?.contains(target)) return true;
  if (!target) return true;
  if (target.tagName === "INPUT" || target.tagName === "TEXTAREA" || target.tagName === "SELECT") return false;
  if ((target as HTMLElement).isContentEditable) return false;
  return true;
}

// The Mirror window: pick the plane (an axis plus where along it -- the selection's own
// centre/near/far face, the nearest grid line, or a typed coordinate), see a live readout of
// where the copy would land, tick which rider kinds (equipment/openings/plugin rows) come
// along, then Apply (a mirrored copy, selected and armed to Move, exactly as Duplicate ends) or
// Cancel/Escape (no change at all). Opened from the 3D context menu's "Mirror…", or
// `openMirror()` directly (a keyboard shortcut).
//
// Non-modal and floating: dragged by its header (clamped to the viewport), closed by its X
// button or Escape (see shouldCancelMirrorOnEscape: not when the user is typing Escape into
// another field elsewhere on the page) -- NEVER by a click/mousedown elsewhere, so the viewer
// behind it stays fully interactive (rotate, pick, a gizmo drag) while the panel is open.
const CellBuilderMirrorPanel: React.FC = () => {
  const draft = useCellBuilderStore((s) => s.mirrorDraft);
  const gridStep = useCellBuilderStore((s) => s.gridStep);
  // mirrorSelection()/mirrorRiderKinds()/applyMirror()/cancelMirror() read the LIVE store on
  // every call, so they are called directly rather than kept as a subscribed value -- there is
  // nothing on the store to subscribe to besides mirrorDraft/cells/gridStep, already read above.
  const cells = useCellBuilderStore((s) => s.cells);
  const setDraft = useCellBuilderStore((s) => s.setMirrorDraft);
  const setRiderEnabled = useCellBuilderStore((s) => s.setMirrorRiderEnabled);
  const boxRef = React.useRef<HTMLDivElement>(null);
  const [rect, setRect] = React.useState<WindowRect | null>(null);

  React.useEffect(() => {
    if (!draft) {
      setRect(null); // closed: re-centre the next time it opens
      return;
    }
    const onKey = (e: KeyboardEvent) => {
      if (e.key !== "Escape") return;
      if (!shouldCancelMirrorOnEscape(e.target as Element | null, boxRef.current)) return;
      e.preventDefault();
      e.stopPropagation();
      useCellBuilderStore.getState().cancelMirror();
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

  const selected = useCellBuilderStore.getState().mirrorSelection();
  const preview = mirrorPreview(selected, draft, gridStep);
  const riderKinds = useCellBuilderStore.getState().mirrorRiderKinds();
  void cells; // re-renders this panel when the doc changes under it (riders can come and go)
  const mode = MODES.find((m) => m.value === draft.planeMode) ?? MODES[0];
  const hasEquipment = selected.some((c) => c.kind === "equipment");

  return createPortal(
    <div
      ref={boxRef}
      role="dialog"
      aria-label="Mirror"
      className={
        "fixed z-[70] w-80 rounded-sm border border-gray-700 bg-gray-800 p-3 text-xs text-gray-100 shadow-lg" +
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
        <span>Mirror</span>
        <button
          type="button"
          aria-label="Close"
          title="Close"
          className="rounded-sm p-0.5 text-gray-400 hover:bg-gray-700 hover:text-gray-100"
          // Stop the pointerdown here from reaching the header's own drag handler.
          onPointerDown={(e) => e.stopPropagation()}
          onClick={() => useCellBuilderStore.getState().cancelMirror()}
        >
          <CloseIcon />
        </button>
      </div>
      <div className="mb-2 flex items-center gap-1">
        <span className="mr-1 text-gray-400">Plane axis</span>
        {([0, 1, 2] as const).map((a) => (
          <button
            key={a}
            type="button"
            aria-pressed={draft.axis === a}
            className={`px-2 py-0.5 rounded-sm ${draft.axis === a ? "bg-blue-600 text-white" : "bg-gray-700 text-gray-300 hover:bg-gray-600"}`}
            onClick={() => setDraft({ axis: a })}
          >
            {axisLabel(a)}
          </button>
        ))}
      </div>
      <label className="mb-2 flex items-center gap-1">
        <span className="text-gray-400">At</span>
        <select
          className="flex-1 rounded-sm border border-gray-600 bg-gray-900 px-1 py-0.5 text-gray-100"
          value={draft.planeMode}
          onChange={(e) => setDraft({ planeMode: e.target.value as MirrorPlaneMode })}
        >
          {MODES.map((m) => (
            <option key={m.value} value={m.value}>
              {m.label}
            </option>
          ))}
        </select>
      </label>
      <label className="mb-2 flex items-center gap-1">
        <span className="text-gray-400">{mode.offsetLabel}</span>
        <input
          type="number"
          step={0.1}
          className="w-24 rounded-sm border border-gray-600 bg-gray-900 px-1 py-0.5 text-gray-100"
          value={draft.offset}
          onChange={(e) => setDraft({ offset: Number(e.target.value) })}
        />
        <span className="text-gray-500">m</span>
      </label>
      {/* "Also mirror" sits ABOVE the preview info box: that box's height varies with the
          selection (one line per mirrored item), which used to push these checkboxes up and
          down the panel on every selection change -- annoying on a control the user is actively
          ticking. Fixed above the thing that resizes, it stays put. */}
      {riderKinds.length > 0 && (
        <div className="mb-2 rounded-sm border border-gray-700 bg-gray-900 p-2">
          <div className="mb-1 text-gray-400">Also mirror</div>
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
      {preview && (
        <div className="mb-2 rounded-sm border border-gray-700 bg-gray-900 p-2">
          <div className="text-gray-400">
            Plane at {axisLabel(draft.axis)} = {fmt(preview.planePosition)} m
          </div>
          <ul className="mt-1 max-h-32 overflow-y-auto">
            {preview.items.map((it) => (
              <li key={it.id} className="text-gray-300">
                {it.name} <span className="text-gray-500">({it.kind === "cell" ? "space" : it.kind})</span> → (
                {it.origin.map(fmt).join(", ")})
              </li>
            ))}
          </ul>
        </div>
      )}
      {hasEquipment && (
        <p className="mb-2 text-amber-300">
          Its body is kept as drawn: mirroring repositions and reorients an equipment unit, it cannot mirror its CAD shape.
        </p>
      )}
      <div className="flex justify-end gap-2">
        <button
          type="button"
          className="rounded-sm bg-gray-700 px-2 py-1 text-gray-200 hover:bg-gray-600"
          onClick={() => useCellBuilderStore.getState().cancelMirror()}
        >
          Cancel
        </button>
        <button
          type="button"
          className="rounded-sm bg-blue-600 px-2 py-1 text-white hover:bg-blue-500"
          disabled={!selected.length}
          onClick={() => useCellBuilderStore.getState().applyMirror()}
        >
          Apply
        </button>
      </div>
    </div>,
    document.body,
  );
};

export default CellBuilderMirrorPanel;
