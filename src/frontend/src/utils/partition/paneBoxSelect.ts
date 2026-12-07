// Box selection in the partition panes: the rectangle the viewer's marquee draws (the camera
// mapping's "select" drag, Shift + left by default), rightwards a WINDOW (what lies wholly inside),
// leftwards a CROSSING (what the rectangle touches), as the regular viewer's `screenBox`. It
// selects by the pick mode -- cells, faces, edges or vertices -- on the projected geometry of the
// pane's topology, only what is shown (hidden / ghosted / ignored cells are left out by the caller's
// `cells`) and kept by the section planes (`keep`).
//
// No stores, no three.js: node-testable.

import type { TopoIndex } from "@/topo/model";
import type { TopoKind, Vec3 } from "@/topo/ref";

/** A rectangle in CSS px of the view. */
export interface PxRect {
  readonly x0: number;
  readonly y0: number;
  readonly x1: number;
  readonly y1: number;
}

export type BoxMode = "window" | "crossing";

/** Rightwards a window, leftwards a crossing (the regular viewer's rule). */
export const boxModeOf = (startX: number, endX: number): BoxMode => (endX >= startX ? "window" : "crossing");

export const pxRect = (a: { x: number; y: number }, b: { x: number; y: number }): PxRect => ({ x0: Math.min(a.x, b.x), y0: Math.min(a.y, b.y), x1: Math.max(a.x, b.x), y1: Math.max(a.y, b.y) });

/** Points projected: x, y (px) and whether each is in front of the camera, 3 numbers per point. */
export type ProjectPoints = (points: Float32Array) => Float32Array;

const inRect = (r: PxRect, x: number, y: number) => x >= r.x0 && x <= r.x1 && y >= r.y0 && y <= r.y1;

function segMeetsRect(r: PxRect, ax: number, ay: number, bx: number, by: number): boolean {
  if (inRect(r, ax, ay) || inRect(r, bx, by)) return true;
  // Liang-Barsky clip of the segment against the rectangle.
  let t0 = 0;
  let t1 = 1;
  const dx = bx - ax;
  const dy = by - ay;
  for (const [p, q] of [
    [-dx, ax - r.x0],
    [dx, r.x1 - ax],
    [-dy, ay - r.y0],
    [dy, r.y1 - ay],
  ] as const) {
    if (p === 0) {
      if (q < 0) return false;
      continue;
    }
    const t = q / p;
    if (p < 0) t0 = Math.max(t0, t);
    else t1 = Math.min(t1, t);
    if (t0 > t1) return false;
  }
  return true;
}

function triMeetsRect(r: PxRect, p: Float32Array, a: number, b: number, c: number): boolean {
  const ax = p[a], ay = p[a + 1], bx = p[b], by = p[b + 1], cx = p[c], cy = p[c + 1];
  if (segMeetsRect(r, ax, ay, bx, by) || segMeetsRect(r, bx, by, cx, cy) || segMeetsRect(r, cx, cy, ax, ay)) return true;
  // The rectangle wholly inside the triangle: one corner is.
  const s = (x0: number, y0: number, x1: number, y1: number, x: number, y: number) => (x1 - x0) * (y - y0) - (y1 - y0) * (x - x0);
  const d1 = s(ax, ay, bx, by, r.x0, r.y0), d2 = s(bx, by, cx, cy, r.x0, r.y0), d3 = s(cx, cy, ax, ay, r.x0, r.y0);
  return (d1 >= 0 && d2 >= 0 && d3 >= 0) || (d1 <= 0 && d2 <= 0 && d3 <= 0);
}

/** Whether a set of points (and the triangles / segments over them) is taken by the box. */
function takes(r: PxRect, mode: BoxMode, pts: Float32Array, kept: (i: number) => boolean, shape: "tris" | "line" | "points"): boolean {
  const n = pts.length / 3;
  let any = false;
  for (let i = 0; i < n; i++) {
    if (!kept(i)) continue;
    any = true;
    const front = pts[i * 3 + 2] > 0;
    const inside = front && inRect(r, pts[i * 3], pts[i * 3 + 1]);
    if (mode === "window" && !inside) return false;
    if (mode === "crossing" && inside) return true;
  }
  if (!any) return false;
  if (mode === "window") return true;
  // Crossing with no point inside: an edge or a triangle across the rectangle.
  if (shape === "line") {
    for (let i = 0; i + 1 < n; i++) if (kept(i) && kept(i + 1) && pts[i * 3 + 2] > 0 && pts[i * 3 + 5] > 0 && segMeetsRect(r, pts[i * 3], pts[i * 3 + 1], pts[i * 3 + 3], pts[i * 3 + 4])) return true;
  } else if (shape === "tris") {
    for (let i = 0; i + 2 < n; i += 3) if (kept(i) && kept(i + 1) && kept(i + 2) && pts[i * 3 + 2] > 0 && pts[i * 3 + 5] > 0 && pts[i * 3 + 8] > 0 && triMeetsRect(r, pts, i * 3, i * 3 + 3, i * 3 + 6)) return true;
  }
  return false;
}

/**
 * The ids of `kind` the box takes, of the cells in `cells`: cells and faces by their triangles,
 * edges by their polylines, vertices by their points. `keep` drops points cut away by the section
 * planes (model coordinates).
 */
export function boxSelectTopo(index: TopoIndex, kind: TopoKind, project: ProjectPoints, r: PxRect, mode: BoxMode, cells: ReadonlySet<number>, keep: (p: Vec3) => boolean = () => true): number[] {
  const keptOf = (src: ArrayLike<number>) => (i: number) => keep([src[i * 3], src[i * 3 + 1], src[i * 3 + 2]]);
  const out: number[] = [];
  if (kind === "solid") {
    for (const c of index.model.cells) if (cells.has(c.id) && takes(r, mode, project(c.positions), keptOf(c.positions), "tris")) out.push(c.id);
    return out;
  }
  const shownFace = (f: number) => (index.face(f)?.cells ?? []).some((c) => cells.has(c));
  if (kind === "face") {
    for (const f of index.model.faces) {
      if (!shownFace(f.id)) continue;
      const first = index.faceRanges(f.id).find((x) => cells.has(x.cell)) ?? index.faceRanges(f.id)[0];
      if (!first) continue;
      const soup = index.cell(first.cell)!.positions.subarray(first.range.start * 9, (first.range.start + first.range.count) * 9);
      if (takes(r, mode, project(soup), keptOf(soup), "tris")) out.push(f.id);
    }
    return out;
  }
  const shownEdges = index.model.edges.filter((e) => e.faces.some(shownFace));
  if (kind === "edge") {
    for (const e of shownEdges) if (e.polyline.length >= 6 && takes(r, mode, project(e.polyline), keptOf(e.polyline), "line")) out.push(e.id);
    return out;
  }
  const verts = new Set(shownEdges.flatMap((e) => e.verts));
  for (const v of index.model.vertices) {
    if (!verts.has(v.id)) continue;
    const p = new Float32Array(v.p);
    if (takes(r, "window", project(p), keptOf(p), "points")) out.push(v.id);
  }
  return out;
}
