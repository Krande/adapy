// Which mesh techniques a cell permits, from its topology alone: a port of the partition engine's
// `classify_cell`, spec v3 (cell_classify_SPEC.md; the shared authority, both run the same golden
// cases `ada.hexpipe/cell-classify-cases@3`). Rules, in short:
//   structured  a topological box: 6 faces of one 4-edge loop each, 12 edges, 8 vertices of degree 3
//   sweep       a TOPOLOGICAL sweep along d (the hint, then each planar face normal, faces with more
//               edges first), on the virtual topology (vertices closer than merge_tol are one, split
//               and doubled edges resolved): every face a side (normal within 25° of ⟂ d, or curved
//               along d) or an end (normal within 60° of d); every side face one loop of the runs
//               bottom, rail, top, rail; the caps' boundaries on the sides; one cap a single face or
//               the target's inner edges found on the source. With the mesher's sizes
//               (`element_size`) the mesher's repair rounds run too: short cap edges and the short
//               cap chain of a triangular side face are collapsed, within a move limit. Without
//               them: the rule of spec v2.
//   free_hex    no face with a hole, every face planar, the cell convex
//   hex_dominated, free_tet  always
// `reasons` say why the better techniques are out (only "not a topological box" once sweep is in).
//
// Pure: node-testable.

import type { ClassifyHints, TopoModel } from "@/topo/model";
import type { Vec3 } from "@/topo/ref";

export const CELL_TECHNIQUES = ["structured", "sweep", "free_hex", "hex_dominated", "free_tet"] as const;
export type CellTechnique = (typeof CELL_TECHNIQUES)[number];

/** One cell's topology (`ada.topo@1` shape, cell-local vertex indices). */
export interface CellTopology {
  readonly vertices: readonly (readonly number[])[];
  readonly edges: readonly { readonly id: number; readonly verts: readonly number[]; readonly mid: readonly number[] }[];
  readonly faces: readonly {
    readonly id: number;
    readonly edges: readonly number[];
    readonly normal?: readonly number[] | null;
    readonly point?: readonly number[] | null;
    /** The kernel's surface kind: when given, a face is planar iff it is "plane" (v3). */
    readonly surface?: string | null;
    /** The normal at `point`, used when `normal` is null (curved faces, v3). */
    readonly normal_at_point?: readonly number[] | null;
  }[];
  readonly sweep_dir?: readonly number[] | null;
  /** Virtual-topology merge distance (model units), default 1e-3. */
  readonly merge_tol?: number | null;
  /** The mesher's in-plane element size: enables the repair rounds (v3). */
  readonly element_size?: number | null;
  /** Through-thickness size, default `element_size`. */
  readonly layer_size?: number | null;
  readonly min_layers?: number | null;
  /** Vertex index pairs already merged (collapses the mesher applied for neighbours). */
  readonly forced?: readonly (readonly number[])[] | null;
}

export interface CellClass {
  readonly technique: CellTechnique;
  readonly permitted: readonly CellTechnique[];
  readonly reasons: readonly string[];
  readonly sweep_dir: Vec3 | null;
}

const RAD = Math.PI / 180;
const ANGLE_TOL = 1 * RAD;
const SIDE_TILT = 25 * RAD;
const MAX_SHEAR = 60 * RAD;
const REL_TOL = 1e-6;
const MERGE_TOL = 1e-3;
const LINE_REL = 0.5;
// The mesher's repair constants.
const REPAIR_ROUNDS = 4;
const SHORT_EDGE_REL = 0.1;
const MAX_MOVE_REL = 0.25;
const AR_INPLANE = 3.0;
const MIN_LAYERS = 2;

type V3 = [number, number, number];
const sub = (a: readonly number[], b: readonly number[]): V3 => [a[0] - b[0], a[1] - b[1], a[2] - b[2]];
const dot = (a: readonly number[], b: readonly number[]) => a[0] * b[0] + a[1] * b[1] + a[2] * b[2];
const norm = (a: readonly number[]) => Math.hypot(a[0], a[1], a[2]);
const cross = (a: readonly number[], b: readonly number[]): V3 => [a[1] * b[2] - a[2] * b[1], a[2] * b[0] - a[0] * b[2], a[0] * b[1] - a[1] * b[0]];
const unit = (a: readonly number[]): V3 => {
  const n = norm(a);
  return n > 0 ? [a[0] / n, a[1] / n, a[2] / n] : [a[0], a[1], a[2]];
};
const pairKey = (a: number, b: number) => `${Math.min(a, b)},${Math.max(a, b)}`;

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
  vtopo: Map<string, VTopo>;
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

const vec3 = (v: readonly number[] | null | undefined): V3 | null => (v && v.length === 3 ? [v[0], v[1], v[2]] : null);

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
    const nv = vec3(f.normal) ?? vec3(f.normal_at_point);
    const n: V3 = nv ? unit(nv) : [0, 0, 0];
    const p: V3 = vec3(f.point) ?? [0, 0, 0];
    const es = f.edges.map((i) => E.get(i)!).filter(Boolean);
    const vids = [...new Set(es.flatMap((e) => e.verts))].sort((a, b) => a - b);
    let planar: boolean;
    if (f.surface != null) planar = f.surface === "plane" && norm(n) > 0.5; // (v3: the kernel's kind; tolerant vertices sit off the plane)
    else {
      const pts: readonly number[][] = [...vids.map((v) => V[v]), ...es.map((e) => [...e.mid])];
      planar = pts.length ? norm(n) > 0.5 && Math.max(...pts.map((q) => Math.abs(dot(sub(q, p), n)))) <= 10 * tol : true;
    }
    return { id: f.id, n, p, edges: es, vids, planar, loops: loops(es) };
  });
  return { V, E, faces, tol, vt, vtopo: new Map() };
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

/** The edge's chord leans at most SIDE_TILT from d (an arc or a tolerant rail of a curved side). */
function rail(e: Edge, V: V3[], d: V3, tol: number): boolean {
  const c = sub(V[last(e)], V[first(e)]);
  const L = norm(c);
  return L > tol && Math.abs(dot(c, d)) / L >= Math.cos(SIDE_TILT);
}

function level(e: Edge, V: V3[], d: V3, tol: number): boolean {
  const s = [...e.verts.map((v) => dot(V[v], d)), dot(e.mid, d)];
  return Math.max(...s) - Math.min(...s) <= 10 * tol;
}

function centroid(V: V3[]): V3 {
  const c: V3 = [0, 0, 0];
  for (const v of V) for (let k = 0; k < 3; k++) c[k] += v[k];
  return [c[0] / V.length, c[1] / V.length, c[2] / V.length];
}

interface Once {
  ok: boolean;
  reasons: string[];
  /** Bottom and top face ids (a sweep only). */
  bottom: number[];
  top: number[];
  /** Extent along d of the caps (raw vertices). */
  ext: number;
  /** The rails' cluster pairs (`pairKey`). */
  rails: Set<string>;
  /** A triangular side face's one cap chain: start / end cluster and length. */
  repair: [number, number, number] | null;
}

/** One evaluation of the sweep rule on the virtual topology T. */
function sweepOnce(pre: Prep, d: V3, T: VTopo): Once {
  const { V, faces, tol } = pre;
  const { vt, rep, ve } = T;
  const sinTilt = Math.sin(SIDE_TILT);
  const cosShear = Math.cos(MAX_SHEAR);
  const centre = centroid(V);
  const bottom: Face[] = [];
  const top: Face[] = [];
  const sides: Face[] = [];
  const reasons: string[] = [];
  const res: Once = { ok: false, reasons: [], bottom: [], top: [], ext: 0, rails: new Set(), repair: null };
  const fail = (r: string) => ({ ...res, reasons: [r] });
  for (const f of faces) {
    if (!T.faces.has(f.id)) continue; // collapsed by the virtual topology
    if (f.planar) {
      const c = Math.abs(dot(f.n, d));
      if (c <= sinTilt) sides.push(f);
      else if (c >= cosShear) (dot(sub(f.p, centre), d) < 0 ? bottom : top).push(f);
      else reasons.push("kink");
    } else {
      // A curved face is a side when every edge keeps one level or is a rail, one at least is a rail,
      // and its normal (when known) is within the side tilt of normal to d.
      const es = f.edges.filter((e) => T.chain.get(e.id)!.length);
      const lw = Math.max(tol, 0.1 * vt);
      const isRail = es.map((e) => along(e, V, d, tol) || rail(e, V, d, tol));
      const known = norm(f.n) > 0.5;
      if (es.every((e, i) => level(e, V, d, lw) || isRail[i]) && isRail.some(Boolean) && (!known || Math.abs(dot(f.n, d)) <= sinTilt)) sides.push(f);
      else reasons.push("curved end face");
    }
  }
  if (!bottom.length || !top.length) reasons.push("no end faces");
  if (reasons.length) return { ...res, reasons: uniqSorted(reasons) };
  let tmax = -Infinity;
  let bmin = Infinity;
  for (const f of top) for (const v of f.vids) tmax = Math.max(tmax, dot(V[v], d));
  for (const f of bottom) for (const v of f.vids) bmin = Math.min(bmin, dot(V[v], d));
  res.ext = tmax - bmin;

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
    const lps = T.faces.get(f.id)!;
    if (lps.length !== 1) return fail("non-quad side face");
    const loop = lps[0];
    const lab = loop.map(([x]) => (cb.has(x) ? "B" : ct.has(x) ? "T" : "R"));
    const n = lab.length;
    const startAt = (c: string) => {
      for (let i = 0; i < n; i++) if (lab[i] === c && lab[(i - 1 + n) % n] !== c) return i;
      return -1;
    };
    let i0 = startAt("B");
    if (i0 < 0) i0 = startAt("T"); // (no bottom edge: read from the top chain, so a triangular face can be repaired)
    const runs: [string, number[]][] = [];
    if (i0 >= 0)
      for (let k = 0; k < n; k++) {
        const i = (i0 + k) % n;
        const r = runs[runs.length - 1];
        if (r && r[0] === lab[i]) r[1].push(i);
        else runs.push([lab[i], [i]]);
      }
    if (runs.map((r) => r[0]).join() !== "B,R,T,R") {
      const caps = runs.filter((r) => r[0] !== "R");
      if (caps.length === 1 && runs.length <= 3) {
        // A triangular side face: its one cap chain may be collapsed.
        const ch = caps[0][1].map((i) => loop[i]);
        const [x0, d0] = ch[0];
        const [x1, d1] = ch[ch.length - 1];
        const s = d0 > 0 ? ve[x0][0] : ve[x0][1];
        const e = d1 > 0 ? ve[x1][1] : ve[x1][0];
        res.repair = [s, e, ch.reduce((a, [x]) => a + T.len[x], 0)];
      }
      return fail("non-quad side face");
    }
    for (const [x] of loop) if (cb.has(x) || ct.has(x)) covered.add(x);
    for (const r of [runs[1], runs[3]]) for (const i of r[1]) res.rails.add(pairKey(...ve[loop[i][0]]));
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
  return { ...res, ok: true, bottom: bottom.map((f) => f.id), top: top.map((f) => f.id) };
}

/** Whether the cell is a sweep along `d`, and the reasons when not: the rule on the virtual
 *  topology, repeated after the mesher's repairs when the cell carries `element_size`. */
export function sweepCheck(cell: CellTopology, dir: readonly number[], pre: Prep = prep(cell)): { ok: boolean; reasons: string[] } {
  const { V } = pre;
  const d = unit(dir);
  const forced: [number, number][] = (cell.forced ?? []).map((p) => [Number(p[0]), Number(p[1])]);
  const h = cell.element_size || 0;
  let out: Once | null = null;
  for (let round = 0; round < REPAIR_ROUNDS; round++) {
    const T = virtualTopology(pre, forced);
    const r = sweepOnce(pre, d, T);
    out = r;
    if (!h) break; // no mesh size: no repair rounds (the rule of spec v2)
    const ls = cell.layer_size || h;
    const nl = Math.max(Math.trunc(cell.min_layers || MIN_LAYERS), Math.ceil(r.ext / ls - 1e-9));
    const size = r.ext > 0 ? Math.min(h, (AR_INPLANE * r.ext) / nl) : h;
    const lead = T.members.map((m) => Math.min(...m));
    const proposed: [number, number][] = [];
    if (r.ok) {
      // 1. Short straight cap edges that are not rails.
      for (const fid of [...r.bottom, ...r.top])
        for (const loop of T.faces.get(fid)!)
          for (const [x] of loop) {
            const [a, b] = T.ve[x];
            if (T.straight.has(x) && T.len[x] < SHORT_EDGE_REL * size && !r.rails.has(pairKey(a, b))) proposed.push([lead[a], lead[b]]);
          }
    } else if (r.repair && r.repair[2] <= 2 * MAX_MOVE_REL * size) {
      // 2. The short cap chain of a triangular side face.
      proposed.push([lead[r.repair[0]], lead[r.repair[1]]]);
    }
    const done = new Set<string>();
    for (const [a, b] of forced) done.add(`${a},${b}`).add(`${b},${a}`);
    let add: [number, number][] = [];
    for (const [a, b] of proposed) {
      if (a === b || done.has(`${a},${b}`)) continue;
      done.add(`${a},${b}`);
      add.push([a, b]);
    }
    if (add.length) {
      // 3. Move limit: merge groups that would move a vertex more than MAX_MOVE_REL x h are withdrawn.
      const par = T.members.map((_, k) => k);
      const find = (k: number) => {
        while (par[k] !== k) {
          par[k] = par[par[k]];
          k = par[k];
        }
        return k;
      };
      for (const [a, b] of add) {
        const ra = find(T.cl[a]);
        const rb = find(T.cl[b]);
        if (ra !== rb) par[Math.max(ra, rb)] = Math.min(ra, rb);
      }
      const groups = new Map<number, number[]>();
      par.forEach((_, k) => {
        const g = find(k);
        const l = groups.get(g);
        if (l) l.push(k);
        else groups.set(g, [k]);
      });
      const over = new Set<number>();
      for (const [g, ks] of groups) {
        if (ks.length < 2) continue;
        const P = ks.flatMap((k) => T.members[k].map((i) => V[i]));
        const m = centroid(P);
        if (Math.max(...P.map((p) => norm(sub(p, m)))) > MAX_MOVE_REL * h) over.add(g);
      }
      add = add.filter(([a]) => !over.has(find(T.cl[a])));
    }
    if (!add.length) break;
    forced.push(...add);
  }
  return { ok: out!.ok, reasons: out!.reasons };
}

/** numpy's round: halves to even. */
function roundHalfEven(x: number): number {
  const r = Math.round(x);
  return Math.abs(x % 1) === 0.5 ? 2 * Math.round(x / 2) : r;
}

// --- Virtual topology (spec v3) ------------------------------------------------------------------

/** A virtual edge instance: [virtual edge index, direction ±1]. */
type VEdge = [number, number];
interface VTopo {
  vt: number;
  /** Cluster positions. */
  rep: V3[];
  /** Per vertex: its cluster. */
  cl: number[];
  /** Per cluster: its vertices, ascending. */
  members: number[][];
  /** Virtual edges as cluster pairs. */
  ve: [number, number][];
  /** The straight virtual edges. */
  straight: Set<number>;
  /** Per virtual edge: its length (a curved one through its mid point). */
  len: number[];
  /** Per non-collapsed face id: its loops. */
  faces: Map<number, VEdge[][]>;
  /** Per raw edge id: its virtual edges (empty: collapsed). */
  chain: Map<number, VEdge[]>;
  collapsed: number[];
}

function virtualTopology(pre: Prep, forced: readonly [number, number][] = []): VTopo {
  const ck = forced.join(";");
  const hit0 = pre.vtopo.get(ck);
  if (hit0) return hit0;
  const { V, E, faces, vt, tol } = pre;
  const n = V.length;
  const par = Array.from({ length: n }, (_, i) => i);
  const find = (a: number) => {
    while (par[a] !== a) {
      par[a] = par[par[a]];
      a = par[a];
    }
    return a;
  };
  const union = (i: number, j: number) => {
    const ra = find(i);
    const rb = find(j);
    if (ra !== rb) par[Math.max(ra, rb)] = Math.min(ra, rb);
  };
  for (let i = 0; i < n; i++) for (let j = i + 1; j < n; j++) if (norm(sub(V[i], V[j])) < vt) union(i, j);
  for (const [i, j] of forced) union(i, j);
  const roots = [...new Set(par.map((_, i) => find(i)))].sort((a, b) => a - b);
  const cix = new Map(roots.map((r, k) => [r, k]));
  const cl = par.map((_, i) => cix.get(find(i))!);
  const members: number[][] = roots.map(() => []);
  for (let i = 0; i < n; i++) members[cl[i]].push(i);
  const rep: V3[] = members.map((m) => centroid(m.map((i) => V[i])));
  const ve: [number, number][] = [];
  const skey = new Map<string, number>();
  const ckey = new Map<string, { mid: readonly number[]; hit: number }[]>();
  const cmid = new Map<number, readonly number[]>();
  const straightVe = (p: number, q: number): VEdge => {
    const key = pairKey(p, q);
    let x = skey.get(key);
    if (x === undefined) {
      skey.set(key, (x = ve.length));
      ve.push([Math.min(p, q), Math.max(p, q)]);
    }
    return [x, p < q ? 1 : -1];
  };
  // Per edge: the normals of the planar faces on it (two planes at an angle meet in a line).
  const pl = new Map<number, V3[]>();
  for (const f of faces)
    if (f.planar)
      for (const e of f.edges) {
        const l = pl.get(e.id);
        if (l) l.push(f.n);
        else pl.set(e.id, [f.n]);
      }
  const cosPar = Math.cos(ANGLE_TOL);
  const chain = new Map<number, VEdge[]>();
  for (const eid of [...E.keys()].sort((a, b) => a - b)) {
    const e = E.get(eid)!;
    const s = cl[first(e)];
    const t = cl[last(e)];
    const mid = e.mid;
    const a = V[first(e)];
    const b = V[last(e)];
    const ns = pl.get(eid) ?? [];
    const line =
      norm(sub(mid, [0.5 * (a[0] + b[0]), 0.5 * (a[1] + b[1]), 0.5 * (a[2] + b[2])])) <= LINE_REL * vt + tol ||
      (s !== t && ns.some((p, i) => ns.slice(i + 1).some((q) => Math.abs(dot(p, q)) < cosPar)));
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
    const key = pairKey(s, t);
    const list = ckey.get(key) ?? [];
    let hit = list.find((m) => norm(sub(m.mid, mid)) < 2 * vt)?.hit;
    if (hit === undefined) {
      hit = ve.length;
      ve.push([s, t]);
      list.push({ mid, hit });
      ckey.set(key, list);
      cmid.set(hit, mid);
    }
    chain.set(eid, [[hit, ve[hit][0] === s || s === t ? 1 : -1]]);
  }
  const straightSet = new Set(skey.values());
  const len = ve.map(([a, b], x) => {
    const m = cmid.get(x);
    return m ? norm(sub(rep[a], m)) + norm(sub(m, rep[b])) : norm(sub(rep[a], rep[b]));
  });
  const out = new Map<number, VEdge[][]>();
  const collapsed: number[] = [];
  for (const f of faces) {
    const cnt = new Map<number, number>();
    for (const e of f.edges) for (const [x] of chain.get(e.id) ?? []) cnt.set(x, (cnt.get(x) ?? 0) + 1);
    const keys = [...cnt.keys()].sort((a, b) => a - b);
    let es: number[];
    if (f.planar) es = keys.filter((x) => cnt.get(x)! % 2);
    else if (keys.length && keys.every((x) => cnt.get(x)! % 2 === 0 && straightSet.has(x))) es = []; // (a curved strip whose rims collapsed)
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
  const T: VTopo = { vt, rep, cl, members, ve, straight: straightSet, len, faces: out, chain, collapsed };
  pre.vtopo.set(ck, T);
  return T;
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

/** What `cellTopology` reads of a model: its entities, plus where they came from and the mesher's
 *  sizes (when the run published them). */
export type ClassifiedModel = Pick<TopoModel, "cells" | "faces" | "edges" | "vertices"> & Partial<Pick<TopoModel, "origin" | "classifyHints">>;

/** The classifier's input for one cell of a topology model (its faces, their edges and vertices),
 *  as the engine's `topology_cell`: faces and vertices in id order, the kernel's surface kind
 *  (a topology GLB's own), the normals at the faces' points and the mesher's sizes when known. */
export function cellTopology(model: ClassifiedModel, cellId: number, maps?: TopoMaps): CellTopology | null {
  const m = maps ?? topoMaps(model);
  const cell = m.cells.get(cellId);
  if (!cell) return null;
  // (the faces the cell draws, and those the face table gives it: a face without triangles, a micro face, draws nothing)
  const faceIds = [...new Set([...cell.faceRanges.map((r) => r.faceId), ...(m.cellFaces.get(cellId) ?? [])])].sort((a, b) => a - b);
  const faces = faceIds.map((id) => m.faces.get(id)).filter((f): f is NonNullable<typeof f> => !!f);
  const edgeIds = [...new Set(faces.flatMap((f) => f.edges))].sort((a, b) => a - b);
  const vertices: number[][] = [];
  const local = new Map<number, number>();
  const vids = [...new Set(edgeIds.flatMap((id) => m.edges.get(id)?.verts ?? []))].sort((a, b) => a - b);
  for (const vid of vids) {
    local.set(vid, vertices.length);
    vertices.push([...(m.verts.get(vid) ?? [0, 0, 0])]);
  }
  const at = (vid: number) => local.get(vid)!;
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
  // The kernel's surface kind is only known for a topology GLB's faces ("other": not said).
  const kinds = model.origin === "topo-glb";
  const hints = model.classifyHints ?? {};
  return {
    vertices,
    edges,
    faces: faces.map((f) => ({
      id: f.id,
      edges: [...f.edges],
      normal: f.normal ? [...f.normal] : null,
      point: [...f.point],
      ...(kinds && f.surface && f.surface !== "other" ? { surface: f.surface } : {}),
      ...(f.normalAtPoint ? { normal_at_point: [...f.normalAtPoint] } : {}),
    })),
    sweep_dir: Array.isArray(dir) && dir.length === 3 && dir.every((x) => typeof x === "number") ? (dir as number[]) : null,
    ...(hints.merge_tol ? { merge_tol: hints.merge_tol } : {}),
    // (the mesher's sizes enable the repair rounds; an edited cell gets them too)
    ...(hints.element_size ? { element_size: hints.element_size, layer_size: hints.layer_size ?? null, min_layers: hints.min_layers ?? null } : {}),
  };
}

/** The classifier's hints from a published run: the mesher's sizes (partition.json
 *  `options.mesh`), the virtual-topology merge distance (report.json `mesh_virtual_topology.tol`)
 *  and the faces' normals at their points (partition.json `topology.faces[]`, by face id). Runs
 *  without them keep the model as it is (the classifier's v2 behaviour). */
export function withClassifyHints<M extends TopoModel>(model: M, partition: unknown, report: unknown): M {
  const rec = (x: unknown): Record<string, unknown> | null => (x && typeof x === "object" && !Array.isArray(x) ? (x as Record<string, unknown>) : null);
  const pos = (x: unknown) => (typeof x === "number" && Number.isFinite(x) && x > 0 ? x : undefined);
  const p = rec(partition);
  const mesh = rec(rec(p?.options)?.mesh);
  const hints: ClassifyHints = {
    element_size: pos(mesh?.element_size),
    layer_size: pos(mesh?.layer_size),
    min_layers: pos(mesh?.min_layers),
    merge_tol: pos(rec(rec(report)?.mesh_virtual_topology)?.tol),
  };
  const nap = new Map<number, Vec3>();
  const tfaces = rec(p?.topology)?.faces;
  if (model.origin === "topo-glb" && Array.isArray(tfaces))
    for (const f of tfaces) {
      const v = rec(f)?.normal_at_point;
      if (Array.isArray(v) && v.length === 3 && v.every((x) => typeof x === "number")) nap.set(Number(rec(f)!.id), [v[0], v[1], v[2]]);
    }
  const given = Object.values(hints).some((x) => x !== undefined);
  if (!given && !nap.size) return model;
  return {
    ...model,
    ...(given ? { classifyHints: Object.fromEntries(Object.entries(hints).filter(([, x]) => x !== undefined)) as ClassifyHints } : {}),
    faces: nap.size ? model.faces.map((f) => (nap.has(f.id) && !f.normalAtPoint ? { ...f, normalAtPoint: nap.get(f.id)! } : f)) : model.faces,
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
  /** Per cell: the faces that name it. */
  readonly cellFaces: ReadonlyMap<number, readonly number[]>;
}

export function topoMaps(model: Pick<TopoModel, "cells" | "faces" | "edges" | "vertices">): TopoMaps {
  const cellFaces = new Map<number, number[]>();
  for (const f of model.faces)
    for (const c of f.cells) {
      const l = cellFaces.get(c);
      if (l) l.push(f.id);
      else cellFaces.set(c, [f.id]);
    }
  return {
    cells: new Map(model.cells.map((c) => [c.id, c])),
    faces: new Map(model.faces.map((f) => [f.id, f])),
    edges: new Map(model.edges.map((e) => [e.id, e])),
    verts: new Map(model.vertices.map((v) => [v.id, v.p])),
    cellFaces,
  };
}

/** Every cell's class. */
export function classifyCells(model: ClassifiedModel): Map<number, CellClass> {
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
