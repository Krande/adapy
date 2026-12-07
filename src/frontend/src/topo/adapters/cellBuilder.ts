// Adapter: the cell builder's own pick result (`CellSelection`) <-> TopoRef, so the builder can
// move onto the shared topology selection store (`topo/selectionStore.ts`, planned for v2) without
// changing what it picks. A builder cell is a box: its faces are `faceIndex` 0..5 (BoxGeometry
// material order +x, -x, +y, -y, +z, -z) and an edge is named by its axis and the boundary it lies
// on. The ids below encode that so a ref round-trips.

import type { CellSelection } from "@/state/cellbuilder/types";
import type { EdgeHit } from "@/utils/cellbuilder/snap";
import type { TopoRef } from "../ref";

/** The owner of every builder ref: there is one builder document open at a time. */
export const CELL_BUILDER_OWNER = "cellbuilder";

export function cellSelectionToRef(sel: CellSelection): TopoRef {
  if (sel.kind === "face" && sel.faceIndex !== undefined) {
    return { owner: CELL_BUILDER_OWNER, kind: "face", id: `${sel.cellId}#f${sel.faceIndex}` };
  }
  if (sel.kind === "edge" && sel.edge) {
    const e = sel.edge;
    return {
      owner: CELL_BUILDER_OWNER,
      kind: "edge",
      id: `${sel.cellId}#e${e.axis}${e.boundaryAxis}${e.boundaryPositive ? "+" : "-"}${sel.faceIndex ?? ""}`,
    };
  }
  return { owner: CELL_BUILDER_OWNER, kind: "solid", id: sel.cellId };
}

export function refToCellSelection(ref: TopoRef): CellSelection | null {
  if (ref.owner !== CELL_BUILDER_OWNER) return null;
  const id = String(ref.id);
  if (ref.kind === "solid") return { kind: "cell", cellId: id };
  const face = /^(.*)#f(\d)$/.exec(id);
  if (ref.kind === "face" && face) return { kind: "face", cellId: face[1], faceIndex: Number(face[2]) };
  const edge = /^(.*)#e([012])([012])([+-])(\d?)$/.exec(id);
  if (ref.kind === "edge" && edge) {
    const hit: EdgeHit = {
      axis: Number(edge[2]) as 0 | 1 | 2,
      boundaryAxis: Number(edge[3]) as 0 | 1 | 2,
      boundaryPositive: edge[4] === "+",
    };
    return { kind: "edge", cellId: edge[1], edge: hit, ...(edge[5] ? { faceIndex: Number(edge[5]) } : {}) };
  }
  return null;
}
