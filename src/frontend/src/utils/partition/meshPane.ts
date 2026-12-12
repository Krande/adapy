// What the "Hex mesh" pane draws from a run's volume mesh (`mesh.vol.bin`, meshVol.ts): per meshed
// cell, the skin of its elements (the element faces no other element of the same cell shares) as
// one body of shaded triangles, and the element edges on that skin as one merged set of line
// segments. Quadratic elements (hex20, wedge15, tet10) draw each edge through its mid-side node
// (two segments), and a curved quadratic face is shaded through its mid-side nodes too, so the
// lines lie on the shading. Plus the element counts per type for the pane's header. Pure.

import type { TopoIndex } from "@/topo/model";
import type { StudioBody } from "@/topo/studioGlb";
import { blockOf, CORNERS, MID_EDGES, type ElementType, type MeshBlock, type MeshVol } from "./meshVol";
import { meshNodeName } from "./studioPanes";
import { entityId } from "./reference";

type Family = "hex" | "wedge" | "pyramid" | "tet";
const familyOf = (t: ElementType): Family =>
  t.startsWith("hex") ? "hex" : t.startsWith("wedge") ? "wedge" : t.startsWith("pyramid") ? "pyramid" : "tet";
const NPE: Readonly<Record<ElementType, number>> = { hex8: 8, hex20: 20, wedge6: 6, wedge15: 15, pyramid5: 5, pyramid13: 13, tet4: 4, tet10: 10 };

/** Each family's faces by local corner, outward for a valid element (gmsh order). */
const FACES: Readonly<Record<Family, readonly (readonly number[])[]>> = {
  hex: [[0, 3, 2, 1], [4, 5, 6, 7], [0, 1, 5, 4], [1, 2, 6, 5], [2, 3, 7, 6], [3, 0, 4, 7]],
  wedge: [[0, 2, 1], [3, 4, 5], [0, 1, 4, 3], [1, 2, 5, 4], [2, 0, 3, 5]],
  pyramid: [[0, 3, 2, 1], [0, 1, 4], [1, 2, 4], [2, 3, 4], [3, 0, 4]],
  tet: [[0, 2, 1], [0, 1, 3], [1, 2, 3], [2, 0, 3]],
};

/** Precomputed O(1) lookup table for mid-side local node index by `(a << 3) | b` (corners 0..7). */
const MID_TABLE: Readonly<Record<ElementType, Int8Array | null>> = (() => {
  const types: ElementType[] = ["hex8", "hex20", "wedge6", "wedge15", "pyramid5", "pyramid13", "tet4", "tet10"];
  const out = {} as Record<ElementType, Int8Array | null>;
  for (const t of types) {
    if (NPE[t] === CORNERS[t]) {
      out[t] = null;
      continue;
    }
    const tbl = new Int8Array(64).fill(-1);
    const edges = MID_EDGES.gmsh[t] ?? [];
    const base = CORNERS[t];
    for (let k = 0; k < edges.length; k++) {
      const [x, y] = edges[k];
      tbl[(x << 3) | y] = base + k;
      tbl[(y << 3) | x] = base + k;
    }
    out[t] = tbl;
  }
  return out;
})();

/** The local node in the middle of the edge between local corners `a` and `b` (null on a linear
 *  element, or when a-b is not an edge). */
export function midNode(type: ElementType, a: number, b: number): number | null {
  const tbl = MID_TABLE[type];
  if (!tbl) return null;
  const v = tbl[(a << 3) | b];
  return v < 0 ? null : v;
}

/** Partition cell id -> topology cell id, from the topology cells' `attrs.partition_id` (what the
 *  loader matched by locator); null when every cell keeps its id. */
export function partitionIdMap(index: TopoIndex): [number, number][] | null {
  const out: [number, number][] = [];
  let moved = false;
  for (const c of index.model.cells) {
    const pid = c.attrs.partition_id;
    if (typeof pid !== "number") continue;
    out.push([pid, c.id]);
    if (pid !== c.id) moved = true;
  }
  return moved ? out : null;
}

/** Element counts per type, in the order the types first appear. */
export function meshTypeCounts(vol: MeshVol): [ElementType, number][] {
  const out = new Map<ElementType, number>();
  for (const b of vol.blocks) out.set(b.type, (out.get(b.type) ?? 0) + b.count);
  return [...out];
}

/** "45,988 hex20 · 13,176 wedge15" */
export function formatTypeCounts(counts: readonly [string, number][]): string {
  return counts.map(([t, n]) => `${n.toLocaleString("en-US")} ${t}`).join(" · ");
}

/** The cells the mesh has elements for. */
export function meshedCells(vol: MeshVol): Set<number> {
  return new Set(vol.blocks.filter((b) => b.count > 0).map((b) => b.cell));
}

export interface MeshPaneCell {
  readonly cell: number;
  /** Shaded skin, triangle soup (9 floats per triangle), model coordinates. */
  readonly positions: Float32Array;
  /** Global element index for each triangle in `positions` (`positions.length / 9` entries). */
  readonly triElements: Int32Array;
  /** Axis-aligned bounding box of `positions` (`[minX, minY, minZ, maxX, maxY, maxZ]`). */
  readonly bounds: readonly [number, number, number, number, number, number];
  /** Element edges on the skin, 6 floats per segment. */
  readonly edges: Float32Array;
  readonly elements: number;
  readonly types: readonly ElementType[];
}

export interface MeshElementHit {
  readonly element: number;
  readonly cell: number;
  readonly t: number;
  readonly point: readonly [number, number, number];
}

/** One skin face: the block, the element's local index and the face's local corners. */
interface SkinFace {
  readonly block: MeshBlock;
  readonly local: number;
  readonly face: readonly number[];
}

const MESH_PANE_CELLS_CACHE = new WeakMap<MeshVol, MeshPaneCell[]>();

/** Per meshed cell: its skin's triangles and the element edges on it, cached per `MeshVol`. */
export function cachedMeshPaneCells(vol: MeshVol): MeshPaneCell[] {
  let cells = MESH_PANE_CELLS_CACHE.get(vol);
  if (!cells) {
    cells = meshPaneCells(vol);
    MESH_PANE_CELLS_CACHE.set(vol, cells);
  }
  return cells;
}

/** Per meshed cell: its skin's triangles and the element edges on it. */
export function meshPaneCells(vol: MeshVol): MeshPaneCell[] {
  const byCell = new Map<number, MeshBlock[]>();
  for (const b of vol.blocks) if (b.count) (byCell.get(b.cell) ?? byCell.set(b.cell, []).get(b.cell)!).push(b);
  const out: MeshPaneCell[] = [];
  for (const [cell, blocks] of byCell) {
    const skin = cellSkin(blocks);
    const tris = skinTriangles(vol.nodes, skin);
    out.push({
      cell,
      positions: tris.positions,
      triElements: tris.triElements,
      bounds: tris.bounds,
      edges: skinEdges(vol.nodes, skin),
      elements: blocks.reduce((n, b) => n + b.count, 0),
      types: [...new Set(blocks.map((b) => b.type))],
    });
  }
  return out;
}

/** Canonical sorted BigInt key for a 3- or 4-corner face (zero array/string allocations). */
function canonicalFaceKey(conn: Uint32Array | Int32Array | readonly number[], base: number, face: readonly number[]): bigint {
  let a = conn[base + face[0]];
  let b = conn[base + face[1]];
  let c = conn[base + face[2]];
  if (face.length === 3) {
    if (a > b) { const t = a; a = b; b = t; }
    if (b > c) { const t = b; b = c; c = t; }
    if (a > b) { const t = a; a = b; b = t; }
    return (BigInt(a) << 64n) | (BigInt(b) << 32n) | BigInt(c);
  }
  let d = conn[base + face[3]];
  if (a > b) { const t = a; a = b; b = t; }
  if (c > d) { const t = c; c = d; d = t; }
  if (a > c) { const t = a; a = c; c = t; }
  if (b > d) { const t = b; b = d; d = t; }
  if (b > c) { const t = b; b = c; c = t; }
  return (1n << 128n) | (BigInt(a) << 96n) | (BigInt(b) << 64n) | (BigInt(c) << 32n) | BigInt(d);
}

function cellSkin(blocks: readonly MeshBlock[]): SkinFace[] {
  const seen = new Map<bigint, SkinFace | null>();
  for (const block of blocks) {
    const npe = NPE[block.type];
    const faces = FACES[familyOf(block.type)];
    const conn = block.conn;
    for (let i = 0; i < block.count; i++) {
      const base = i * npe;
      for (let fi = 0; fi < faces.length; fi++) {
        const face = faces[fi];
        const key = canonicalFaceKey(conn, base, face);
        const cur = seen.get(key);
        if (cur === undefined) seen.set(key, { block, local: i, face });
        else if (cur !== null) seen.set(key, null);
      }
    }
  }
  const out: SkinFace[] = [];
  for (const f of seen.values()) {
    if (f !== null) out.push(f);
  }
  return out;
}

/** The global node of local node `k` of a face's element. */
const nodeOf = (f: SkinFace, k: number) => f.block.conn[f.local * NPE[f.block.type] + k];

/** The face's boundary loop, global nodes: corner, mid, corner, mid... (corners only when linear). */
function boundary(f: SkinFace): number[] {
  const out: number[] = [];
  const n = f.face.length;
  const tbl = MID_TABLE[f.block.type];
  const base = f.local * NPE[f.block.type];
  const conn = f.block.conn;
  for (let j = 0; j < n; j++) {
    const a = f.face[j];
    const b = f.face[(j + 1) % n];
    out.push(conn[base + a]);
    if (tbl) {
      const m = tbl[(a << 3) | b];
      if (m >= 0) out.push(conn[base + m]);
    }
  }
  return out;
}

const EDGE_STRIDE = 67_108_864; // 2^26: fits two node IDs < 67M into an exact IEEE-754 integer

function skinEdges(nodes: Float64Array, skin: readonly SkinFace[]): Float32Array {
  const seen = new Set<number | bigint>();
  const seg: number[] = [];
  const put = (a: number, b: number) => {
    const oa = a * 3;
    const ob = b * 3;
    seg.push(nodes[oa], nodes[oa + 1], nodes[oa + 2], nodes[ob], nodes[ob + 1], nodes[ob + 2]);
  };
  for (let si = 0; si < skin.length; si++) {
    const f = skin[si];
    const n = f.face.length;
    const tbl = MID_TABLE[f.block.type];
    const base = f.local * NPE[f.block.type];
    const conn = f.block.conn;
    for (let j = 0; j < n; j++) {
      const a = f.face[j];
      const b = f.face[(j + 1) % n];
      const ga = conn[base + a];
      const gb = conn[base + b];
      const lo = ga < gb ? ga : gb;
      const hi = ga < gb ? gb : ga;
      const key: number | bigint = hi < EDGE_STRIDE ? lo * EDGE_STRIDE + hi : (BigInt(lo) << 32n) | BigInt(hi);
      if (seen.has(key)) continue;
      seen.add(key);
      const m = tbl ? tbl[(a << 3) | b] : -1;
      if (m < 0) put(ga, gb);
      else {
        const gm = conn[base + m];
        put(ga, gm);
        put(gm, gb);
      }
    }
  }
  return new Float32Array(seg);
}

/** Whether a quadratic face's mid-side nodes sit off the straight corner-to-corner chords. */
function curved(nodes: Float64Array, loop: readonly number[]): boolean {
  for (let j = 1; j < loop.length; j += 2) {
    const a = loop[j - 1];
    const m = loop[j];
    const b = loop[(j + 1) % loop.length];
    let d2 = 0;
    let l2 = 0;
    for (let k = 0; k < 3; k++) {
      const mid = (nodes[a * 3 + k] + nodes[b * 3 + k]) / 2;
      d2 += (nodes[m * 3 + k] - mid) ** 2;
      l2 += (nodes[b * 3 + k] - nodes[a * 3 + k]) ** 2;
    }
    if (d2 > 1e-6 * l2) return true;
  }
  return false;
}

function skinTriangles(nodes: Float64Array, skin: readonly SkinFace[]): {
  positions: Float32Array;
  triElements: Int32Array;
  bounds: [number, number, number, number, number, number];
} {
  const out: number[] = [];
  const triEl: number[] = [];
  const lo: [number, number, number] = [Infinity, Infinity, Infinity];
  const hi: [number, number, number] = [-Infinity, -Infinity, -Infinity];
  const tri = (el: number, a: number, b: number, c: number) => {
    const oa = a * 3, ob = b * 3, oc = c * 3;
    const ax = nodes[oa], ay = nodes[oa + 1], az = nodes[oa + 2];
    const bx = nodes[ob], by = nodes[ob + 1], bz = nodes[ob + 2];
    const cx = nodes[oc], cy = nodes[oc + 1], cz = nodes[oc + 2];
    out.push(ax, ay, az, bx, by, bz, cx, cy, cz);
    if (ax < lo[0]) lo[0] = ax; if (ax > hi[0]) hi[0] = ax;
    if (ay < lo[1]) lo[1] = ay; if (ay > hi[1]) hi[1] = ay;
    if (az < lo[2]) lo[2] = az; if (az > hi[2]) hi[2] = az;
    if (bx < lo[0]) lo[0] = bx; if (bx > hi[0]) hi[0] = bx;
    if (by < lo[1]) lo[1] = by; if (by > hi[1]) hi[1] = by;
    if (bz < lo[2]) lo[2] = bz; if (bz > hi[2]) hi[2] = bz;
    if (cx < lo[0]) lo[0] = cx; if (cx > hi[0]) hi[0] = cx;
    if (cy < lo[1]) lo[1] = cy; if (cy > hi[1]) hi[1] = cy;
    if (cz < lo[2]) lo[2] = cz; if (cz > hi[2]) hi[2] = cz;
    triEl.push(el);
  };
  for (const f of skin) {
    const el = f.block.first + f.local;
    const quadratic = midNode(f.block.type, f.face[0], f.face[1]) !== null;
    const loop = quadratic ? boundary(f) : f.face.map((k) => nodeOf(f, k));
    if (quadratic && curved(nodes, loop)) {
      // A corner triangle at each corner, then the polygon of the mid-side nodes as a fan.
      const n = loop.length;
      for (let j = 0; j < n; j += 2) tri(el, loop[(j - 1 + n) % n], loop[j], loop[j + 1]);
      for (let j = 3; j + 2 < n; j += 2) tri(el, loop[1], loop[j], loop[j + 2]);
    } else {
      const c = quadratic ? loop.filter((_, j) => j % 2 === 0) : loop;
      for (let k = 1; k + 1 < c.length; k++) tri(el, c[0], c[k], c[k + 1]);
    }
  }
  return {
    positions: new Float32Array(out),
    triElements: Int32Array.from(triEl),
    bounds: [lo[0], lo[1], lo[2], hi[0], hi[1], hi[2]],
  };
}

/** All surface triangles of a single global element (following quadratic mid-side nodes when curved). */
export function elementSurfaceTriangles(vol: MeshVol, element: number): Float32Array {
  const at = blockOf(vol, element);
  if (!at) return new Float32Array(0);
  const faces = FACES[familyOf(at.block.type)].map((face): SkinFace => ({ block: at.block, local: at.local, face }));
  return skinTriangles(vol.nodes, faces).positions;
}

/** All wireframe edges of a single global element (split through mid-side nodes for quadratic elements). */
export function elementWireframeEdges(vol: MeshVol, element: number): Float32Array {
  const at = blockOf(vol, element);
  if (!at) return new Float32Array(0);
  const faces = FACES[familyOf(at.block.type)].map((face): SkinFace => ({ block: at.block, local: at.local, face }));
  return skinEdges(vol.nodes, faces);
}

/** Ray-AABB slab intersection test; true when the forward ray (t > 0) intersects `box`. */
function rayHitsBox(o: readonly number[], d: readonly number[], box: readonly [number, number, number, number, number, number]): boolean {
  let tmin = -Infinity;
  let tmax = Infinity;
  for (let k = 0; k < 3; k++) {
    const dk = d[k];
    if (Math.abs(dk) < 1e-18) {
      if (o[k] < box[k] || o[k] > box[k + 3]) return false;
    } else {
      const inv = 1 / dk;
      let t1 = (box[k] - o[k]) * inv;
      let t2 = (box[k + 3] - o[k]) * inv;
      if (t1 > t2) {
        const tmp = t1;
        t1 = t2;
        t2 = tmp;
      }
      if (t1 > tmin) tmin = t1;
      if (t2 < tmax) tmax = t2;
      if (tmin > tmax) return false;
    }
  }
  return tmax > 1e-12;
}

/** Elements hit by a ray (model coordinates) across visible mesh cells, nearest first (unique per element). */
export function pickMeshElements(
  cells: readonly MeshPaneCell[],
  origin: readonly number[],
  dir: readonly number[],
  keepCell: (cell: number) => boolean = () => true,
  keepPoint: (point: readonly [number, number, number]) => boolean = () => true,
): MeshElementHit[] {
  const best = new Map<number, MeshElementHit>();
  const ox = origin[0], oy = origin[1], oz = origin[2];
  const dx = dir[0], dy = dir[1], dz = dir[2];
  for (const c of cells) {
    if (!c.positions.length || !keepCell(c.cell)) continue;
    if (!rayHitsBox(origin, dir, c.bounds)) continue;
    const p = c.positions;
    const els = c.triElements;
    const nTris = els.length;
    for (let ti = 0; ti < nTris; ti++) {
      const i = ti * 9;
      const ax = p[i], ay = p[i + 1], az = p[i + 2];
      const e1x = p[i + 3] - ax, e1y = p[i + 4] - ay, e1z = p[i + 5] - az;
      const e2x = p[i + 6] - ax, e2y = p[i + 7] - ay, e2z = p[i + 8] - az;
      const px = dy * e2z - dz * e2y;
      const py = dz * e2x - dx * e2z;
      const pz = dx * e2y - dy * e2x;
      const det = e1x * px + e1y * py + e1z * pz;
      if (det > -1e-12 && det < 1e-12) continue;
      const inv = 1 / det;
      const tx = ox - ax, ty = oy - ay, tz = oz - az;
      const u = (tx * px + ty * py + tz * pz) * inv;
      if (u < -1e-6 || u > 1 + 1e-6) continue;
      const qx = ty * e1z - tz * e1y;
      const qy = tz * e1x - tx * e1z;
      const qz = tx * e1y - ty * e1x;
      const v = (dx * qx + dy * qy + dz * qz) * inv;
      if (v < -1e-6 || u + v > 1 + 1e-6) continue;
      const t = (e2x * qx + e2y * qy + e2z * qz) * inv;
      if (t <= 1e-12) continue;
      const el = els[ti];
      const prev = best.get(el);
      if (prev && t >= prev.t) continue;
      const point: [number, number, number] = [ox + dx * t, oy + dy * t, oz + dz * t];
      if (!keepPoint(point)) continue;
      best.set(el, { element: el, cell: c.cell, t, point });
    }
  }
  return [...best.values()].sort((a, b) => a.t - b.t);
}

/** The mesh pane's bodies: one per meshed cell, `mesh:<cell id>`, in a neutral grey. */
export function meshPaneBodies(cells: readonly MeshPaneCell[]): StudioBody[] {
  return cells.map((c) => ({
    name: meshNodeName(c.cell),
    positions: c.positions,
    color: [0.72, 0.74, 0.77] as const,
    metadata: { type: "Mesh block", id: entityId({ kind: "solid", id: c.cell }), elements: c.elements, element_types: c.types.join(", "), source: "mesh.vol.bin" },
  }));
}

/** The element edges of the cells in `keep` (all when null), merged into one buffer. */
export function mergedEdges(cells: readonly MeshPaneCell[], keep: (cell: number) => boolean): Float32Array {
  let n = 0;
  for (const c of cells) if (keep(c.cell)) n += c.edges.length;
  const out = new Float32Array(n);
  let at = 0;
  for (const c of cells) {
    if (!keep(c.cell)) continue;
    out.set(c.edges, at);
    at += c.edges.length;
  }
  return out;
}
