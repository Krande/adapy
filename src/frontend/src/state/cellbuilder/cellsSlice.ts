/**
 * Cellbuilder CELL-EDITING slice.
 *
 * Owns: the `cells` map itself plus the snap grid, and every edit to an
 * EXISTING cell — move, resize by face or edge, rotate, rename, per-cell
 * params, per-instance port overrides, floor bumping, enclosure and removal.
 * Creating cells lives in the placement slice; loft band cells are regenerated
 * by the loft slice. Every mutation is wrapped in `withHistory` and marks the
 * document dirty.
 */

import {Vector3} from "three";
import {useModelState} from "@/state/modelState";
import {structureNameToGroup} from "@/utils/cellbuilder/groups";
import {isItemIncluded, itemStructure, placedCells, withInclude} from "@/utils/cellbuilder/include";
import {cellIdsForSpace, orderRefIdsForCascadeRemoval, refIdsForSpace} from "@/utils/cellbuilder/cascadeDelete";
import {rehomeEquipmentParams} from "@/utils/cellbuilder/equipmentHost";
import {setMemberIncluded} from "@/utils/cellbuilder/loft";
import {PORT_OVERRIDES_KEY, readPortOverrides, withPortOverride} from "@/utils/cellbuilder/ports";
import {BOX_FACE_SIDES, applyFaceOffset, nearestFaceStraddled, quantize, quantizeVec, withAxisLength, type Vec3} from "@/utils/cellbuilder/snap";
import {equipmentRiders, openingRiders, openingRidersOnSide} from "@/utils/cellbuilder/spaceRiders";
import type {BuilderCell} from "./types";
import type {CellBuilderSlice} from "./state";
import {makeWithHistory} from "./historySlice";
import {holdCellBuilderFrame} from "./cellFrame";
import {regenLoftMemberCells, replaceLoftMember} from "./loftCells";
import {extrasForSpaceRename} from "./refsSlice";
import {BUILDER_DOC_KEYS} from "./docCodec";
import {showCascadeDeleteToast} from "./cascadeDeleteToast";

/**
 * A GLOBAL opening's SPACE_NAME/SPACE_SIDE are metadata the tree files it by, not read for its
 * compiled geometry (it stays USE_GLOBAL_COORDS) -- but once set at creation they go stale on a
 * move unless kept in sync. Re-homes `opening` (already at its new origin/size) to whichever
 * space's face it now straddles -- within its own structure, if it names one -- or clears both
 * keys when it has moved off every candidate. A "local" opening (placed on a side of its space by
 * the workbook's own columns) is untouched: its SPACE_NAME is load-bearing there, kept in sync by
 * `renameCell` instead. */
function rehomeGlobalOpeningParams(
  cells: Record<string, BuilderCell>,
  opening: BuilderCell,
): Record<string, unknown> {
  const structure = structureNameToGroup(opening.params ?? {});
  const candidates = Object.values(cells).filter(
    (c): c is BuilderCell & {kind: "cell"} =>
      c.kind === "cell" && (structure === undefined || c.group === structure),
  );
  const hit = nearestFaceStraddled(opening, candidates);
  const next = { ...opening.params };
  if (hit) {
    next.SPACE_NAME = hit.cell.name;
    next.SPACE_SIDE = hit.side.label.replace("+", "");
  } else {
    delete next.SPACE_NAME;
    delete next.SPACE_SIDE;
  }
  return next;
}

/** Whether `cell` is a GLOBAL opening (rehomeGlobalOpeningParams applies; a "local" one, placed
 *  by the workbook's own side/position columns, does not). */
function isGlobalOpening(cell: BuilderCell): boolean {
  return cell.kind === "opening" && cell.openingFrame !== "local";
}

export interface CellsSlice {
  cells: Record<string, BuilderCell>;
  gridStep: number;
  snapThreshold: number;
  /** Move a cell by `delta` metres along `axis` (origin-quantised, undoable) —
   * the Blender-style "G, X, 2, Enter" numeric nudge. */
  translateCellAlongAxis: (id: string, axis: 0 | 1 | 2, delta: number) => void;
  /** Persist a per-instance port edit (position and/or outward direction, in
   * the equipment's LOCAL frame) as an override on the equipment cell — it
   * round-trips through the doc so it survives a recompile. Undoable. */
  updateEquipmentPort: (
    cellId: string,
    portName: string,
    patch: {
      position?: [number, number, number];
      direction_vector?: [number, number, number];
    },
  ) => void;
  /** Recompute the viewer model translation from the current cells so the model
   * sits centred in the scene. Fixes a skewed placement left over after deleting
   * a far-off cell/equipment that had stretched the original bounding box. */
  recenterModel: () => void;
  setGridStep: (v: number) => void;
  setSnapThreshold: (v: number) => void;
  /** Type-derived sizing: resize every placed equipment of a given type to the
   * catalog bbox (kept centred on its footprint). Called when the equipment
   * type's bbox is edited in the admin panel. */
  resizeEquipmentOfType: (slug: string, bbox: [number, number, number]) => void;
  /** Mark a cell as a fully-enclosed room (plated walls + decks) or not, by
   * toggling its name in blueprintOptions.enclosed_cells. */
  setCellEnclosed: (cellName: string, enclosed: boolean) => void;
  updateCell: (id: string, patch: Partial<BuilderCell>) => void;
  /** Move a space cell to `newOrigin`, carrying `equipIds` (its contained equipment) and
   * `openingIds` (its openings, every side) by the same delta — both move rigidly with the
   * cell. One undo step for the whole move. */
  moveCellAndRiders: (
    id: string,
    newOrigin: [number, number, number],
    equipIds: readonly string[],
    openingIds: readonly string[],
  ) => void;
  /** Resize a cell to `next` (a face/edge drag or the Properties panel's own length field):
   * when it is a SPACE AND `moveRidersWithCell` is on (the "Move equipment and openings with
   * the space" toggle -- the same one `moveCellAndRiders`'s callers gate equipment/openings on
   * for a plain move), the openings riding on the one DRAGGED side (`faceIndex`, a
   * `BOX_FACE_SIDES` index) shift with it, by exactly how far that face moved — the opposite
   * side's openings are untouched either way, since that face itself did not move (see
   * `applyFaceOffset`). With the toggle off, a resize carries nothing, same as a move.
   * One undo step for the resize and every opening it carries. */
  resizeCellWithOpenings: (
    id: string,
    faceIndex: number,
    next: {origin: Vec3; size: Vec3},
  ) => void;
  /** Set an equipment cell's absolute per-axis rotation (degrees). No-op for
   * non-equipment cells. Undoable — the gizmo wraps a drag in a transaction. */
  setCellRotation: (id: string, rotation: [number, number, number]) => void;
  /** Desktop shortcut: move the selected equipment (or opening) up (+1) / down
   * (-1) one cell floor level, preserving its height offset within the floor and
   * re-homing SPACE_NAME to the space cell it lands in. No-op for space cells or
   * when there's no floor in that direction. Undoable. */
  bumpSelectedFloor: (delta: 1 | -1) => void;
  /** Rename a cell/equipment; for equipment, rewrites matching system
   * connections so no run is orphaned. No-op on an empty/duplicate name. */
  renameCell: (id: string, name: string) => void;
  setCellParam: (id: string, key: string, value: unknown) => void;
  /** Set the INCLUDE flag of these components (spaces, equipment, openings) in
   * one undoable document edit: the workbook's INCLUDE column, read back by the
   * compile and by export. Loft bands and unknown ids are skipped; nothing
   * changes when every flag already has the value. */
  setCellsIncluded: (ids: readonly string[], include: boolean) => void;
  /** Extend (positive) / contract (negative) a face outward by `length`. */
  applyFaceExtension: (id: string, faceIndex: number, length: number) => void;
  /** Set the box length along `axis` (origin fixed). */
  setEdgeLength: (id: string, axis: 0 | 1 | 2, length: number) => void;
  removeCell: (id: string) => void;
}

export const createCellsSlice: CellBuilderSlice<CellsSlice> = (set, get) => {
  const withHistory = makeWithHistory(set);

  return {
    cells: {},
    gridStep: 0.1,
    snapThreshold: 0.25,
    translateCellAlongAxis: (id, axis, delta) =>
      withHistory((s) => {
        const cur = s.cells[id];
        if (!cur || !delta) return {};
        // Only `axis` moves (and lands on the grid); the other two keep their values exactly.
        const origin: Vec3 = [...cur.origin];
        origin[axis] = quantize(origin[axis] + delta, s.gridStep);
        let next: BuilderCell = { ...cur, origin };
        // A global opening's SPACE_NAME/SPACE_SIDE follow it to wherever it lands, and an
        // equipment's SPACE_NAME follows it to whichever space it now sits over -- both are
        // metadata the tree files the item by, kept in sync here rather than re-derived wrong
        // later from a stale name that still happens to resolve to SOME space.
        if (isGlobalOpening(next)) next = { ...next, params: rehomeGlobalOpeningParams(s.cells, next) };
        else if (next.kind === "equipment") next = { ...next, params: rehomeEquipmentParams(s.cells, next, s.groups, s.loftMembers) };
        let cells: Record<string, BuilderCell> = { ...s.cells, [id]: next };
        // A SPACE carries its own equipment and openings along for free (moveRidersWithCell,
        // spaceRiders.ts) on a gizmo drag/modal move (moveCellAndRiders) -- but this
        // Blender-style numeric "G, X, 2, Enter" nudge moved only the space itself, stranding
        // every door/window/equipment it hosts, however it was created (core's own 3D face menu
        // or a plugin's row-menu side item both end in the same insertOpeningOnFace, so the gap
        // was here, not in how the opening's params were written). Riders are read off `cur`
        // (its pre-move origin), the same moment equipmentRiders/openingRiders are captured for
        // a drag.
        if (cur.kind === "cell" && s.moveRidersWithCell) {
          const d: Vec3 = [0, 0, 0];
          d[axis] = origin[axis] - cur.origin[axis];
          if (d[axis]) {
            for (const rid of equipmentRiders(s, cur)) {
              const e = s.cells[rid];
              if (e) cells[rid] = { ...e, origin: [e.origin[0] + d[0], e.origin[1] + d[1], e.origin[2] + d[2]] };
            }
            for (const rid of openingRiders(s, cur).keys()) {
              const o = s.cells[rid];
              if (!o) continue;
              let moved: BuilderCell = { ...o, origin: [o.origin[0] + d[0], o.origin[1] + d[1], o.origin[2] + d[2]] };
              if (isGlobalOpening(moved)) moved = { ...moved, params: rehomeGlobalOpeningParams(cells, moved) };
              cells = { ...cells, [rid]: moved };
            }
          }
        }
        return {
          cells,
          dirty: true,
        };
      }),
    updateEquipmentPort: (cellId, portName, patch) =>
      withHistory((s) => {
        const cur = s.cells[cellId];
        if (!cur || cur.kind !== "equipment") return {};
        const overrides = readPortOverrides(cur.params);
        const next = withPortOverride(overrides, portName, patch);
        const params = { ...cur.params, [PORT_OVERRIDES_KEY]: next };
        return {
          cells: { ...s.cells, [cellId]: { ...cur, params } },
          dirty: true,
        };
      }),
    recenterModel: () => {
      // Where the boxes are in the model: each structure's at its origin.
      const s0 = get();
      const cells = Object.values(placedCells(s0.cells, s0.groups, s0.loftMembers));
      if (!cells.length) {
        // Empty model: nothing to centre on, so the builder holds no frame and the scene's follows
        // what is loaded (state/sceneFrameStore) -- no offset is inherited from a model closed before.
        holdCellBuilderFrame(null);
        return;
      }
      let minX = Infinity, minY = Infinity, minZ = Infinity;
      let maxX = -Infinity, maxY = -Infinity, maxZ = -Infinity;
      for (const c of cells) {
        minX = Math.min(minX, c.origin[0]);
        maxX = Math.max(maxX, c.origin[0] + c.size[0]);
        minY = Math.min(minY, c.origin[1]);
        maxY = Math.max(maxY, c.origin[1] + c.size[1]);
        minZ = Math.min(minZ, c.origin[2]);
        maxZ = Math.max(maxZ, c.origin[2] + c.size[2]);
      }
      const t = new Vector3(-(minX + maxX) / 2, -(minY + maxY) / 2, -(minZ + maxZ) / 2);
      // Match the GLB loader's convention (setupModelLoader): centre X/Y, and put
      // the model's bottom ~5% of its height above the ground plane on the up axis.
      const ms = useModelState.getState();
      if (ms.zIsUp) t.z = -minZ + (maxZ - minZ) * 0.05;
      else t.y = -minY + (maxY - minY) * 0.05;
      // The builder pins the scene frame there while the model is open (cellFrame.ts); the
      // controllers follow the frame and re-sync the cell container.
      holdCellBuilderFrame([t.x, t.y, t.z]);
    },
    setGridStep: (gridStep) => set({ gridStep: Math.max(0, gridStep) }),
    setSnapThreshold: (snapThreshold) =>
      set({ snapThreshold: Math.max(0, snapThreshold) }),
    setCellEnclosed: (cellName, enclosed) =>
      withHistory((s) => {
        const cur = Array.isArray(
          (s.blueprintOptions as { enclosed_cells?: unknown }).enclosed_cells,
        )
          ? (s.blueprintOptions as { enclosed_cells: string[] }).enclosed_cells
          : [];
        const names = new Set(cur);
        if (enclosed) names.add(cellName);
        else names.delete(cellName);
        return {
          blueprintOptions: {
            ...s.blueprintOptions,
            enclosed_cells: [...names],
          },
          dirty: true,
        };
      }),

    resizeEquipmentOfType: (slug, [lx, ly, lz]) =>
      set((s) => {
        // Plain (non-undoable) sync from the catalog edit — keep each unit
        // centred on its footprint (x/y) and seated at its base z.
        let changed = false;
        const cells = { ...s.cells };
        for (const [id, c] of Object.entries(s.cells)) {
          if (c.kind !== "equipment" || c.equipmentType !== slug) continue;
          const cx = c.origin[0] + c.size[0] / 2;
          const cy = c.origin[1] + c.size[1] / 2;
          cells[id] = {
            ...c,
            size: [lx, ly, lz],
            origin: [cx - lx / 2, cy - ly / 2, c.origin[2]],
          };
          changed = true;
        }
        return changed ? { cells, dirty: true } : {};
      }),

    updateCell: (id, patch) =>
      withHistory((s) => {
        const cur = s.cells[id];
        if (!cur) return {};
        let next: BuilderCell = { ...cur, ...patch };
        // Every move/resize of a global opening (drag, resize, modal move, a bulk relocation)
        // keeps SPACE_NAME/SPACE_SIDE pointed at the face it actually straddles now; every move of
        // an equipment keeps its SPACE_NAME pointed at the space it actually sits over now.
        if (patch.origin && isGlobalOpening(next)) next = { ...next, params: rehomeGlobalOpeningParams(s.cells, next) };
        else if (patch.origin && next.kind === "equipment") next = { ...next, params: rehomeEquipmentParams(s.cells, next, s.groups, s.loftMembers) };
        return {
          cells: { ...s.cells, [id]: next },
          dirty: true,
        };
      }),
    // Move a space cell to `newOrigin` AND carry the given equipment/opening cells
    // (captured as "riding" when the drag started, spaceRiders.ts) by the same delta — so they
    // move rigidly with the cell they sit in/on. Per-frame during a translate drag; coalesced
    // into the drag's single undo step via withHistory.
    moveCellAndRiders: (cellId, newOrigin, equipIds, openingIds) =>
      withHistory((s) => {
        const cell = s.cells[cellId];
        if (!cell) return {};
        const dx = newOrigin[0] - cell.origin[0];
        const dy = newOrigin[1] - cell.origin[1];
        const dz = newOrigin[2] - cell.origin[2];
        let cells = { ...s.cells, [cellId]: { ...cell, origin: newOrigin } };
        for (const id of equipIds) {
          const e = s.cells[id];
          if (e)
            cells[id] = {
              ...e,
              origin: [e.origin[0] + dx, e.origin[1] + dy, e.origin[2] + dz],
            };
        }
        for (const id of openingIds) {
          const o = s.cells[id];
          if (!o) continue;
          let next: BuilderCell = { ...o, origin: [o.origin[0] + dx, o.origin[1] + dy, o.origin[2] + dz] };
          // A GLOBAL opening's SPACE_NAME/SPACE_SIDE stay pointed at the face it now
          // straddles -- the same rehome `updateCell` runs for a plain drag.
          if (isGlobalOpening(next)) next = { ...next, params: rehomeGlobalOpeningParams(cells, next) };
          cells = { ...cells, [id]: next };
        }
        return { cells, dirty: true };
      }),
    resizeCellWithOpenings: (id, faceIndex, next) =>
      withHistory((s) => {
        const cur = s.cells[id];
        if (!cur) return {};
        let primary: BuilderCell = { ...cur, origin: next.origin, size: next.size };
        if (isGlobalOpening(primary)) primary = { ...primary, params: rehomeGlobalOpeningParams(s.cells, primary) };
        else if (primary.kind === "equipment") primary = { ...primary, params: rehomeEquipmentParams(s.cells, primary, s.groups, s.loftMembers) };
        let cells = { ...s.cells, [id]: primary };
        // Only a resized SPACE carries openings, and only when the toggle is on -- a move's own
        // riders are already filtered upstream by the same toggle (cellGizmo.ts's
        // equipContainedIn/openingsRidingWith), but a resize computes its riders here, so the
        // gate has to be here too. Of those, only the ones on the dragged side move: the
        // opposite side's face did not move (applyFaceOffset keeps it put), so its openings
        // need no shift at all.
        const side = cur.kind === "cell" ? BOX_FACE_SIDES[faceIndex] : undefined;
        if (side && s.moveRidersWithCell) {
          const oldFace = side.positive ? cur.origin[side.axis] + cur.size[side.axis] : cur.origin[side.axis];
          const newFace = side.positive ? next.origin[side.axis] + next.size[side.axis] : next.origin[side.axis];
          const delta = newFace - oldFace;
          if (delta) {
            for (const oid of openingRidersOnSide(s, cur, faceIndex)) {
              const o = s.cells[oid];
              if (!o) continue;
              const origin: Vec3 = [...o.origin];
              origin[side.axis] += delta;
              let moved: BuilderCell = { ...o, origin };
              if (isGlobalOpening(moved)) moved = { ...moved, params: rehomeGlobalOpeningParams(cells, moved) };
              cells = { ...cells, [oid]: moved };
            }
          }
        }
        return { cells, dirty: true };
      }),
    setCellRotation: (id, rotation) =>
      withHistory((s) => {
        const cur = s.cells[id];
        if (!cur || cur.kind !== "equipment") return {};
        const prev = cur.rotation ?? [0, 0, 0];
        // Skip a no-op set so a gizmo that fires objectChange without moving
        // (or the manual panel re-applying the same value) doesn't spawn an
        // empty undo step.
        if (
          prev[0] === rotation[0] &&
          prev[1] === rotation[1] &&
          prev[2] === rotation[2]
        )
          return {};
        return {
          cells: { ...s.cells, [id]: { ...cur, rotation } },
          dirty: true,
        };
      }),
    bumpSelectedFloor: (delta) =>
      withHistory((s) => {
        const sel = s.selection;
        if (!sel?.cellId) return {};
        const cell = s.cells[sel.cellId];
        // Equipment and openings ride on a floor; a space cell defines the
        // floors itself, so it doesn't bump.
        if (!cell || (cell.kind !== "equipment" && cell.kind !== "opening"))
          return {};
        // Floor levels = the distinct base-Z of the space cells, ascending: those
        // of its own structure, whose frame its coordinates are in.
        const structure = itemStructure(cell, s.cells, s.groups, s.loftMembers);
        const own = Object.values(s.cells).filter((c) => c.kind === "cell" && c.group === structure);
        const floors = Array.from(new Set(own.map((c) => c.origin[2]))).sort((a, b) => a - b);
        if (floors.length < 2) return {};
        const z = cell.origin[2];
        let ci = 0;
        for (let i = 0; i < floors.length; i++)
          if (floors[i] <= z + 1e-6) ci = i;
        const ti = ci + delta;
        if (ti < 0 || ti >= floors.length) return {}; // no floor that way
        const dz = floors[ti] - floors[ci];
        const origin: Vec3 = [
          cell.origin[0],
          cell.origin[1],
          cell.origin[2] + dz,
        ];
        // Re-home SPACE_NAME to a space cell on the new floor whose XY footprint
        // holds the moved object (best-effort; geometry keys on X/Y/Z, not name).
        const host = own.find(
          (c) =>
            c.kind === "cell" &&
            Math.abs(c.origin[2] - floors[ti]) < 1e-6 &&
            c.origin[0] - 1e-6 <= origin[0] &&
            origin[0] <= c.origin[0] + c.size[0] + 1e-6 &&
            c.origin[1] - 1e-6 <= origin[1] &&
            origin[1] <= c.origin[1] + c.size[1] + 1e-6,
        );
        const params = host
          ? { ...cell.params, SPACE_NAME: host.name }
          : cell.params;
        return {
          cells: { ...s.cells, [cell.id]: { ...cell, origin, params } },
          dirty: true,
        };
      }),
    renameCell: (id, name) =>
      withHistory((s) => {
        const cur = s.cells[id];
        const trimmed = name.trim();
        if (!cur || !trimmed || trimmed === cur.name) return {};
        // Reject a name already taken by another cell — connections and the
        // compiled entities key on the name, so it must stay unique.
        if (
          Object.values(s.cells).some((c) => c.id !== id && c.name === trimmed)
        )
          return {};
        const cells = { ...s.cells, [id]: { ...cur, name: trimmed } };
        // An opening names its space BY NAME (SPACE_NAME): a workbook opening (local) is placed
        // on a side of it, so a stale name would be written back against a space that is no
        // longer there; a global opening's SPACE_NAME is metadata only, but it still follows the
        // rename -- a stale name is as wrong as a missing one for filing it.
        if (cur.kind === "cell") {
          for (const c of Object.values(s.cells)) {
            if (c.kind === "opening" && c.params?.SPACE_NAME === cur.name)
              cells[c.id] = { ...c, params: { ...c.params, SPACE_NAME: trimmed } };
          }
        }
        // Equipment names are referenced by system connections; rewrite them
        // in the same history step so a rename never orphans a run.
        let systems = s.systems;
        if (cur.kind === "equipment") {
          systems = Object.fromEntries(
            Object.entries(s.systems).map(([sid, sys]) => [
              sid,
              {
                ...sys,
                connections: sys.connections.map((c) =>
                  c.equipment === cur.name ? { ...c, equipment: trimmed } : c,
                ),
              },
            ]),
          );
        }
        // Enclosure is keyed by cell name too — carry it across a rename.
        let blueprintOptions = s.blueprintOptions;
        const enc = (blueprintOptions as { enclosed_cells?: string[] })
          .enclosed_cells;
        if (
          cur.kind === "cell" &&
          Array.isArray(enc) &&
          enc.includes(cur.name)
        ) {
          blueprintOptions = {
            ...blueprintOptions,
            enclosed_cells: enc.map((n) => (n === cur.name ? trimmed : n)),
          };
        }
        // The plugins' rows that name a space by name (a shell's modifications) follow it too, in
        // this same undo step (refsSlice `renameSpace`).
        const docExtras = cur.kind === "cell" ? extrasForSpaceRename(s.docExtras, cur.name, trimmed, BUILDER_DOC_KEYS) : s.docExtras;
        return { cells, systems, blueprintOptions, ...(docExtras !== s.docExtras ? { docExtras } : {}), dirty: true };
      }),
    setCellParam: (id, key, value) =>
      withHistory((s) => {
        const cur = s.cells[id];
        if (!cur) return {};
        const params = { ...cur.params };
        if (value === undefined || value === null || value === "")
          delete params[key];
        else params[key] = value;
        return { cells: { ...s.cells, [id]: { ...cur, params } }, dirty: true };
      }),
    setCellsIncluded: (ids, include) =>
      withHistory((s) => {
        let cells = s.cells;
        let loftMembers = s.loftMembers;
        const touchedMembers = new Set<string>();
        for (const id of new Set(ids)) {
          const cur = s.cells[id];
          if (!cur) continue;
          // A loft band carries no INCLUDE of its own -- the flag is the whole MEMBER's
          // (`setMemberIncluded`/`loftSlice.setLoftMemberIncluded`'s own rule). Several
          // selected bays of the same member toggle it only once.
          if (cur.kind === "loft") {
            const memberName = cur.loft?.member;
            if (!memberName || touchedMembers.has(memberName)) continue;
            const member = loftMembers.find((m) => m.NAME === memberName);
            if (!member) continue;
            const next = setMemberIncluded(member, include);
            if (next === member) continue;
            touchedMembers.add(memberName);
            loftMembers = replaceLoftMember(loftMembers, memberName, next);
            cells = regenLoftMemberCells(cells, next);
            continue;
          }
          if (isItemIncluded(cur) === include) continue;
          if (cells === s.cells) cells = { ...s.cells };
          cells[id] = { ...cur, params: withInclude(cur.params, include) };
        }
        return cells === s.cells && loftMembers === s.loftMembers ? {} : { cells, loftMembers, dirty: true };
      }),
    applyFaceExtension: (id, faceIndex, length) => {
      const s = get();
      const cur = s.cells[id];
      const side = BOX_FACE_SIDES[faceIndex];
      if (!cur || !side || !length) return;
      // outward extension of a negative face = negative offset along +axis
      const next = applyFaceOffset(
        cur,
        side.axis,
        side.positive,
        side.positive ? length : -length,
        s.gridStep || 0.1,
      );
      s.resizeCellWithOpenings(id, faceIndex, { origin: next.origin, size: next.size });
    },
    setEdgeLength: (id, axis, length) => {
      const s = get();
      const cur = s.cells[id];
      if (!cur || !(length > 0)) return;
      const next = withAxisLength(cur, axis, length, s.gridStep || 0.1);
      // withAxisLength keeps the origin fixed, so the POSITIVE face along `axis` is the one
      // that actually moved -- that side's openings are the ones to carry.
      const faceIndex = BOX_FACE_SIDES.findIndex((side) => side.axis === axis && side.positive);
      s.resizeCellWithOpenings(id, faceIndex, { origin: next.origin, size: next.size });
    },
    // Cascading: deleting a Space also deletes every item placed in it (equipment, openings,
    // and a plugin's own loads/supports/modifications that name it) -- the user's own report,
    // "we don't want to end up having a lot of unassigned items if the level item above is
    // deleted". Equipment and openings have no children of their own, so for those `cellIds`
    // below is just `{id}`: this is the one `removeCell` every caller (Classic, the Docked UI,
    // the Delete key, a row menu) already goes through, so the cascade reaches all of them.
    removeCell: (id) => {
      const cell = get().cells[id];
      if (!cell) return;
      const cellIds = cellIdsForSpace(get().cells, cell);
      const refIds = cell.kind === "cell" ? refIdsForSpace(get().refs, cell.name, cell.group) : [];
      // Only the ones `removeRef` will actually remove -- a read-only ref (its provider offers
      // no `remove`, or this ref's own `edit.remove` is false) is left exactly where it is, so
      // counting it as "deleted" in the toast would overstate what the cascade did.
      const removableRefIds = refIds.filter((rid) => get().refs[rid]?.edit.remove);
      const childCount = cellIds.size - 1 + removableRefIds.length;
      const inTransaction = childCount > 0;
      if (inTransaction) get().beginTransaction();
      withHistory((s) => {
        const cells = { ...s.cells };
        let removedAny = false;
        for (const cid of cellIds) {
          if (cells[cid]) {
            delete cells[cid];
            removedAny = true;
          }
        }
        if (!removedAny) return {};
        const selectionGone = !!s.selection?.cellId && cellIds.has(s.selection.cellId);
        return {
          cells,
          dirty: true,
          selection: selectionGone ? null : s.selection,
          selectedCellIds: s.selectedCellIds.filter((cid) => !cellIds.has(cid)),
          gizmoMode: selectionGone ? "none" : s.gizmoMode,
        };
      });
      // Grouped per provider, DESCENDING position: a positional-key provider re-projects its
      // rows fresh after each removal, so going front-to-back would shift a later target under
      // a still-pending id (see orderRefIdsForCascadeRemoval's own docstring).
      for (const refId of orderRefIdsForCascadeRemoval(get().refs, refIds)) get().removeRef(refId);
      if (inTransaction) get().endTransaction();
      if (childCount > 0) {
        const noun = childCount === 1 ? "item" : "items";
        // Undo must only ever undo THIS cascade: guarded by `historyToken`, an identity stamped
        // on the history entry THIS cascade just pushed (historySlice.ts), captured right after
        // it landed. Another edit, or an unrelated undo/redo, before the toast is dismissed
        // bumps the token regardless of which way `past.length` happens to move -- Undo then
        // does nothing rather than reach past it and take back the WRONG step. `past.length`
        // alone could not tell the two apart: HISTORY_LIMIT caps it at the same ceiling before
        // and after a further push, and an undo followed by a new edit can land back on the
        // exact depth it undid from.
        const token = get().historyToken;
        showCascadeDeleteToast(`Deleted ${cell.name} and ${childCount} ${noun} inside it`, () => {
          if (get().historyToken === token) get().undo();
        });
      }
    },

  };
};
