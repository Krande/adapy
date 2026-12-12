// Fast picking and marquee box selection on a `MeshSurfaceIndex`:
//   - `pickMeshElementFace`  ray-triangle hit returning `{ element, localFace, skinIndex, point, t }`
//   - `pickMeshNode`         screen-nearest exterior node (depth-biased toward the front surface)
//   - `boxSelectMesh`        marquee rectangle selection for mesh nodes, elements, or element faces
//
// Pure TypeScript (no DOM, no three.js).

import type { Vec3 } from "@/topo/ref";
import type { IndexedSkinFace, MeshSurfaceIndex } from "./resolveTargets";
import type { FeaMeshPickKind, MeshFaceRef } from "./types";

export interface ClipPlane {
  readonly normal: Vec3;
  readonly constant: number;
}

export interface SkinFaceHit {
  readonly skinIndex: number;
  readonly face: IndexedSkinFace;
  readonly element: number;
  readonly localFace: number;
  readonly t: number;
  readonly point: Vec3;
}

export interface MeshNodeHit {
  readonly nodeId: number;
  readonly point: Vec3;
  readonly pxDist: number;
  readonly depth: number;
}

export type Projector = (p: Vec3) => { x: number; y: number; z: number } | null;

export interface BoxRect {
  readonly x0: number;
  readonly y0: number;
  readonly x1: number;
  readonly y1: number;
}

function clippedXyz(x: number, y: number, z: number, clips: readonly ClipPlane[]): boolean {
  for (let i = 0; i < clips.length; i++) {
    const c = clips[i];
    if (c.normal[0] * x + c.normal[1] * y + c.normal[2] * z + c.constant < 0) return true;
  }
  return false;
}

function clipped(p: Vec3, clips: readonly ClipPlane[]): boolean {
  return clippedXyz(p[0], p[1], p[2], clips);
}

// --- Flat BVH acceleration structure over skin triangles ------------------------------------------
// Stored in contiguous typed arrays for O(log N) raycast with zero per-ray heap allocations.

interface TriBvh {
  /** Interleaved AABBs: 6 floats per node `[minX, minY, minZ, maxX, maxY, maxZ]`. */
  readonly bounds: Float32Array;
  /** Internal node: left child index (>= 0). Leaf node: `-(start + 1)` into `triOrder`. */
  readonly leftOrStart: Int32Array;
  /** Internal node: right child index. Leaf node: triangle count. */
  readonly rightOrCount: Int32Array;
  /** Permutation of triangle indices `[0..nTris-1]`. */
  readonly triOrder: Int32Array;
}

const BVH_CACHE = new WeakMap<MeshSurfaceIndex, TriBvh>();
const BVH_LEAF_SIZE = 8;
const BVH_MAX_DEPTH = 32;
const BVH_PAD = 1e-5;

function buildTriBvh(idx: MeshSurfaceIndex): TriBvh {
  const cached = BVH_CACHE.get(idx);
  if (cached) return cached;

  const pos = idx.triPositions;
  const nTris = idx.triFaceIndex.length;
  const triOrder = new Int32Array(nTris);
  const centroids = new Float32Array(nTris * 3);
  const triBounds = new Float32Array(nTris * 6);

  for (let i = 0; i < nTris; i++) {
    triOrder[i] = i;
    const o = i * 9;
    const ax = pos[o], ay = pos[o + 1], az = pos[o + 2];
    const bx = pos[o + 3], by = pos[o + 4], bz = pos[o + 5];
    const cx = pos[o + 6], cy = pos[o + 7], cz = pos[o + 8];
    const cOff = i * 3;
    centroids[cOff] = (ax + bx + cx) * (1 / 3);
    centroids[cOff + 1] = (ay + by + cy) * (1 / 3);
    centroids[cOff + 2] = (az + bz + cz) * (1 / 3);
    const bOff = i * 6;
    triBounds[bOff] = Math.min(ax, bx, cx) - BVH_PAD;
    triBounds[bOff + 1] = Math.min(ay, by, cy) - BVH_PAD;
    triBounds[bOff + 2] = Math.min(az, bz, cz) - BVH_PAD;
    triBounds[bOff + 3] = Math.max(ax, bx, cx) + BVH_PAD;
    triBounds[bOff + 4] = Math.max(ay, by, cy) + BVH_PAD;
    triBounds[bOff + 5] = Math.max(az, bz, cz) + BVH_PAD;
  }

  const maxNodes = Math.max(2 * nTris + 1, 1);
  const bounds = new Float32Array(maxNodes * 6);
  const leftOrStart = new Int32Array(maxNodes);
  const rightOrCount = new Int32Array(maxNodes);
  let nodeCount = 0;

  const buildNode = (start: number, count: number, depth: number): number => {
    const ni = nodeCount++;
    const bo = ni * 6;
    let minX = Infinity, minY = Infinity, minZ = Infinity;
    let maxX = -Infinity, maxY = -Infinity, maxZ = -Infinity;
    let cMinX = Infinity, cMinY = Infinity, cMinZ = Infinity;
    let cMaxX = -Infinity, cMaxY = -Infinity, cMaxZ = -Infinity;

    for (let i = start; i < start + count; i++) {
      const ti = triOrder[i];
      const tb = ti * 6;
      if (triBounds[tb] < minX) minX = triBounds[tb];
      if (triBounds[tb + 1] < minY) minY = triBounds[tb + 1];
      if (triBounds[tb + 2] < minZ) minZ = triBounds[tb + 2];
      if (triBounds[tb + 3] > maxX) maxX = triBounds[tb + 3];
      if (triBounds[tb + 4] > maxY) maxY = triBounds[tb + 4];
      if (triBounds[tb + 5] > maxZ) maxZ = triBounds[tb + 5];
      const co = ti * 3;
      const cx = centroids[co], cy = centroids[co + 1], cz = centroids[co + 2];
      if (cx < cMinX) cMinX = cx;
      if (cy < cMinY) cMinY = cy;
      if (cz < cMinZ) cMinZ = cz;
      if (cx > cMaxX) cMaxX = cx;
      if (cy > cMaxY) cMaxY = cy;
      if (cz > cMaxZ) cMaxZ = cz;
    }

    bounds[bo] = minX;
    bounds[bo + 1] = minY;
    bounds[bo + 2] = minZ;
    bounds[bo + 3] = maxX;
    bounds[bo + 4] = maxY;
    bounds[bo + 5] = maxZ;

    if (count <= BVH_LEAF_SIZE || depth >= BVH_MAX_DEPTH) {
      leftOrStart[ni] = -(start + 1);
      rightOrCount[ni] = count;
      return ni;
    }

    const ex = cMaxX - cMinX;
    const ey = cMaxY - cMinY;
    const ez = cMaxZ - cMinZ;
    const axis = ex >= ey && ex >= ez ? 0 : ey >= ez ? 1 : 2;
    const midCoord = axis === 0 ? (cMinX + cMaxX) * 0.5 : axis === 1 ? (cMinY + cMaxY) * 0.5 : (cMinZ + cMaxZ) * 0.5;

    let i = start;
    let j = start + count - 1;
    while (i <= j) {
      if (centroids[triOrder[i] * 3 + axis] < midCoord) {
        i++;
      } else {
        const tmp = triOrder[i];
        triOrder[i] = triOrder[j];
        triOrder[j] = tmp;
        j--;
      }
    }

    let leftCount = i - start;
    if (leftCount === 0 || leftCount === count) {
      leftCount = count >> 1;
    }

    const left = buildNode(start, leftCount, depth + 1);
    const right = buildNode(start + leftCount, count - leftCount, depth + 1);
    leftOrStart[ni] = left;
    rightOrCount[ni] = right;
    return ni;
  };

  if (nTris > 0) buildNode(0, nTris, 0);

  const bvh: TriBvh = {
    bounds: bounds.subarray(0, nodeCount * 6),
    leftOrStart: leftOrStart.subarray(0, nodeCount),
    rightOrCount: rightOrCount.subarray(0, nodeCount),
    triOrder,
  };
  BVH_CACHE.set(idx, bvh);
  return bvh;
}

/** Return ray entry distance `tNear` into AABB at `bounds[bo..bo+5]`, or `Infinity` if missed or beyond `maxT`. */
function rayBoxNear(
  ox: number, oy: number, oz: number,
  invDx: number, invDy: number, invDz: number,
  bounds: Float32Array,
  bo: number,
  maxT: number,
): number {
  const tx1 = (bounds[bo] - ox) * invDx;
  const tx2 = (bounds[bo + 3] - ox) * invDx;
  let tmin = tx1 < tx2 ? tx1 : tx2;
  let tmax = tx1 < tx2 ? tx2 : tx1;

  const ty1 = (bounds[bo + 1] - oy) * invDy;
  const ty2 = (bounds[bo + 4] - oy) * invDy;
  const tymin = ty1 < ty2 ? ty1 : ty2;
  const tymax = ty1 < ty2 ? ty2 : ty1;
  if (tymin > tmin) tmin = tymin;
  if (tymax < tmax) tmax = tymax;

  const tz1 = (bounds[bo + 2] - oz) * invDz;
  const tz2 = (bounds[bo + 5] - oz) * invDz;
  const tzmin = tz1 < tz2 ? tz1 : tz2;
  const tzmax = tz1 < tz2 ? tz2 : tz1;
  if (tzmin > tmin) tmin = tzmin;
  if (tzmax < tmax) tmax = tzmax;

  if (tmax >= 0 && tmin <= tmax && tmin <= maxT) {
    return tmin > 0 ? tmin : 0;
  }
  return Infinity;
}

/** Reusable traversal stack for BVH ray queries (avoids per-ray allocations). */
const TRAVERSAL_STACK = new Int32Array(128);

/** Ray-cast exterior skin faces via flat BVH; returns hits sorted nearest-first (deduplicated per skin face). */
export function pickMeshElementFaces(
  idx: MeshSurfaceIndex,
  origin: Vec3,
  dir: Vec3,
  clips: readonly ClipPlane[] = [],
  maxHits = 16,
): SkinFaceHit[] {
  if (!idx.skinFaces.length || !idx.triFaceIndex.length) return [];
  const bvh = buildTriBvh(idx);
  const ox = origin[0], oy = origin[1], oz = origin[2];
  const dx = dir[0], dy = dir[1], dz = dir[2];
  const invDx = Math.abs(dx) < 1e-18 ? (dx < 0 ? -1e18 : 1e18) : 1 / dx;
  const invDy = Math.abs(dy) < 1e-18 ? (dy < 0 ? -1e18 : 1e18) : 1 / dy;
  const invDz = Math.abs(dz) < 1e-18 ? (dz < 0 ? -1e18 : 1e18) : 1 / dz;

  const { bounds, leftOrStart, rightOrCount, triOrder } = bvh;
  if (rayBoxNear(ox, oy, oz, invDx, invDy, invDz, bounds, 0, Infinity) === Infinity) return [];

  const pos = idx.triPositions;
  const faceIdx = idx.triFaceIndex;
  const hasClips = clips.length > 0;
  const EPS = 1e-10;
  const nearestOnly = maxHits === 1;

  let bestT = Infinity;
  let bestHit: SkinFaceHit | null = null;
  const bestPerFace = nearestOnly ? null : new Map<number, SkinFaceHit>();

  let sp = 0;
  TRAVERSAL_STACK[sp++] = 0;

  while (sp > 0) {
    const ni = TRAVERSAL_STACK[--sp];
    const lo = leftOrStart[ni];
    if (lo < 0) {
      const start = -lo - 1;
      const end = start + rightOrCount[ni];
      for (let k = start; k < end; k++) {
        const ti = triOrder[k];
        const off = ti * 9;
        const ax = pos[off], ay = pos[off + 1], az = pos[off + 2];
        const e1x = pos[off + 3] - ax, e1y = pos[off + 4] - ay, e1z = pos[off + 5] - az;
        const e2x = pos[off + 6] - ax, e2y = pos[off + 7] - ay, e2z = pos[off + 8] - az;
        const px = dy * e2z - dz * e2y;
        const py = dz * e2x - dx * e2z;
        const pz = dx * e2y - dy * e2x;
        const det = e1x * px + e1y * py + e1z * pz;
        if (det > -EPS && det < EPS) continue;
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
        if (t <= 1e-6 || (nearestOnly && t >= bestT)) continue;
        const hx = ox + dx * t, hy = oy + dy * t, hz = oz + dz * t;
        if (hasClips && clippedXyz(hx, hy, hz, clips)) continue;
        const fi = faceIdx[ti];
        if (nearestOnly) {
          bestT = t;
          const f = idx.skinFaces[fi];
          bestHit = { skinIndex: fi, face: f, element: f.element, localFace: f.localFace, t, point: [hx, hy, hz] };
        } else {
          const prev = bestPerFace!.get(fi);
          if (!prev || t < prev.t) {
            const f = idx.skinFaces[fi];
            bestPerFace!.set(fi, { skinIndex: fi, face: f, element: f.element, localFace: f.localFace, t, point: [hx, hy, hz] });
          }
        }
      }
    } else {
      const right = rightOrCount[ni];
      const maxT = nearestOnly ? bestT : Infinity;
      const tL = rayBoxNear(ox, oy, oz, invDx, invDy, invDz, bounds, lo * 6, maxT);
      const tR = rayBoxNear(ox, oy, oz, invDx, invDy, invDz, bounds, right * 6, maxT);
      if (tL < tR) {
        if (tR < Infinity) TRAVERSAL_STACK[sp++] = right;
        if (tL < Infinity) TRAVERSAL_STACK[sp++] = lo;
      } else {
        if (tL < Infinity) TRAVERSAL_STACK[sp++] = lo;
        if (tR < Infinity) TRAVERSAL_STACK[sp++] = right;
      }
    }
  }

  if (nearestOnly) {
    return bestHit ? [bestHit] : [];
  }
  const hits = [...bestPerFace!.values()].sort((a, b) => a.t - b.t);
  return hits.length > maxHits ? hits.slice(0, maxHits) : hits;
}

/** Pick the frontmost mesh node under `(px, py)` within `radiusPx`, snapping onto the hit skin face
 *  when the pointer lies directly over the mesh so back-face nodes never steal the click. */
export function pickMeshNode(
  idx: MeshSurfaceIndex,
  origin: Vec3,
  dir: Vec3,
  project: Projector,
  px: number,
  py: number,
  radiusPx = 14,
  clips: readonly ClipPlane[] = [],
): MeshNodeHit | null {
  const nodes = idx.vol.nodes;
  const hasClips = clips.length > 0;
  // First check nodes of the frontmost hit skin face so picking on a dense mesh always grabs a
  // visible surface node rather than a hidden node behind it.
  const faceHits = pickMeshElementFaces(idx, origin, dir, clips, 1);
  let best: MeshNodeHit | null = null;
  const r2 = radiusPx * radiusPx;
  const scratch: [number, number, number] = [0, 0, 0];

  if (faceHits.length) {
    const f = faceHits[0].face;
    const faceR2 = r2 * 2.25;
    for (let k = 0; k < f.nodes.length; k++) {
      const nid = f.nodes[k];
      const o = nid * 3;
      const x = nodes[o], y = nodes[o + 1], z = nodes[o + 2];
      if (hasClips && clippedXyz(x, y, z, clips)) continue;
      scratch[0] = x;
      scratch[1] = y;
      scratch[2] = z;
      const s = project(scratch);
      if (!s || s.z < -1 || s.z > 1) continue;
      const dx = s.x - px;
      const dy = s.y - py;
      const d2 = dx * dx + dy * dy;
      if (d2 <= faceR2) {
        const d = Math.sqrt(d2);
        if (!best || d < best.pxDist) best = { nodeId: nid, point: [x, y, z], pxDist: d, depth: s.z };
      }
    }
    if (best) return best;
  }

  // General screen-space scan across exterior skin nodes with zero per-node heap allocations.
  const skinNodes = idx.skinNodeIds;
  let bestNid = -1;
  let bestD2 = Infinity;
  let bestDepth = Infinity;
  let bestX = 0, bestY = 0, bestZ = 0;

  for (let i = 0; i < skinNodes.length; i++) {
    const nid = skinNodes[i];
    const o = nid * 3;
    const x = nodes[o], y = nodes[o + 1], z = nodes[o + 2];
    if (hasClips && clippedXyz(x, y, z, clips)) continue;
    scratch[0] = x;
    scratch[1] = y;
    scratch[2] = z;
    const s = project(scratch);
    if (!s || s.z < -1 || s.z > 1) continue;
    const dx = s.x - px;
    const dy = s.y - py;
    const d2 = dx * dx + dy * dy;
    if (d2 > r2) continue;
    if (bestNid < 0 || s.z < bestDepth - 1e-3 || (Math.abs(s.z - bestDepth) <= 1e-3 && d2 < bestD2)) {
      bestNid = nid;
      bestD2 = d2;
      bestDepth = s.z;
      bestX = x;
      bestY = y;
      bestZ = z;
    }
  }
  return bestNid >= 0 ? { nodeId: bestNid, point: [bestX, bestY, bestZ], pxDist: Math.sqrt(bestD2), depth: bestDepth } : null;
}

/** Marquee rectangle selection over mesh nodes, elements, or exterior element faces. */
export function boxSelectMesh(
  idx: MeshSurfaceIndex,
  kind: FeaMeshPickKind,
  project: Projector,
  rect: BoxRect,
  clips: readonly ClipPlane[] = [],
): { nodeIds: number[]; elementIds: number[]; faces: MeshFaceRef[] } {
  const minX = Math.min(rect.x0, rect.x1);
  const maxX = Math.max(rect.x0, rect.x1);
  const minY = Math.min(rect.y0, rect.y1);
  const maxY = Math.max(rect.y0, rect.y1);
  const inside = (s: { x: number; y: number; z: number } | null) =>
    !!s && s.z >= -1 && s.z <= 1 && s.x >= minX && s.x <= maxX && s.y >= minY && s.y <= maxY;

  if (kind === "node") {
    const nodes = idx.vol.nodes;
    const out: number[] = [];
    for (let i = 0; i < idx.skinNodeIds.length; i++) {
      const nid = idx.skinNodeIds[i];
      const o = nid * 3;
      const p: Vec3 = [nodes[o], nodes[o + 1], nodes[o + 2]];
      if (clips.length && clipped(p, clips)) continue;
      if (inside(project(p))) out.push(nid);
    }
    return { nodeIds: out, elementIds: [], faces: [] };
  }

  if (kind === "element-face") {
    const faces: MeshFaceRef[] = [];
    for (const f of idx.skinFaces) {
      if (clips.length && clipped(f.centroid, clips)) continue;
      if (inside(project(f.centroid))) faces.push({ element: f.element, localFace: f.localFace });
    }
    return { nodeIds: [], elementIds: [], faces };
  }

  // element: any exterior skin face centroid inside the marquee selects its element.
  const els = new Set<number>();
  for (const f of idx.skinFaces) {
    if (clips.length && clipped(f.centroid, clips)) continue;
    if (inside(project(f.centroid))) els.add(f.element);
  }
  return { nodeIds: [], elementIds: [...els].sort((a, b) => a - b), faces: [] };
}
