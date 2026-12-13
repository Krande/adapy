// Fast synchronous world- and screen-space raycasting against loaded Three.js model meshes,
// used for real-time 60fps First-Person Walk physics (gravity, floor standing, wall sliding)
// and zero-lag Pegman drag-and-drop onto plates/decks.
//
// Performance: uses the cached per-object AABBs from `rangeBounds(mesh)` to prune 99.9% of
// draw ranges before running double-sided Moller-Trumbore ray-triangle tests only on the
// handful of ranges whose AABB intersects the ray. Typically < 0.1 ms per ray even on
// 18,000-element topside models.

import * as THREE from "three";

import { loadedSourceGroups } from "@/state/modelState";
import { useSectionStore } from "@/state/sectionStore";
import { getViewerRuntime } from "@/state/viewerRuntime";
import { rangeBounds } from "@/utils/bboxSelection/rangeBounds";
import type { CustomBatchedMesh } from "@/utils/mesh_select/CustomBatchedMesh";
import { isBatched } from "@/utils/scene/meshLookup";
import type { ObjectRef, WorldRayHit } from "./viewportApi";

type Point3 = readonly [number, number, number];

const EPS = 1e-8;

export const MAX_WALK_CUT_HOLES = 32;

export interface WalkCutHole {
  x: number;
  y: number;
  z: number;
  radius: number;
  bornAt: number;
}

const walkCutHoles: WalkCutHole[] = [];

export function getWalkCutHoles(): readonly WalkCutHole[] {
  return walkCutHoles;
}

export function addWalkCutHole(point: Point3, radius: number, bornAt: number): number {
  if (walkCutHoles.length >= MAX_WALK_CUT_HOLES) {
    walkCutHoles.shift();
  }
  walkCutHoles.push({ x: point[0], y: point[1], z: point[2], radius, bornAt });
  return walkCutHoles.length;
}

export function clearWalkCutHoles(): void {
  walkCutHoles.length = 0;
}

function isCutByWalkHoles(x: number, y: number, z: number): boolean {
  for (let i = 0; i < walkCutHoles.length; i++) {
    const h = walkCutHoles[i];
    const dx = x - h.x;
    const dy = y - h.y;
    const dz = z - h.z;
    if (dx * dx + dy * dy + dz * dz < h.radius * h.radius) return true;
  }
  return false;
}

/** Slab-method ray vs axis-aligned bounding box test. Returns entry t >= 0 (or 0 if inside), or -1 on miss. */
function rayIntersectsAabb(
  ox: number,
  oy: number,
  oz: number,
  invDx: number,
  invDy: number,
  invDz: number,
  minX: number,
  minY: number,
  minZ: number,
  maxX: number,
  maxY: number,
  maxZ: number,
  maxDist: number,
): number {
  let tx1 = (minX - ox) * invDx;
  let tx2 = (maxX - ox) * invDx;
  let tmin = tx1 < tx2 ? tx1 : tx2;
  let tmax = tx1 > tx2 ? tx1 : tx2;

  let ty1 = (minY - oy) * invDy;
  let ty2 = (maxY - oy) * invDy;
  const tyMin = ty1 < ty2 ? ty1 : ty2;
  const tyMax = ty1 > ty2 ? ty1 : ty2;
  if (tyMin > tmin) tmin = tyMin;
  if (tyMax < tmax) tmax = tyMax;
  if (tmax < tmin) return -1;

  let tz1 = (minZ - oz) * invDz;
  let tz2 = (maxZ - oz) * invDz;
  const tzMin = tz1 < tz2 ? tz1 : tz2;
  const tzMax = tz1 > tz2 ? tz1 : tz2;
  if (tzMin > tmin) tmin = tzMin;
  if (tzMax < tmax) tmax = tzMax;

  if (tmax < 0 || tmin > tmax || tmin > maxDist) return -1;
  return tmin > 0 ? tmin : 0;
}

interface ActiveSectionPlane {
  nx: number;
  ny: number;
  nz: number;
  constant: number;
}

function getActiveSectionPlanes(): ActiveSectionPlane[] {
  const planes = useSectionStore.getState().planes;
  const out: ActiveSectionPlane[] = [];
  for (const p of planes) {
    if (!p.enabled) continue;
    out.push({ nx: p.normal[0], ny: p.normal[1], nz: p.normal[2], constant: p.constant });
  }
  return out;
}

function isClippedByPlanes(x: number, y: number, z: number, planes: readonly ActiveSectionPlane[]): boolean {
  for (let i = 0; i < planes.length; i++) {
    const pl = planes[i];
    if (pl.nx * x + pl.ny * y + pl.nz * z + pl.constant < -1e-4) return true;
  }
  return false;
}

function isObjectVisibleInChain(obj: THREE.Object3D): boolean {
  let cur: THREE.Object3D | null = obj;
  while (cur) {
    if (!cur.visible) return false;
    cur = cur.parent;
  }
  return true;
}

function hasBatchedAncestor(obj: THREE.Object3D): boolean {
  let cur = obj.parent;
  while (cur) {
    if (isBatched(cur)) return true;
    cur = cur.parent;
  }
  return false;
}

function collectModelMeshes(): THREE.Mesh[] {
  const meshes: THREE.Mesh[] = [];
  const seen = new Set<THREE.Object3D>();

  const visit = (root: THREE.Object3D) => {
    root.traverse((obj) => {
      if (seen.has(obj) || !obj.visible) return;
      if (!(obj as THREE.Mesh).isMesh) return;
      const m = obj as THREE.Mesh;
      // Ignore helper/gizmo/overlay/sky meshes, non-layer-0 meshes, and child overlays hung on a
      // CustomBatchedMesh (_selectionOverlay, _faceOverlay, _markOverlay, aligned color overlays)
      // so hidden plates/beams never leave phantom collision geometry behind.
      if (m.userData?.isHelper || m.userData?.isOverlay || m.userData?.isGizmo) return;
      if ((m.layers.mask & 1) === 0) return;
      if (hasBatchedAncestor(m)) return;
      if (!isObjectVisibleInChain(m)) return;
      seen.add(m);
      meshes.push(m);
    });
  };

  for (const grp of loadedSourceGroups.values()) {
    visit(grp);
  }

  // Models pushed over WebSocket / Excel / local file open live in `modelKeyMap`.
  const modelMap = getViewerRuntime().modelKeyMap.current;
  if (modelMap) {
    for (const root of modelMap.values()) {
      if (root) visit(root);
    }
  }

  // Fallback for any batched model mesh directly in the scene or Topology Input cell-builder meshes.
  if (meshes.length === 0) {
    const scene = getViewerRuntime().scene.current;
    if (scene) {
      scene.traverse((obj) => {
        if (seen.has(obj) || !obj.visible) return;
        if (!(obj as THREE.Mesh).isMesh) return;
        const m = obj as THREE.Mesh;
        if (m.userData?.isHelper || m.userData?.isOverlay || m.userData?.isGizmo) return;
        if (isBatched(m) || m.userData?.__cellId !== undefined) {
          if (isObjectVisibleInChain(m)) {
            seen.add(m);
            meshes.push(m);
          }
        }
      });
    }
  }

  return meshes;
}

/**
 * Synchronous double-sided world-space raycast against visible model meshes.
 * Returns the nearest hit within `maxDistance` (with `normal` oriented toward the ray origin).
 */
export function raycastThreeWorld(
  origin: Point3,
  direction: Point3,
  maxDistance: number,
  options?: { respectSectionPlanes?: boolean },
): WorldRayHit | null {
  const dx0 = direction[0];
  const dy0 = direction[1];
  const dz0 = direction[2];
  const dLen = Math.hypot(dx0, dy0, dz0);
  if (!(dLen > 1e-9) || !(maxDistance > 0)) return null;

  const dx = dx0 / dLen;
  const dy = dy0 / dLen;
  const dz = dz0 / dLen;
  const ox = origin[0];
  const oy = origin[1];
  const oz = origin[2];
  const invDx = Math.abs(dx) > 1e-12 ? 1 / dx : dx >= 0 ? 1e12 : -1e12;
  const invDy = Math.abs(dy) > 1e-12 ? 1 / dy : dy >= 0 ? 1e12 : -1e12;
  const invDz = Math.abs(dz) > 1e-12 ? 1 / dz : dz >= 0 ? 1e12 : -1e12;

  const planes = options?.respectSectionPlanes ? getActiveSectionPlanes() : [];
  const meshes = collectModelMeshes();

  let bestT = maxDistance;
  let hitNx = 0;
  let hitNy = 0;
  let hitNz = 1;
  let hitRef: ObjectRef | undefined = undefined;
  let found = false;

  let curModelKey: string | undefined = undefined;
  let curRangeId: string | undefined = undefined;

  const testTriangle = (
    ax: number,
    ay: number,
    az: number,
    bx: number,
    by: number,
    bz: number,
    cx: number,
    cy: number,
    cz: number,
  ) => {
    const e1x = bx - ax;
    const e1y = by - ay;
    const e1z = bz - az;
    const e2x = cx - ax;
    const e2y = cy - ay;
    const e2z = cz - az;

    // pvec = dir x e2
    const px = dy * e2z - dz * e2y;
    const py = dz * e2x - dx * e2z;
    const pz = dx * e2y - dy * e2x;
    const det = e1x * px + e1y * py + e1z * pz;
    if (Math.abs(det) < EPS) return;

    const invDet = 1 / det;
    const tx = ox - ax;
    const ty = oy - ay;
    const tz = oz - az;
    const u = (tx * px + ty * py + tz * pz) * invDet;
    if (u < -1e-6 || u > 1 + 1e-6) return;

    // qvec = tvec x e1
    const qx = ty * e1z - tz * e1y;
    const qy = tz * e1x - tx * e1z;
    const qz = tx * e1y - ty * e1x;
    const v = (dx * qx + dy * qy + dz * qz) * invDet;
    if (v < -1e-6 || u + v > 1 + 1e-6) return;

    const t = (e2x * qx + e2y * qy + e2z * qz) * invDet;
    if (t < 1e-5 || t >= bestT) return;

    const hx = ox + dx * t;
    const hy = oy + dy * t;
    const hz = oz + dz * t;
    if (planes.length > 0 && isClippedByPlanes(hx, hy, hz, planes)) {
      return;
    }
    if (walkCutHoles.length > 0 && isCutByWalkHoles(hx, hy, hz)) {
      return;
    }

    // Face normal (e1 x e2), flipped to face toward the incoming ray.
    let nx = e1y * e2z - e1z * e2y;
    let ny = e1z * e2x - e1x * e2z;
    let nz = e1x * e2y - e1y * e2x;
    const nLen = Math.hypot(nx, ny, nz);
    if (!(nLen > 1e-12)) return;
    nx /= nLen;
    ny /= nLen;
    nz /= nLen;
    if (nx * dx + ny * dy + nz * dz > 0) {
      nx = -nx;
      ny = -ny;
      nz = -nz;
    }

    bestT = t;
    hitNx = nx;
    hitNy = ny;
    hitNz = nz;
    hitRef =
      curModelKey && curRangeId ? { model: curModelKey, id: curRangeId } : undefined;
    found = true;
  };

  for (let mIdx = 0; mIdx < meshes.length; mIdx++) {
    const mesh = meshes[mIdx];
    const geom = mesh.geometry as THREE.BufferGeometry | undefined;
    const pos = geom?.attributes?.position as THREE.BufferAttribute | undefined;
    if (!geom || !pos) continue;

    mesh.updateWorldMatrix(true, false);
    const e = mesh.matrixWorld.elements;
    const p = pos.array;
    const index = geom.index;

    if (isBatched(mesh) && index) {
      const bm = mesh as CustomBatchedMesh;
      const rb = rangeBounds(bm);
      if (!rb) continue;
      const hidden = bm.getHiddenRanges();
      const idx = index.array;
      const nRanges = rb.ids.length;
      const bounds = rb.bounds;
      curModelKey =
        bm.unique_key ?? (bm.userData?.unique_hash as string | undefined);

      for (let r = 0; r < nRanges; r++) {
        const rid = rb.ids[r];
        if (hidden.size > 0 && hidden.has(rid)) continue;
        const bo = r * 6;
        const bMinX = bounds[bo];
        if (!Number.isFinite(bMinX)) continue;
        const hitBox = rayIntersectsAabb(
          ox,
          oy,
          oz,
          invDx,
          invDy,
          invDz,
          bMinX,
          bounds[bo + 1],
          bounds[bo + 2],
          bounds[bo + 3],
          bounds[bo + 4],
          bounds[bo + 5],
          bestT,
        );
        if (hitBox < 0 || hitBox >= bestT) continue;

        curRangeId = rid;
        const start = rb.starts[r];
        const end = start + rb.counts[r];
        for (let i = start; i + 2 < end; i += 3) {
          const v0 = idx[i] * 3;
          const v1 = idx[i + 1] * 3;
          const v2 = idx[i + 2] * 3;
          const ax = e[0] * p[v0] + e[4] * p[v0 + 1] + e[8] * p[v0 + 2] + e[12];
          const ay = e[1] * p[v0] + e[5] * p[v0 + 1] + e[9] * p[v0 + 2] + e[13];
          const az = e[2] * p[v0] + e[6] * p[v0 + 1] + e[10] * p[v0 + 2] + e[14];
          const bx = e[0] * p[v1] + e[4] * p[v1 + 1] + e[8] * p[v1 + 2] + e[12];
          const by = e[1] * p[v1] + e[5] * p[v1 + 1] + e[9] * p[v1 + 2] + e[13];
          const bz = e[2] * p[v1] + e[6] * p[v1 + 1] + e[10] * p[v1 + 2] + e[14];
          const cx = e[0] * p[v2] + e[4] * p[v2 + 1] + e[8] * p[v2 + 2] + e[12];
          const cy = e[1] * p[v2] + e[5] * p[v2 + 1] + e[9] * p[v2 + 2] + e[13];
          const cz = e[2] * p[v2] + e[6] * p[v2 + 1] + e[10] * p[v2 + 2] + e[14];
          testTriangle(ax, ay, az, bx, by, bz, cx, cy, cz);
        }
      }
      curModelKey = undefined;
      curRangeId = undefined;
      continue;
    }

    curModelKey = undefined;
    curRangeId = undefined;

    // Plain THREE.Mesh (non-batched GLB meshes or cell-builder boxes)
    if (!geom.boundingBox) geom.computeBoundingBox();
    if (geom.boundingBox) {
      const wb = geom.boundingBox.clone().applyMatrix4(mesh.matrixWorld);
      const hitBox = rayIntersectsAabb(
        ox,
        oy,
        oz,
        invDx,
        invDy,
        invDz,
        wb.min.x,
        wb.min.y,
        wb.min.z,
        wb.max.x,
        wb.max.y,
        wb.max.z,
        bestT,
      );
      if (hitBox < 0 || hitBox >= bestT) continue;
    }

    const matList = Array.isArray(mesh.material) ? mesh.material : null;
    if (!matList && mesh.material && !(mesh.material as THREE.Material).visible) continue;

    if (index) {
      const idx = index.array;
      if (matList && geom.groups.length > 0) {
        const groups = geom.groups;
        for (let g = 0; g < groups.length; g++) {
          const grp = groups[g];
          const mat = grp.materialIndex !== undefined ? matList[grp.materialIndex] : undefined;
          if (mat && !mat.visible) continue;
          const end = Math.min(idx.length, grp.start + grp.count);
          for (let i = grp.start; i + 2 < end; i += 3) {
            const v0 = idx[i] * 3;
            const v1 = idx[i + 1] * 3;
            const v2 = idx[i + 2] * 3;
            const ax = e[0] * p[v0] + e[4] * p[v0 + 1] + e[8] * p[v0 + 2] + e[12];
            const ay = e[1] * p[v0] + e[5] * p[v0 + 1] + e[9] * p[v0 + 2] + e[13];
            const az = e[2] * p[v0] + e[6] * p[v0 + 1] + e[10] * p[v0 + 2] + e[14];
            const bx = e[0] * p[v1] + e[4] * p[v1 + 1] + e[8] * p[v1 + 2] + e[12];
            const by = e[1] * p[v1] + e[5] * p[v1 + 1] + e[9] * p[v1 + 2] + e[13];
            const bz = e[2] * p[v1] + e[6] * p[v1 + 1] + e[10] * p[v1 + 2] + e[14];
            const cx = e[0] * p[v2] + e[4] * p[v2 + 1] + e[8] * p[v2 + 2] + e[12];
            const cy = e[1] * p[v2] + e[5] * p[v2 + 1] + e[9] * p[v2 + 2] + e[13];
            const cz = e[2] * p[v2] + e[6] * p[v2 + 1] + e[10] * p[v2 + 2] + e[14];
            testTriangle(ax, ay, az, bx, by, bz, cx, cy, cz);
          }
        }
      } else {
        for (let i = 0; i + 2 < idx.length; i += 3) {
          const v0 = idx[i] * 3;
          const v1 = idx[i + 1] * 3;
          const v2 = idx[i + 2] * 3;
          const ax = e[0] * p[v0] + e[4] * p[v0 + 1] + e[8] * p[v0 + 2] + e[12];
          const ay = e[1] * p[v0] + e[5] * p[v0 + 1] + e[9] * p[v0 + 2] + e[13];
          const az = e[2] * p[v0] + e[6] * p[v0 + 1] + e[10] * p[v0 + 2] + e[14];
          const bx = e[0] * p[v1] + e[4] * p[v1 + 1] + e[8] * p[v1 + 2] + e[12];
          const by = e[1] * p[v1] + e[5] * p[v1 + 1] + e[9] * p[v1 + 2] + e[13];
          const bz = e[2] * p[v1] + e[6] * p[v1 + 1] + e[10] * p[v1 + 2] + e[14];
          const cx = e[0] * p[v2] + e[4] * p[v2 + 1] + e[8] * p[v2 + 2] + e[12];
          const cy = e[1] * p[v2] + e[5] * p[v2 + 1] + e[9] * p[v2 + 2] + e[13];
          const cz = e[2] * p[v2] + e[6] * p[v2 + 1] + e[10] * p[v2 + 2] + e[14];
          testTriangle(ax, ay, az, bx, by, bz, cx, cy, cz);
        }
      }
    } else {
      const count = pos.count;
      for (let i = 0; i + 2 < count; i += 3) {
        const v0 = i * 3;
        const v1 = (i + 1) * 3;
        const v2 = (i + 2) * 3;
        const ax = e[0] * p[v0] + e[4] * p[v0 + 1] + e[8] * p[v0 + 2] + e[12];
        const ay = e[1] * p[v0] + e[5] * p[v0 + 1] + e[9] * p[v0 + 2] + e[13];
        const az = e[2] * p[v0] + e[6] * p[v0 + 1] + e[10] * p[v0 + 2] + e[14];
        const bx = e[0] * p[v1] + e[4] * p[v1 + 1] + e[8] * p[v1 + 2] + e[12];
        const by = e[1] * p[v1] + e[5] * p[v1 + 1] + e[9] * p[v1 + 2] + e[13];
        const bz = e[2] * p[v1] + e[6] * p[v1 + 1] + e[10] * p[v1 + 2] + e[14];
        const cx = e[0] * p[v2] + e[4] * p[v2 + 1] + e[8] * p[v2 + 2] + e[12];
        const cy = e[1] * p[v2] + e[5] * p[v2 + 1] + e[9] * p[v2 + 2] + e[13];
        const cz = e[2] * p[v2] + e[6] * p[v2 + 1] + e[10] * p[v2 + 2] + e[14];
        testTriangle(ax, ay, az, bx, by, bz, cx, cy, cz);
      }
    }
  }

  if (!found) return null;
  return {
    distance: bestT,
    point: [ox + dx * bestT, oy + dy * bestT, oz + dz * bestT],
    normal: [hitNx, hitNy, hitNz],
    ...(hitRef ? { ref: hitRef } : {}),
  };
}

const _raycaster = new THREE.Raycaster();
const _ndc = new THREE.Vector2();

/**
 * Synchronous screen-space raycast at `(x, y)` CSS pixels from the canvas top-left.
 * Respects active section planes so Pegman can drop onto exposed interior decks.
 */
export function raycastThreeScreen(x: number, y: number): WorldRayHit | null {
  const rt = getViewerRuntime();
  const renderer = rt.renderer.current;
  const camera = rt.camera.current;
  if (!renderer || !camera) return null;
  const el = renderer.domElement;
  const w = el.clientWidth;
  const h = el.clientHeight;
  if (!(w > 0) || !(h > 0)) return null;

  _ndc.set((x / w) * 2 - 1, -(y / h) * 2 + 1);
  camera.updateMatrixWorld();
  _raycaster.setFromCamera(_ndc, camera);
  const o = _raycaster.ray.origin;
  const d = _raycaster.ray.direction;
  return raycastThreeWorld([o.x, o.y, o.z], [d.x, d.y, d.z], 1e5, { respectSectionPlanes: true });
}
