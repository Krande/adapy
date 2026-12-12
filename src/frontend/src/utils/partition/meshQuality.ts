// Mesh quality of a partition run's volume mesh (meshVol.ts), from the native adacpp_meshq module:
// per element the minimum corner scaled Jacobian (SJ; <= 0 inverted), the aspect ratio (AR,
// longest / shortest corner edge) and whether it is inverted. Then what the inspector shows: the
// metrics per cell, the worst elements, the elements past a threshold, colour bins, the element
// faces drawn and picked, and the crack check (element faces with no partner where two cells
// meet). Pure: the module is passed in (`MeshqEngine`), so this runs in the worker and in tests.

import { blockOf, CORNERS, type ElementType, type MeshVol } from "./meshVol";

/** The embind surface of adacpp_meshq (adacpp #103). */
export interface MeshqEngine {
  elementTypes(): string[];
  meshQuality(nodes: Float64Array, conn: Int32Array, type: string): { sj: Float64Array; ar: Float64Array; inverted: Uint8Array };
}

export interface QualityResult {
  /** Per global element. */
  readonly sj: Float64Array;
  readonly ar: Float64Array;
  readonly inverted: Uint8Array;
}

/** Pure-TS quality fallback for pyramid5/pyramid13 when the WASM module only exposes hex/wedge/tet. */
function pyramidQuality(nodes: Float64Array, conn: Int32Array, npe: number, count: number) {
  const sj = new Float64Array(count);
  const ar = new Float64Array(count);
  const inverted = new Uint8Array(count);
  const corners = [
    [0, 1, 3, 4],
    [1, 2, 0, 4],
    [2, 3, 1, 4],
    [3, 0, 2, 4],
  ];
  const edges = [
    [0, 1],
    [1, 2],
    [2, 3],
    [3, 0],
    [0, 4],
    [1, 4],
    [2, 4],
    [3, 4],
  ];
  for (let i = 0; i < count; i++) {
    const base = i * npe;
    let minSj = Infinity;
    for (const [c, a, b, d] of corners) {
      const nc = conn[base + c] * 3;
      const na = conn[base + a] * 3;
      const nb = conn[base + b] * 3;
      const nd = conn[base + d] * 3;
      const e1x = nodes[na] - nodes[nc], e1y = nodes[na + 1] - nodes[nc + 1], e1z = nodes[na + 2] - nodes[nc + 2];
      const e2x = nodes[nb] - nodes[nc], e2y = nodes[nb + 1] - nodes[nc + 1], e2z = nodes[nb + 2] - nodes[nc + 2];
      const e3x = nodes[nd] - nodes[nc], e3y = nodes[nd + 1] - nodes[nc + 1], e3z = nodes[nd + 2] - nodes[nc + 2];
      const cx = e2y * e3z - e2z * e3y;
      const cy = e2z * e3x - e2x * e3z;
      const cz = e2x * e3y - e2y * e3x;
      const det = e1x * cx + e1y * cy + e1z * cz;
      const nrm = Math.hypot(e1x, e1y, e1z) * Math.hypot(e2x, e2y, e2z) * Math.hypot(e3x, e3y, e3z);
      const val = det / Math.max(nrm, 1e-300);
      if (val < minSj) minSj = val;
    }
    let minL = Infinity;
    let maxL = 0;
    for (const [u, v] of edges) {
      const nu = conn[base + u] * 3;
      const nv = conn[base + v] * 3;
      const len = Math.hypot(nodes[nv] - nodes[nu], nodes[nv + 1] - nodes[nu + 1], nodes[nv + 2] - nodes[nu + 2]);
      if (len < minL) minL = len;
      if (len > maxL) maxL = len;
    }
    sj[i] = minSj;
    ar[i] = maxL / Math.max(minL, 1e-30);
    inverted[i] = minSj <= 0 ? 1 : 0;
  }
  return { sj, ar, inverted };
}

/** Run every block of `vol` through the module. A block the module rejects throws, naming it. */
export function computeQuality(vol: MeshVol, engine: MeshqEngine): QualityResult {
  const n = vol.elementCount;
  const out = { sj: new Float64Array(n), ar: new Float64Array(n), inverted: new Uint8Array(n) };
  const known = new Set(engine.elementTypes());
  for (const b of vol.blocks) {
    if (!b.count) continue;
    let q;
    if (!known.has(b.type)) {
      if (b.type === "pyramid5" || b.type === "pyramid13") {
        q = pyramidQuality(vol.nodes, b.conn, npeOf[b.type], b.count);
      } else {
        throw new Error(`the mesh-quality module has no ${b.type} elements (cell ${b.cell})`);
      }
    } else {
      try {
        q = engine.meshQuality(vol.nodes, b.conn, b.type);
      } catch (e) {
        throw new Error(`cell ${b.cell}, ${b.type}: ${e instanceof Error ? e.message : String(e)}`);
      }
    }
    out.sj.set(q.sj, b.first);
    out.ar.set(q.ar, b.first);
    out.inverted.set(q.inverted, b.first);
  }
  return out;
}

export type Metric = "sj" | "ar" | "inverted";
/** Worse is lower for SJ, higher for AR and inverted. */
const worseIsLower = (m: Metric) => m === "sj";
export const METRIC_LABELS: Readonly<Record<Metric, string>> = { sj: "Scaled Jacobian", ar: "Aspect ratio", inverted: "Inverted" };
/** The default "bad" thresholds: SJ below, AR above. */
export const DEFAULT_THRESHOLD: Readonly<Record<Metric, number>> = { sj: 0.2, ar: 10, inverted: 0.5 };

export const value = (r: QualityResult, m: Metric, e: number): number => (m === "sj" ? r.sj[e] : m === "ar" ? r.ar[e] : r.inverted[e]);

/** Is element `e` past `threshold` (SJ below it, AR or inverted above it)? */
export function fails(r: QualityResult, m: Metric, threshold: number, e: number): boolean {
  const v = value(r, m, e);
  return worseIsLower(m) ? v < threshold : v > threshold;
}

/** The elements past `threshold`. */
export function failing(r: QualityResult, m: Metric, threshold: number): number[] {
  const out: number[] = [];
  for (let e = 0; e < r.sj.length; e++) if (fails(r, m, threshold, e)) out.push(e);
  return out;
}

/** The `n` worst elements by `m`, worst first (ties by index). */
export function worst(r: QualityResult, m: Metric, n: number): number[] {
  const idx = Array.from({ length: r.sj.length }, (_, i) => i);
  const lower = worseIsLower(m);
  idx.sort((a, b) => {
    const d = lower ? value(r, m, a) - value(r, m, b) : value(r, m, b) - value(r, m, a);
    return d || a - b;
  });
  return idx.slice(0, Math.max(0, n));
}

export interface CellQuality {
  readonly cell: number;
  readonly elements: number;
  readonly minSj: number;
  readonly maxAr: number;
  readonly inverted: number;
  readonly types: readonly ElementType[];
}

/** The metrics per cell (its blocks together), by cell id. */
export function perCell(vol: MeshVol, r: QualityResult): Map<number, CellQuality> {
  const acc = new Map<number, { elements: number; minSj: number; maxAr: number; inverted: number; types: Set<ElementType> }>();
  for (const b of vol.blocks) {
    const c = acc.get(b.cell) ?? acc.set(b.cell, { elements: 0, minSj: Infinity, maxAr: -Infinity, inverted: 0, types: new Set() }).get(b.cell)!;
    c.types.add(b.type);
    for (let e = b.first; e < b.first + b.count; e++) {
      c.elements++;
      c.minSj = Math.min(c.minSj, r.sj[e]);
      c.maxAr = Math.max(c.maxAr, r.ar[e]);
      c.inverted += r.inverted[e];
    }
  }
  return new Map([...acc].map(([cell, c]) => [cell, { cell, elements: c.elements, minSj: c.minSj, maxAr: c.maxAr, inverted: c.inverted, types: [...c.types] }]));
}

/** The cells of the topology with no element in the mesh. */
export function cellsWithoutElements(vol: MeshVol, cells: Iterable<number>): number[] {
  const meshed = new Set(vol.blocks.filter((b) => b.count > 0).map((b) => b.cell));
  return [...cells].filter((c) => !meshed.has(c));
}

// --- colours -------------------------------------------------------------------------------------

export interface ColourBin {
  readonly label: string;
  readonly color: readonly [number, number, number];
  readonly hex: string;
  /** In the bin: lo <= v < hi. */
  readonly lo: number;
  readonly hi: number;
}

const bin = (label: string, hex: string, lo: number, hi: number): ColourBin => ({
  label,
  hex,
  lo,
  hi,
  color: [parseInt(hex.slice(1, 3), 16) / 255, parseInt(hex.slice(3, 5), 16) / 255, parseInt(hex.slice(5, 7), 16) / 255],
});

export const COLOUR_BINS: Readonly<Record<Metric, readonly ColourBin[]>> = {
  sj: [bin("<= 0 (inverted)", "#d7191c", -Infinity, 1e-12), bin("0 - 0.2", "#f46d43", 1e-12, 0.2), bin("0.2 - 0.4", "#fdae61", 0.2, 0.4), bin("0.4 - 0.6", "#fee08b", 0.4, 0.6), bin("0.6 - 0.8", "#a6d96a", 0.6, 0.8), bin(">= 0.8", "#1a9641", 0.8, Infinity)],
  ar: [bin("< 2", "#1a9641", -Infinity, 2), bin("2 - 5", "#a6d96a", 2, 5), bin("5 - 10", "#fdae61", 5, 10), bin(">= 10", "#d7191c", 10, Infinity)],
  inverted: [bin("valid", "#9ca3af", -Infinity, 0.5), bin("inverted", "#d7191c", 0.5, Infinity)],
};

export function binOf(m: Metric, v: number): number {
  const bins = COLOUR_BINS[m];
  for (let i = 0; i < bins.length; i++) if (v >= bins[i].lo && v < bins[i].hi) return i;
  return Number.isNaN(v) ? 0 : bins.length - 1;
}

// --- element faces -------------------------------------------------------------------------------

/** Each type's faces by corner (gmsh order), outward for a valid element. */
const FACES: Readonly<Record<"hex" | "wedge" | "pyramid" | "tet", readonly (readonly number[])[]>> = {
  hex: [[0, 3, 2, 1], [4, 5, 6, 7], [0, 1, 5, 4], [1, 2, 6, 5], [2, 3, 7, 6], [3, 0, 4, 7]],
  wedge: [[0, 2, 1], [3, 4, 5], [0, 1, 4, 3], [1, 2, 5, 4], [2, 0, 3, 5]],
  pyramid: [[0, 3, 2, 1], [0, 1, 4], [1, 2, 4], [2, 3, 4], [3, 0, 4]],
  tet: [[0, 2, 1], [0, 1, 3], [1, 2, 3], [2, 0, 3]],
};
const familyOf = (t: ElementType) =>
  t.startsWith("hex") ? "hex" : t.startsWith("wedge") ? "wedge" : t.startsWith("pyramid") ? "pyramid" : "tet";
const npeOf: Readonly<Record<ElementType, number>> = { hex8: 8, hex20: 20, wedge6: 6, wedge15: 15, pyramid5: 5, pyramid13: 13, tet4: 4, tet10: 10 };

/** The corner node indices of each face of global element `e` (`block`, local `i`). */
function facesOf(b: { type: ElementType; conn: Int32Array }, i: number): number[][] {
  const base = i * npeOf[b.type];
  return FACES[familyOf(b.type)].map((f) => f.map((k) => b.conn[base + k]));
}

/** Every face of global element `e`, by its corner nodes. */
export function elementFaces(vol: MeshVol, e: number): FreeFace[] {
  const b = vol.blocks.find((x) => e >= x.first && e < x.first + x.count);
  return b ? facesOf(b, e - b.first).map((nodes) => ({ element: e, nodes })) : [];
}

/** The elements' faces as triangles (positions, model coordinates), each face once per element. */
export function elementTriangles(vol: MeshVol, elements: Iterable<number>): Float32Array {
  const out: number[] = [];
  const blocks = vol.blocks;
  for (const e of elements) {
    const b = blocks.find((x) => e >= x.first && e < x.first + x.count);
    if (!b) continue;
    for (const f of facesOf(b, e - b.first)) pushFace(out, vol.nodes, f);
  }
  return new Float32Array(out);
}

function pushFace(out: number[], nodes: Float64Array, f: readonly number[]): void {
  for (let k = 1; k + 1 < f.length; k++) for (const n of [f[0], f[k], f[k + 1]]) out.push(nodes[n * 3], nodes[n * 3 + 1], nodes[n * 3 + 2]);
}

export interface FreeFace {
  /** The global element the face belongs to. */
  readonly element: number;
  readonly nodes: readonly number[];
}

/** The element faces no other element shares (by their corner nodes): the mesh's skin, plus any
 *  crack -- where two cells meet without sharing nodes. */
export function freeFaces(vol: MeshVol): FreeFace[] {
  const seen = new Map<string, FreeFace | null>();
  for (const b of vol.blocks) {
    for (let i = 0; i < b.count; i++) {
      for (const f of facesOf(b, i)) {
        const key = [...f].sort((x, y) => x - y).join(",");
        seen.set(key, seen.has(key) ? null : { element: b.first + i, nodes: f });
      }
    }
  }
  return [...seen.values()].filter((f): f is FreeFace => f !== null);
}

/** Triangles of `faces` grouped by the colour bin of their element's `m`. */
export function skinByBin(vol: MeshVol, faces: readonly FreeFace[], r: QualityResult, m: Metric): Float32Array[] {
  const bins: number[][] = COLOUR_BINS[m].map(() => []);
  for (const f of faces) pushFace(bins[binOf(m, value(r, m, f.element))], vol.nodes, f.nodes);
  return bins.map((b) => new Float32Array(b));
}

// --- picking -------------------------------------------------------------------------------------

/** The element whose face a ray (model coordinates) meets first, among `faces`. */
export function pickElement(vol: MeshVol, faces: readonly FreeFace[], origin: readonly number[], dir: readonly number[]): { element: number; t: number } | null {
  let best: { element: number; t: number } | null = null;
  const p = vol.nodes;
  const at = (n: number) => [p[n * 3], p[n * 3 + 1], p[n * 3 + 2]];
  for (const f of faces) {
    for (let k = 1; k + 1 < f.nodes.length; k++) {
      const t = rayTriangle(origin, dir, at(f.nodes[0]), at(f.nodes[k]), at(f.nodes[k + 1]));
      if (t !== null && (!best || t < best.t)) best = { element: f.element, t };
    }
  }
  return best;
}

/** Moller-Trumbore, both sides; the distance along the ray or null. */
export function rayTriangle(o: readonly number[], d: readonly number[], a: number[], b: number[], c: number[]): number | null {
  const e1 = [b[0] - a[0], b[1] - a[1], b[2] - a[2]];
  const e2 = [c[0] - a[0], c[1] - a[1], c[2] - a[2]];
  const h = [d[1] * e2[2] - d[2] * e2[1], d[2] * e2[0] - d[0] * e2[2], d[0] * e2[1] - d[1] * e2[0]];
  const det = e1[0] * h[0] + e1[1] * h[1] + e1[2] * h[2];
  if (Math.abs(det) < 1e-18) return null;
  const f = 1 / det;
  const s = [o[0] - a[0], o[1] - a[1], o[2] - a[2]];
  const u = f * (s[0] * h[0] + s[1] * h[1] + s[2] * h[2]);
  if (u < 0 || u > 1) return null;
  const q = [s[1] * e1[2] - s[2] * e1[1], s[2] * e1[0] - s[0] * e1[2], s[0] * e1[1] - s[1] * e1[0]];
  const v = f * (d[0] * q[0] + d[1] * q[1] + d[2] * q[2]);
  if (v < 0 || u + v > 1) return null;
  const t = f * (e2[0] * q[0] + e2[1] * q[1] + e2[2] * q[2]);
  return t > 1e-12 ? t : null;
}

// --- crack check ---------------------------------------------------------------------------------

/** Free element faces lying on an internal face of the partition (where two cells meet, the mesh
 *  must be connected): per topology face id, how many. `internal` is the internal faces' triangles
 *  (9 numbers each) with their face id per triangle; `tol` the distance a face centroid may be off. */
export function crackFaces(vol: MeshVol, faces: readonly FreeFace[], internal: { soup: Float32Array; faceOf: Int32Array }, tol: number): Map<number, number> {
  const out = new Map<number, number>();
  const tris = internal.faceOf.length;
  if (!tris || !faces.length) return out;
  // A uniform grid over the triangles' boxes: each centroid tests the triangles of its grid cell.
  const lo = [Infinity, Infinity, Infinity];
  const hi = [-Infinity, -Infinity, -Infinity];
  for (let i = 0; i < internal.soup.length; i += 3) for (let k = 0; k < 3; k++) {
    lo[k] = Math.min(lo[k], internal.soup[i + k]);
    hi[k] = Math.max(hi[k], internal.soup[i + k]);
  }
  const span = Math.max(hi[0] - lo[0], hi[1] - lo[1], hi[2] - lo[2], 1e-9);
  const size = span / Math.max(1, Math.round(Math.cbrt(tris)));
  const key = (x: number, y: number, z: number) => `${x},${y},${z}`;
  const grid = new Map<string, number[]>();
  const cellOf = (v: number, k: number) => Math.floor((v - lo[k]) / size);
  for (let t = 0; t < tris; t++) {
    const s = internal.soup.subarray(t * 9, t * 9 + 9);
    const a = [0, 1, 2].map((k) => cellOf(Math.min(s[k], s[k + 3], s[k + 6]) - tol, k));
    const b = [0, 1, 2].map((k) => cellOf(Math.max(s[k], s[k + 3], s[k + 6]) + tol, k));
    for (let x = a[0]; x <= b[0]; x++) for (let y = a[1]; y <= b[1]; y++) for (let z = a[2]; z <= b[2]; z++) (grid.get(key(x, y, z)) ?? grid.set(key(x, y, z), []).get(key(x, y, z))!).push(t);
  }
  const p = vol.nodes;
  for (const f of faces) {
    const c = [0, 0, 0];
    for (const n of f.nodes) for (let k = 0; k < 3; k++) c[k] += p[n * 3 + k] / f.nodes.length;
    const near = grid.get(key(cellOf(c[0], 0), cellOf(c[1], 1), cellOf(c[2], 2)));
    if (!near) continue;
    for (const t of near) {
      const s = internal.soup.subarray(t * 9, t * 9 + 9);
      if (pointTriangleDistance(c, s) <= tol) {
        const id = internal.faceOf[t];
        out.set(id, (out.get(id) ?? 0) + 1);
        break;
      }
    }
  }
  return out;
}

/** Distance from `p` to triangle `s` (9 numbers). */
export function pointTriangleDistance(p: readonly number[], s: ArrayLike<number>): number {
  const a = [s[0], s[1], s[2]], b = [s[3], s[4], s[5]], c = [s[6], s[7], s[8]];
  const sub = (u: number[], v: readonly number[]) => [u[0] - v[0], u[1] - v[1], u[2] - v[2]];
  const dot = (u: number[], v: number[]) => u[0] * v[0] + u[1] * v[1] + u[2] * v[2];
  const ab = sub(b, a), ac = sub(c, a), ap = sub([...p], a);
  const d1 = dot(ab, ap), d2 = dot(ac, ap);
  const at = (q: number[]) => Math.hypot(p[0] - q[0], p[1] - q[1], p[2] - q[2]);
  if (d1 <= 0 && d2 <= 0) return at(a);
  const bp = sub([...p], b), d3 = dot(ab, bp), d4 = dot(ac, bp);
  if (d3 >= 0 && d4 <= d3) return at(b);
  const vc = d1 * d4 - d3 * d2;
  if (vc <= 0 && d1 >= 0 && d3 <= 0) {
    const v = d1 / (d1 - d3);
    return at([a[0] + ab[0] * v, a[1] + ab[1] * v, a[2] + ab[2] * v]);
  }
  const cp = sub([...p], c), d5 = dot(ab, cp), d6 = dot(ac, cp);
  if (d6 >= 0 && d5 <= d6) return at(c);
  const vb = d5 * d2 - d1 * d6;
  if (vb <= 0 && d2 >= 0 && d6 <= 0) {
    const w = d2 / (d2 - d6);
    return at([a[0] + ac[0] * w, a[1] + ac[1] * w, a[2] + ac[2] * w]);
  }
  const va = d3 * d6 - d5 * d4;
  if (va <= 0 && d4 - d3 >= 0 && d5 - d6 >= 0) {
    const w = (d4 - d3) / (d4 - d3 + (d5 - d6));
    return at([b[0] + (c[0] - b[0]) * w, b[1] + (c[1] - b[1]) * w, b[2] + (c[2] - b[2]) * w]);
  }
  const den = 1 / (va + vb + vc);
  const v = vb * den, w = vc * den;
  return at([a[0] + ab[0] * v + ac[0] * w, a[1] + ab[1] * v + ac[1] * w, a[2] + ab[2] * v + ac[2] * w]);
}

/** The bounding box (model coordinates) of the elements. */
export function elementsBox(vol: MeshVol, elements: Iterable<number>): [number[], number[]] | null {
  const t = elementTriangles(vol, elements);
  if (!t.length) return null;
  const lo = [Infinity, Infinity, Infinity], hi = [-Infinity, -Infinity, -Infinity];
  for (let i = 0; i < t.length; i += 3) for (let k = 0; k < 3; k++) {
    lo[k] = Math.min(lo[k], t[i + k]);
    hi[k] = Math.max(hi[k], t[i + k]);
  }
  return [lo, hi];
}

export interface MeshElementInfo {
  readonly element: number;
  readonly label: number | null;
  readonly cell: number;
  readonly type: ElementType;
  readonly nodeCount: number;
  readonly cornerCount: number;
  readonly nodes: readonly number[];
  readonly centroid: readonly [number, number, number];
  readonly bounds: readonly [number, number, number, number, number, number];
  readonly volume: number;
  readonly minEdgeLength: number;
  readonly maxEdgeLength: number;
  readonly sj: number;
  readonly maxSj: number;
  readonly ar: number;
  readonly inverted: boolean;
  readonly units: string;
}

/** Corner edge triples matching adacpp::meshq::mesh_quality (each entry: [corner, a, b, c]). */
const CORNER_TRIPLES: Readonly<Record<"hex" | "wedge" | "pyramid" | "tet", readonly (readonly [number, number, number, number])[]>> = {
  hex: [[0, 1, 3, 4], [1, 2, 0, 5], [2, 3, 1, 6], [3, 0, 2, 7], [4, 7, 5, 0], [5, 4, 6, 1], [6, 5, 7, 2], [7, 6, 4, 3]],
  wedge: [[0, 1, 2, 3], [1, 2, 0, 4], [2, 0, 1, 5], [3, 5, 4, 0], [4, 3, 5, 1], [5, 4, 3, 2]],
  pyramid: [[0, 1, 3, 4], [1, 2, 0, 4], [2, 3, 1, 4], [3, 0, 2, 4]],
  tet: [[0, 1, 2, 3]],
};

/** Corner-node edges matching adacpp::meshq::mesh_quality. */
const CORNER_EDGES: Readonly<Record<"hex" | "wedge" | "pyramid" | "tet", readonly (readonly [number, number])[]>> = {
  hex: [[0, 1], [1, 2], [2, 3], [3, 0], [4, 5], [5, 6], [6, 7], [7, 4], [0, 4], [1, 5], [2, 6], [3, 7]],
  wedge: [[0, 1], [1, 2], [2, 0], [3, 4], [4, 5], [5, 3], [0, 3], [1, 4], [2, 5]],
  pyramid: [[0, 1], [1, 2], [2, 3], [3, 0], [0, 4], [1, 4], [2, 4], [3, 4]],
  tet: [[0, 1], [1, 2], [2, 0], [0, 3], [1, 3], [2, 3]],
};

/** Geometry and quality properties of a single global element (exact same SJ/AR definition as adacpp_meshq). */
export function inspectElement(vol: MeshVol, element: number): MeshElementInfo | null {
  const at = blockOf(vol, element);
  if (!at) return null;
  const { block, local } = at;
  const npe = npeOf[block.type];
  const cornerCount = CORNERS[block.type];
  const fam = familyOf(block.type);
  const base = local * npe;
  const nodes: number[] = [];
  for (let k = 0; k < npe; k++) nodes.push(block.conn[base + k]);

  const coords = vol.nodes;
  let cx = 0, cy = 0, cz = 0;
  let minX = Infinity, minY = Infinity, minZ = Infinity;
  let maxX = -Infinity, maxY = -Infinity, maxZ = -Infinity;
  for (let k = 0; k < npe; k++) {
    const ni = nodes[k] * 3;
    const x = coords[ni], y = coords[ni + 1], z = coords[ni + 2];
    if (k < cornerCount) {
      cx += x;
      cy += y;
      cz += z;
    }
    if (x < minX) minX = x;
    if (y < minY) minY = y;
    if (z < minZ) minZ = z;
    if (x > maxX) maxX = x;
    if (y > maxY) maxY = y;
    if (z > maxZ) maxZ = z;
  }
  cx /= cornerCount;
  cy /= cornerCount;
  cz /= cornerCount;

  let minSj = Infinity;
  let maxSj = -Infinity;
  for (const [o, a, b, c] of CORNER_TRIPLES[fam]) {
    const no = nodes[o] * 3, na = nodes[a] * 3, nb = nodes[b] * 3, nc = nodes[c] * 3;
    const e1x = coords[na] - coords[no], e1y = coords[na + 1] - coords[no + 1], e1z = coords[na + 2] - coords[no + 2];
    const e2x = coords[nb] - coords[no], e2y = coords[nb + 1] - coords[no + 1], e2z = coords[nb + 2] - coords[no + 2];
    const e3x = coords[nc] - coords[no], e3y = coords[nc + 1] - coords[no + 1], e3z = coords[nc + 2] - coords[no + 2];
    const crx = e2y * e3z - e2z * e3y;
    const cry = e2z * e3x - e2x * e3z;
    const crz = e2x * e3y - e2y * e3x;
    const det = e1x * crx + e1y * cry + e1z * crz;
    const nrm = Math.hypot(e1x, e1y, e1z) * Math.hypot(e2x, e2y, e2z) * Math.hypot(e3x, e3y, e3z);
    const val = det / Math.max(nrm, 1e-300);
    if (val < minSj) minSj = val;
    if (val > maxSj) maxSj = val;
  }

  let minEdgeLength = Infinity;
  let maxEdgeLength = 0;
  for (const [u, v] of CORNER_EDGES[fam]) {
    const nu = nodes[u] * 3, nv = nodes[v] * 3;
    const len = Math.hypot(coords[nv] - coords[nu], coords[nv + 1] - coords[nu + 1], coords[nv + 2] - coords[nu + 2]);
    if (len < minEdgeLength) minEdgeLength = len;
    if (len > maxEdgeLength) maxEdgeLength = len;
  }
  const ar = maxEdgeLength / Math.max(minEdgeLength, 1e-30);

  // Signed volume via divergence theorem about the element centroid (symmetric on warped quads).
  let vol6 = 0;
  const tet6 = (ax: number, ay: number, az: number, bx: number, by: number, bz: number, px: number, py: number, pz: number) =>
    ax * (by * pz - bz * py) + ay * (bz * px - bx * pz) + az * (bx * py - by * px);
  for (const f of FACES[fam]) {
    const fn = f.length;
    if (fn === 3) {
      const n0 = nodes[f[0]] * 3, n1 = nodes[f[1]] * 3, n2 = nodes[f[2]] * 3;
      vol6 += tet6(
        coords[n0] - cx, coords[n0 + 1] - cy, coords[n0 + 2] - cz,
        coords[n1] - cx, coords[n1 + 1] - cy, coords[n1 + 2] - cz,
        coords[n2] - cx, coords[n2 + 1] - cy, coords[n2 + 2] - cz,
      );
    } else {
      let fx = 0, fy = 0, fz = 0;
      for (const k of f) {
        const nk = nodes[k] * 3;
        fx += coords[nk] - cx;
        fy += coords[nk + 1] - cy;
        fz += coords[nk + 2] - cz;
      }
      fx /= fn;
      fy /= fn;
      fz /= fn;
      for (let j = 0; j < fn; j++) {
        const na = nodes[f[j]] * 3, nb = nodes[f[(j + 1) % fn]] * 3;
        vol6 += tet6(
          fx, fy, fz,
          coords[na] - cx, coords[na + 1] - cy, coords[na + 2] - cz,
          coords[nb] - cx, coords[nb + 1] - cy, coords[nb + 2] - cz,
        );
      }
    }
  }

  return {
    element,
    label: block.ids ? block.ids[local] : null,
    cell: block.cell,
    type: block.type,
    nodeCount: npe,
    cornerCount,
    nodes,
    centroid: [cx, cy, cz],
    bounds: [minX, minY, minZ, maxX, maxY, maxZ],
    volume: vol6 / 6,
    minEdgeLength,
    maxEdgeLength,
    sj: minSj,
    maxSj,
    ar,
    inverted: minSj <= 0,
    units: vol.units,
  };
}

export { CORNERS };

// --- the run's own interface report ---------------------------------------------------------------

export interface MeshInterface {
  readonly cells: readonly number[];
  readonly face: number | null;
  readonly status: string;
  /** Element faces with no partner across it. */
  readonly freeFaces: number | null;
  readonly reason: string;
}

/** report.json `mesh_interfaces` (the algorithm's crack check); null without the field. */
export function parseMeshInterfaces(report: { mesh_interfaces?: unknown } | null | undefined): MeshInterface[] | null {
  if (!report || !Array.isArray(report.mesh_interfaces)) return null;
  const num = (v: unknown) => (typeof v === "number" && Number.isFinite(v) ? v : null);
  return report.mesh_interfaces
    .filter((r): r is Record<string, unknown> => !!r && typeof r === "object")
    .map((r) => ({
      cells: Array.isArray(r.cells) ? r.cells.filter((c): c is number => typeof c === "number") : [],
      face: num(r.face),
      status: typeof r.status === "string" ? r.status : "",
      freeFaces: num(r.free_faces ?? r.unmatched_faces),
      reason: typeof r.reason === "string" ? r.reason : "",
    }));
}