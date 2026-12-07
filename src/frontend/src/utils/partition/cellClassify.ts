// Which mesh techniques a cell permits, from its topology alone: a port of the partition engine's
// `classify_cell`, spec v2 (cell_classify_SPEC.md; the shared authority, both run the same golden
// cases `ada.hexpipe/cell-classify-cases@2`). Rules, in short:
//   structured  a topological box: 6 faces of one 4-edge loop each, 12 edges, 8 vertices of degree 3
//   sweep       a TOPOLOGICAL sweep along d (the hint, then each planar face normal, faces with more
//               edges first), on the virtual topology (vertices closer than merge_tol are one, split
//               and doubled edges resolved): every face a side (normal within 25° of ⟂ d, or curved
//               along d) or an end (normal within 60° of d); every side face one loop of the runs
//               bottom, rail, top, rail; the caps' boundaries on the sides; one cap a single face or
//               the target's inner edges found on the source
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
  /** Virtual-topology merge distance (model units), default 1e-3. */
  readonly merge_tol?: number | null;
}

export interface CellClass {
  readonly technique: CellTechnique;
  readonly permitted: readonly CellTechnique[];
  readonly reasons: readonly string[];
  readonly sweep_dir: Vec3 | null;
}

const ANGLE_TOL = (1 * Math.PI) / 180;
const SIDE_TILT = (25 * Math.PI) / 180;
const MAX_SHEAR = (60 * Math.PI) / 180;
const REL_TOL = 1e-6;
const MERGE_TOL = 1e-3;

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
  vt: number;
  vtopo?: VTopo;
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
  const vt = cell.merge_tol || MERGE_TOL;
  const tol = Math.max(REL_TOL * diag, 1e-7, 0.005 * vt); // (published coordinates are rounded)
  const faces = cell.faces.map((f): Face => {
    const n: V3 = f.normal && f.normal.length === 3 ? unit(f.normal) : [0, 0, 0];
    const p: V3 = f.point && f.point.length === 3 ? [f.point[0], f.point[1], f.point[2]] : [0, 0, 0];
    const es = f.edges.map((i) => E.get(i)!).filter(Boolean);
    const vids = [...new Set(es.flatMap((e) => e.verts))].sort((a, b) => a - b);
    const pts: readonly number[][] = [...vids.map((v) => V[v]), ...es.map((e) => [...e.mid])];
    const planar = pts.length ? norm(n) > 0.5 && Math.max(...pts.map((q) => Math.abs(dot(sub(q, p), n)))) <= 10 * tol : true;
    return { id: f.id, n, p, edges: es, vids, planar, loops: loops(es) };
  });
  return { V, E, faces, tol, vt };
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
  const T = virtualTopology(pre);
  const { vt, rep, ve } = T;
  const sinTilt = Math.sin(SIDE_TILT);
  const cosShear = Math.cos(MAX_SHEAR);
  const centre = centroid(V);
  const bottom: Face[] = [];
  const top: Face[] = [];
  const sides: Face[] = [];
  const reasons: string[] = [];
  const fail = (r: string) => ({ ok: false, reasons: [r] });
  for (const f of faces) {
    if (!T.faces.has(f.id)) continue; // collapsed by the virtual topology
    if (f.planar) {
      const c = Math.abs(dot(f.n, d));
      if (c <= sinTilt) sides.push(f);
      else if (c >= cosShear) (dot(sub(f.p, centre), d) < 0 ? bottom : top).push(f);
      else reasons.push("kink");
    } else {
      // A curved face is a side when every edge runs along d or keeps one level (a hole, a rounded edge).
      const es = f.edges.filter((e) => T.chain.get(e.id)!.length);
      if (es.every((e) => along(e, V, d, tol) || level(e, V, d, tol)) && es.some((e) => along(e, V, d, tol))) sides.push(f);
      else reasons.push("curved end face");
    }
  }
  if (!bottom.length || !top.length) reasons.push("no end faces");
  if (reasons.length) return { ok: false, reasons: uniqSorted(reasons) };

  const count = (fs: Face[]) => {
    const cnt = new Map<number, number>();
    for (const f of fs) for (const loop of T.faces.get(f.id)!) for (const [x] of loop) cnt.set(x, (cnt.get(x) ?? 0) + 1);
    return cnt;
  };
  const cb = count(bottom);
  const ct = count(top);
  let lo = Infinity;
  let hi = -Infinity;
  for (const x of cb.keys()) for (const c of ve[x]) lo = Math.min(lo, dot(rep[c], d));
  for (const x of ct.keys()) for (const c of ve[x]) hi = Math.max(hi, dot(rep[c], d));
  if (hi - lo <= 2 * vt) return fail("too thin");
  for (const x of cb.keys()) if (ct.has(x)) return fail("kink");
  const covered = new Set<number>();
  for (const f of sides) {
    const loops = T.faces.get(f.id)!;
    const lab = loops[0].map(([x]) => (cb.has(x) ? "B" : ct.has(x) ? "T" : "R"));
    const n = lab.length;
    let i0 = -1;
    for (let i = 0; i < n; i++)
      if (lab[i] === "B" && lab[(i - 1 + n) % n] !== "B") {
        i0 = i;
        break;
      }
    const runs: string[] = [];
    if (i0 >= 0)
      for (let k = 0; k < n; k++) {
        const c = lab[(i0 + k) % n];
        if (runs[runs.length - 1] !== c) runs.push(c);
      }
    if (loops.length !== 1 || runs.join() !== "B,R,T,R") return fail("non-quad side face");
    for (const [x] of loops[0]) if (cb.has(x) || ct.has(x)) covered.add(x);
  }
  const uncovered = [cb, ct].some((cnt) => [...cnt].some(([x, k]) => k === 1 && !covered.has(x)));
  if (!sides.length || uncovered) return fail("caps differ");
  const distinct = (fs: Face[]) =>
    new Set(
      fs.map((f) =>
        T.faces
          .get(f.id)!
          .flatMap((lp) => lp.map(([x]) => x))
          .sort((a, b) => a - b)
          .join(),
      ),
    ).size;
  const nb = distinct(bottom);
  const nt = distinct(top);
  if (nb > 1 && nt > 1) {
    // Both caps carry inner edges: the target's must exist on the source.
    const g = top.reduce((a, f) => (f.edges.length > a.edges.length ? f : a));
    const den = dot(g.n, d);
    const keys = (cnt: Map<number, number>) => {
      const out = new Set<string>();
      for (const [x, k] of cnt) {
        if (k < 2) continue;
        const pts = ve[x].map((c) => {
          const s = dot(sub(g.p, rep[c]), g.n) / den;
          return [0, 1, 2].map((i) => roundHalfEven((rep[c][i] + d[i] * s) / (3 * vt)) + 0);
        });
        pts.sort((a, b) => a[0] - b[0] || a[1] - b[1] || a[2] - b[2]);
        out.add(JSON.stringify(pts));
      }
      return out;
    };
    const kb = keys(cb);
    const kt = keys(ct);
    const subset = (a: Set<string>, b: Set<string>) => [...a].every((x) => b.has(x));
    if (!subset(kt, kb) && !subset(kb, kt)) return fail("caps differ");
  }
  return { ok: true, reasons: [] };
}

/** numpy's round: halves to even. */
function roundHalfEven(x: number): number {
  const r = Math.round(x);
  return Math.abs(x % 1) === 0.5 ? 2 * Math.round(x / 2) : r;
}

// --- Virtual topology (spec v2) ------------------------------------------------------------------

/** A virtual edge instance: [virtual edge index, direction ±1]. */
type VEdge = [number, number];
interface VTopo {
  vt: number;
  /** Cluster positions. */
  rep: V3[];
  /** Virtual edges as cluster pairs. */
  ve: [number, number][];
  /** Per non-collapsed face id: its loops. */
  faces: Map<number, VEdge[][]>;
  /** Per raw edge id: its virtual edges (empty: collapsed). */
  chain: Map<number, VEdge[]>;
  collapsed: number[];
}

function virtualTopology(pre: Prep): VTopo {
  if (pre.vtopo) return pre.vtopo;
  const { V, E, faces, vt } = pre;
  const n = V.length;
  const par = Array.from({ length: n }, (_, i) => i);
  const find = (a: number) => {
    while (par[a] !== a) {
      par[a] = par[par[a]];
      a = par[a];
    }
    return a;
  };
  for (let i = 0; i < n; i++)
    for (let j = i + 1; j < n; j++)
      if (norm(sub(V[i], V[j])) < vt) {
        const ra = find(i);
        const rb = find(j);
        if (ra !== rb) par[Math.max(ra, rb)] = Math.min(ra, rb);
      }
  const roots = [...new Set(par.map((_, i) => find(i)))].sort((a, b) => a - b);
  const cix = new Map(roots.map((r, k) => [r, k]));
  const cl = par.map((_, i) => cix.get(find(i))!);
  const rep: V3[] = roots.map((_, k) => {
    const s: V3 = [0, 0, 0];
    let m = 0;
    for (let i = 0; i < n; i++)
      if (cl[i] === k) {
        for (let q = 0; q < 3; q++) s[q] += V[i][q];
        m++;
      }
    return [s[0] / m, s[1] / m, s[2] / m];
  });
  const ve: [number, number][] = [];
  const skey = new Map<string, number>();
  const ckey = new Map<string, { mid: readonly number[]; hit: number }[]>();
  const straightVe = (p: number, q: number): VEdge => {
    const key = `${Math.min(p, q)},${Math.max(p, q)}`;
    let x = skey.get(key);
    if (x === undefined) {
      skey.set(key, (x = ve.length));
      ve.push([Math.min(p, q), Math.max(p, q)]);
    }
    return [x, p < q ? 1 : -1];
  };
  const chain = new Map<number, VEdge[]>();
  for (const eid of [...E.keys()].sort((a, b) => a - b)) {
    const e = E.get(eid)!;
    const s = cl[first(e)];
    const t = cl[last(e)];
    const mid = e.mid;
    const a = V[first(e)];
    const b = V[last(e)];
    const line = norm(sub(mid, [0.5 * (a[0] + b[0]), 0.5 * (a[1] + b[1]), 0.5 * (a[2] + b[2])])) < 0.25 * vt;
    if (s === t && (line || norm(sub(mid, rep[s])) < 2 * vt)) {
      chain.set(eid, []); // collapsed
      continue;
    }
    if (line) {
      const ps = rep[s];
      const w0 = sub(rep[t], ps);
      const L = norm(w0);
      const u: V3 = [w0[0] / L, w0[1] / L, w0[2] / L];
      const on: [number, number][] = [];
      for (let k = 0; k < rep.length; k++) {
        if (k === s || k === t) continue;
        const w = sub(rep[k], ps);
        const tt = dot(w, u);
        if (0 < tt && tt < L && norm([w[0] - tt * u[0], w[1] - tt * u[1], w[2] - tt * u[2]]) < vt) on.push([tt, k]);
      }
      on.sort((x, y) => x[0] - y[0] || x[1] - y[1]);
      const seq = [s, ...on.map(([, k]) => k), t];
      chain.set(
        eid,
        seq.slice(1).map((q, i) => straightVe(seq[i], q)),
      );
      continue;
    }
    const key = `${Math.min(s, t)},${Math.max(s, t)}`;
    const list = ckey.get(key) ?? [];
    let hit = list.find((m) => norm(sub(m.mid, mid)) < 2 * vt)?.hit;
    if (hit === undefined) {
      hit = ve.length;
      ve.push([s, t]);
      list.push({ mid, hit });
      ckey.set(key, list);
    }
    chain.set(eid, [[hit, ve[hit][0] === s || s === t ? 1 : -1]]);
  }
  const out = new Map<number, VEdge[][]>();
  const collapsed: number[] = [];
  for (const f of faces) {
    const cnt = new Map<number, number>();
    for (const e of f.edges) for (const [x] of chain.get(e.id) ?? []) cnt.set(x, (cnt.get(x) ?? 0) + 1);
    const keys = [...cnt.keys()].sort((a, b) => a - b);
    let es: number[];
    if (f.planar) es = keys.filter((x) => cnt.get(x)! % 2);
    else {
      const deg = new Map<number, number>();
      for (const x of keys) for (const c of ve[x]) deg.set(c, (deg.get(c) ?? 0) + 1);
      const odd = (c: number) => deg.get(c)! % 2 === 1;
      es = [...keys, ...keys.filter((x) => ve[x][0] !== ve[x][1] && odd(ve[x][0]) && odd(ve[x][1]))]; // a seam, twice
    }
    if (!es.length) {
      collapsed.push(f.id);
      continue;
    }
    out.set(f.id, walk(es, ve));
  }
  return (pre.vtopo = { vt, rep, ve, faces: out, chain, collapsed });
}

/** Edge instances ordered into closed loops; closed edges are taken first at a vertex. */
function walk(es: number[], ve: [number, number][]): VEdge[][] {
  const used = es.map(() => false);
  const at = new Map<number, number[]>();
  es.forEach((x, i) => {
    for (const c of new Set(ve[x])) {
      const l = at.get(c);
      if (l) l.push(i);
      else at.set(c, [i]);
    }
  });
  const isOpen = (i: number) => (ve[es[i]][0] !== ve[es[i]][1] ? 1 : 0);
  const loops: VEdge[][] = [];
  for (let i0 = 0; i0 < es.length; i0++) {
    if (used[i0]) continue;
    used[i0] = true;
    let cur = ve[es[i0]][1];
    const loop: VEdge[] = [[es[i0], 1]];
    for (;;) {
      // (no stop at the start while edges remain there: a band's seam, a pinch)
      const nxt = (at.get(cur) ?? []).filter((i) => !used[i]).sort((a, b) => isOpen(a) - isOpen(b) || a - b);
      if (!nxt.length) break;
      const i = nxt[0];
      used[i] = true;
      const dd = ve[es[i]][0] === cur ? 1 : -1;
      loop.push([es[i], dd]);
      cur = dd > 0 ? ve[es[i]][1] : ve[es[i]][0];
    }
    loops.push(loop);
  }
  return loops;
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
