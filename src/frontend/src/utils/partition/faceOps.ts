// Face operations the user asks the partition engine for, from a face selection (journal ops,
// applied by the engine on its next run): the geometry their dialogs preview.
//
//   make_coplanar  several faces (cell faces of the partition pane or input faces, `<body>:F<k>`)
//                  onto the plane of one control face: each target's max deviation from that plane
//                  (mm) and its angle to it.
//   extend_face    one face's plane extended into cells: the plane clipped to each target cell's box,
//                  drawn as a translucent quad.
//
// No stores, no three.js: node-testable.

import type { TopoIndex } from "@/topo/model";
import type { TopoRef, Vec3 } from "@/topo/ref";

/** What the right-click menu offers for the selection: "Make coplanar" with two or more faces (of
 *  the partition and / or the input pane; the control is the face right-clicked when it is one of
 *  them, else the last picked), "Extend face" with a face and one or more partition cells. */
export function faceOpTargets(
  items: readonly TopoRef[],
  underPointer: TopoRef | null,
  owner: string | null,
  inputOwner: string | null,
): {
  coplanar: { faces: TopoRef[]; control: TopoRef } | null;
  extend: { face: TopoRef; cells: number[] } | null;
} {
  const faces = items.filter((r) => r.kind === "face" && (r.owner === owner || r.owner === inputOwner));
  const cells = items.filter((r) => r.kind === "solid" && r.owner === owner).map((r) => Number(r.id));
  const hit = underPointer && faces.find((f) => f.owner === underPointer.owner && f.id === underPointer.id);
  const control = hit ?? faces[faces.length - 1];
  return {
    coplanar: faces.length >= 2 ? { faces, control } : null,
    extend: faces.length >= 1 && cells.length >= 1 ? { face: control, cells } : null,
  };
}

export interface Plane {
  /** Unit normal. */
  readonly n: Vec3;
  /** n . x = d */
  readonly d: number;
  /** A point on the face (its locator). */
  readonly point: Vec3;
}

/** The vertices of a face's triangles (model coordinates, 3 floats each). */
export function faceVertices(index: TopoIndex, faceId: number): Float32Array {
  const out: number[] = [];
  // One side is enough: an internal face is drawn the same in both of its cells.
  const first = index.faceRanges(faceId)[0];
  if (!first) return new Float32Array(0);
  const p = index.cell(first.cell)!.positions;
  for (let k = first.range.start * 9; k < (first.range.start + first.range.count) * 9; k++) out.push(p[k]);
  return new Float32Array(out);
}

/** A face's plane: its table normal (planar faces), else the area-weighted normal of its
 *  triangles. Null without triangles and normal. */
export function facePlane(index: TopoIndex, faceId: number): Plane | null {
  const f = index.face(faceId);
  if (!f) return null;
  let n: Vec3 | null = f.normal ? [...f.normal] : null;
  if (!n) {
    const v = faceVertices(index, faceId);
    const s: [number, number, number] = [0, 0, 0];
    for (let i = 0; i + 8 < v.length; i += 9) {
      const ax = v[i + 3] - v[i], ay = v[i + 4] - v[i + 1], az = v[i + 5] - v[i + 2];
      const bx = v[i + 6] - v[i], by = v[i + 7] - v[i + 1], bz = v[i + 8] - v[i + 2];
      s[0] += ay * bz - az * by;
      s[1] += az * bx - ax * bz;
      s[2] += ax * by - ay * bx;
    }
    n = Math.hypot(...s) > 0 ? s : null;
  }
  if (!n) return null;
  const l = Math.hypot(...n);
  const u: Vec3 = [n[0] / l, n[1] / l, n[2] / l];
  return { n: u, d: u[0] * f.point[0] + u[1] * f.point[1] + u[2] * f.point[2], point: f.point };
}

/** Millimetres per model unit. */
export function mmPerUnit(units: string): number {
  return units === "mm" ? 1 : units === "cm" ? 10 : 1000;
}

export interface CoplanarPreview {
  /** The largest distance of the target face's vertices from the control plane, mm. */
  readonly maxDeviationMm: number;
  /** The angle between the target's plane and the control plane, degrees (0..90). */
  readonly angleDeg: number;
}

/** How far `target` (a face of `targetIndex`) is from the control plane. */
export function coplanarPreview(control: Plane, targetIndex: TopoIndex, targetFace: number): CoplanarPreview | null {
  const v = faceVertices(targetIndex, targetFace);
  const tp = facePlane(targetIndex, targetFace);
  if (!v.length || !tp) return null;
  let max = 0;
  const [nx, ny, nz] = control.n;
  for (let i = 0; i + 2 < v.length; i += 3) max = Math.max(max, Math.abs(nx * v[i] + ny * v[i + 1] + nz * v[i + 2] - control.d));
  const c = Math.min(1, Math.abs(nx * tp.n[0] + ny * tp.n[1] + nz * tp.n[2]));
  return { maxDeviationMm: max * mmPerUnit(targetIndex.model.units), angleDeg: (Math.acos(c) * 180) / Math.PI };
}

/** The axis-aligned box of a soup, `[minx, miny, minz, maxx, maxy, maxz]`, or null. */
export function soupBox(p: ArrayLike<number>): [number, number, number, number, number, number] | null {
  if (p.length < 3) return null;
  const b: [number, number, number, number, number, number] = [Infinity, Infinity, Infinity, -Infinity, -Infinity, -Infinity];
  for (let i = 0; i + 2 < p.length; i += 3)
    for (let k = 0; k < 3; k++) {
      b[k] = Math.min(b[k], p[i + k]);
      b[k + 3] = Math.max(b[k + 3], p[i + k]);
    }
  return b;
}

/** The plane clipped to a box: the polygon where it cuts the box (corners in order), or [] when it
 *  misses. */
export function planeInBox(plane: Pick<Plane, "n" | "d">, box: readonly number[]): Vec3[] {
  const c = (i: number): Vec3 => [box[i & 1 ? 3 : 0], box[i & 2 ? 4 : 1], box[i & 4 ? 5 : 2]];
  const dist = (p: Vec3) => plane.n[0] * p[0] + plane.n[1] * p[1] + plane.n[2] * p[2] - plane.d;
  const pts: Vec3[] = [];
  for (let a = 0; a < 8; a++)
    for (const bit of [1, 2, 4]) {
      if (a & bit) continue;
      const b = a | bit;
      const pa = c(a), pb = c(b);
      const da = dist(pa), db = dist(pb);
      if ((da > 0 && db > 0) || (da < 0 && db < 0) || da === db) continue;
      const t = da / (da - db);
      pts.push([pa[0] + (pb[0] - pa[0]) * t, pa[1] + (pb[1] - pa[1]) * t, pa[2] + (pb[2] - pa[2]) * t]);
    }
  if (pts.length < 3) return [];
  // Order around the centre, in the plane.
  const m: [number, number, number] = [0, 0, 0];
  for (const p of pts) for (let k = 0; k < 3; k++) m[k] += p[k] / pts.length;
  const n = plane.n;
  const ref: Vec3 = Math.abs(n[0]) < 0.9 ? [1, 0, 0] : [0, 1, 0];
  const u: Vec3 = [n[1] * ref[2] - n[2] * ref[1], n[2] * ref[0] - n[0] * ref[2], n[0] * ref[1] - n[1] * ref[0]];
  const w: Vec3 = [n[1] * u[2] - n[2] * u[1], n[2] * u[0] - n[0] * u[2], n[0] * u[1] - n[1] * u[0]];
  const ang = (p: Vec3) => Math.atan2((p[0] - m[0]) * w[0] + (p[1] - m[1]) * w[1] + (p[2] - m[2]) * w[2], (p[0] - m[0]) * u[0] + (p[1] - m[1]) * u[1] + (p[2] - m[2]) * u[2]);
  const out: Vec3[] = [];
  for (const p of pts.sort((a, b) => ang(a) - ang(b))) if (!out.some((q) => Math.hypot(q[0] - p[0], q[1] - p[1], q[2] - p[2]) < 1e-9)) out.push(p);
  return out.length >= 3 ? out : [];
}

/** Triangles (a fan) of polygons, for an overlay mesh. */
export function fanTriangles(polys: readonly Vec3[][]): Float32Array {
  const out: number[] = [];
  for (const poly of polys) for (let i = 1; i + 1 < poly.length; i++) out.push(...poly[0], ...poly[i], ...poly[i + 1]);
  return new Float32Array(out);
}

/** The extended plane of `plane` inside each of `cells` (their boxes), as triangles. */
export function extendPreview(plane: Pick<Plane, "n" | "d">, index: TopoIndex, cells: readonly number[]): Float32Array {
  const polys: Vec3[][] = [];
  for (const id of cells) {
    const b = soupBox(index.cell(id)?.positions ?? []);
    if (b) polys.push(planeInBox(plane, b));
  }
  return fanTriangles(polys.filter((p) => p.length));
}
