/**
 * What rides along with a SPACE cell: the equipment sitting inside its footprint, and the
 * openings that belong to it. One rule, shared by a single space's move, a multi-selection's
 * move and a resize (which only takes the openings on the one dragged side) -- equipment riding
 * along with a moved space used to be worked out twice, once in the scene's own gizmo code and
 * once for a multi-selection; a resize carried nothing at all.
 *
 * Pure over the builder's own state shapes -- no store, no scene (the rest of utils/cellbuilder's
 * own rule), so it is one function whether the caller is a live drag or a keyboard shortcut.
 */

import type {BuilderCell} from "@/state/cellbuilder/types";
import type {CellGroup} from "./groups";
import {itemStructure} from "./include";
import {BOX_FACE_SIDES, nearestFaceStraddled, type FaceSide} from "./snap";

export type RiderState = {
  cells: Record<string, BuilderCell>;
  groups: readonly CellGroup[];
  loftMembers: readonly {NAME: string; STRUCTURE_NAME?: string}[];
  /** Named while a duplicate/mirror copy is being placed: only a rider that is ITSELF one of
   * these copies may ride along with it (the original's own riders stay with the original). */
  placingCopyIds: readonly string[] | null;
};

/** Equipment belonging to `cell`: by its own SPACE_NAME when it names this cell (the seat
 * recorded by insertEquipmentIntoCell/insertEquipmentAtLocal — see docCodec's
 * `containingCellName`, the same authority the exporter uses), or — for one with no seat
 * recorded — geometrically, its CENTRE inside `cell`'s box (all 3 axes, so the two floors of a
 * stacked model don't grab each other's units). Named-but-pointed-elsewhere never falls back to
 * geometry here, matching `openingRiders`.
 *
 * The geometric-only rule this replaced missed every roof/floor-mounted unit: equipment seated
 * ONTO a roof (or hung below a floor) has its centre OUTSIDE the host cell's Z range on purpose
 * (`placeInCell`'s "top"/"bottom" sides), so it never counted as that space's rider — a space
 * mirrored (or moved) its openings but left its roof equipment behind. */
export function equipmentRiders(st: RiderState, cell: BuilderCell): string[] {
  if (cell.kind !== "cell") return [];
  const [ox, oy, oz] = cell.origin;
  const [dx, dy, dz] = cell.size;
  const placing = st.placingCopyIds;
  const ids: string[] = [];
  for (const c of Object.values(st.cells)) {
    if (c.kind !== "equipment") continue;
    if (itemStructure(c, st.cells, st.groups, st.loftMembers) !== cell.group) continue;
    if (placing && !placing.includes(c.id)) continue;
    const named = c.params?.SPACE_NAME;
    if (named === cell.name) {
      ids.push(c.id);
      continue;
    }
    if (named !== undefined && named !== "") continue; // seated elsewhere: never this cell's rider
    const cx = c.origin[0] + c.size[0] / 2;
    const cy = c.origin[1] + c.size[1] / 2;
    const cz = c.origin[2] + c.size[2] / 2;
    if (cx >= ox && cx <= ox + dx && cy >= oy && cy <= oy + dy && cz >= oz && cz <= oz + dz) ids.push(c.id);
  }
  return ids;
}

/** Every opening belonging to `cell`, with the box-face side (a `BOX_FACE_SIDES` index) it is
 * on: by its own SPACE_NAME/SPACE_SIDE when they name this cell (kept in sync on every move of a
 * GLOBAL opening — see cellsSlice.ts's `rehomeGlobalOpeningParams`), or — for one whose metadata
 * is missing or does not (yet) agree with its actual box, e.g. one just placed — geometrically,
 * the face its centre currently straddles (`nearestFaceStraddled`). Scoped by `placingCopyIds`
 * exactly as `equipmentRiders` is. */
export function openingRiders(st: RiderState, cell: BuilderCell): Map<string, number> {
  const out = new Map<string, number>();
  if (cell.kind !== "cell") return out;
  const placing = st.placingCopyIds;
  for (const c of Object.values(st.cells)) {
    if (c.kind !== "opening") continue;
    if (placing && !placing.includes(c.id)) continue;
    const named = c.params?.SPACE_NAME;
    let side: FaceSide | undefined;
    if (named === cell.name) {
      const spaceSide = c.params?.SPACE_SIDE;
      side =
        typeof spaceSide === "string"
          ? BOX_FACE_SIDES.find((s) => s.label.replace("+", "") === spaceSide)
          : undefined;
      if (!side) side = nearestFaceStraddled(c, [cell])?.side;
    } else if (named === undefined || named === "") {
      side = nearestFaceStraddled(c, [cell])?.side;
    }
    if (side) out.set(c.id, BOX_FACE_SIDES.indexOf(side));
  }
  return out;
}

/** The ids of every opening riding on `cell`'s one given side (a `BOX_FACE_SIDES` index) --
 * what a resize of that one side carries along, instead of every opening on the space. */
export function openingRidersOnSide(st: RiderState, cell: BuilderCell, faceIndex: number): string[] {
  const ids: string[] = [];
  for (const [id, side] of openingRiders(st, cell)) if (side === faceIndex) ids.push(id);
  return ids;
}
