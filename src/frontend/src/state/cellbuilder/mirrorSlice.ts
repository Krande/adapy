/**
 * Cellbuilder MIRROR slice.
 *
 * Owns: the Mirror panel's draft (plane axis/mode/offset) and Apply/Cancel -- a mirrored COPY of
 * the current selection (as Duplicate makes a plain copy), plus, for a mirrored space, its own
 * equipment and openings (also mirrored) even when they were not themselves selected. Apply
 * selects the copies and arms the move gizmo, ending in Move exactly as Duplicate does; one undo
 * step for the whole thing. Cancel/Esc leaves no change (the draft is UI-only, never in the undo
 * history).
 *
 * The geometry itself (where the plane sits, reflecting a box/side/rotation) is
 * `utils/cellbuilder/mirror.ts`, pure and unit-tested on its own; this slice is the store glue.
 */

import {mirrorBox, mirrorPlanePosition, mirrorRotation, mirrorSpaceSide, unionBounds, type MirrorPlaneMode} from "@/utils/cellbuilder/mirror";
import {equipmentRiders, openingRiders} from "@/utils/cellbuilder/spaceRiders";
import {nextFreeName} from "@/utils/cellbuilder/names";
import type {BuilderCell} from "./types";
import type {CellBuilderSlice} from "./state";
import {nextId} from "./shared";

export interface MirrorDraft {
  axis: 0 | 1 | 2;
  planeMode: MirrorPlaneMode;
  /** Added to the plane's own position for `planeMode` ("custom": the plane's absolute
   * coordinate, bounds ignored). */
  offset: number;
}

/** `name` without a trailing `_NN` -- `nextFreeName` numbers the copy again (duplicateSlice.ts's
 * own rule, repeated here: a 3-line regex is cheaper than a shared import for it). */
function nameStem(name: string): string {
  const m = /^(.*)_\d+$/.exec(name);
  return m ? m[1] : name;
}

export interface MirrorSlice {
  /** Non-null while the Mirror panel is open: the draft it edits. Never part of the undo
   * history (opening/closing/editing it is not a model change). */
  mirrorDraft: MirrorDraft | null;
  /** Open the panel for the current selection (selectedCellIds, or the lone primary pick),
   * seeded with a default draft (X axis, through the selection's centre). False (no-op) when
   * nothing selected can be mirrored (a space/equipment/opening; not a loft band or a ref). */
  openMirror: () => boolean;
  /** Patch the open draft -- a live preview reads it back (mirrorPreview.ts). No-op when the
   * panel is not open. */
  setMirrorDraft: (patch: Partial<MirrorDraft>) => void;
  /** Close the panel without applying anything. */
  cancelMirror: () => void;
  /** The cells the open draft would mirror: the explicit selection plus, for each selected
   * space, its own equipment and openings (not themselves necessarily selected) -- what the
   * live preview and `applyMirror` both read. Empty when the panel is not open. */
  mirrorSelection: () => BuilderCell[];
  /** Make the mirrored copy (the explicit selection, plus a mirrored space's own equipment and
   * openings), select it and arm the move gizmo, exactly as `duplicateSelection` does; close the
   * panel. One undo step. Returns the new ids, or null when there was nothing to mirror. */
  applyMirror: () => string[] | null;
}

/** The cells a Mirror draft targets: the explicit selection (cells only, never a loft band --
 * mirroring a swept band is out of scope), or the lone primary pick with no multi-select. */
function explicitSelection(s: {selectedCellIds: string[]; selection: {kind: string; cellId?: string} | null; cells: Record<string, BuilderCell>}): BuilderCell[] {
  const ids = s.selectedCellIds.length
    ? s.selectedCellIds
    : s.selection?.kind === "cell" && s.selection.cellId
      ? [s.selection.cellId]
      : [];
  return ids.map((id) => s.cells[id]).filter((c): c is BuilderCell => !!c && c.kind !== "loft");
}

export const createMirrorSlice: CellBuilderSlice<MirrorSlice> = (set, get) => {
  return {
    mirrorDraft: null,
    openMirror: () => {
      const s0 = get();
      if (!explicitSelection(s0).length) return false;
      set({mirrorDraft: {axis: 0, planeMode: "centre", offset: 0}});
      return true;
    },
    setMirrorDraft: (patch) => set((s) => (s.mirrorDraft ? {mirrorDraft: {...s.mirrorDraft, ...patch}} : {})),
    cancelMirror: () => set({mirrorDraft: null}),
    mirrorSelection: () => {
      const s = get();
      if (!s.mirrorDraft) return [];
      const selected = explicitSelection(s);
      const ids = new Set(selected.map((c) => c.id));
      const out = [...selected];
      for (const cell of selected) {
        if (cell.kind !== "cell") continue;
        for (const id of equipmentRiders(s, cell)) {
          if (ids.has(id)) continue;
          const c = s.cells[id];
          if (c) {
            ids.add(id);
            out.push(c);
          }
        }
        for (const id of openingRiders(s, cell).keys()) {
          if (ids.has(id)) continue;
          const c = s.cells[id];
          if (c) {
            ids.add(id);
            out.push(c);
          }
        }
      }
      return out;
    },
    applyMirror: () => {
      const s0 = get();
      const draft = s0.mirrorDraft;
      const selected = explicitSelection(s0);
      if (!draft || !selected.length) {
        set({mirrorDraft: null});
        return null;
      }
      const bounds = unionBounds(selected);
      const planePos = mirrorPlanePosition(bounds, draft.axis, draft.planeMode, draft.offset, s0.gridStep);

      get().beginTransaction();
      try {
        const newIds: string[] = [];
        set((s) => {
          let cells = s.cells;
          // original id -> its copy's id, and (for a mirrored SPACE) its original name -> the
          // copy's new name, so a mirrored rider's SPACE_NAME is retargeted to the copy, never
          // left pointing at the original.
          const idMap = new Map<string, string>();
          const spaceNameMap = new Map<string, string>();

          const mirrorOne = (cell: BuilderCell): void => {
            const box = mirrorBox(cell, draft.axis, planePos);
            const newId = nextId();
            const name = nextFreeName(nameStem(cell.name), cells);
            let next: BuilderCell = {...cell, id: newId, name, origin: box.origin, size: box.size};
            if (cell.kind === "equipment" && cell.rotation) next = {...next, rotation: mirrorRotation(cell.rotation, draft.axis)};
            if (cell.kind === "opening" && typeof cell.params?.SPACE_SIDE === "string") {
              const side = mirrorSpaceSide(cell.params.SPACE_SIDE, draft.axis);
              if (side !== undefined) next = {...next, params: {...next.params, SPACE_SIDE: side}};
            }
            cells = {...cells, [newId]: next};
            idMap.set(cell.id, newId);
            if (cell.kind === "cell") spaceNameMap.set(cell.name, name);
            newIds.push(newId);
          };

          for (const cell of selected) {
            mirrorOne(cell);
            // A mirrored space's own equipment and openings come along too, mirrored --
            // even when they were not themselves part of the explicit selection.
            if (cell.kind !== "cell") continue;
            const riderIds = new Set<string>([...equipmentRiders(s, cell), ...openingRiders(s, cell).keys()]);
            for (const rid of riderIds) {
              if (idMap.has(rid)) continue; // independently selected too: already copied
              const rc = s.cells[rid];
              if (rc) mirrorOne(rc);
            }
          }
          // Retarget every copy's SPACE_NAME from the original space's name to its own
          // mirrored copy's -- never left pointing at the space it did NOT come along with.
          for (const newId of idMap.values()) {
            const copy = cells[newId];
            const named = copy.params?.SPACE_NAME;
            if (typeof named === "string" && spaceNameMap.has(named)) {
              cells = {...cells, [newId]: {...copy, params: {...copy.params, SPACE_NAME: spaceNameMap.get(named)}}};
            }
          }
          if (!newIds.length) return {};
          return {cells, dirty: true};
        });

        if (!newIds.length) {
          set({mirrorDraft: null});
          return null;
        }
        set({
          selection: {kind: "cell", cellId: newIds[newIds.length - 1]},
          selectedCellIds: newIds,
          selectedRefIds: [],
          // Armed exactly as Duplicate arms it: a drag places the mirrored copy; Esc leaves it
          // where Apply put it (across the plane from the original).
          gizmoMode: "translate",
          gizmoAxisLock: null,
          // The copy can sit exactly on top of the original (a plane through the selection's own
          // centre), so the rider rule must only ever pick up a rider that is ITSELF a copy --
          // see duplicateSlice.ts's own placingCopyIds for why.
          placingCopyIds: newIds,
          mirrorDraft: null,
        });
        return newIds;
      } finally {
        get().endTransaction();
      }
    },
  };
};
