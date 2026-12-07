// Which mesh techniques a cell permits, from its topology alone: a port of the partition engine's
// `classify_cell` (the shared authority; both run the same golden cases). Rules, in short:
//   structured  a topological box: 6 faces of one 4-edge loop each, 12 edges, 8 vertices of degree 3
//   sweep       along d (the hint, then each planar face normal, faces with more edges first): every
//               face a side (normal ⟂ d) or an end (normal within 60° of d), sides quads linking the
//               caps (or a periodic band round a hole), the caps the same when carried along d
//   free_hex    no face with a hole, every face planar, the cell convex
//   hex_dominated, free_tet  always
// `reasons` say why the better techniques are out (only "not a topological box" once sweep is in).
//
// Pure: node-testable.

import type { TopoModel } from "@/topo/model";
import type { Vec3 } from "@/topo/ref";

export const CELL_TECHNIQUES = ["structured", "sweep", "free_hex", "hex_dominated", "free_tet"] as const;
export type CellTechnique = (typeof CELL_TECHNIQUES)[number];

/** One cell's topology (`ada.topo@1` shape, cell-local vertex indices). */
export interface CellTopology {
  readonly vertices: readonly (readonly number[])[];
  readonly edges: readonly { readonly id: number; readonly verts: readonly number[]; readonly mid: readonly number[] }[];
  readonly faces: readonly { readonly id: number; readonly edges: readonly number[]; readonly normal?: readonly number[] | null; readonly point?: readonly number[] | null }[];
  readonly sweep_dir?: readonly number[] | null;
}

export interface CellClass {
  readonly technique: CellTechnique;
  readonly permitted: readonly CellTechnique[];
  readonly reasons: readonly string[];
  readonly sweep_dir: Vec3 | null;
}

const ANGLE_TOL = (1 * Math.PI) / 180;
const MAX_SHEAR = (60 * Math.PI) / 180;
const REL_TOL = 1e-6;

type V3 = [number, number, number];
const sub = (a: readonly number[], b: readonly number[]): V3 => [a[0] - b[0], a[1] - b[1], a[2] - b[2]];
const dot = (a: readonly number[], b: readonly number[]) => a[0] * b[0] + a[1] * b[1] + a[2] * b[2];
const norm = (a: readonly number[]) => Math.hypot(a[0], a[1], a[2]);
const cross = (a: readonly number[], b: readonly number[]): V3 => [a[1] * b[2] - a[2] * b[1], a[2] * b[0] - a[0] * b[2], a[0] * b[1] - a[1] * b[0]];
const unit = (a: readonly number[]): V3 => {
  const n = norm(a);
  return n > 0 ? [a[0] / n, a[1] / n, a[2] / n] : [a[0], a[1], a[2]];
};

type Edge = CellTopology["edges"][number];
interface Face {
  id: number;
  n: V3;
  p: V3;
  edges: Edge[];
  vids: number[];
  planar: boolean;
  loops: number;
}
interface Prep {
  V: V3[];
  E: Map<number, Edge>;
  faces: Face[];
  tol: number;
}

const first = (e: Edge) => e.verts[0];
const last = (e: Edge) => e.verts[e.verts.length - 1];

function loops(es: readonly Edge[]): number {
  const par = new Map<number, number>();
  const find = (a: number): number => {
    if (!par.has(a)) par.set(a, a);
    while (par.get(a) !== a) {
      par.set(a, par.get(par.get(a)!)!);
      a = par.get(a)!;
    }
    return a;
  };
  for (const e of es) par.set(find(first(e)), find(last(e)));
  const roots = new Set<number>();
  for (const e of es) for (const v of [first(e), last(e)]) roots.add(find(v));
  return roots.size;
}

function prep(cell: CellTopology): Prep {
  const V = cell.vertices.map((v) => [v[0], v[1], v[2]] as V3);
  const E = new Map(cell.edges.map((e) => [e.id, e]));
  let diag = 1;
  if (V.length) {
    const lo: V3 = [Infinity, Infinity, Infinity];
    const hi: V3 = [-Infinity, -Infinity, -Infinity];
    for (const v of V)
      for (let k = 0; k < 3; k++) {
        lo[k] = Math.min(lo[k], v[k]);
        hi[k] = Math.max(hi[k], v[k]);
      }
    diag = norm(sub(hi, lo));
  }
  const tol = Math.max(REL_TOL * diag, 1e-7);
  const faces = cell.faces.map((f): Face => {
    const n: V3 = f.normal && f.normal.length === 3 ? unit(f.normal) : [0, 0, 0];
    const p: V3 = f.point && f.point.length === 3 ? [f.point[0], f.point[1], f.point[2]] : [0, 0, 0];
    const es = f.edges.map((i) => E.get(i)!).filter(Boolean);
    const vids = [...new Set(es.flatMap((e) => e.verts))].sort((a, b) => a - b);
    const pts: readonly number[][] = [...vids.map((v) => V[v]), ...es.map((e) => [...e.mid])];
    const planar = pts.length ? norm(n) > 0.5 && Math.max(...pts.map((q) => Math.abs(dot(sub(q, p), n)))) <= 10 * tol : true;
    return { id: f.id, n, p, edges: es, vids, planar, loops: loops(es) };
  });
  return { V, E, faces, tol };
}

function straight(e: Edge, V: V3[], tol: number): boolean {
  const a = V[first(e)];
  const b = V[last(e)];
  if (norm(sub(b, a)) <= tol) return false;
  return norm(cross(sub(e.mid, a), unit(sub(b, a)))) <= 10 * tol;
}

function along(e: Edge, V: V3[], d: V3, tol: number): boolean {
  if (!straight(e, V, tol)) return false;
  return Math.abs(dot(unit(sub(V[last(e)], V[first(e)])), d)) >= Math.cos(ANGLE_TOL);
}

function level(e: Edge, V: V3[], d: V3, tol: number): boolean {
  const s = [...e.verts.map((v) => dot(V[v], d)), dot(e.mid, d)];
  return Math.max(...s) - Math.min(...s) <= 10 * tol;
}

function centroid(V: V3[]): V3 {
  const c: V3 = [0, 0, 0];
  for (const v of V) for (let k = 0; k < 3; k++) c[k] += v[k] / V.length;
  return c;
}

/** Whether the cell is a sweep along `d`, and the reasons when not. */
export function sweepCheck(cell: CellTopology, dir: readonly number[], pre: Prep = prep(cell)): { ok: boolean; reasons: string[] } {
  const { V, faces, tol } = pre;
  const d = unit(dir);
  const sinTol = Math.sin(ANGLE_TOL);
  const cosShear = Math.cos(MAX_SHEAR);
  const centre = centroid(V);
  const bottom: Face[] = [];
  const top: Face[] = [];
  const sides: Face[] = [];
  const reasons: string[] = [];
  for (const f of faces) {
    if (f.planar) {
      const c = Math.abs(dot(f.n, d));
      if (c <= sinTol) sides.push(f);
      else if (c >= cosShear) (dot(sub(f.p, centre), d) < 0 ? bottom : top).push(f);
      else reasons.push("kink");
    } else if (f.edges.every((e) => along(e, V, d, tol) || level(e, V, d, tol)) && f.edges.some((e) => along(e, V, d, tol))) {
      sides.push(f);
    } else reasons.push("curved end face");
  }
  if (!bottom.length || !top.length) reasons.push("no end faces");
  if (reasons.length) return { ok: false, reasons: uniqSorted(reasons) };
  for (const f of sides) {
    const k = f.edges.filter((e) => along(e, V, d, tol)).length;
    const closed = f.edges.filter((e) => new Set(e.verts).size === 1).length;
    const band = k === 1 && closed === 2;
    if (!band && (f.loops !== 1 || k !== 2)) {
      reasons.push("non-quad side face");
      break;
    }
  }
  const vb = [...new Set(bottom.flatMap((f) => f.vids))].sort((a, b) => a - b);
  const vt = [...new Set(top.flatMap((f) => f.vids))].sort((a, b) => a - b);
  const carry = (vs: number[], onto: Face[]): V3[] =>
    vs.map((v) => {
      const x = V[v];
      let best: { s: number; q: V3 } | null = null;
      for (const g of onto) {
        const s = dot(sub(g.p, x), g.n) / dot(g.n, d);
        if (!best || Math.abs(s) < Math.abs(best.s)) best = { s, q: [x[0] + s * d[0], x[1] + s * d[1], x[2] + s * d[2]] };
      }
      return best!.q;
    });
  const matched = (src: number[], dst: number[], onto: Face[]) => carry(src, onto).every((p) => Math.min(...dst.map((i) => norm(sub(V[i], p)))) <= 10 * tol);
  const gaps = vb.map((v) => Math.min(...top.map((g) => Math.abs(dot(sub(g.p, V[v]), g.n) / dot(g.n, d)))));
  if (gaps.length && Math.min(...gaps) <= 10 * tol) reasons.push("kink");
  const edgeCount = (fs: Face[]) => fs.reduce((n, f) => n + f.edges.length, 0);
  if (vb.length !== vt.length || !(matched(vb, vt, top) && matched(vt, vb, bottom))) reasons.push("caps differ");
  else if (edgeCount(bottom) !== edgeCount(top)) reasons.push("caps differ");
  return { ok: !reasons.length, reasons: uniqSorted(reasons) };
}

function isBox(pre: Prep): boolean {
  const { faces, V, E } = pre;
  if (faces.length !== 6 || faces.some((f) => f.edges.length !== 4 || f.loops !== 1)) return false;
  if (E.size !== 12 || V.length !== 8) return false;
  const deg = new Array<number>(V.length).fill(0);
  for (const e of E.values()) for (const v of new Set(e.verts)) deg[v]++;
  return deg.every((x) => x === 3);
}

const uniqSorted = (xs: readonly string[]) => [...new Set(xs)].sort();

/** The permitted techniques of one cell, the best first, and why the better ones are out. */
export function classifyCell(cell: CellTopology): CellClass {
  const pre = prep(cell);
  const { V, faces, tol } = pre;
  let reasons: string[] = [];
  const box = isBox(pre);
  if (!box) reasons.push("not a topological box");
  const cands: V3[] = [];
  if (cell.sweep_dir) cands.push(unit(cell.sweep_dir));
  for (const f of faces.filter((x) => x.planar).sort((a, b) => b.edges.length - a.edges.length)) cands.push(f.n);
  const uniq: V3[] = [];
  for (const d of cands) if (!uniq.some((u) => Math.abs(dot(d, u)) > 0.9999)) uniq.push(d);
  let sweepDir: V3 | null = null;
  let firstReasons: string[] | null = null;
  for (const d of uniq) {
    const r = sweepCheck(cell, d, pre);
    if (firstReasons === null) firstReasons = r.reasons;
    if (r.ok) {
      sweepDir = d;
      break;
    }
  }
  if (!sweepDir && firstReasons) reasons.push(...firstReasons);
  const permitted: CellTechnique[] = [];
  if (box) permitted.push("structured");
  if (sweepDir) permitted.push("sweep");
  const holes = faces.some((f) => f.loops > 1);
  const curved = faces.some((f) => !f.planar);
  if (holes) reasons.push("face with a hole");
  if (curved) reasons.push("non-planar face");
  const c = centroid(V);
  const convex = faces.filter((f) => f.planar).every((f) => {
    const out = dot(sub(f.p, c), f.n) >= 0 ? f.n : ([-f.n[0], -f.n[1], -f.n[2]] as V3);
    return V.every((v) => dot(sub(v, f.p), out) <= 10 * tol);
  });
  if (!convex) reasons.push("not convex");
  if (!holes && !curved && convex) permitted.push("free_hex");
  permitted.push("hex_dominated", "free_tet");
  if (sweepDir) reasons = reasons.filter((r) => r === "not a topological box");
  const round6 = (x: number) => Math.round(x * 1e6) / 1e6 + 0;
  return { technique: permitted[0], permitted, reasons: uniqSorted(reasons), sweep_dir: sweepDir ? [round6(sweepDir[0]), round6(sweepDir[1]), round6(sweepDir[2])] : null };
}

/** The classifier's input for one cell of a topology model (its faces, their edges and vertices). */
export function cellTopology(model: Pick<TopoModel, "cells" | "faces" | "edges" | "vertices">, cellId: number, maps?: TopoMaps): CellTopology | null {
  const m = maps ?? topoMaps(model);
  const cell = m.cells.get(cellId);
  if (!cell) return null;
  const faceIds = [...new Set(cell.faceRanges.map((r) => r.faceId))];
  const faces = faceIds.map((id) => m.faces.get(id)).filter((f): f is NonNullable<typeof f> => !!f);
  const edgeIds = [...new Set(faces.flatMap((f) => f.edges))].sort((a, b) => a - b);
  const vertices: number[][] = [];
  const local = new Map<number, number>();
  const at = (vid: number) => {
    let i = local.get(vid);
    if (i === undefined) {
      local.set(vid, (i = vertices.length));
      vertices.push([...(m.verts.get(vid) ?? [0, 0, 0])]);
    }
    return i;
  };
  const edges = edgeIds.flatMap((id) => {
    const e = m.edges.get(id);
    if (!e) return [];
    const pl = e.polyline;
    let verts: number[];
    if (e.verts.length) verts = [at(e.verts[0]), at(e.verts[e.verts.length - 1])];
    else {
      // A closed edge without a vertex: one at its start, as the engine's table has.
      vertices.push([pl[0] ?? 0, pl[1] ?? 0, pl[2] ?? 0]);
      verts = [vertices.length - 1, vertices.length - 1];
    }
    const mid = e.mid ?? midOf(pl);
    return [{ id, verts, mid: [...mid] }];
  });
  const dir = cell.attrs.sweep_dir;
  return {
    vertices,
    edges,
    faces: faces.map((f) => ({ id: f.id, edges: [...f.edges], normal: f.normal ? [...f.normal] : null, point: [...f.point] })),
    sweep_dir: Array.isArray(dir) && dir.length === 3 && dir.every((x) => typeof x === "number") ? (dir as number[]) : null,
  };
}

function midOf(pl: Float32Array): number[] {
  const n = Math.floor(pl.length / 3);
  if (!n) return [0, 0, 0];
  const i = Math.floor((n - 1) / 2) * 3;
  return [pl[i], pl[i + 1], pl[i + 2]];
}

export interface TopoMaps {
  readonly cells: ReadonlyMap<number, TopoModel["cells"][number]>;
  readonly faces: ReadonlyMap<number, TopoModel["faces"][number]>;
  readonly edges: ReadonlyMap<number, TopoModel["edges"][number]>;
  readonly verts: ReadonlyMap<number, Vec3>;
}

export function topoMaps(model: Pick<TopoModel, "cells" | "faces" | "edges" | "vertices">): TopoMaps {
  return {
    cells: new Map(model.cells.map((c) => [c.id, c])),
    faces: new Map(model.faces.map((f) => [f.id, f])),
    edges: new Map(model.edges.map((e) => [e.id, e])),
    verts: new Map(model.vertices.map((v) => [v.id, v.p])),
  };
}

/** Every cell's class. */
export function classifyCells(model: Pick<TopoModel, "cells" | "faces" | "edges" | "vertices">): Map<number, CellClass> {
  const maps = topoMaps(model);
  const out = new Map<number, CellClass>();
  for (const c of model.cells) {
    const t = cellTopology(model, c.id, maps);
    if (t) out.set(c.id, classifyCell(t));
  }
  return out;
}

// --- Display: Abaqus's colours -------------------------------------------------------------------

/** The colour class of a cell's check: green structured, yellow sweep, pink free (hex), orange
 *  cannot be meshed with hexes. */
export type CheckColour = "structured" | "sweep" | "free" | "no_hex";

export const CHECK_ORDER: readonly CheckColour[] = ["structured", "sweep", "free", "no_hex"];
export const CHECK_COLORS: Readonly<Record<CheckColour, string>> = {
  structured: "#43b047",
  sweep: "#f2d22e",
  free: "#f08bb8",
  no_hex: "#f28c28",
};
export const CHECK_LABELS: Readonly<Record<CheckColour, string>> = {
  structured: "Structured",
  sweep: "Sweep",
  free: "Free (hex)",
  no_hex: "Can't mesh with hex",
};

export function checkColour(c: Pick<CellClass, "technique">): CheckColour {
  switch (c.technique) {
    case "structured":
      return "structured";
    case "sweep":
      return "sweep";
    case "free_hex":
      return "free";
    default:
      return "no_hex";
  }
}
