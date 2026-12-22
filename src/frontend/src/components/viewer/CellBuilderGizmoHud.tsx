import React from "react";

import { useCellBuilderStore } from "@/state/cellBuilderStore";
import { GIZMO_DELTA_FIELD_ATTR } from "./cellbuilder/sceneConstants";
import {
  movableCount,
  movableSet,
  multiMoveActive,
  translateSelectionAlongAxis,
} from "./cellbuilder/multiMove";

// Floating HUD for the active translate / rotate gizmo — the on-screen half of
// the Blender-style keyboard flow (G/R activate, X/Y/Z lock an axis, type a
// value, Enter). It offers:
//   • axis-lock buttons (mirroring the X/Y/Z keys),
//   • a single numeric "delta" field that, once an axis is locked, nudges the
//     selection along/about that axis by the typed amount (Enter applies) --
//     a MULTI-selection (2+ movable items, the same "G" rule multiMove.ts
//     gates the drag on) moves every one of them together, as one undo step
//     (translateSelectionAlongAxis), rotate staying single-item only,
//   • for rotate, the exact per-axis absolute angles too (ROT_X/Y/Z).
// Shown at the bottom so it clears the gizmo and stays thumb-reachable on a
// phone. Rendered only while a translate/rotate gizmo is active.

const fieldCls =
  "w-16 text-gray-100 bg-gray-700 border border-gray-600 rounded-sm px-1 py-0.5 text-right disabled:opacity-40";
const btn =
  "px-2 py-1 rounded-sm bg-blue-600 text-white disabled:opacity-50 hover:bg-blue-500";
const btnGray = "px-2 py-1 rounded-sm bg-gray-600 text-white hover:bg-gray-500";
const axisBtn = (on: boolean) =>
  "w-7 py-0.5 rounded-sm " +
  (on
    ? "bg-blue-600 text-white"
    : "bg-gray-700 text-gray-200 hover:bg-gray-600");

const AXES: { key: 0 | 1 | 2; label: string }[] = [
  { key: 0, label: "X" },
  { key: 1, label: "Y" },
  { key: 2, label: "Z" },
];

const CellBuilderGizmoHud: React.FC = () => {
  const gizmoMode = useCellBuilderStore((s) => s.gizmoMode);
  const axisLock = useCellBuilderStore((s) => s.gizmoAxisLock);
  const cell = useCellBuilderStore((s) =>
    s.selection?.cellId ? s.cells[s.selection.cellId] : null,
  );
  // The multi-item movable set (see multiMove.ts): only read/computed for real while translating
  // -- the same slices movableSet/multiMoveActive themselves read off the store.
  const cells = useCellBuilderStore((s) => s.cells);
  const refs = useCellBuilderStore((s) => s.refs);
  const groups = useCellBuilderStore((s) => s.groups);
  const loftMembers = useCellBuilderStore((s) => s.loftMembers);
  const selectedCellIds = useCellBuilderStore((s) => s.selectedCellIds);
  const selectedRefIds = useCellBuilderStore((s) => s.selectedRefIds);
  const moveRidersWithCell = useCellBuilderStore((s) => s.moveRidersWithCell);
  const placingCopyIds = useCellBuilderStore((s) => s.placingCopyIds);
  const setGizmoMode = useCellBuilderStore((s) => s.setGizmoMode);
  const setGizmoAxisLock = useCellBuilderStore((s) => s.setGizmoAxisLock);
  const setCellRotation = useCellBuilderStore((s) => s.setCellRotation);
  const translateCellAlongAxis = useCellBuilderStore(
    (s) => s.translateCellAlongAxis,
  );

  const isTranslate = gizmoMode === "translate";
  const isRotate = gizmoMode === "rotate";
  // `multiMoveActive`, not a plain `movableCount(...) >= 2`: see multiMove.ts for why (a
  // selection that is 2+ picks but only one truly independent movable item still arms this).
  const multiState = {
    cells,
    refs,
    groups,
    loftMembers,
    selectedCellIds,
    selectedRefIds,
    moveRidersWithCell,
    placingCopyIds,
  };
  const isMulti = isTranslate && multiMoveActive(multiState);
  const multiCount = isMulti ? movableCount(movableSet(multiState)) : 0;
  const active =
    isMulti ||
    (!!cell && (isTranslate || (isRotate && cell.kind === "equipment")));

  // Absolute per-axis rotation draft (rotate only -- never multi, see isMulti above), re-seeded
  // from the live rotation unless mid-edit so the rings and the fields stay in lockstep.
  const rot = cell?.rotation ?? [0, 0, 0];
  const r0 = rot[0] ?? 0;
  const r1 = rot[1] ?? 0;
  const r2 = rot[2] ?? 0;
  const cellId = cell?.id ?? null;
  const [absDraft, setAbsDraft] = React.useState<[string, string, string]>([
    String(r0),
    String(r1),
    String(r2),
  ]);
  const editingRef = React.useRef(false);
  React.useEffect(() => {
    if (editingRef.current) return;
    setAbsDraft([String(r0), String(r1), String(r2)]);
  }, [cellId, r0, r1, r2]);

  // The Blender-style locked-axis numeric delta. Keyed on the multi-selection itself (not just
  // the primary cell) so switching between selections still clears a stale typed value.
  const targetKey = isMulti
    ? `multi:${selectedCellIds.join(",")}|${selectedRefIds.join(",")}`
    : cellId;
  const [delta, setDelta] = React.useState("");
  const deltaRef = React.useRef<HTMLInputElement | null>(null);
  // Focus the delta field as soon as an axis is locked (so "X 2 Enter" works
  // without a click), and clear a stale value when the lock/mode changes.
  React.useEffect(() => {
    setDelta("");
    if (axisLock !== null) deltaRef.current?.focus();
  }, [axisLock, gizmoMode, targetKey]);

  if (!active) return null;

  const unit = isTranslate ? "m" : "°";
  const applyDelta = () => {
    if (axisLock === null) return;
    const v = Number(delta);
    if (!Number.isFinite(v) || v === 0) {
      setDelta("");
      return;
    }
    if (isMulti) {
      translateSelectionAlongAxis(axisLock, v);
    } else if (isTranslate && cell) {
      translateCellAlongAxis(cell.id, axisLock, v);
    } else if (cell) {
      const next: [number, number, number] = [r0, r1, r2];
      next[axisLock] = (rot[axisLock] ?? 0) + v;
      setCellRotation(cell.id, next);
    }
    // Keep focus for chained entries ("X 2 Enter, 2 Enter, …").
    setDelta("");
    deltaRef.current?.focus();
  };

  const applyAbs = () => {
    if (!cell) return;
    const parsed = absDraft.map((d) => {
      const n = Number(d);
      return Number.isFinite(n) ? n : 0;
    }) as [number, number, number];
    setAbsDraft([String(parsed[0]), String(parsed[1]), String(parsed[2])]);
    setCellRotation(cell.id, parsed);
  };

  const axisLabel = axisLock === null ? "" : AXES[axisLock].label;
  const targetLabel = isMulti
    ? `${multiCount} ${multiCount === 1 ? "item" : "items"}`
    : (cell?.name ?? "");

  return (
    <div
      className="pointer-events-auto absolute bottom-24 left-1/2 -translate-x-1/2 z-40 flex flex-col gap-2 rounded-md border border-gray-600 bg-gray-800/95 px-3 py-2 text-sm text-gray-100 shadow-lg"
      onPointerDown={(e) => e.stopPropagation()}
    >
      <div className="flex items-center justify-between gap-4">
        <span className="font-medium">
          {isTranslate ? "Move" : "Rotate"}{" "}
          <span className="text-gray-400">{targetLabel}</span>
        </span>
        <button
          className={btnGray}
          onClick={() => setGizmoMode("none")}
          title="Close the gizmo (Esc)"
        >
          Done
        </button>
      </div>

      {/* Axis lock + locked-axis numeric delta (the G/R · X/Y/Z · value flow). */}
      <div className="flex items-center gap-2">
        <span className="text-xs text-gray-400">axis</span>
        {AXES.map(({ key, label }) => (
          <button
            key={key}
            className={axisBtn(axisLock === key)}
            onClick={() => setGizmoAxisLock(axisLock === key ? null : key)}
            title={`Lock to ${label} (key ${label})`}
          >
            {label}
          </button>
        ))}
        <input
          ref={deltaRef}
          {...{ [GIZMO_DELTA_FIELD_ATTR]: "" }}
          className={fieldCls}
          type="number"
          step={isTranslate ? 0.1 : 15}
          placeholder="Δ"
          disabled={axisLock === null}
          value={delta}
          onChange={(e) => setDelta(e.target.value)}
          onKeyDown={(e) => {
            if (e.key === "Enter") applyDelta();
            // With a move live, Escape is the move's cancel (keyboard.ts, on the window
            // first). Here it leaves the field: a rotate, or a lock with no move yet.
            else if (e.key === "Escape") deltaRef.current?.blur();
          }}
          title={
            axisLock === null
              ? "Lock an axis (X/Y/Z) to enter a value"
              : `${isTranslate ? "Move along" : "Rotate about"} ${axisLabel} by this much, then Enter`
          }
        />
        <button
          className={btn}
          onClick={applyDelta}
          disabled={axisLock === null}
          title="Apply the delta along the locked axis"
        >
          {isTranslate ? "Move" : "Rotate"}
        </button>
        <span className="text-xs text-gray-400">
          {axisLock === null ? "lock an axis" : `Δ ${axisLabel} [${unit}]`}
        </span>
      </div>

      {/* Rotate also exposes the exact absolute per-axis angles. */}
      {isRotate && cell && (
        <div className="flex items-end gap-2 border-t border-gray-600/60 pt-2">
          <span className="text-xs text-gray-400">set°</span>
          {AXES.map(({ key, label }) => (
            <label key={key} className="flex flex-col items-center gap-0.5">
              <span className="text-xs text-gray-400">{label}</span>
              <input
                className={fieldCls}
                type="number"
                step={15}
                value={absDraft[key]}
                onFocus={() => {
                  editingRef.current = true;
                }}
                onBlur={() => {
                  editingRef.current = false;
                }}
                onChange={(e) => {
                  const next: [string, string, string] = [...absDraft];
                  next[key] = e.target.value;
                  setAbsDraft(next);
                }}
                onKeyDown={(e) => {
                  if (e.key === "Enter") applyAbs();
                }}
              />
            </label>
          ))}
          <button className={btn} onClick={applyAbs} title="Set exact angles">
            Rotate
          </button>
          <button
            className={btnGray}
            onClick={() => {
              setAbsDraft(["0", "0", "0"]);
              setCellRotation(cell.id, [0, 0, 0]);
            }}
            title="Reset to axis-aligned"
          >
            Reset
          </button>
        </div>
      )}
    </div>
  );
};

export default CellBuilderGizmoHud;
