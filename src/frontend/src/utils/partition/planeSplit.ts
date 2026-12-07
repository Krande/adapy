// Partition cell by plane (Abaqus "Partition Cell: Define Cutting Plane"), as a DRAFT over the
// published run: the cutting plane, from one of three methods, splits the chosen cells.
//
//   point_normal    a point and a normal (the default)
//   three_points    three points not on one line
//   normal_to_edge  an edge and a point on it: the plane through that point, normal to the edge
//
// Every method resolves to a point and a unit normal; the journal op stores both
// (`partition_cells_by_plane`, `planeCutFeature`), so the engine never has to redo the picks.
//
// The split, in the viewer: a cell the plane crosses becomes two cells sharing one new face (the
// section, the "cap"). Faces the plane crosses split in two (on a neighbour too, so the model stays
// conforming); edges it crosses split at new vertices (a curved edge may cross more than once);
// each split face gets the cut line as new edges. Curved faces (cylinders, ...) split by their
// triangles, so a curved cell's halves are as fine as its tessellation: a draft, the engine cuts the
// exact B-rep on its next run. The cell on the plane's positive side keeps the id. A section with a
// hole (one loop inside another) or that does not close is left to the engine ("complex").
//
// Pure: node-testable.

import { chainSegments, polylineLengthAndMid } from "@/topo/derive";
import type { CellFaceRange, TopoCell, TopoEdge, TopoFace, TopoIndex, TopoModel, TopoVertex } from "@/topo/model";
import { boundsOf, soupVolume } from "@/topo/model";
import { sourcesOf } from "@/topo/queries";
import { cross, dot, pointInSoup, sub, unit, type Vec3 } from "@/topo/ref";

import { cellTopology, classifyCell } from "./cellClassify";
import { entityId } from "./reference";
import type { JournalFeature } from "./journal";

export const PLANE_CUT_OP = "partition_cells_by_plane";

export type PlaneMethod = "point_normal" | "three_points" | "normal_to_edge";
export const PLANE_METHODS: readonly PlaneMethod[] = ["point_normal", "three_points", "normal_to_edge"];

export interface CutPlane {
  readonly point: Vec3;
  /** Unit length. */
  readonly normal: Vec3;
}

const isFiniteVec = (v: readonly number[]) => v.length === 3 && v.every((x) => Number.isFinite(x));

/** The plane through `point` with `normal`, or why not. */
export function planeFromPointNormal(point: Vec3, normal: Vec3): CutPlane | string {
  if (!isFiniteVec(point)) return "the point needs three numbers";
  if (!isFiniteVec(normal) || Math.hypot(...normal) < 1e-12) return "the normal must not be zero";
  return { point: [...point], normal: unit(normal) };
}

/** The plane through three points (normal by the right hand: (b - a) x (c - a)), or why not. */
export function planeFromThreePoints(a: Vec3, b: Vec3, c: Vec3): CutPlane | string {
  if (![a, b, c].every(isFiniteVec)) return "each point needs three numbers";
  const n = cross(sub(b, a), sub(c, a));
  const scale = Math.max(Math.hypot(...sub(b, a)), Math.hypot(...sub(c, a)), 1e-30);
  if (Math.hypot(...n) <= 1e-9 * scale * scale) return "the three points are on one line";
  return { point: [...a], normal: unit(n) };
}

/** The point of a polyline nearest `at` (or at arc-length fraction `at`), its fraction and the
 *  polyline's direction there. Null for a polyline of fewer than two points. */
export function pointOnPolyline(poly: ArrayLike<number>, at: Vec3 | number): { point: Vec3; param: number; tangent: Vec3 } | null {
  const n = Math.floor(poly.length / 3);
  if (n < 2) return null;
  const P = (i: number): Vec3 => [poly[i * 3], poly[i * 3 + 1], poly[i * 3 + 2]];
  const lens: number[] = [];
  let total = 0;
  for (let i = 0; i < n - 1; i++) {
    const l = Math.hypot(...sub(P(i + 1), P(i)));
    lens.push(l);
    total += l;
  }
  let seg = 0;
  let t = 0;
  if (typeof at === "number") {
    let want = Math.min(1, Math.max(0, at)) * total;
    for (seg = 0; seg < lens.length - 1 && want > lens[seg]; seg++) want -= lens[seg];
    t = lens[seg] > 0 ? Math.min(1, want / lens[seg]) : 0;
  } else {
    let best = Infinity;
    for (let i = 0; i < n - 1; i++) {
      const a = P(i);
      const d = sub(P(i + 1), a);
      const dd = dot(d, d);
      const u = dd > 0 ? Math.min(1, Math.max(0, dot(sub(at, a), d) / dd)) : 0;
      const q: Vec3 = [a[0] + d[0] * u, a[1] + d[1] * u, a[2] + d[2] * u];
      const dist = Math.hypot(...sub(at, q));
      if (dist < best) {
        best = dist;
        seg = i;
        t = u;
      }
    }
  }
  const a = P(seg);
  const d = sub(P(seg + 1), a);
  const point: Vec3 = [a[0] + d[0] * t, a[1] + d[1] * t, a[2] + d[2] * t];
  let before = 0;
  for (let i = 0; i < seg; i++) before += lens[i];
  return { point, param: total > 0 ? (before + lens[seg] * t) / total : 0, tangent: unit(d) };
}

/** The plane normal to an edge (its polyline) at a point on it (or an arc-length fraction), or why not. */
export function planeNormalToEdge(poly: ArrayLike<number>, at: Vec3 | number): CutPlane | string {
  const p = pointOnPolyline(poly, at);
  if (!p) return "the edge has no length";
  if (Math.hypot(...p.tangent) < 1e-12) return "the edge has no direction there";
  return { point: p.point, normal: p.tangent };
}

/** A method's inputs (as the panel holds them) as a plane, or what is still missing / wrong. */
export function resolvePlane(
  index: TopoIndex,
  s: { readonly method: PlaneMethod; readonly point: Vec3 | null; readonly normal: Vec3 | null; readonly points: readonly (Vec3 | null)[]; readonly edge: { readonly id: number; readonly param: number } | null },
): CutPlane | string {
  if (s.method === "point_normal") return !s.point ? "needs a point" : !s.normal ? "needs a normal" : planeFromPointNormal(s.point, s.normal);
  if (s.method === "three_points") {
    const [a, b, c] = s.points;
    return a && b && c ? planeFromThreePoints(a, b, c) : `needs ${[a, b, c].filter((x) => !x).length} more point(s)`;
  }
  if (!s.edge) return "needs an edge";
  const e = index.edge(s.edge.id);
  return e ? planeNormalToEdge(e.polyline, s.edge.param) : `E${s.edge.id} is not in the model shown`;
}

/** The point of a polyline nearest a screen position (CSS px), by its projection; null when no
 *  segment is in front of the camera. */
export function nearestOnScreen(poly: ArrayLike<number>, project: (p: Vec3) => { x: number; y: number; visible: boolean }, x: number, y: number): Vec3 | null {
  let best: Vec3 | null = null;
  let bestD = Infinity;
  const n = Math.floor(poly.length / 3);
  const P = (i: number): Vec3 => [poly[i * 3], poly[i * 3 + 1], poly[i * 3 + 2]];
  for (let i = 0; i + 1 < n; i++) {
    const a = project(P(i));
    const b = project(P(i + 1));
    if (!a.visible || !b.visible) continue;
    const dx = b.x - a.x;
    const dy = b.y - a.y;
    const den = dx * dx + dy * dy;
    const t = den > 0 ? Math.max(0, Math.min(1, ((x - a.x) * dx + (y - a.y) * dy) / den)) : 0;
    const d = Math.hypot(a.x + dx * t - x, a.y + dy * t - y);
    if (d < bestD) [bestD, best] = [d, lerp(P(i), P(i + 1), t)];
  }
  return best;
}

// --- sections -----------------------------------------------------------------------------------

interface Frame {
  readonly n: Vec3;
  readonly d: number;
  /** Below this a signed distance is zero (on the plane). */
  readonly eps: number;
  /** Points closer than this are one point. */
  readonly weld: number;
}

function frameOf(model: Pick<TopoModel, "cells">, plane: CutPlane): Frame {
  const b = boundsOf(model);
  const extent = Math.max(Math.hypot(b[3] - b[0], b[4] - b[1], b[5] - b[2]), 1e-9);
  const n = unit(plane.normal);
  return { n, d: dot(n, plane.point), eps: extent * 1e-7, weld: extent * 1e-6 };
}

const sd = (f: Frame, p: ArrayLike<number>, i: number) => {
  const s = f.n[0] * p[i] + f.n[1] * p[i + 1] + f.n[2] * p[i + 2] - f.d;
  return Math.abs(s) <= f.eps ? 0 : s;
};

/** Min and max signed distance of a point list (3 floats each). */
function span(f: Frame, p: ArrayLike<number>): [number, number] {
  let lo = Infinity;
  let hi = -Infinity;
  for (let i = 0; i + 2 < p.length; i += 3) {
    const s = sd(f, p, i);
    if (s < lo) lo = s;
    if (s > hi) hi = s;
  }
  return [lo, hi];
}

type Side = "+" | "-" | "x" | "0";
const sideOfSpan = ([lo, hi]: [number, number]): Side => (lo < 0 && hi > 0 ? "x" : hi > 0 ? "+" : lo < 0 ? "-" : "0");

/** Points welded within a tolerance: the same index for the same point. */
class Welder {
  readonly pts: Vec3[] = [];
  constructor(private readonly tol: number) {}
  id(p: Vec3): number {
    for (let i = 0; i < this.pts.length; i++) {
      const q = this.pts[i];
      if (Math.abs(q[0] - p[0]) <= this.tol && Math.abs(q[1] - p[1]) <= this.tol && Math.abs(q[2] - p[2]) <= this.tol) return i;
    }
    this.pts.push(p);
    return this.pts.length - 1;
  }
}

const lerp = (a: Vec3, b: Vec3, t: number): Vec3 => [a[0] + (b[0] - a[0]) * t, a[1] + (b[1] - a[1]) * t, a[2] + (b[2] - a[2]) * t];
const tri = (p: ArrayLike<number>, i: number): [Vec3, Vec3, Vec3] => [
  [p[i], p[i + 1], p[i + 2]],
  [p[i + 3], p[i + 4], p[i + 5]],
  [p[i + 6], p[i + 7], p[i + 8]],
];

/** Where the plane cuts one triangle: a segment, or null. */
function triSection(f: Frame, p: ArrayLike<number>, i: number): [Vec3, Vec3] | null {
  const v = tri(p, i);
  const s = [sd(f, p, i), sd(f, p, i + 3), sd(f, p, i + 6)];
  if (s[0] === 0 && s[1] === 0 && s[2] === 0) return null;
  const pts: Vec3[] = [];
  for (let k = 0; k < 3; k++) if (s[k] === 0) pts.push(v[k]);
  for (let k = 0; k < 3; k++) {
    const j = (k + 1) % 3;
    if (s[k] !== 0 && s[j] !== 0 && s[k] * s[j] < 0) pts.push(lerp(v[k], v[j], s[k] / (s[k] - s[j])));
  }
  return pts.length === 2 && Math.hypot(...sub(pts[0], pts[1])) > f.weld ? [pts[0], pts[1]] : null;
}

/** The part of one triangle on one side of the plane (winding kept), as triangles (9 floats each). */
function clipTri(f: Frame, p: ArrayLike<number>, i: number, positive: boolean, out: number[]): void {
  const v = tri(p, i);
  const s = [sd(f, p, i), sd(f, p, i + 3), sd(f, p, i + 6)].map((x) => (positive ? x : -x));
  if (s[0] >= 0 && s[1] >= 0 && s[2] >= 0) {
    if (s[0] > 0 || s[1] > 0 || s[2] > 0) for (const q of v) out.push(...q);
    return;
  }
  if (s[0] <= 0 && s[1] <= 0 && s[2] <= 0) return;
  const poly: Vec3[] = [];
  for (let k = 0; k < 3; k++) {
    const j = (k + 1) % 3;
    if (s[k] >= 0) poly.push(v[k]);
    if ((s[k] > 0 && s[j] < 0) || (s[k] < 0 && s[j] > 0)) poly.push(lerp(v[k], v[j], s[k] / (s[k] - s[j])));
  }
  for (let k = 1; k + 1 < poly.length; k++) {
    const a = poly[0], b = poly[k], c = poly[k + 1];
    if (Math.hypot(...cross(sub(b, a), sub(c, a))) <= f.weld * f.weld) continue;
    out.push(...a, ...b, ...c);
  }
}

/** Section segments of a soup, deduplicated (a segment along a shared triangle edge comes twice). */
function sectionSegments(f: Frame, soup: ArrayLike<number>, welder: Welder): [number, number][] {
  const seen = new Set<string>();
  const segs: [number, number][] = [];
  for (let i = 0; i + 8 < soup.length; i += 9) {
    const s = triSection(f, soup, i);
    if (!s) continue;
    const a = welder.id(s[0]);
    const b = welder.id(s[1]);
    if (a === b) continue;
    const key = a < b ? `${a}:${b}` : `${b}:${a}`;
    if (seen.has(key)) continue;
    seen.add(key);
    segs.push([a, b]);
  }
  return segs;
}

/** Orthonormal in-plane axes for a normal. */
function axes(n: Vec3): [Vec3, Vec3] {
  const ref: Vec3 = Math.abs(n[0]) < 0.9 ? [1, 0, 0] : [0, 1, 0];
  const u = unit(cross(n, ref));
  return [u, cross(n, u)];
}

const area2 = (q: readonly [number, number][]) => q.reduce((s, a, i) => {
  const b = q[(i + 1) % q.length];
  return s + a[0] * b[1] - b[0] * a[1];
}, 0);

function inPoly2(p: readonly [number, number], q: readonly [number, number][]): boolean {
  let inside = false;
  for (let i = 0, j = q.length - 1; i < q.length; j = i++) {
    const [xi, yi] = q[i];
    const [xj, yj] = q[j];
    if (yi > p[1] !== yj > p[1] && p[0] < ((xj - xi) * (p[1] - yi)) / (yj - yi) + xi) inside = !inside;
  }
  return inside;
}

/** Ear clipping of a simple polygon (2D); triangles as index triples, counter-clockwise. */
function earClip(q: readonly [number, number][]): [number, number, number][] {
  let idx = q.map((_, i) => i);
  if (area2(q) < 0) idx.reverse();
  const out: [number, number, number][] = [];
  const crossZ = (a: number, b: number, c: number) => (q[b][0] - q[a][0]) * (q[c][1] - q[a][1]) - (q[b][1] - q[a][1]) * (q[c][0] - q[a][0]);
  const inside = (p: number, a: number, b: number, c: number) => crossZ(a, b, p) >= 0 && crossZ(b, c, p) >= 0 && crossZ(c, a, p) >= 0;
  let guard = idx.length * idx.length + 10;
  while (idx.length > 3 && guard-- > 0) {
    let cut = false;
    for (let k = 0; k < idx.length; k++) {
      const a = idx[(k + idx.length - 1) % idx.length], b = idx[k], c = idx[(k + 1) % idx.length];
      if (crossZ(a, b, c) <= 0) continue;
      if (idx.some((p) => p !== a && p !== b && p !== c && inside(p, a, b, c))) continue;
      out.push([a, b, c]);
      idx = idx.filter((_, i) => i !== k);
      cut = true;
      break;
    }
    if (!cut) {
      // Degenerate (collinear points left): drop the flattest corner.
      let flat = 0;
      let best = Infinity;
      for (let k = 0; k < idx.length; k++) {
        const z = Math.abs(crossZ(idx[(k + idx.length - 1) % idx.length], idx[k], idx[(k + 1) % idx.length]));
        if (z < best) [best, flat] = [z, k];
      }
      idx = idx.filter((_, i) => i !== flat);
    }
  }
  if (idx.length === 3 && crossZ(idx[0], idx[1], idx[2]) > 0) out.push([idx[0], idx[1], idx[2]]);
  return out;
}

export interface Section {
  /** Segment end points, 6 floats per segment. */
  readonly lines: Float32Array;
  /** The section's triangles, wound about +normal; null when the loops do not close or nest. */
  readonly cap: Float32Array | null;
  readonly loops: number;
}

/** The plane's section of a closed soup (a cell). */
function soupSection(f: Frame, soup: ArrayLike<number>): Section {
  const w = new Welder(f.weld);
  const segs = sectionSegments(f, soup, w);
  const lines = new Float32Array(segs.length * 6);
  segs.forEach(([a, b], i) => lines.set([...w.pts[a], ...w.pts[b]], i * 6));
  if (!segs.length) return { lines, cap: null, loops: 0 };
  const chains = chainSegments(segs);
  if (chains.some((c) => c.length < 4 || c[0] !== c[c.length - 1])) return { lines, cap: null, loops: chains.length };
  const [u, v] = axes(f.n);
  const loops = chains.map((c) => c.slice(0, -1).map((i) => w.pts[i]));
  const flat = loops.map((l) => l.map((p) => [dot(p, u), dot(p, v)] as [number, number]));
  for (let i = 0; i < flat.length; i++) for (let j = 0; j < flat.length; j++) if (i !== j && inPoly2(flat[i][0], flat[j])) return { lines, cap: null, loops: loops.length };
  const out: number[] = [];
  loops.forEach((l, k) => {
    for (const [a, b, c] of earClip(flat[k])) out.push(...l[a], ...l[b], ...l[c]);
  });
  return { lines, cap: new Float32Array(out), loops: loops.length };
}

// --- preview ------------------------------------------------------------------------------------

export type CutStatus = "split" | "curved" | "miss" | "complex";

export interface CutPreview {
  /** The section of every cell the plane crosses (translucent quad clipped to the cells). */
  readonly cap: Float32Array;
  /** The cut lines: the section's outline on each cell's faces (6 floats per segment). */
  readonly lines: Float32Array;
  readonly cells: readonly { readonly cell: number; readonly status: CutStatus }[];
}

/** What cutting `cells` with `plane` would do, without doing it. */
export function planeCutPreview(index: TopoIndex, cells: readonly number[], plane: CutPlane): CutPreview {
  const f = frameOf(index.model, plane);
  const cap: number[] = [];
  const lines: number[] = [];
  const out: { cell: number; status: CutStatus }[] = [];
  for (const id of cells) {
    const c = index.cell(id);
    if (!c) continue;
    const s = sideOfSpan(span(f, c.positions));
    if (s !== "x") {
      out.push({ cell: id, status: "miss" });
      continue;
    }
    const sec = soupSection(f, c.positions);
    for (const x of sec.lines) lines.push(x);
    if (sec.cap) for (const x of sec.cap) cap.push(x);
    out.push({ cell: id, status: sec.cap ? "split" : "complex" });
  }
  return { cap: new Float32Array(cap), lines: new Float32Array(lines), cells: out };
}

// --- the split ----------------------------------------------------------------------------------

export interface SplitCell {
  /** The cell on the plane's positive side (the id it had). */
  readonly cell: number;
  /** The new cell on the negative side. */
  readonly minus: number;
  /** The new face between them. */
  readonly cap: number;
}

export interface SplitResult {
  readonly model: TopoModel;
  readonly split: readonly SplitCell[];
  /** Cells not split, and why ("curved" ones the engine splits on its next run). */
  readonly skipped: readonly { readonly cell: number; readonly status: Exclude<CutStatus, "split"> }[];
}

const nextId = (xs: readonly { id: number }[]) => xs.reduce((m, x) => Math.max(m, x.id), -1) + 1;

/** The geometry of a face from its triangles: area, centroid, and a point on it (its locator: the
 *  centroid of the largest triangle). */
function faceGeom(t: ArrayLike<number>): { area: number; centroid: Vec3; point: Vec3 } {
  let area = 0;
  const c: [number, number, number] = [0, 0, 0];
  let best = -1;
  let point: Vec3 = [t[0] ?? 0, t[1] ?? 0, t[2] ?? 0];
  for (let i = 0; i + 8 < t.length; i += 9) {
    const [a, b, q] = tri(t, i);
    const ar = Math.hypot(...cross(sub(b, a), sub(q, a))) / 2;
    const m: Vec3 = [(a[0] + b[0] + q[0]) / 3, (a[1] + b[1] + q[1]) / 3, (a[2] + b[2] + q[2]) / 3];
    area += ar;
    for (let k = 0; k < 3; k++) c[k] += m[k] * ar;
    if (ar > best) [best, point] = [ar, m];
  }
  return { area, centroid: area > 0 ? [c[0] / area, c[1] / area, c[2] / area] : point, point };
}

/** A point strictly inside a closed, outward-wound soup: half way from its largest triangle to the
 *  first triangle behind it. The centroid when that fails. */
export function interiorPoint(soup: ArrayLike<number>, centroid: Vec3): Vec3 {
  if (pointInSoup(soup, centroid)) return centroid;
  let best = -1;
  let at = -1;
  for (let i = 0; i + 8 < soup.length; i += 9) {
    const [a, b, q] = tri(soup, i);
    const ar = Math.hypot(...cross(sub(b, a), sub(q, a)));
    if (ar > best) [best, at] = [ar, i];
  }
  if (at < 0) return centroid;
  const [a, b, q] = tri(soup, at);
  const o: Vec3 = [(a[0] + b[0] + q[0]) / 3, (a[1] + b[1] + q[1]) / 3, (a[2] + b[2] + q[2]) / 3];
  const dir = unit(cross(sub(q, a), sub(b, a))); // inward: against the outward winding
  let tmin = Infinity;
  for (let i = 0; i + 8 < soup.length; i += 9) {
    if (i === at) continue;
    const [p0, p1, p2] = tri(soup, i);
    const e1 = sub(p1, p0), e2 = sub(p2, p0);
    const h = cross(dir, e2);
    const det = dot(e1, h);
    if (Math.abs(det) < 1e-20) continue;
    const s = sub(o, p0);
    const uu = dot(s, h) / det;
    if (uu < 0 || uu > 1) continue;
    const qq = cross(s, e1);
    const vv = dot(dir, qq) / det;
    if (vv < 0 || uu + vv > 1) continue;
    const t = dot(e2, qq) / det;
    if (t > 1e-9 && t < tmin) tmin = t;
  }
  if (!Number.isFinite(tmin)) return centroid;
  const p: Vec3 = [o[0] + dir[0] * tmin / 2, o[1] + dir[1] * tmin / 2, o[2] + dir[2] * tmin / 2];
  return pointInSoup(soup, p) ? p : centroid;
}

/** The model with `cells` split by `plane` (see the header), or why nothing was. */
export function splitCellsByPlane(model: TopoModel, cells: readonly number[], plane: CutPlane): SplitResult | { readonly error: string; readonly skipped: SplitResult["skipped"] } {
  const fr = frameOf(model, plane);
  const cellMap = new Map(model.cells.map((c) => [c.id, c]));
  const faceMap = new Map(model.faces.map((f) => [f.id, f]));
  const faceSoup = (fid: number): Float32Array | null => {
    for (const c of model.cells) {
      const r = c.faceRanges.find((x) => x.faceId === fid);
      if (r) return c.positions.subarray(r.start * 9, (r.start + r.count) * 9);
    }
    return null;
  };
  const faceSides = new Map<number, Side>();
  const faceSide = (fid: number): Side => {
    let s = faceSides.get(fid);
    if (!s) faceSides.set(fid, (s = sideOfSpan(span(fr, faceSoup(fid) ?? []))));
    return s;
  };
  // Which side of the plane cell `c` is on at a face of it that does not cross.
  const sideAt = (fid: number, c: number): "+" | "-" => {
    const s = faceSide(fid);
    if (s === "+" || s === "-") return s;
    const f = faceMap.get(fid)!;
    const out = f.normal ? (f.cells[0] === c ? f.normal : ([-f.normal[0], -f.normal[1], -f.normal[2]] as Vec3)) : fr.n;
    return dot(out, fr.n) > 0 ? "-" : "+";
  };

  // The cells that split, with their sections.
  const S = new Map<number, Float32Array>();
  const skipped: { cell: number; status: Exclude<CutStatus, "split"> }[] = [];
  for (const id of [...new Set(cells)]) {
    const c = cellMap.get(id);
    if (!c) continue;
    if (sideOfSpan(span(fr, c.positions)) !== "x") {
      skipped.push({ cell: id, status: "miss" });
      continue;
    }
    const sec = soupSection(fr, c.positions);
    if (!sec.cap || !sec.cap.length) {
      skipped.push({ cell: id, status: "complex" });
      continue;
    }
    S.set(id, sec.cap);
  }
  if (!S.size) return { error: skipped.length ? `no cell split (${skipped.map((s) => `C${s.cell} ${s.status}`).join(", ")})` : "no such cell", skipped };

  let nextF = nextId(model.faces);
  let nextE = nextId(model.edges);
  let nextV = nextId(model.vertices);
  let nextC = nextId(model.cells);
  const minusCell = new Map<number, number>();
  const capFace = new Map<number, number>();
  for (const c of S.keys()) {
    minusCell.set(c, nextC++);
    capFace.set(c, nextF++);
  }
  // Faces the plane crosses: every crossing face of a splitting cell (and so of its neighbour).
  const X = new Set<number>();
  for (const c of S.keys()) for (const r of cellMap.get(c)!.faceRanges) if (faceSide(r.faceId) === "x") X.add(r.faceId);
  const minusFace = new Map<number, number>();
  for (const f of [...X].sort((a, b) => a - b)) minusFace.set(f, nextF++);

  // Vertices on the plane, old and new: the ends of the cut lines.
  const vertices: TopoVertex[] = [...model.vertices];
  const vertexPos = new Map(model.vertices.map((v) => [v.id, v.p]));
  const onPlane = model.vertices.filter((v) => sd(fr, v.p, 0) === 0);
  const vertexAt = (p: Vec3): number => {
    for (const v of onPlane) if (Math.hypot(...sub(v.p, p)) <= fr.weld * 10) return v.id;
    const v = { id: nextV++, p: [...p] as Vec3 };
    vertices.push(v);
    onPlane.push(v);
    return v.id;
  };

  // Edges of crossing faces that cross: split at the plane.
  const edgeMap = new Map(model.edges.map((e) => [e.id, e]));
  // An edge splits into parts, alternately on either side (a curved edge may cross the plane more
  // than once); the first part keeps the id.
  const split = new Map<number, { plus: TopoEdge[]; minus: TopoEdge[] }>();
  const edgeSide = (e: TopoEdge): Side => sideOfSpan(span(fr, e.polyline));
  for (const fid of X) {
    for (const eid of faceMap.get(fid)!.edges) {
      if (split.has(eid)) continue;
      const e = edgeMap.get(eid);
      if (!e || edgeSide(e) !== "x") continue;
      const pl = e.polyline;
      const n = pl.length / 3;
      const P = (i: number): Vec3 => [pl[i * 3], pl[i * 3 + 1], pl[i * 3 + 2]];
      // The parts: runs of points between crossings (each crossing point ends one and starts the next).
      const parts: { pts: number[]; side: "+" | "-" }[] = [];
      let cur: number[] = [...P(0)];
      let side: "+" | "-" | null = sd(fr, pl, 0) > 0 ? "+" : sd(fr, pl, 0) < 0 ? "-" : null;
      const cuts: Vec3[] = [];
      for (let i = 0; i < n - 1; i++) {
        const a = sd(fr, pl, i * 3);
        const b = sd(fr, pl, i * 3 + 3);
        const next = P(i + 1);
        if (side === null && b !== 0) side = b > 0 ? "+" : "-";
        if (a * b < 0) {
          const c = lerp(P(i), next, a / (a - b));
          cur.push(...c);
          parts.push({ pts: cur, side: side! });
          cuts.push(c);
          cur = [...c];
          side = b > 0 ? "+" : "-";
        } else if (b === 0 && i + 1 < n - 1 && side !== null) {
          // On the plane at a polyline point: a cut there when the next point is on the other side.
          const c2 = sd(fr, pl, i * 3 + 6);
          if ((c2 > 0 ? "+" : c2 < 0 ? "-" : side) !== side) {
            cur.push(...next);
            parts.push({ pts: cur, side });
            cuts.push(next);
            cur = [...next];
            side = side === "+" ? "-" : "+";
            continue;
          }
        }
        cur.push(...next);
      }
      parts.push({ pts: cur, side: side ?? "+" });
      if (parts.length < 2) continue;
      const cutVerts = cuts.map((c) => vertexAt(c));
      // A cut on a polyline point: that point is the vertex, not repeated.
      const dedupe = (xs: number[]) => {
        const out: number[] = [];
        for (let i = 0; i < xs.length; i += 3) if (!out.length || Math.hypot(xs[i] - out[out.length - 3], xs[i + 1] - out[out.length - 2], xs[i + 2] - out[out.length - 1]) > fr.weld) out.push(xs[i], xs[i + 1], xs[i + 2]);
        return new Float32Array(out);
      };
      const mk = (id: number, poly: Float32Array, verts: number[]): TopoEdge => {
        const { length, mid } = polylineLengthAndMid(poly);
        const { seed: _seed, ...rest } = e;
        return { ...rest, id, polyline: poly, verts, length, mid };
      };
      // An edge's vertices need not be listed in its polyline's direction: the one at its start.
      // A closed edge (no vertex, or one) starts and ends at its first cut's vertex.
      let vs: number;
      let ve: number;
      if (e.verts.length >= 2 && e.verts[0] !== e.verts[e.verts.length - 1]) {
        const v0 = e.verts[0];
        const v1 = e.verts[e.verts.length - 1];
        const p0 = vertexPos.get(v0);
        const p1 = vertexPos.get(v1);
        const at0 = P(0);
        const startFirst = !p0 || !p1 || Math.hypot(...sub(p0, at0)) <= Math.hypot(...sub(p1, at0));
        [vs, ve] = startFirst ? [v0, v1] : [v1, v0];
      } else {
        vs = e.verts[0] ?? vertexAt(P(0));
        ve = vs;
      }
      const ends = [vs, ...cutVerts, ve];
      const out = { plus: [] as TopoEdge[], minus: [] as TopoEdge[] };
      parts.forEach((part, i) => {
        const edge = mk(i === 0 ? e.id : nextE++, dedupe(part.pts), [ends[i], ends[i + 1]]);
        (part.side === "+" ? out.plus : out.minus).push(edge);
      });
      split.set(eid, out);
    }
  }

  // The cut line on each crossing face: new edges.
  const newEdges: TopoEdge[] = [];
  const cutEdges = new Map<number, number[]>();
  for (const fid of [...X].sort((a, b) => a - b)) {
    const w = new Welder(fr.weld);
    const segs = sectionSegments(fr, faceSoup(fid) ?? [], w);
    const ids: number[] = [];
    for (const chain of chainSegments(segs)) {
      const poly = new Float32Array(chain.flatMap((i) => w.pts[i]));
      const { length, mid } = polylineLengthAndMid(poly);
      const va = vertexAt(w.pts[chain[0]]);
      const vb = vertexAt(w.pts[chain[chain.length - 1]]);
      const id = nextE++;
      newEdges.push({ id, faces: [], length, mid, curve: "line", verts: [va, vb], polyline: poly });
      ids.push(id);
    }
    cutEdges.set(fid, ids);
  }

  // Triangles, by cell and face.
  const tris = new Map<number, Map<number, number[]>>();
  const put = (cell: number, face: number): number[] => {
    let m = tris.get(cell);
    if (!m) tris.set(cell, (m = new Map()));
    let l = m.get(face);
    if (!l) m.set(face, (l = []));
    return l;
  };
  const touched = new Set<number>();
  for (const c of model.cells) {
    const inS = S.has(c.id);
    if (!inS && !c.faceRanges.some((r) => X.has(r.faceId))) continue;
    touched.add(c.id);
    const minus = inS ? minusCell.get(c.id)! : c.id;
    for (const r of c.faceRanges) {
      const sub9 = c.positions.subarray(r.start * 9, (r.start + r.count) * 9);
      if (X.has(r.faceId)) {
        const plus = put(c.id, r.faceId);
        const neg = put(minus, minusFace.get(r.faceId)!);
        for (let i = 0; i + 8 < sub9.length; i += 9) {
          clipTri(fr, sub9, i, true, plus);
          clipTri(fr, sub9, i, false, neg);
        }
      } else {
        const to = inS && sideAt(r.faceId, c.id) === "-" ? minus : c.id;
        const l = put(to, r.faceId);
        for (const x of sub9) l.push(x);
      }
    }
    if (inS) {
      // The cap: outward from the positive cell is -n, from the negative one +n.
      const cap = S.get(c.id)!;
      const capId = capFace.get(c.id)!;
      const toPlus = put(c.id, capId);
      const toMinus = put(minus, capId);
      for (let i = 0; i + 8 < cap.length; i += 9) {
        toMinus.push(...cap.subarray(i, i + 9));
        toPlus.push(cap[i], cap[i + 1], cap[i + 2], cap[i + 6], cap[i + 7], cap[i + 8], cap[i + 3], cap[i + 4], cap[i + 5]);
      }
    }
  }
  const soupOf = (cell: number): { positions: Float32Array; faceRanges: CellFaceRange[] } => {
    const m = tris.get(cell) ?? new Map<number, number[]>();
    const ids = [...m.keys()].filter((f) => m.get(f)!.length).sort((a, b) => a - b);
    const positions = new Float32Array(ids.reduce((s, f) => s + m.get(f)!.length, 0));
    const faceRanges: CellFaceRange[] = [];
    let at = 0;
    for (const f of ids) {
      const l = m.get(f)!;
      positions.set(l, at);
      faceRanges.push({ start: at / 9, count: l.length / 9, faceId: f });
      at += l.length;
    }
    return { positions, faceRanges };
  };
  const faceTris = (fid: number): number[] => {
    for (const m of tris.values()) {
      const l = m.get(fid);
      if (l?.length) return l;
    }
    return [];
  };

  // Faces.
  const faces: TopoFace[] = [];
  const withSplitEdges = (edges: readonly number[]) => edges.flatMap((e) => (split.has(e) ? [...split.get(e)!.plus, ...split.get(e)!.minus].map((x) => x.id) : [e]));
  for (const f of model.faces) {
    if (X.has(f.id)) {
      const plusEdges: number[] = [];
      const minusEdges: number[] = [];
      for (const eid of f.edges) {
        const sp = split.get(eid);
        if (sp) {
          plusEdges.push(...sp.plus.map((x) => x.id));
          minusEdges.push(...sp.minus.map((x) => x.id));
          continue;
        }
        const e = edgeMap.get(eid);
        (e && edgeSide(e) === "-" ? minusEdges : plusEdges).push(eid);
      }
      const cut = cutEdges.get(f.id) ?? [];
      const gp = faceGeom(faceTris(f.id));
      const mid = minusFace.get(f.id)!;
      const gm = faceGeom(faceTris(mid));
      faces.push({ ...f, ...gp, edges: [...plusEdges, ...cut].sort((a, b) => a - b) });
      faces.push({ ...f, id: mid, ...gm, cells: f.cells.map((c) => minusCell.get(c) ?? c), edges: [...minusEdges, ...cut].sort((a, b) => a - b) });
      continue;
    }
    const cellsNow = f.cells.map((c) => (S.has(c) && sideAt(f.id, c) === "-" ? minusCell.get(c)! : c));
    const edgesNow = f.edges.some((e) => split.has(e)) ? withSplitEdges(f.edges) : f.edges;
    faces.push(cellsNow.every((c, i) => c === f.cells[i]) && edgesNow === f.edges ? f : { ...f, cells: cellsNow, edges: edgesNow });
  }
  for (const [c, capId] of capFace) {
    const cell = cellMap.get(c)!;
    // Its edges: the cut lines of the cell's crossing faces, and any edge of the cell on the plane.
    const own = new Set(cell.faceRanges.map((r) => r.faceId));
    const edges = new Set<number>();
    for (const fid of own) {
      if (X.has(fid)) for (const e of cutEdges.get(fid) ?? []) edges.add(e);
      else for (const eid of faceMap.get(fid)!.edges) {
        const e = edgeMap.get(eid);
        if (e && !split.has(eid) && edgeSide(e) === "0") edges.add(eid);
      }
    }
    const g = faceGeom(faceTris(capId));
    faces.push({
      id: capId,
      cells: [c, minusCell.get(c)!],
      kind: "internal",
      surface: "plane",
      ...g,
      normal: [0 - fr.n[0] || 0, 0 - fr.n[1] || 0, 0 - fr.n[2] || 0],
      sweepRole: "other",
      plates: sourcesOf(cell.attrs),
      edges: [...edges].sort((a, b) => a - b),
    });
  }
  faces.sort((a, b) => a.id - b.id);

  // Edges: old (split ones as their two parts) and the cut lines, each naming the faces using it.
  const use = new Map<number, number[]>();
  for (const f of faces) for (const e of f.edges) (use.get(e) ?? use.set(e, []).get(e)!).push(f.id);
  const edges: TopoEdge[] = [];
  const named = (e: TopoEdge): TopoEdge => {
    const fs = use.get(e.id) ?? [];
    return fs.length === e.faces.length && fs.every((x, i) => x === e.faces[i]) ? e : { ...e, faces: fs };
  };
  for (const e of model.edges) {
    const sp = split.get(e.id);
    if (sp) for (const x of [...sp.plus, ...sp.minus]) edges.push(named(x));
    else edges.push(named(e));
  }
  for (const e of newEdges) edges.push(named(e));
  edges.sort((a, b) => a.id - b.id);

  // Cells.
  const out: TopoCell[] = [];
  for (const c of model.cells) {
    if (!touched.has(c.id)) {
      out.push(c);
      continue;
    }
    if (!S.has(c.id)) {
      out.push({ ...c, ...soupOf(c.id) });
      continue;
    }
    const mid = minusCell.get(c.id)!;
    const { partition_id: _pid, ...attrs } = c.attrs;
    for (const [id, keepAttrs] of [
      [c.id, c.attrs],
      [mid, attrs],
    ] as const) {
      const soup = soupOf(id);
      const { volume, centroid } = soupVolume(soup.positions);
      out.push({ ...c, id, name: id === c.id ? c.name : `cell:${id}`, ...soup, volume, centroid, point: interiorPoint(soup.positions, centroid), attrs: { ...keepAttrs, edited: true, split_from: c.id } });
    }
  }
  out.sort((a, b) => a.id - b.id);
  let result: TopoModel = { ...model, cells: out, faces, edges, vertices };
  // The two halves' technique: what the check gives them.
  const classes = new Map<number, { technique: string; reason: string }>();
  for (const c of S.keys()) {
    for (const id of [c, minusCell.get(c)!]) {
      const t = cellTopology(result, id);
      if (!t) continue;
      const cls = classifyCell(t);
      classes.set(id, { technique: cls.technique === "structured" ? "structured" : cls.technique === "sweep" ? "sweep" : "free", reason: cls.reasons.join(", ") });
    }
  }
  result = { ...result, cells: result.cells.map((c) => (classes.has(c.id) ? { ...c, attrs: { ...c.attrs, ...classes.get(c.id)! } } : c)) };
  return {
    model: result,
    split: [...S.keys()].map((c) => ({ cell: c, minus: minusCell.get(c)!, cap: capFace.get(c)! })),
    skipped,
  };
}

// --- the journal op -----------------------------------------------------------------------------

export interface PlaneCutSpec {
  readonly method: PlaneMethod;
  readonly plane: CutPlane;
  /** three_points: the three points. */
  readonly points?: readonly Vec3[];
  /** normal_to_edge: the edge (of the shown model) and where on it (arc-length fraction). */
  readonly edge?: { readonly id: number; readonly param: number };
}

/** The journal feature of cutting `cells` (of the model shown now) by a plane. */
export function planeCutFeature(run: string, index: TopoIndex, cells: readonly number[], spec: PlaneCutSpec): Omit<JournalFeature, "id" | "enabled"> {
  const e = spec.edge ? index.edge(spec.edge.id) : undefined;
  return {
    op: PLANE_CUT_OP as JournalFeature["op"],
    targets: [],
    params: {
      run,
      method: spec.method,
      point: [...spec.plane.point],
      normal: [...spec.plane.normal],
      ...(spec.method === "three_points" && spec.points ? { points: spec.points.map((p) => [...p]) } : {}),
      ...(spec.method === "normal_to_edge" && spec.edge ? { edge: { run, edge: entityId({ kind: "edge", id: spec.edge.id }), locator: e?.mid ? [...e.mid] : null, param: spec.edge.param } } : {}),
      cells: cells.filter((c) => index.cell(c)).map((c) => ({ run, cell: entityId({ kind: "solid", id: c }), locator: [...index.cell(c)!.point] })),
    },
  };
}
