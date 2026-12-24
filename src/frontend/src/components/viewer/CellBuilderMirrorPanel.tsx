import React from "react";

import { useCellBuilderStore } from "@/state/cellBuilderStore";
import { mirrorPreview } from "./cellbuilder/mirrorPreview";
import { axisLabel } from "@/utils/cellbuilder/snap";
import type { MirrorPlaneMode } from "@/utils/cellbuilder/mirror";
import CopyPanel, { RiderChecks, shouldCancelOnEscape } from "./CopyPanel";

/** Whether Escape cancels this panel (CopyPanel.tsx has the rule, shared with the Duplicate panel). */
export const shouldCancelMirrorOnEscape = shouldCancelOnEscape;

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

  React.useEffect(() => {
    if (!draft) return;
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

  if (!draft) return null;

  const selected = useCellBuilderStore.getState().mirrorSelection();
  const preview = mirrorPreview(selected, draft, gridStep);
  const riderKinds = useCellBuilderStore.getState().mirrorRiderKinds();
  void cells; // re-renders this panel when the doc changes under it (riders can come and go)
  const mode = MODES.find((m) => m.value === draft.planeMode) ?? MODES[0];
  const hasEquipment = selected.some((c) => c.kind === "equipment");

  return (
    <CopyPanel title="Mirror" width="w-80" boxRef={boxRef} onClose={() => useCellBuilderStore.getState().cancelMirror()}>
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
      <RiderChecks heading="Also mirror" kinds={riderKinds} onChange={setRiderEnabled} />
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
    </CopyPanel>
  );
};

export default CellBuilderMirrorPanel;
