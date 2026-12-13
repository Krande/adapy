// Geometry-to-mesh and direct-mesh target resolution for FEA Setup.
//
// Builds a lightweight spatial index over a `MeshVol`'s outer skin (nodes, element faces, element
// centroids) and resolves ANY `FeaTarget` -- whether picked directly on the mesh (nodes, elements,
// element faces) or on the partitioned/adjusted B-rep geometry (cells, faces, edges, vertices) --
// into exact mesh node IDs, element IDs, skin element faces, centroid, average normal, and surface
// area. Pure TypeScript (no DOM, no three.js).

import type { TopoEdge, TopoIndex } from "@/topo/model";
import type { Vec3 } from "@/topo/ref";
import type { InputTopo } from "@/utils/partition/inputTopo";
import { blockOf, CORNERS, MID_EDGES, NODES_PER_ELEMENT, type ElementType, type MeshBlock, type MeshVol } from "@/utils/partition/meshVol";
import type { CouplingMaster, FeaTarget, MeshFaceRef } from "./types";

type Family = "hex" | "wedge" | "pyramid" | "tet";
const familyOf = (t: ElementType): Family =>
  t.startsWith("hex") ? "hex" : t.startsWith("wedge") ? "wedge" : t.startsWith("pyramid") ? "pyramid" : "tet";

/** Outward face local corner indices (gmsh order) -- 1-to-1 with Abaqus S1..S6. */
export const ELEMENT_LOCAL_FACES: Readonly<Record<Family, readonly (readonly number[])[]>> = {
  hex: [
    [0, 3, 2, 1],
    [4, 5, 6, 7],
    [0, 1, 5, 4],
    [1, 2, 6, 5],
    [2, 3, 7, 6],
    [3, 0, 4, 7],
  ],
  wedge: [
    [0, 2, 1],
    [3, 4, 5],
    [0, 1, 4, 3],
    [1, 2, 5, 4],
    [2, 0, 3, 5],
  ],
  pyramid: [
    [0, 3, 2, 1],
    [0, 1, 4],
    [1, 2, 4],
    [2, 3, 4],
    [3, 0, 4],
  ],
  tet: [
    [0, 2, 1],
    [0, 1, 3],
    [1, 2, 3],
    [2, 0, 3],
  ],
};

const MID_LOCAL_TABLE: Readonly<Record<ElementType, Int8Array | null>> = (() => {
  const types: ElementType[] = ["hex8", "hex20", "wedge6", "wedge15", "pyramid5", "pyramid13", "tet4", "tet10"];
  const out = {} as Record<ElementType, Int8Array | null>;
  for (const t of types) {
    if (NODES_PER_ELEMENT[t] === CORNERS[t]) {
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

function midLocalNode(type: ElementType, a: number, b: number): number | null {
  const tbl = MID_LOCAL_TABLE[type];
  if (!tbl) return null;
  const v = tbl[(a << 3) | b];
  return v < 0 ? null : v;
}

/** One exterior (boundary) element face of the whole volume mesh. */
export interface IndexedSkinFace {
  readonly index: number;
  readonly element: number;
  readonly localFace: number;
  readonly cell: number;
  readonly type: ElementType;
  /** Global node IDs (corners first, then mid-side nodes if quadratic). */
  readonly nodes: readonly number[];
  /** Corner global node IDs in outward CCW order. */
  readonly corners: readonly number[];
  readonly centroid: Vec3;
  readonly normal: Vec3;
  readonly area: number;
}

/** Precomputed outer-skin index for fast picking, target resolution and solver export. */
export interface MeshSurfaceIndex {
  readonly vol: MeshVol;
  readonly nodeCount: number;
  /** Exterior boundary faces of the entire mesh (shared internal faces cancelled). */
  readonly skinFaces: readonly IndexedSkinFace[];
  /** Lookup `"element:localFace"` -> index into `skinFaces`. */
  readonly faceLookup: ReadonlyMap<string, number>;
  /** All unique global node IDs lying on the outer skin. */
  readonly skinNodeIds: Int32Array;
  /** Flat triangles for raycasting the outer skin (`skinFaces` triangulated; 9 floats/tri). */
  readonly triPositions: Float32Array;
  /** Index into `skinFaces` for each triangle in `triPositions`. */
  readonly triFaceIndex: Int32Array;
  /** Global bounding box `[minX, minY, minZ, maxX, maxY, maxZ]`. */
  readonly bounds: readonly [number, number, number, number, number, number];
  /** Characteristic edge size estimated from skin face areas. */
  readonly charSize: number;
  /** Partition cell ID -> blocks belonging to that cell. */
  readonly cellBlocks: ReadonlyMap<number, readonly MeshBlock[]>;
  /** Spatial hash over `skinFaces` centroids for fast geometric queries. */
  readonly faceGrid: SpatialGrid;
  /** Spatial hash over `skinNodeIds` for fast edge/vertex resolution. */
  readonly nodeGrid: SpatialGrid;
}

type GridKey = number | bigint;

interface SpatialGrid {
  readonly cellSize: number;
  readonly buckets: ReadonlyMap<GridKey, number[]>;
}

const GRID_BIAS = 65_536;
const GRID_SPAN = 131_072; // 2^17 -> 3 axes = 51 bits <= MAX_SAFE_INTEGER

function gridKey(ix: number, iy: number, iz: number): GridKey {
  if (
    ix >= -GRID_BIAS && ix < GRID_BIAS &&
    iy >= -GRID_BIAS && iy < GRID_BIAS &&
    iz >= -GRID_BIAS && iz < GRID_BIAS
  ) {
    return ((ix + GRID_BIAS) * GRID_SPAN + (iy + GRID_BIAS)) * GRID_SPAN + (iz + GRID_BIAS);
  }
  return (BigInt(ix + 0x80000000) << 64n) | (BigInt(iy + 0x80000000) << 32n) | BigInt(iz + 0x80000000);
}

function buildSpatialGridFromFaces(faces: readonly IndexedSkinFace[], cellSize: number): SpatialGrid {
  const buckets = new Map<GridKey, number[]>();
  const step = Math.max(cellSize, 1e-6);
  const inv = 1 / step;
  for (let i = 0; i < faces.length; i++) {
    const c = faces[i].centroid;
    const k = gridKey(Math.floor(c[0] * inv), Math.floor(c[1] * inv), Math.floor(c[2] * inv));
    let arr = buckets.get(k);
    if (!arr) {
      arr = [];
      buckets.set(k, arr);
    }
    arr.push(i);
  }
  return { cellSize: step, buckets };
}

function buildSpatialGridFromNodes(skinNodeIds: Int32Array, nodes: Float64Array, cellSize: number): SpatialGrid {
  const buckets = new Map<GridKey, number[]>();
  const step = Math.max(cellSize, 1e-6);
  const inv = 1 / step;
  for (let i = 0; i < skinNodeIds.length; i++) {
    const o = skinNodeIds[i] * 3;
    const k = gridKey(Math.floor(nodes[o] * inv), Math.floor(nodes[o + 1] * inv), Math.floor(nodes[o + 2] * inv));
    let arr = buckets.get(k);
    if (!arr) {
      arr = [];
      buckets.set(k, arr);
    }
    arr.push(i);
  }
  return { cellSize: step, buckets };
}

/** Canonical sorted BigInt key for a 3- or 4-corner face (zero array/string allocations). */
function canonicalFaceKey(conn: Uint32Array | Int32Array | readonly number[], base: number, fc: readonly number[]): bigint {
  let a = conn[base + fc[0]];
  let b = conn[base + fc[1]];
  let c = conn[base + fc[2]];
  if (fc.length === 3) {
    if (a > b) { const t = a; a = b; b = t; }
    if (b > c) { const t = b; b = c; c = t; }
    if (a > b) { const t = a; a = b; b = t; }
    return (BigInt(a) << 64n) | (BigInt(b) << 32n) | BigInt(c);
  }
  let d = conn[base + fc[3]];
  if (a > b) { const t = a; a = b; b = t; }
  if (c > d) { const t = c; c = d; d = t; }
  if (a > c) { const t = a; a = c; c = t; }
  if (b > d) { const t = b; b = d; d = t; }
  if (b > c) { const t = b; b = c; c = t; }
  return (1n << 128n) | (BigInt(a) << 96n) | (BigInt(b) << 64n) | (BigInt(c) << 32n) | BigInt(d);
}

function querySpatialGrid(grid: SpatialGrid, lo: Vec3, hi: Vec3, pad: number): number[] {
  const inv = 1 / grid.cellSize;
  const x0 = Math.floor((lo[0] - pad) * inv);
  const y0 = Math.floor((lo[1] - pad) * inv);
  const z0 = Math.floor((lo[2] - pad) * inv);
  const x1 = Math.floor((hi[0] + pad) * inv);
  const y1 = Math.floor((hi[1] + pad) * inv);
  const z1 = Math.floor((hi[2] + pad) * inv);
  const out: number[] = [];
  for (let ix = x0; ix <= x1; ix++) {
    for (let iy = y0; iy <= y1; iy++) {
      for (let iz = z0; iz <= z1; iz++) {
        const b = grid.buckets.get(gridKey(ix, iy, iz));
        if (b) for (let k = 0; k < b.length; k++) out.push(b[k]);
      }
    }
  }
  return out;
}

const faceKey = (el: number, lf: number) => `${el}:${lf}`;

function polygonGeom(nodes: Float64Array, corners: readonly number[]): { centroid: Vec3; normal: Vec3; area: number } {
  const n = corners.length;
  let cx = 0;
  let cy = 0;
  let cz = 0;
  for (let i = 0; i < n; i++) {
    const o = corners[i] * 3;
    cx += nodes[o];
    cy += nodes[o + 1];
    cz += nodes[o + 2];
  }
  cx /= n;
  cy /= n;
  cz /= n;
  let nx = 0;
  let ny = 0;
  let nz = 0;
  const o0 = corners[0] * 3;
  const x0 = nodes[o0];
  const y0 = nodes[o0 + 1];
  const z0 = nodes[o0 + 2];
  for (let i = 1; i + 1 < n; i++) {
    const oa = corners[i] * 3;
    const ob = corners[i + 1] * 3;
    const ax = nodes[oa] - x0;
    const ay = nodes[oa + 1] - y0;
    const az = nodes[oa + 2] - z0;
    const bx = nodes[ob] - x0;
    const by = nodes[ob + 1] - y0;
    const bz = nodes[ob + 2] - z0;
    nx += ay * bz - az * by;
    ny += az * bx - ax * bz;
    nz += ax * by - ay * bx;
  }
  const len = Math.hypot(nx, ny, nz);
  const area = 0.5 * len;
  const normal: Vec3 = len > 1e-18 ? [nx / len, ny / len, nz / len] : [0, 0, 1];
  return { centroid: [cx, cy, cz], normal, area };
}

/** Build the exterior skin index for `vol`. Cached per `MeshVol` via WeakMap. */
const INDEX_CACHE = new WeakMap<MeshVol, MeshSurfaceIndex>();

export function buildMeshSurfaceIndex(vol: MeshVol): MeshSurfaceIndex {
  const cached = INDEX_CACHE.get(vol);
  if (cached) return cached;

  const nodes = vol.nodes;
  const nodeCount = nodes.length / 3;
  const cellBlocks = new Map<number, MeshBlock[]>();

  // Global skin: cancel any face shared by two elements across the entire mesh (numeric BigInt keys).
  interface RawFace {
    block: MeshBlock;
    local: number;
    localFace: number;
    faceCorners: readonly number[];
  }
  const seen = new Map<bigint, RawFace | null>();
  for (const block of vol.blocks) {
    if (!block.count) continue;
    let list = cellBlocks.get(block.cell);
    if (!list) {
      list = [];
      cellBlocks.set(block.cell, list);
    }
    list.push(block);
    const npe = NODES_PER_ELEMENT[block.type];
    const faces = ELEMENT_LOCAL_FACES[familyOf(block.type)];
    const conn = block.conn;
    for (let i = 0; i < block.count; i++) {
      const base = i * npe;
      for (let lf = 0; lf < faces.length; lf++) {
        const fc = faces[lf];
        const key = canonicalFaceKey(conn, base, fc);
        const cur = seen.get(key);
        if (cur === undefined) seen.set(key, { block, local: i, localFace: lf, faceCorners: fc });
        else if (cur !== null) seen.set(key, null);
      }
    }
  }

  const skinFaces: IndexedSkinFace[] = [];
  const faceLookup = new Map<string, number>();
  const skinNodeSet = new Set<number>();
  const triPos: number[] = [];
  const triFaceIdx: number[] = [];
  let areaSum = 0;

  for (const rf of seen.values()) {
    if (!rf) continue;
    const { block, local, localFace, faceCorners } = rf;
    const npe = NODES_PER_ELEMENT[block.type];
    const base = local * npe;
    const corners = faceCorners.map((k) => block.conn[base + k]);
    const faceNodes = [...corners];
    for (let j = 0; j < faceCorners.length; j++) {
      const a = faceCorners[j];
      const b = faceCorners[(j + 1) % faceCorners.length];
      const m = midLocalNode(block.type, a, b);
      if (m !== null) faceNodes.push(block.conn[base + m]);
    }
    for (const nid of faceNodes) skinNodeSet.add(nid);

    const { centroid, normal, area } = polygonGeom(nodes, corners);
    areaSum += area;
    const element = block.first + local;
    const idx = skinFaces.length;
    skinFaces.push({
      index: idx,
      element,
      localFace,
      cell: block.cell,
      type: block.type,
      nodes: faceNodes,
      corners,
      centroid,
      normal,
      area,
    });
    faceLookup.set(faceKey(element, localFace), idx);

    for (let k = 1; k + 1 < corners.length; k++) {
      const a = corners[0] * 3;
      const b = corners[k] * 3;
      const c = corners[k + 1] * 3;
      triPos.push(nodes[a], nodes[a + 1], nodes[a + 2], nodes[b], nodes[b + 1], nodes[b + 2], nodes[c], nodes[c + 1], nodes[c + 2]);
      triFaceIdx.push(idx);
    }
  }

  let loX = Infinity,
    loY = Infinity,
    loZ = Infinity,
    hiX = -Infinity,
    hiY = -Infinity,
    hiZ = -Infinity;
  for (let i = 0; i < nodeCount; i++) {
    const x = nodes[i * 3];
    const y = nodes[i * 3 + 1];
    const z = nodes[i * 3 + 2];
    if (x < loX) loX = x;
    if (y < loY) loY = y;
    if (z < loZ) loZ = z;
    if (x > hiX) hiX = x;
    if (y > hiY) hiY = y;
    if (z > hiZ) hiZ = z;
  }
  const bounds: [number, number, number, number, number, number] =
    nodeCount > 0 ? [loX, loY, loZ, hiX, hiY, hiZ] : [0, 0, 0, 0, 0, 0];

  const charSize = skinFaces.length > 0 ? Math.sqrt(areaSum / skinFaces.length) : 0.02;
  const gridStep = Math.max(charSize * 2.5, 0.02);
  const skinNodeIds = Int32Array.from(skinNodeSet);
  const faceGrid = buildSpatialGridFromFaces(skinFaces, gridStep);
  const nodeGrid = buildSpatialGridFromNodes(skinNodeIds, nodes, gridStep);

  const built: MeshSurfaceIndex = {
    vol,
    nodeCount,
    skinFaces,
    faceLookup,
    skinNodeIds,
    triPositions: Float32Array.from(triPos),
    triFaceIndex: Int32Array.from(triFaceIdx),
    bounds,
    charSize,
    cellBlocks,
    faceGrid,
    nodeGrid,
  };
  INDEX_CACHE.set(vol, built);
  return built;
}

// --- Geometry distance helpers --------------------------------------------------------------------

function pointToTriangleDistSq(p: Vec3, ax: number, ay: number, az: number, bx: number, by: number, bz: number, cx: number, cy: number, cz: number): number {
  const abx = bx - ax, aby = by - ay, abz = bz - az;
  const acx = cx - ax, acy = cy - ay, acz = cz - az;
  const apx = p[0] - ax, apy = p[1] - ay, apz = p[2] - az;
  const d1 = abx * apx + aby * apy + abz * apz;
  const d2 = acx * apx + acy * apy + acz * apz;
  if (d1 <= 0 && d2 <= 0) return apx * apx + apy * apy + apz * apz;

  const bpx = p[0] - bx, bpy = p[1] - by, bpz = p[2] - bz;
  const d3 = abx * bpx + aby * bpy + abz * bpz;
  const d4 = acx * bpx + acy * bpy + acz * bpz;
  if (d3 >= 0 && d4 <= d3) return bpx * bpx + bpy * bpy + bpz * bpz;

  const vc = d1 * d4 - d3 * d2;
  if (vc <= 0 && d1 >= 0 && d3 <= 0) {
    const v = d1 / (d1 - d3);
    const dx = p[0] - (ax + v * abx);
    const dy = p[1] - (ay + v * aby);
    const dz = p[2] - (az + v * abz);
    return dx * dx + dy * dy + dz * dz;
  }

  const cpx = p[0] - cx, cpy = p[1] - cy, cpz = p[2] - cz;
  const d5 = abx * cpx + aby * cpy + abz * cpz;
  const d6 = acx * cpx + acy * cpy + acz * cpz;
  if (d6 >= 0 && d5 <= d6) return cpx * cpx + cpy * cpy + cpz * cpz;

  const vb = d5 * d2 - d1 * d6;
  if (vb <= 0 && d2 >= 0 && d6 <= 0) {
    const w = d2 / (d2 - d6);
    const dx = p[0] - (ax + w * acx);
    const dy = p[1] - (ay + w * acy);
    const dz = p[2] - (az + w * acz);
    return dx * dx + dy * dy + dz * dz;
  }

  const va = d3 * d6 - d5 * d4;
  if (va <= 0 && d4 - d3 >= 0 && d5 - d6 >= 0) {
    const w = (d4 - d3) / (d4 - d3 + (d5 - d6));
    const dx = p[0] - (bx + w * (cx - bx));
    const dy = p[1] - (by + w * (cy - by));
    const dz = p[2] - (bz + w * (cz - bz));
    return dx * dx + dy * dy + dz * dz;
  }

  const denom = 1 / (va + vb + vc);
  const v = vb * denom;
  const w = vc * denom;
  const dx = p[0] - (ax + abx * v + acx * w);
  const dy = p[1] - (ay + aby * v + acy * w);
  const dz = p[2] - (az + abz * v + acz * w);
  return dx * dx + dy * dy + dz * dz;
}

function pointToSegmentDistSq(p: Vec3, ax: number, ay: number, az: number, bx: number, by: number, bz: number): number {
  const abx = bx - ax, aby = by - ay, abz = bz - az;
  const apx = p[0] - ax, apy = p[1] - ay, apz = p[2] - az;
  const l2 = abx * abx + aby * aby + abz * abz;
  const t = l2 > 1e-24 ? Math.max(0, Math.min(1, (apx * abx + apy * aby + apz * abz) / l2)) : 0;
  const dx = p[0] - (ax + t * abx);
  const dy = p[1] - (ay + t * aby);
  const dz = p[2] - (az + t * abz);
  return dx * dx + dy * dy + dz * dz;
}

function faceTriangles(topo: TopoIndex, faceId: number): Float32Array {
  const first = topo.faceRanges(faceId)[0];
  if (!first) return new Float32Array(0);
  const cell = topo.cell(first.cell);
  if (!cell) return new Float32Array(0);
  return cell.positions.subarray(first.range.start * 9, (first.range.start + first.range.count) * 9);
}

function faceBounds(tris: Float32Array): { lo: Vec3; hi: Vec3 } {
  let x0 = Infinity, y0 = Infinity, z0 = Infinity;
  let x1 = -Infinity, y1 = -Infinity, z1 = -Infinity;
  for (let i = 0; i < tris.length; i += 3) {
    const x = tris[i], y = tris[i + 1], z = tris[i + 2];
    if (x < x0) x0 = x;
    if (y < y0) y0 = y;
    if (z < z0) z0 = z;
    if (x > x1) x1 = x;
    if (y > y1) y1 = y;
    if (z > z1) z1 = z;
  }
  return { lo: [x0, y0, z0], hi: [x1, y1, z1] };
}

function edgeBounds(edge: TopoEdge): { lo: Vec3; hi: Vec3 } {
  let x0 = Infinity, y0 = Infinity, z0 = Infinity;
  let x1 = -Infinity, y1 = -Infinity, z1 = -Infinity;
  const p = edge.polyline;
  for (let i = 0; i < p.length; i += 3) {
    const x = p[i], y = p[i + 1], z = p[i + 2];
    if (x < x0) x0 = x;
    if (y < y0) y0 = y;
    if (z < z0) z0 = z;
    if (x > x1) x1 = x;
    if (y > y1) y1 = y;
    if (z > z1) z1 = z;
  }
  return { lo: [x0, y0, z0], hi: [x1, y1, z1] };
}

function minDistSqToTopoFace(p: Vec3, tris: Float32Array, fallbackNormal: Vec3): { distSq: number; triNormal: Vec3 } {
  let best = Infinity;
  let bestN: Vec3 = fallbackNormal;
  for (let i = 0; i < tris.length; i += 9) {
    const ax = tris[i], ay = tris[i + 1], az = tris[i + 2];
    const bx = tris[i + 3], by = tris[i + 4], bz = tris[i + 5];
    const cx = tris[i + 6], cy = tris[i + 7], cz = tris[i + 8];
    const d2 = pointToTriangleDistSq(p, ax, ay, az, bx, by, bz, cx, cy, cz);
    if (d2 < best) {
      best = d2;
      const ex = bx - ax, ey = by - ay, ez = bz - az;
      const fx = cx - ax, fy = cy - ay, fz = cz - az;
      const nx = ey * fz - ez * fy;
      const ny = ez * fx - ex * fz;
      const nz = ex * fy - ey * fx;
      const l = Math.hypot(nx, ny, nz);
      if (l > 1e-18) bestN = [nx / l, ny / l, nz / l];
    }
  }
  return { distSq: best, triNormal: bestN };
}

function minDistSqToTopoEdge(p: Vec3, edge: TopoEdge): number {
  const pts = edge.polyline;
  let best = Infinity;
  for (let i = 0; i + 5 < pts.length; i += 3) {
    const d2 = pointToSegmentDistSq(p, pts[i], pts[i + 1], pts[i + 2], pts[i + 3], pts[i + 4], pts[i + 5]);
    if (d2 < best) best = d2;
  }
  return best;
}

// --- Public target resolution ---------------------------------------------------------------------

export interface ResolvedTarget {
  /** Unique 0-based global mesh node indices. */
  readonly nodeIds: readonly number[];
  /** Unique 0-based global mesh element indices (for element/cell targets). */
  readonly elementIds: readonly number[];
  /** Unique skin element faces (for surface targets). */
  readonly faces: readonly IndexedSkinFace[];
  /** Node positions `[x, y, z]` corresponding to `nodeIds`. */
  readonly nodePositions: readonly Vec3[];
  /** Centroid of resolved nodes/faces (or geometry locator fallback when unmeshed). */
  readonly centroid: Vec3 | null;
  /** Area-weighted average outward normal for surface targets. */
  readonly normal: Vec3 | null;
  /** Total area of resolved surface faces (m^2). */
  readonly area: number;
  /** Non-empty warning if resolution found no mesh entities. */
  readonly warning?: string;
}

export interface ResolveContext {
  readonly mesh: MeshSurfaceIndex | null;
  readonly partitionTopo: TopoIndex | null;
  readonly adjustedTopo: InputTopo | null;
}

function topoForSource(source: "partition" | "adjusted", ctx: ResolveContext): TopoIndex | null {
  return source === "partition" ? ctx.partitionTopo : ctx.adjustedTopo?.index ?? null;
}

function nearestMeshNode(mesh: MeshSurfaceIndex, p: Vec3, maxDist: number): number | null {
  const cand = querySpatialGrid(mesh.nodeGrid, p, p, maxDist);
  const nodes = mesh.vol.nodes;
  let bestId = -1;
  let bestD2 = maxDist * maxDist;
  for (const idx of cand) {
    const nid = mesh.skinNodeIds[idx];
    const o = nid * 3;
    const dx = nodes[o] - p[0], dy = nodes[o + 1] - p[1], dz = nodes[o + 2] - p[2];
    const d2 = dx * dx + dy * dy + dz * dz;
    if (d2 < bestD2) {
      bestD2 = d2;
      bestId = nid;
    }
  }
  if (bestId >= 0) return bestId;
  // Fallback scan over all skin nodes so a vertex always finds its closest node.
  bestD2 = Infinity;
  for (let i = 0; i < mesh.skinNodeIds.length; i++) {
    const nid = mesh.skinNodeIds[i];
    const o = nid * 3;
    const dx = nodes[o] - p[0], dy = nodes[o + 1] - p[1], dz = nodes[o + 2] - p[2];
    const d2 = dx * dx + dy * dy + dz * dz;
    if (d2 < bestD2) {
      bestD2 = d2;
      bestId = nid;
    }
  }
  return bestId >= 0 ? bestId : null;
}

function summariseNodes(vol: MeshVol, nodeIds: number[]): { positions: Vec3[]; centroid: Vec3 | null } {
  const positions: Vec3[] = [];
  let cx = 0, cy = 0, cz = 0;
  for (const nid of nodeIds) {
    const o = nid * 3;
    const p: Vec3 = [vol.nodes[o], vol.nodes[o + 1], vol.nodes[o + 2]];
    positions.push(p);
    cx += p[0];
    cy += p[1];
    cz += p[2];
  }
  const centroid: Vec3 | null = nodeIds.length ? [cx / nodeIds.length, cy / nodeIds.length, cz / nodeIds.length] : null;
  return { positions, centroid };
}

function summariseFaces(faces: readonly IndexedSkinFace[]): { centroid: Vec3 | null; normal: Vec3 | null; area: number } {
  let area = 0;
  let cx = 0, cy = 0, cz = 0;
  let nx = 0, ny = 0, nz = 0;
  for (const f of faces) {
    const w = Math.max(f.area, 1e-12);
    area += f.area;
    cx += f.centroid[0] * w;
    cy += f.centroid[1] * w;
    cz += f.centroid[2] * w;
    nx += f.normal[0] * w;
    ny += f.normal[1] * w;
    nz += f.normal[2] * w;
  }
  if (!faces.length) return { centroid: null, normal: null, area: 0 };
  const wSum = Math.max(area, faces.length * 1e-12);
  const nLen = Math.hypot(nx, ny, nz);
  return {
    centroid: [cx / wSum, cy / wSum, cz / wSum],
    normal: nLen > 1e-12 ? [nx / nLen, ny / nLen, nz / nLen] : [0, 0, 1],
    area,
  };
}

const RESOLVE_TARGET_CACHE = new WeakMap<ResolveContext, WeakMap<FeaTarget, ResolvedTarget>>();

/** Resolve any `FeaTarget` to exact mesh nodes, elements, and skin faces (memoised per `(ctx, target)`). */
export function resolveFeaTarget(target: FeaTarget, ctx: ResolveContext): ResolvedTarget {
  let byTarget = RESOLVE_TARGET_CACHE.get(ctx);
  if (byTarget) {
    const hit = byTarget.get(target);
    if (hit) return hit;
  } else {
    byTarget = new WeakMap<FeaTarget, ResolvedTarget>();
    RESOLVE_TARGET_CACHE.set(ctx, byTarget);
  }
  const resolved = resolveFeaTargetUncached(target, ctx);
  byTarget.set(target, resolved);
  return resolved;
}

function resolveFeaTargetUncached(target: FeaTarget, ctx: ResolveContext): ResolvedTarget {
  const mesh = ctx.mesh;
  if (!mesh) {
    // Geometry-only preview fallback when no volume mesh is loaded.
    const locs = "locators" in target ? target.locators : [];
    let centroid: Vec3 | null = null;
    if (locs.length) {
      let x = 0, y = 0, z = 0;
      for (const l of locs) {
        x += l.point[0];
        y += l.point[1];
        z += l.point[2];
      }
      centroid = [x / locs.length, y / locs.length, z / locs.length];
    }
    return { nodeIds: [], elementIds: [], faces: [], nodePositions: [], centroid, normal: locs[0]?.normal ?? null, area: 0, warning: "No volume mesh loaded" };
  }

  const vol = mesh.vol;

  if (target.kind === "mesh-node") {
    const unique = [...new Set(target.nodeIds.filter((n) => n >= 0 && n < mesh.nodeCount))].sort((a, b) => a - b);
    const { positions, centroid } = summariseNodes(vol, unique);
    return { nodeIds: unique, elementIds: [], faces: [], nodePositions: positions, centroid, normal: null, area: 0 };
  }

  if (target.kind === "mesh-element") {
    const els = [...new Set(target.elementIds.filter((e) => e >= 0 && e < vol.elementCount))].sort((a, b) => a - b);
    const nSet = new Set<number>();
    for (const e of els) {
      const at = blockOf(vol, e);
      if (!at) continue;
      const npe = NODES_PER_ELEMENT[at.block.type];
      const base = at.local * npe;
      for (let k = 0; k < npe; k++) nSet.add(at.block.conn[base + k]);
    }
    const nodeIds = [...nSet].sort((a, b) => a - b);
    const { positions, centroid } = summariseNodes(vol, nodeIds);
    return { nodeIds, elementIds: els, faces: [], nodePositions: positions, centroid, normal: null, area: 0 };
  }

  if (target.kind === "mesh-face") {
    const seenIdx = new Set<number>();
    const faces: IndexedSkinFace[] = [];
    const nSet = new Set<number>();
    for (const ref of target.faces) {
      const idx = mesh.faceLookup.get(faceKey(ref.element, ref.localFace));
      if (idx === undefined || seenIdx.has(idx)) continue;
      seenIdx.add(idx);
      const sf = mesh.skinFaces[idx];
      faces.push(sf);
      for (const n of sf.nodes) nSet.add(n);
    }
    const nodeIds = [...nSet].sort((a, b) => a - b);
    const { positions } = summariseNodes(vol, nodeIds);
    const { centroid, normal, area } = summariseFaces(faces);
    return { nodeIds, elementIds: [], faces, nodePositions: positions, centroid, normal, area };
  }

  // Geometry targets (partition or adjusted B-rep entities).
  const topo = topoForSource(target.source, ctx);

  if (target.kind === "geo-cell") {
    const cellIds = new Set<number>();
    if (target.source === "partition") {
      for (const id of target.ids) cellIds.add(id);
    } else {
      // Adjusted body -> all partition cells whose `attrs.sources` contain that body name.
      const bodyNames = new Set<string>();
      for (const loc of target.locators) if (loc.body) bodyNames.add(loc.body);
      if (topo) {
        for (const id of target.ids) {
          const c = topo.cell(id);
          const srcs = Array.isArray(c?.attrs.sources) ? (c!.attrs.sources as string[]) : [];
          for (const s of srcs) bodyNames.add(s);
          if (c?.name) bodyNames.add(c.name);
        }
      }
      if (ctx.partitionTopo && bodyNames.size) {
        for (const c of ctx.partitionTopo.model.cells) {
          const srcs = Array.isArray(c.attrs.sources) ? (c.attrs.sources as string[]) : [];
          if (srcs.some((s) => bodyNames.has(s))) cellIds.add(c.id);
        }
      }
    }
    const elSet = new Set<number>();
    const nSet = new Set<number>();
    for (const cid of cellIds) {
      for (const b of mesh.cellBlocks.get(cid) ?? []) {
        const npe = NODES_PER_ELEMENT[b.type];
        for (let i = 0; i < b.count; i++) {
          elSet.add(b.first + i);
          const base = i * npe;
          for (let k = 0; k < npe; k++) nSet.add(b.conn[base + k]);
        }
      }
    }
    const elementIds = [...elSet].sort((a, b) => a - b);
    const nodeIds = [...nSet].sort((a, b) => a - b);
    const { positions, centroid } = summariseNodes(vol, nodeIds);
    return {
      nodeIds,
      elementIds,
      faces: [],
      nodePositions: positions,
      centroid,
      normal: null,
      area: 0,
      ...(elementIds.length === 0 ? { warning: "No meshed elements found in selected cell(s)" } : {}),
    };
  }

  if (target.kind === "geo-face") {
    const tol = Math.max(mesh.charSize * 0.35, 3e-3);
    const tolSq = tol * tol;
    const faceSet = new Set<number>();
    const faces: IndexedSkinFace[] = [];
    const nSet = new Set<number>();

    if (topo) {
      for (const fid of target.ids) {
        const tf = topo.face(fid);
        const tris = faceTriangles(topo, fid);
        if (!tf || !tris.length) continue;
        const { lo, hi } = faceBounds(tris);
        const candidates = querySpatialGrid(mesh.faceGrid, lo, hi, tol);
        const cellFilter = target.source === "partition" && tf.cells.length > 0 ? new Set(tf.cells) : null;
        const fallbackN: Vec3 = tf.normal ?? tf.normalAtPoint ?? [0, 0, 1];
        for (const idx of candidates) {
          if (faceSet.has(idx)) continue;
          const sf = mesh.skinFaces[idx];
          if (cellFilter && !cellFilter.has(sf.cell)) continue;
          const { distSq, triNormal } = minDistSqToTopoFace(sf.centroid, tris, fallbackN);
          if (distSq > tolSq) continue;
          // Reject perpendicular side faces whose centroid happens to touch the face edge.
          const dot = Math.abs(sf.normal[0] * triNormal[0] + sf.normal[1] * triNormal[1] + sf.normal[2] * triNormal[2]);
          if (dot < 0.72) continue;
          faceSet.add(idx);
          faces.push(sf);
          for (const n of sf.nodes) nSet.add(n);
        }
      }
    }

    const nodeIds = [...nSet].sort((a, b) => a - b);
    const { positions } = summariseNodes(vol, nodeIds);
    const { centroid, normal, area } = summariseFaces(faces);
    return {
      nodeIds,
      elementIds: [],
      faces,
      nodePositions: positions,
      centroid: centroid ?? target.locators[0]?.point ?? null,
      normal: normal ?? target.locators[0]?.normal ?? null,
      area,
      ...(faces.length === 0 ? { warning: "No mesh skin faces matched selected geometry face(s)" } : {}),
    };
  }

  if (target.kind === "geo-edge") {
    const tol = Math.max(mesh.charSize * 0.35, 3e-3);
    const tolSq = tol * tol;
    const nSet = new Set<number>();
    if (topo) {
      for (const eid of target.ids) {
        const te = topo.edge(eid);
        if (!te || te.polyline.length < 6) continue;
        const { lo, hi } = edgeBounds(te);
        const candidates = querySpatialGrid(mesh.nodeGrid, lo, hi, tol);
        for (const idx of candidates) {
          const nid = mesh.skinNodeIds[idx];
          const o = nid * 3;
          const p: Vec3 = [vol.nodes[o], vol.nodes[o + 1], vol.nodes[o + 2]];
          if (minDistSqToTopoEdge(p, te) <= tolSq) nSet.add(nid);
        }
      }
    }
    const nodeIds = [...nSet].sort((a, b) => a - b);
    const { positions, centroid } = summariseNodes(vol, nodeIds);
    return {
      nodeIds,
      elementIds: [],
      faces: [],
      nodePositions: positions,
      centroid: centroid ?? target.locators[0]?.point ?? null,
      normal: null,
      area: 0,
      ...(nodeIds.length === 0 ? { warning: "No mesh nodes matched selected edge(s)" } : {}),
    };
  }

  // geo-vertex
  const tol = Math.max(mesh.charSize * 0.75, 5e-3);
  const nSet = new Set<number>();
  for (const loc of target.locators) {
    const nid = nearestMeshNode(mesh, loc.point, tol);
    if (nid !== null) nSet.add(nid);
  }
  if (!nSet.size && topo) {
    for (const vid of target.ids) {
      const v = topo.model.vertices.find((x) => x.id === vid);
      if (!v) continue;
      const nid = nearestMeshNode(mesh, v.p, tol);
      if (nid !== null) nSet.add(nid);
    }
  }
  const nodeIds = [...nSet].sort((a, b) => a - b);
  const { positions, centroid } = summariseNodes(vol, nodeIds);
  return {
    nodeIds,
    elementIds: [],
    faces: [],
    nodePositions: positions,
    centroid: centroid ?? target.locators[0]?.point ?? null,
    normal: null,
    area: 0,
    ...(nodeIds.length === 0 ? { warning: "No mesh node matched selected vertex" } : {}),
  };
}

/** Resolve a coupling master to a 3D coordinate and optional existing mesh node ID (0-based). */
export function resolveCouplingMaster(
  master: CouplingMaster,
  ctx: ResolveContext,
): { position: Vec3; nodeId: number | null } {
  if (master.kind === "point") return { position: master.position, nodeId: null };
  if (master.kind === "mesh-node") {
    if (ctx.mesh && master.nodeId >= 0 && master.nodeId < ctx.mesh.nodeCount) {
      const o = master.nodeId * 3;
      return {
        position: [ctx.mesh.vol.nodes[o], ctx.mesh.vol.nodes[o + 1], ctx.mesh.vol.nodes[o + 2]],
        nodeId: master.nodeId,
      };
    }
    return { position: [0, 0, 0], nodeId: master.nodeId };
  }
  // geo-vertex
  const nid = ctx.mesh ? nearestMeshNode(ctx.mesh, master.point, Math.max(ctx.mesh.charSize * 0.75, 5e-3)) : null;
  if (nid !== null && ctx.mesh) {
    const o = nid * 3;
    return { position: [ctx.mesh.vol.nodes[o], ctx.mesh.vol.nodes[o + 1], ctx.mesh.vol.nodes[o + 2]], nodeId: nid };
  }
  return { position: master.point, nodeId: null };
}

/** Deduplicate mesh face refs by `(element, localFace)`. */
export function uniqueMeshFaces(faces: readonly MeshFaceRef[]): MeshFaceRef[] {
  const seen = new Set<string>();
  const out: MeshFaceRef[] = [];
  for (const f of faces) {
    const k = faceKey(f.element, f.localFace);
    if (seen.has(k)) continue;
    seen.add(k);
    out.push(f);
  }
  return out;
}
