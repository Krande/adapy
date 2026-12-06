// P7 -- explode / shrink, as two RELATIVE morph targets per cell, so a slider pair moves cells
// on the GPU and picking stays right with no new code (three.js's raycast, and
// `customBatchedMesh/morph.ts`'s CPU path, both apply morph influences):
//
//   shrink  : (c_cell - v)  -- influence s in [0, 1): each cell shrinks towards its own centroid,
//             so every interface opens into two parallel faces with a gap between them;
//   explode : (c_cell - C)  -- influence e >= 0: cells move away from the assembly centre C.
//
// v' = v + s (c_cell - v) + e (c_cell - C). Picking either side of an opened interface still
// resolves to the one face id (the face ranges do not move).
//
// No three.js: the targets are plain arrays the viewport puts on its geometry.

import type { Vec3 } from "./ref";

export const SHRINK_MAX = 0.9;
export const EXPLODE_MAX = 2;

/** The shrink and explode targets for one cell's positions (3 floats per vertex). */
export function explodeTargets(positions: ArrayLike<number>, cellCentroid: Vec3, centre: Vec3): { shrink: Float32Array; explode: Float32Array } {
  const n = positions.length;
  const shrink = new Float32Array(n);
  const explode = new Float32Array(n);
  const ex = cellCentroid[0] - centre[0];
  const ey = cellCentroid[1] - centre[1];
  const ez = cellCentroid[2] - centre[2];
  for (let i = 0; i + 2 < n; i += 3) {
    shrink[i] = cellCentroid[0] - positions[i];
    shrink[i + 1] = cellCentroid[1] - positions[i + 1];
    shrink[i + 2] = cellCentroid[2] - positions[i + 2];
    explode[i] = ex;
    explode[i + 1] = ey;
    explode[i + 2] = ez;
  }
  return { shrink, explode };
}

/** Where a vertex is drawn for influences (s, e): the CPU mirror of the GPU morph. */
export function morphPoint(v: Vec3, cellCentroid: Vec3, centre: Vec3, s: number, e: number): Vec3 {
  return [
    v[0] + s * (cellCentroid[0] - v[0]) + e * (cellCentroid[0] - centre[0]),
    v[1] + s * (cellCentroid[1] - v[1]) + e * (cellCentroid[1] - centre[1]),
    v[2] + s * (cellCentroid[2] - v[2]) + e * (cellCentroid[2] - centre[2]),
  ];
}

/** The assembly centre: the volume-weighted mean of the cell centroids. */
export function assemblyCentre(cells: readonly { centroid: Vec3; volume: number }[]): Vec3 {
  let w = 0;
  const c = [0, 0, 0];
  for (const cell of cells) {
    const k = cell.volume > 0 ? cell.volume : 1;
    w += k;
    c[0] += k * cell.centroid[0];
    c[1] += k * cell.centroid[1];
    c[2] += k * cell.centroid[2];
  }
  return w > 0 ? [c[0] / w, c[1] / w, c[2] / w] : [0, 0, 0];
}

export function clampShrink(s: number): number {
  return Math.max(0, Math.min(SHRINK_MAX, s));
}

export function clampExplode(e: number): number {
  return Math.max(0, Math.min(EXPLODE_MAX, e));
}
