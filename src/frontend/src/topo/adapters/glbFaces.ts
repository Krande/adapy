// Adapter: a model GLB's opt-in face ranges (`face_ranges_node<m>`, STEP face ids, written by
// `occ_faces_to_glb.py` and adacpp's native face regions) -> TopoRefs. This is how Topology
// Output's per-face picking joins the shared topology selection: a picked triangle of a node's
// draw range becomes `{owner: <model key>, kind: "face", id: <STEP face id>}`.

import type { TopoRef } from "../ref";

/** One node's face ranges, in index units relative to the node's draw range. */
export type FaceRangeRow = readonly [start: number, len: number, faceId: number, seq: number];

/** The face a node-relative index offset falls in, or null. Rows are sorted by start. */
export function faceRowAt(rows: readonly FaceRangeRow[], indexOffset: number): FaceRangeRow | null {
  let lo = 0;
  let hi = rows.length - 1;
  while (lo <= hi) {
    const mid = (lo + hi) >> 1;
    const r = rows[mid];
    if (indexOffset < r[0]) hi = mid - 1;
    else if (indexOffset >= r[0] + r[1]) lo = mid + 1;
    else return r;
  }
  return null;
}

/** The face ref of a triangle (`tri`, counted within the node's draw range) of model `owner`. */
export function glbFaceRef(owner: string, rows: readonly FaceRangeRow[], tri: number): TopoRef | null {
  const r = faceRowAt(rows, tri * 3);
  return r ? { owner, kind: "face", id: r[2], seq: r[3] } : null;
}
