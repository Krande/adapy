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

function clipped(p: Vec3, clips: readonly ClipPlane[]): boolean {
  for (let i = 0; i < clips.length; i++) {
    const c = clips[i];
    if (c.normal[0] * p[0] + c.normal[1] * p[1] + c.normal[2] * p[2] + c.constant < 0) return true;
  }
  return false;
}

function rayHitsBox(o: Vec3, d: Vec3, b: readonly [number, number, number, number, number, number]): boolean {
  let lo = 0;
  let hi = Infinity;
  for (let k = 0; k < 3; k++) {
    const dk = d[k];
    if (Math.abs(dk) < 1e-12) {
      if (o[k] < b[k] || o[k] > b[k + 3]) return false;
      continue;
    }
    let t0 = (b[k] - o[k]) / dk;
    let t1 = (b[k + 3] - o[k]) / dk;
    if (t0 > t1) {
      const tmp = t0;
      t0 = t1;
      t1 = tmp;
    }
    if (t0 > lo) lo = t0;
    if (t1 < hi) hi = t1;
    if (lo > hi) return false;
  }
  return hi >= 0;
}

/** Ray-cast all exterior skin faces; returns hits sorted nearest-first (deduplicated per skin face). */
export function pickMeshElementFaces(
  idx: MeshSurfaceIndex,
  origin: Vec3,
  dir: Vec3,
  clips: readonly ClipPlane[] = [],
  maxHits = 16,
): SkinFaceHit[] {
  if (!idx.skinFaces.length || !rayHitsBox(origin, dir, idx.bounds)) return [];
  const pos = idx.triPositions;
  const faceIdx = idx.triFaceIndex;
  const nTris = faceIdx.length;
  const bestPerFace = new Map<number, SkinFaceHit>();
  const EPS = 1e-10;

  for (let ti = 0; ti < nTris; ti++) {
    const off = ti * 9;
    const ax = pos[off], ay = pos[off + 1], az = pos[off + 2];
    const e1x = pos[off + 3] - ax, e1y = pos[off + 4] - ay, e1z = pos[off + 5] - az;
    const e2x = pos[off + 6] - ax, e2y = pos[off + 7] - ay, e2z = pos[off + 8] - az;
    const px = dir[1] * e2z - dir[2] * e2y;
    const py = dir[2] * e2x - dir[0] * e2z;
    const pz = dir[0] * e2y - dir[1] * e2x;
    const det = e1x * px + e1y * py + e1z * pz;
    if (Math.abs(det) < EPS) continue;
    const inv = 1 / det;
    const tx = origin[0] - ax, ty = origin[1] - ay, tz = origin[2] - az;
    const u = (tx * px + ty * py + tz * pz) * inv;
    if (u < -1e-6 || u > 1 + 1e-6) continue;
    const qx = ty * e1z - tz * e1y;
    const qy = tz * e1x - tx * e1z;
    const qz = tx * e1y - ty * e1x;
    const v = (dir[0] * qx + dir[1] * qy + dir[2] * qz) * inv;
    if (v < -1e-6 || u + v > 1 + 1e-6) continue;
    const t = (e2x * qx + e2y * qy + e2z * qz) * inv;
    if (t <= 1e-6) continue;
    const point: Vec3 = [origin[0] + dir[0] * t, origin[1] + dir[1] * t, origin[2] + dir[2] * t];
    if (clips.length && clipped(point, clips)) continue;
    const fi = faceIdx[ti];
    const prev = bestPerFace.get(fi);
    if (!prev || t < prev.t) {
      const f = idx.skinFaces[fi];
      bestPerFace.set(fi, { skinIndex: fi, face: f, element: f.element, localFace: f.localFace, t, point });
    }
  }
  const hits = [...bestPerFace.values()].sort((a, b) => a.t - b.t);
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
  // First check nodes of the frontmost hit skin face (and its immediate neighbourhood) so picking
  // on a dense mesh always grabs a visible surface node rather than a hidden node behind it.
  const faceHits = pickMeshElementFaces(idx, origin, dir, clips, 2);
  let best: MeshNodeHit | null = null;
  const r2 = radiusPx * radiusPx;

  if (faceHits.length) {
    const f = faceHits[0].face;
    for (const nid of f.nodes) {
      const o = nid * 3;
      const p: Vec3 = [nodes[o], nodes[o + 1], nodes[o + 2]];
      if (clips.length && clipped(p, clips)) continue;
      const s = project(p);
      if (!s || s.z < -1 || s.z > 1) continue;
      const d2 = (s.x - px) ** 2 + (s.y - py) ** 2;
      if (d2 <= r2 * 2.25) {
        const d = Math.sqrt(d2);
        if (!best || d < best.pxDist) best = { nodeId: nid, point: p, pxDist: d, depth: s.z };
      }
    }
    if (best) return best;
  }

  // General screen-space scan across exterior skin nodes, choosing shallowest depth within pixel tol.
  for (let i = 0; i < idx.skinNodeIds.length; i++) {
    const nid = idx.skinNodeIds[i];
    const o = nid * 3;
    const p: Vec3 = [nodes[o], nodes[o + 1], nodes[o + 2]];
    if (clips.length && clipped(p, clips)) continue;
    const s = project(p);
    if (!s || s.z < -1 || s.z > 1) continue;
    const d2 = (s.x - px) ** 2 + (s.y - py) ** 2;
    if (d2 > r2) continue;
    const d = Math.sqrt(d2);
    if (!best || s.z < best.depth - 1e-3 || (Math.abs(s.z - best.depth) <= 1e-3 && d < best.pxDist)) {
      best = { nodeId: nid, point: p, pxDist: d, depth: s.z };
    }
  }
  return best;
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
