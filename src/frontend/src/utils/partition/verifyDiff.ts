// Volume-diff and geometric deviation engine for Partition mode "Verify": compares the final
// volume mesh against the original input solid bodies. Pure TypeScript (no three.js, no DOM,
// node-testable), safe to run in a Web Worker or directly in unit tests.
//
//   1. `extractMeshExteriorSoup`: global face-hash across ALL blocks/cells so every internal
//      element-to-element and cell-to-cell face cancels out, leaving only the outer boundary skin.
//   2. `TriangleBvh`: compact flat-array AABB-BVH supporting exact point-to-triangle distance and
//      ray-triangle intersection intervals.
//   3. `subdivideSoup`: breadth-first longest-edge bisection so large flat plates resolve local
//      deviation gradients cleanly without exceeding a triangle budget.
//   4. `computeVerifyDiff`: exact signed volumes, union-interval scanline slab volume diff (so
//      overlapping raw input bodies are never double-counted), bidirectional surface deviation
//      with inside/outside classification, per-body stats, and top deduplicated hotspots.
//   5. `buildVerifyLayers`: pure visualization layer builder for 5 modes (`filled-missing`,
//      `dev-on-original`, `dev-on-mesh`, `signed-on-original`, `signed-on-mesh`).

import { CORNERS, MID_EDGES, NODES_PER_ELEMENT, type ElementType, type MeshBlock, type MeshVol } from "./meshVol";

export type Vec3 = readonly [number, number, number];

type Family = "hex" | "wedge" | "pyramid" | "tet";
const familyOf = (t: ElementType): Family =>
  t.startsWith("hex") ? "hex" : t.startsWith("wedge") ? "wedge" : t.startsWith("pyramid") ? "pyramid" : "tet";

/** Each element family's faces by local corner, outward for a valid element (gmsh order). */
const FACES: Readonly<Record<Family, readonly (readonly number[])[]>> = {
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

/** Precomputed O(1) lookup table for mid-side local node index by `(a << 3) | b` (corners 0..7). */
const MID_TABLE: Readonly<Record<ElementType, Int8Array | null>> = (() => {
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

function canonicalFaceKey(conn: Int32Array, base: number, face: readonly number[]): bigint {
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

interface ExteriorFace {
  readonly block: MeshBlock;
  readonly local: number;
  readonly face: readonly number[];
}

function faceBoundaryLoop(f: ExteriorFace): number[] {
  const out: number[] = [];
  const n = f.face.length;
  const tbl = MID_TABLE[f.block.type];
  const base = f.local * NODES_PER_ELEMENT[f.block.type];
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

function faceIsCurved(nodes: Float64Array, loop: readonly number[]): boolean {
  for (let j = 1; j < loop.length; j += 2) {
    const a = loop[j - 1];
    const m = loop[j];
    const b = loop[(j + 1) % loop.length];
    let d2 = 0;
    let l2 = 0;
    for (let k = 0; k < 3; k++) {
      const mid = (nodes[a * 3 + k] + nodes[b * 3 + k]) * 0.5;
      d2 += (nodes[m * 3 + k] - mid) ** 2;
      l2 += (nodes[b * 3 + k] - nodes[a * 3 + k]) ** 2;
    }
    if (d2 > 1e-6 * l2) return true;
  }
  return false;
}

/**
 * Extract ONLY the true outer boundary faces of the entire volume mesh (hashing element faces
 * globally across ALL blocks/cells by sorted corner node IDs; faces shared by 2+ elements are
 * discarded). Quads and curved quadratic faces are triangulated cleanly matching `meshPane.ts`.
 */
export function extractMeshExteriorSoup(vol: MeshVol): Float32Array {
  const seen = new Map<bigint, ExteriorFace | null>();
  for (const block of vol.blocks) {
    const npe = NODES_PER_ELEMENT[block.type];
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

  const out: number[] = [];
  const nodes = vol.nodes;
  const pushTri = (a: number, b: number, c: number) => {
    const oa = a * 3;
    const ob = b * 3;
    const oc = c * 3;
    out.push(nodes[oa], nodes[oa + 1], nodes[oa + 2], nodes[ob], nodes[ob + 1], nodes[ob + 2], nodes[oc], nodes[oc + 1], nodes[oc + 2]);
  };

  for (const f of seen.values()) {
    if (f === null) continue;
    const tbl = MID_TABLE[f.block.type];
    const npe = NODES_PER_ELEMENT[f.block.type];
    const base = f.local * npe;
    const conn = f.block.conn;
    const quadratic = tbl !== null && tbl[(f.face[0] << 3) | f.face[1]] >= 0;
    const loop = quadratic ? faceBoundaryLoop(f) : f.face.map((k) => conn[base + k]);
    if (quadratic && faceIsCurved(nodes, loop)) {
      const n = loop.length;
      for (let j = 0; j < n; j += 2) pushTri(loop[(j - 1 + n) % n], loop[j], loop[j + 1]);
      for (let j = 3; j + 2 < n; j += 2) pushTri(loop[1], loop[j], loop[j + 2]);
    } else {
      const corners = quadratic ? loop.filter((_, j) => j % 2 === 0) : loop;
      for (let k = 1; k + 1 < corners.length; k++) pushTri(corners[0], corners[k], corners[k + 1]);
    }
  }
  return new Float32Array(out);
}

/** Exact enclosed volume of a closed triangle soup (divergence theorem, origin-shifted for precision). */
export function signedSoupVolume(positions: Float32Array): number {
  if (positions.length < 9) return 0;
  const rx = positions[0];
  const ry = positions[1];
  const rz = positions[2];
  let v6 = 0;
  for (let i = 0; i + 8 < positions.length; i += 9) {
    const ax = positions[i] - rx;
    const ay = positions[i + 1] - ry;
    const az = positions[i + 2] - rz;
    const bx = positions[i + 3] - rx;
    const by = positions[i + 4] - ry;
    const bz = positions[i + 5] - rz;
    const cx = positions[i + 6] - rx;
    const cy = positions[i + 7] - ry;
    const cz = positions[i + 8] - rz;
    v6 += ax * (by * cz - bz * cy) + ay * (bz * cx - bx * cz) + az * (bx * cy - by * cx);
  }
  return Math.abs(v6) / 6;
}

// --- Compact flat-array AABB-BVH -----------------------------------------------------------------

/** Exact squared distance from point P to triangle ABC (Ericson, Real-Time Collision Detection §5.1.5). */
function pointTriangleDistSq(
  px: number, py: number, pz: number,
  ax: number, ay: number, az: number,
  bx: number, by: number, bz: number,
  cx: number, cy: number, cz: number,
): number {
  const abx = bx - ax, aby = by - ay, abz = bz - az;
  const acx = cx - ax, acy = cy - ay, acz = cz - az;
  const apx = px - ax, apy = py - ay, apz = pz - az;

  const d1 = abx * apx + aby * apy + abz * apz;
  const d2 = acx * apx + acy * apy + acz * apz;
  if (d1 <= 0 && d2 <= 0) return apx * apx + apy * apy + apz * apz;

  const bpx = px - bx, bpy = py - by, bpz = pz - bz;
  const d3 = abx * bpx + aby * bpy + abz * bpz;
  const d4 = acx * bpx + acy * bpy + acz * bpz;
  if (d3 >= 0 && d4 <= d3) return bpx * bpx + bpy * bpy + bpz * bpz;

  const vc = d1 * d4 - d3 * d2;
  if (vc <= 0 && d1 >= 0 && d3 <= 0) {
    const v = d1 / (d1 - d3);
    const dx = px - (ax + v * abx);
    const dy = py - (ay + v * aby);
    const dz = pz - (az + v * abz);
    return dx * dx + dy * dy + dz * dz;
  }

  const cpx = px - cx, cpy = py - cy, cpz = pz - cz;
  const d5 = abx * cpx + aby * cpy + abz * cpz;
  const d6 = acx * cpx + acy * cpy + acz * cpz;
  if (d6 >= 0 && d5 <= d6) return cpx * cpx + cpy * cpy + cpz * cpz;

  const vb = d5 * d2 - d1 * d6;
  if (vb <= 0 && d2 >= 0 && d6 <= 0) {
    const w = d2 / (d2 - d6);
    const dx = px - (ax + w * acx);
    const dy = py - (ay + w * acy);
    const dz = pz - (az + w * acz);
    return dx * dx + dy * dy + dz * dz;
  }

  const va = d3 * d6 - d5 * d4;
  if (va <= 0 && d4 - d3 >= 0 && d5 - d6 >= 0) {
    const w = (d4 - d3) / (d4 - d3 + (d5 - d6));
    const dx = px - (bx + w * (cx - bx));
    const dy = py - (by + w * (cy - by));
    const dz = pz - (bz + w * (cz - bz));
    return dx * dx + dy * dy + dz * dz;
  }

  const denom = 1 / (va + vb + vc);
  const v = vb * denom;
  const w = vc * denom;
  const dx = px - (ax + abx * v + acx * w);
  const dy = py - (ay + aby * v + acy * w);
  const dz = pz - (az + abz * v + acz * w);
  return dx * dx + dy * dy + dz * dz;
}

function pointBoxDistSq(
  px: number, py: number, pz: number,
  minX: number, minY: number, minZ: number,
  maxX: number, maxY: number, maxZ: number,
): number {
  let d2 = 0;
  if (px < minX) { const d = minX - px; d2 += d * d; } else if (px > maxX) { const d = px - maxX; d2 += d * d; }
  if (py < minY) { const d = minY - py; d2 += d * d; } else if (py > maxY) { const d = py - maxY; d2 += d * d; }
  if (pz < minZ) { const d = minZ - pz; d2 += d * d; } else if (pz > maxZ) { const d = pz - maxZ; d2 += d * d; }
  return d2;
}

const LEAF_MAX = 6;

export class TriangleBvh {
  readonly positions: Float32Array;
  readonly triCount: number;
  readonly bounds: readonly [number, number, number, number, number, number];
  private readonly order: Int32Array;
  private readonly minX: Float32Array;
  private readonly minY: Float32Array;
  private readonly minZ: Float32Array;
  private readonly maxX: Float32Array;
  private readonly maxY: Float32Array;
  private readonly maxZ: Float32Array;
  /** `>= 0`: left child node index; `< 0`: leaf starting at `-(left + 1)` in `order`. */
  private readonly left: Int32Array;
  /** Internal: right child node index; leaf: triangle count. */
  private readonly right: Int32Array;
  private readonly nodeCount: number;
  private readonly stack = new Int32Array(128);

  constructor(positions: Float32Array) {
    this.positions = positions;
    const n = Math.floor(positions.length / 9);
    this.triCount = n;
    this.order = new Int32Array(n);
    if (n === 0) {
      this.bounds = [0, 0, 0, 0, 0, 0];
      this.minX = new Float32Array(0);
      this.minY = new Float32Array(0);
      this.minZ = new Float32Array(0);
      this.maxX = new Float32Array(0);
      this.maxY = new Float32Array(0);
      this.maxZ = new Float32Array(0);
      this.left = new Int32Array(0);
      this.right = new Int32Array(0);
      this.nodeCount = 0;
      return;
    }

    const tMinX = new Float32Array(n);
    const tMinY = new Float32Array(n);
    const tMinZ = new Float32Array(n);
    const tMaxX = new Float32Array(n);
    const tMaxY = new Float32Array(n);
    const tMaxZ = new Float32Array(n);
    const cX = new Float32Array(n);
    const cY = new Float32Array(n);
    const cZ = new Float32Array(n);

    for (let i = 0; i < n; i++) {
      this.order[i] = i;
      const o = i * 9;
      const ax = positions[o], ay = positions[o + 1], az = positions[o + 2];
      const bx = positions[o + 3], by = positions[o + 4], bz = positions[o + 5];
      const cx = positions[o + 6], cy = positions[o + 7], cz = positions[o + 8];
      tMinX[i] = ax < bx ? (ax < cx ? ax : cx) : (bx < cx ? bx : cx);
      tMinY[i] = ay < by ? (ay < cy ? ay : cy) : (by < cy ? by : cy);
      tMinZ[i] = az < bz ? (az < cz ? az : cz) : (bz < cz ? bz : cz);
      tMaxX[i] = ax > bx ? (ax > cx ? ax : cx) : (bx > cx ? bx : cx);
      tMaxY[i] = ay > by ? (ay > cy ? ay : cy) : (by > cy ? by : cy);
      tMaxZ[i] = az > bz ? (az > cz ? az : cz) : (bz > cz ? bz : cz);
      cX[i] = (ax + bx + cx) / 3;
      cY[i] = (ay + by + cy) / 3;
      cZ[i] = (az + bz + cz) / 3;
    }

    const maxNodes = Math.max(1, 2 * n);
    this.minX = new Float32Array(maxNodes);
    this.minY = new Float32Array(maxNodes);
    this.minZ = new Float32Array(maxNodes);
    this.maxX = new Float32Array(maxNodes);
    this.maxY = new Float32Array(maxNodes);
    this.maxZ = new Float32Array(maxNodes);
    this.left = new Int32Array(maxNodes);
    this.right = new Int32Array(maxNodes);

    let nextNode = 0;
    const ord = this.order;

    const build = (start: number, count: number): number => {
      const idx = nextNode++;
      let bMinX = Infinity, bMinY = Infinity, bMinZ = Infinity;
      let bMaxX = -Infinity, bMaxY = -Infinity, bMaxZ = -Infinity;
      let cMinX = Infinity, cMinY = Infinity, cMinZ = Infinity;
      let cMaxX = -Infinity, cMaxY = -Infinity, cMaxZ = -Infinity;
      for (let i = start; i < start + count; i++) {
        const t = ord[i];
        if (tMinX[t] < bMinX) bMinX = tMinX[t];
        if (tMinY[t] < bMinY) bMinY = tMinY[t];
        if (tMinZ[t] < bMinZ) bMinZ = tMinZ[t];
        if (tMaxX[t] > bMaxX) bMaxX = tMaxX[t];
        if (tMaxY[t] > bMaxY) bMaxY = tMaxY[t];
        if (tMaxZ[t] > bMaxZ) bMaxZ = tMaxZ[t];
        const x = cX[t], y = cY[t], z = cZ[t];
        if (x < cMinX) cMinX = x; if (x > cMaxX) cMaxX = x;
        if (y < cMinY) cMinY = y; if (y > cMaxY) cMaxY = y;
        if (z < cMinZ) cMinZ = z; if (z > cMaxZ) cMaxZ = z;
      }
      this.minX[idx] = bMinX;
      this.minY[idx] = bMinY;
      this.minZ[idx] = bMinZ;
      this.maxX[idx] = bMaxX;
      this.maxY[idx] = bMaxY;
      this.maxZ[idx] = bMaxZ;

      if (count <= LEAF_MAX) {
        this.left[idx] = -(start + 1);
        this.right[idx] = count;
        return idx;
      }

      const ex = cMaxX - cMinX;
      const ey = cMaxY - cMinY;
      const ez = cMaxZ - cMinZ;
      const maxExtent = ex >= ey && ex >= ez ? ex : ey >= ez ? ey : ez;
      if (maxExtent <= 1e-15) {
        const mid = start + (count >> 1);
        this.left[idx] = build(start, mid - start);
        this.right[idx] = build(mid, start + count - mid);
        return idx;
      }

      const cent = ex >= ey && ex >= ez ? cX : ey >= ez ? cY : cZ;
      const split = ex >= ey && ex >= ez ? (cMinX + cMaxX) * 0.5 : ey >= ez ? (cMinY + cMaxY) * 0.5 : (cMinZ + cMaxZ) * 0.5;
      let i = start;
      let j = start + count - 1;
      while (i <= j) {
        if (cent[ord[i]] < split) i++;
        else {
          const tmp = ord[i];
          ord[i] = ord[j];
          ord[j] = tmp;
          j--;
        }
      }
      let leftCount = i - start;
      if (leftCount === 0 || leftCount === count) leftCount = count >> 1;
      this.left[idx] = build(start, leftCount);
      this.right[idx] = build(start + leftCount, count - leftCount);
      return idx;
    };

    build(0, n);
    this.nodeCount = nextNode;
    this.bounds = [this.minX[0], this.minY[0], this.minZ[0], this.maxX[0], this.maxY[0], this.maxZ[0]];
  }

  /** Exact unsigned Euclidean distance from `(px, py, pz)` to the nearest triangle in the BVH. */
  closestDistance(px: number, py: number, pz: number): number {
    if (this.nodeCount === 0) return Infinity;
    const pos = this.positions;
    const ord = this.order;
    const minX = this.minX, minY = this.minY, minZ = this.minZ;
    const maxX = this.maxX, maxY = this.maxY, maxZ = this.maxZ;
    const leftArr = this.left, rightArr = this.right;
    const stack = this.stack;

    let bestSq = Infinity;
    let sp = 0;
    stack[sp++] = 0;

    while (sp > 0) {
      const idx = stack[--sp];
      const boxD2 = pointBoxDistSq(px, py, pz, minX[idx], minY[idx], minZ[idx], maxX[idx], maxY[idx], maxZ[idx]);
      if (boxD2 >= bestSq) continue;

      const l = leftArr[idx];
      if (l < 0) {
        const start = -(l + 1);
        const end = start + rightArr[idx];
        for (let k = start; k < end; k++) {
          const o = ord[k] * 9;
          const d2 = pointTriangleDistSq(
            px, py, pz,
            pos[o], pos[o + 1], pos[o + 2],
            pos[o + 3], pos[o + 4], pos[o + 5],
            pos[o + 6], pos[o + 7], pos[o + 8],
          );
          if (d2 < bestSq) bestSq = d2;
        }
      } else {
        const r = rightArr[idx];
        const dl = pointBoxDistSq(px, py, pz, minX[l], minY[l], minZ[l], maxX[l], maxY[l], maxZ[l]);
        const dr = pointBoxDistSq(px, py, pz, minX[r], minY[r], minZ[r], maxX[r], maxY[r], maxZ[r]);
        // Push farther child first so nearer child pops first and tightens `bestSq`.
        if (dl < dr) {
          if (dr < bestSq) stack[sp++] = r;
          if (dl < bestSq) stack[sp++] = l;
        } else {
          if (dl < bestSq) stack[sp++] = l;
          if (dr < bestSq) stack[sp++] = r;
        }
      }
    }
    return Math.sqrt(bestSq);
  }

  /**
   * Sorted forward ray-triangle intersection distances `t > 0` for `origin + t * dir`.
   * Suitable for parity inside/outside checks and 2D scanline slab integration.
   */
  rayIntervals(origin: Vec3, dir: Vec3): number[] {
    if (this.nodeCount === 0) return [];
    const ox = origin[0], oy = origin[1], oz = origin[2];
    const dx = dir[0], dy = dir[1], dz = dir[2];
    const invX = Math.abs(dx) > 1e-18 ? 1 / dx : Infinity;
    const invY = Math.abs(dy) > 1e-18 ? 1 / dy : Infinity;
    const invZ = Math.abs(dz) > 1e-18 ? 1 / dz : Infinity;

    const pos = this.positions;
    const ord = this.order;
    const minX = this.minX, minY = this.minY, minZ = this.minZ;
    const maxX = this.maxX, maxY = this.maxY, maxZ = this.maxZ;
    const leftArr = this.left, rightArr = this.right;
    const stack = this.stack;

    const hits: number[] = [];
    let sp = 0;
    stack[sp++] = 0;

    while (sp > 0) {
      const idx = stack[--sp];

      // Ray-AABB slab test
      let tmin = -Infinity;
      let tmax = Infinity;
      if (invX === Infinity) {
        if (ox < minX[idx] || ox > maxX[idx]) continue;
      } else {
        let t1 = (minX[idx] - ox) * invX;
        let t2 = (maxX[idx] - ox) * invX;
        if (t1 > t2) { const tmp = t1; t1 = t2; t2 = tmp; }
        if (t1 > tmin) tmin = t1;
        if (t2 < tmax) tmax = t2;
        if (tmin > tmax) continue;
      }
      if (invY === Infinity) {
        if (oy < minY[idx] || oy > maxY[idx]) continue;
      } else {
        let t1 = (minY[idx] - oy) * invY;
        let t2 = (maxY[idx] - oy) * invY;
        if (t1 > t2) { const tmp = t1; t1 = t2; t2 = tmp; }
        if (t1 > tmin) tmin = t1;
        if (t2 < tmax) tmax = t2;
        if (tmin > tmax) continue;
      }
      if (invZ === Infinity) {
        if (oz < minZ[idx] || oz > maxZ[idx]) continue;
      } else {
        let t1 = (minZ[idx] - oz) * invZ;
        let t2 = (maxZ[idx] - oz) * invZ;
        if (t1 > t2) { const tmp = t1; t1 = t2; t2 = tmp; }
        if (t1 > tmin) tmin = t1;
        if (t2 < tmax) tmax = t2;
        if (tmin > tmax) continue;
      }
      if (tmax <= 1e-12) continue;

      const l = leftArr[idx];
      if (l < 0) {
        const start = -(l + 1);
        const end = start + rightArr[idx];
        for (let k = start; k < end; k++) {
          const o = ord[k] * 9;
          const ax = pos[o], ay = pos[o + 1], az = pos[o + 2];
          const e1x = pos[o + 3] - ax, e1y = pos[o + 4] - ay, e1z = pos[o + 5] - az;
          const e2x = pos[o + 6] - ax, e2y = pos[o + 7] - ay, e2z = pos[o + 8] - az;
          const px = dy * e2z - dz * e2y;
          const py = dz * e2x - dx * e2z;
          const pz = dx * e2y - dy * e2x;
          const det = e1x * px + e1y * py + e1z * pz;
          if (det > -1e-15 && det < 1e-15) continue;
          const inv = 1 / det;
          const tx = ox - ax, ty = oy - ay, tz = oz - az;
          const u = (tx * px + ty * py + tz * pz) * inv;
          if (u < 0 || u > 1) continue;
          const qx = ty * e1z - tz * e1y;
          const qy = tz * e1x - tx * e1z;
          const qz = tx * e1y - ty * e1x;
          const v = (dx * qx + dy * qy + dz * qz) * inv;
          if (v < 0 || u + v > 1) continue;
          const t = (e2x * qx + e2y * qy + e2z * qz) * inv;
          if (t > 1e-12) hits.push(t);
        }
      } else {
        stack[sp++] = rightArr[idx];
        stack[sp++] = l;
      }
    }
    if (hits.length > 1) hits.sort((a, b) => a - b);
    return hits;
  }

  /**
   * Signed enter/exit ray intervals along `origin + t * dir` (`t > 0`), using Möller-Trumbore
   * `det = dot(e1, dir × e2) = -dot(dir, e1 × e2)`: for outward-oriented closed meshes, `det > 0`
   * enters the solid and `det < 0` exits. Deduplicating coincident same-sign hits on shared edges
   * prevents parity flips across empty cavities on axis-aligned plates.
   */
  raySignedIntervals(origin: Vec3, dir: Vec3): Interval[] {
    if (this.triCount === 0) return [];
    const ox = origin[0], oy = origin[1], oz = origin[2];
    const dx = dir[0], dy = dir[1], dz = dir[2];
    const invX = dx !== 0 ? 1 / dx : Infinity;
    const invY = dy !== 0 ? 1 / dy : Infinity;
    const invZ = dz !== 0 ? 1 / dz : Infinity;
    const pos = this.positions;
    const ord = this.order;
    const minX = this.minX, minY = this.minY, minZ = this.minZ;
    const maxX = this.maxX, maxY = this.maxY, maxZ = this.maxZ;
    const leftArr = this.left, rightArr = this.right;
    const stack = this.stack;

    const hitsT: number[] = [];
    const hitsEnter: number[] = [];
    let sp = 0;
    stack[sp++] = 0;

    while (sp > 0) {
      const idx = stack[--sp];
      let tmin = -Infinity;
      let tmax = Infinity;
      if (invX === Infinity) {
        if (ox < minX[idx] || ox > maxX[idx]) continue;
      } else {
        let t1 = (minX[idx] - ox) * invX;
        let t2 = (maxX[idx] - ox) * invX;
        if (t1 > t2) { const tmp = t1; t1 = t2; t2 = tmp; }
        if (t1 > tmin) tmin = t1;
        if (t2 < tmax) tmax = t2;
        if (tmin > tmax) continue;
      }
      if (invY === Infinity) {
        if (oy < minY[idx] || oy > maxY[idx]) continue;
      } else {
        let t1 = (minY[idx] - oy) * invY;
        let t2 = (maxY[idx] - oy) * invY;
        if (t1 > t2) { const tmp = t1; t1 = t2; t2 = tmp; }
        if (t1 > tmin) tmin = t1;
        if (t2 < tmax) tmax = t2;
        if (tmin > tmax) continue;
      }
      if (invZ === Infinity) {
        if (oz < minZ[idx] || oz > maxZ[idx]) continue;
      } else {
        let t1 = (minZ[idx] - oz) * invZ;
        let t2 = (maxZ[idx] - oz) * invZ;
        if (t1 > t2) { const tmp = t1; t1 = t2; t2 = tmp; }
        if (t1 > tmin) tmin = t1;
        if (t2 < tmax) tmax = t2;
        if (tmin > tmax) continue;
      }
      if (tmax <= 1e-12) continue;

      const l = leftArr[idx];
      if (l < 0) {
        const start = -(l + 1);
        const end = start + rightArr[idx];
        for (let k = start; k < end; k++) {
          const o = ord[k] * 9;
          const ax = pos[o], ay = pos[o + 1], az = pos[o + 2];
          const e1x = pos[o + 3] - ax, e1y = pos[o + 4] - ay, e1z = pos[o + 5] - az;
          const e2x = pos[o + 6] - ax, e2y = pos[o + 7] - ay, e2z = pos[o + 8] - az;
          const px = dy * e2z - dz * e2y;
          const py = dz * e2x - dx * e2z;
          const pz = dx * e2y - dy * e2x;
          const det = e1x * px + e1y * py + e1z * pz;
          if (det > -1e-15 && det < 1e-15) continue;
          const inv = 1 / det;
          const tx = ox - ax, ty = oy - ay, tz = oz - az;
          const u = (tx * px + ty * py + tz * pz) * inv;
          if (u < 0 || u > 1) continue;
          const qx = ty * e1z - tz * e1y;
          const qy = tz * e1x - tx * e1z;
          const qz = tx * e1y - ty * e1x;
          const v = (dx * qx + dy * qy + dz * qz) * inv;
          if (v < 0 || u + v > 1) continue;
          const t = (e2x * qx + e2y * qy + e2z * qz) * inv;
          if (t > 1e-12) {
            hitsT.push(t);
            hitsEnter.push(det > 0 ? 1 : -1);
          }
        }
      } else {
        stack[sp++] = rightArr[idx];
        stack[sp++] = l;
      }
    }

    const n = hitsT.length;
    if (n < 2) return [];
    const idx = new Int32Array(n);
    for (let i = 0; i < n; i++) idx[i] = i;
    idx.sort((a, b) => hitsT[a] - hitsT[b]);

    // Check if the solid has consistent outward winding (first hit enters); if inverted, flip signs.
    const firstSign = hitsEnter[idx[0]];
    const signFlip = firstSign < 0 ? -1 : 1;

    const out: Interval[] = [];
    let depth = 0;
    let startT = 0;
    let prevT = -Infinity;
    let prevEv = 0;
    for (let k = 0; k < n; k++) {
      const i = idx[k];
      const t = hitsT[i];
      const ev = hitsEnter[i] * signFlip;
      // Deduplicate coincident hits of the same orientation on shared triangle edges.
      if (ev === prevEv && t - prevT < 1e-8) continue;
      prevT = t;
      prevEv = ev;
      if (ev > 0) {
        if (depth === 0) startT = t;
        depth++;
      } else {
        if (depth > 0) {
          depth--;
          if (depth === 0 && t > startT + 1e-12) out.push([startT, t]);
        }
      }
    }
    return out;
  }
}

// Three fixed irrational directions for robust majority-vote inside/outside parity.
const PARITY_DIRS: readonly Vec3[] = [
  [0.847998304005088, 0.3153816239303152, 0.4240797848050891],
  [-0.3713906763541037, 0.8703882797784892, 0.3232540919129457],
  [0.29488391230979427, -0.4423258684646914, 0.847052041098261],
];

/** Exact parity inside/outside test against a closed BVH using irrational ray directions. */
function isPointInsideBvh(bvh: TriangleBvh, px: number, py: number, pz: number): boolean {
  if (bvh.triCount === 0) return false;
  const b = bvh.bounds;
  if (px < b[0] || px > b[3] || py < b[1] || py > b[4] || pz < b[2] || pz > b[5]) return false;
  const o: Vec3 = [px, py, pz];
  const h0 = bvh.rayIntervals(o, PARITY_DIRS[0]).length & 1;
  const h1 = bvh.rayIntervals(o, PARITY_DIRS[1]).length & 1;
  if (h0 === h1) return h0 === 1;
  return (bvh.rayIntervals(o, PARITY_DIRS[2]).length & 1) === 1;
}

// --- Adaptive triangle subdivision ---------------------------------------------------------------

export interface SubdividedSoup {
  readonly positions: Float32Array;
  readonly bodyIdx?: Int32Array;
}

/**
 * Breadth-first longest-edge bisection of a triangle soup until every triangle's longest edge
 * is `<= maxEdge` or the triangle budget `maxTris` is reached. Optionally tracks per-triangle
 * `bodyIdx` through splits.
 */
export function subdivideSoup(
  positions: Float32Array,
  maxEdge: number,
  maxTris = 36_000,
  bodyIdx?: Int32Array,
): SubdividedSoup {
  const initTris = Math.floor(positions.length / 9);
  if (initTris === 0 || maxEdge <= 0 || initTris >= maxTris) {
    return bodyIdx ? { positions, bodyIdx } : { positions };
  }
  const maxEdgeSq = maxEdge * maxEdge;
  let curPos = positions;
  let curBody = bodyIdx;
  let curCount = initTris;

  for (let pass = 0; pass < 16 && curCount < maxTris; pass++) {
    // Identify triangles needing a split in this pass.
    const splitMask = new Uint8Array(curCount);
    let toSplit = 0;
    for (let i = 0; i < curCount; i++) {
      const o = i * 9;
      const ax = curPos[o], ay = curPos[o + 1], az = curPos[o + 2];
      const bx = curPos[o + 3], by = curPos[o + 4], bz = curPos[o + 5];
      const cx = curPos[o + 6], cy = curPos[o + 7], cz = curPos[o + 8];
      const ab = (bx - ax) ** 2 + (by - ay) ** 2 + (bz - az) ** 2;
      const bc = (cx - bx) ** 2 + (cy - by) ** 2 + (cz - bz) ** 2;
      const ca = (ax - cx) ** 2 + (ay - cy) ** 2 + (az - cz) ** 2;
      if (ab > maxEdgeSq || bc > maxEdgeSq || ca > maxEdgeSq) {
        splitMask[i] = 1;
        toSplit++;
      }
    }
    if (toSplit === 0) break;

    const budget = maxTris - curCount;
    if (toSplit > budget) {
      // Pick the `budget` triangles with the largest longest edge so resolution stays balanced.
      const candidates: { idx: number; lenSq: number }[] = [];
      for (let i = 0; i < curCount; i++) {
        if (!splitMask[i]) continue;
        const o = i * 9;
        const ax = curPos[o], ay = curPos[o + 1], az = curPos[o + 2];
        const bx = curPos[o + 3], by = curPos[o + 4], bz = curPos[o + 5];
        const cx = curPos[o + 6], cy = curPos[o + 7], cz = curPos[o + 8];
        const ab = (bx - ax) ** 2 + (by - ay) ** 2 + (bz - az) ** 2;
        const bc = (cx - bx) ** 2 + (cy - by) ** 2 + (cz - bz) ** 2;
        const ca = (ax - cx) ** 2 + (ay - cy) ** 2 + (az - cz) ** 2;
        candidates.push({ idx: i, lenSq: Math.max(ab, bc, ca) });
      }
      candidates.sort((a, b) => b.lenSq - a.lenSq);
      splitMask.fill(0);
      for (let k = 0; k < budget; k++) splitMask[candidates[k].idx] = 1;
      toSplit = budget;
    }

    const nextCount = curCount + toSplit;
    const nextPos = new Float32Array(nextCount * 9);
    const nextBody = curBody ? new Int32Array(nextCount) : undefined;
    let dst = 0;

    for (let i = 0; i < curCount; i++) {
      const o = i * 9;
      const ax = curPos[o], ay = curPos[o + 1], az = curPos[o + 2];
      const bx = curPos[o + 3], by = curPos[o + 4], bz = curPos[o + 5];
      const cx = curPos[o + 6], cy = curPos[o + 7], cz = curPos[o + 8];
      if (!splitMask[i]) {
        const d = dst * 9;
        nextPos[d] = ax; nextPos[d + 1] = ay; nextPos[d + 2] = az;
        nextPos[d + 3] = bx; nextPos[d + 4] = by; nextPos[d + 5] = bz;
        nextPos[d + 6] = cx; nextPos[d + 7] = cy; nextPos[d + 8] = cz;
        if (nextBody && curBody) nextBody[dst] = curBody[i];
        dst++;
        continue;
      }

      const ab = (bx - ax) ** 2 + (by - ay) ** 2 + (bz - az) ** 2;
      const bc = (cx - bx) ** 2 + (cy - by) ** 2 + (cz - bz) ** 2;
      const ca = (ax - cx) ** 2 + (ay - cy) ** 2 + (az - cz) ** 2;
      const d1 = dst * 9;
      const d2 = (dst + 1) * 9;
      if (ab >= bc && ab >= ca) {
        const mx = (ax + bx) * 0.5, my = (ay + by) * 0.5, mz = (az + bz) * 0.5;
        nextPos[d1] = ax; nextPos[d1 + 1] = ay; nextPos[d1 + 2] = az;
        nextPos[d1 + 3] = mx; nextPos[d1 + 4] = my; nextPos[d1 + 5] = mz;
        nextPos[d1 + 6] = cx; nextPos[d1 + 7] = cy; nextPos[d1 + 8] = cz;
        nextPos[d2] = mx; nextPos[d2 + 1] = my; nextPos[d2 + 2] = mz;
        nextPos[d2 + 3] = bx; nextPos[d2 + 4] = by; nextPos[d2 + 5] = bz;
        nextPos[d2 + 6] = cx; nextPos[d2 + 7] = cy; nextPos[d2 + 8] = cz;
      } else if (bc >= ca) {
        const mx = (bx + cx) * 0.5, my = (by + cy) * 0.5, mz = (bz + cz) * 0.5;
        nextPos[d1] = ax; nextPos[d1 + 1] = ay; nextPos[d1 + 2] = az;
        nextPos[d1 + 3] = bx; nextPos[d1 + 4] = by; nextPos[d1 + 5] = bz;
        nextPos[d1 + 6] = mx; nextPos[d1 + 7] = my; nextPos[d1 + 8] = mz;
        nextPos[d2] = ax; nextPos[d2 + 1] = ay; nextPos[d2 + 2] = az;
        nextPos[d2 + 3] = mx; nextPos[d2 + 4] = my; nextPos[d2 + 5] = mz;
        nextPos[d2 + 6] = cx; nextPos[d2 + 7] = cy; nextPos[d2 + 8] = cz;
      } else {
        const mx = (cx + ax) * 0.5, my = (cy + ay) * 0.5, mz = (cz + az) * 0.5;
        nextPos[d1] = ax; nextPos[d1 + 1] = ay; nextPos[d1 + 2] = az;
        nextPos[d1 + 3] = bx; nextPos[d1 + 4] = by; nextPos[d1 + 5] = bz;
        nextPos[d1 + 6] = mx; nextPos[d1 + 7] = my; nextPos[d1 + 8] = mz;
        nextPos[d2] = mx; nextPos[d2 + 1] = my; nextPos[d2 + 2] = mz;
        nextPos[d2 + 3] = bx; nextPos[d2 + 4] = by; nextPos[d2 + 5] = bz;
        nextPos[d2 + 6] = cx; nextPos[d2 + 7] = cy; nextPos[d2 + 8] = cz;
      }
      if (nextBody && curBody) {
        nextBody[dst] = curBody[i];
        nextBody[dst + 1] = curBody[i];
      }
      dst += 2;
    }

    curPos = nextPos;
    curBody = nextBody;
    curCount = nextCount;
  }

  return curBody ? { positions: curPos, bodyIdx: curBody } : { positions: curPos };
}

// --- 1D interval set operations (for scanline ray-slab union & intersection) ---------------------

type Interval = [number, number];

function hitsToIntervals(hits: readonly number[]): Interval[] {
  const out: Interval[] = [];
  for (let i = 0; i + 1 < hits.length; i += 2) {
    const a = hits[i];
    const b = hits[i + 1];
    if (b > a + 1e-12) out.push([a, b]);
  }
  return out;
}

function mergeIntervals(intervals: Interval[]): Interval[] {
  if (intervals.length <= 1) return intervals;
  intervals.sort((a, b) => a[0] - b[0]);
  const out: Interval[] = [intervals[0]];
  for (let i = 1; i < intervals.length; i++) {
    const prev = out[out.length - 1];
    const cur = intervals[i];
    if (cur[0] <= prev[1] + 1e-12) {
      if (cur[1] > prev[1]) prev[1] = cur[1];
    } else {
      out.push(cur);
    }
  }
  return out;
}

function intervalsLength(iv: readonly Interval[]): number {
  let sum = 0;
  for (let i = 0; i < iv.length; i++) sum += iv[i][1] - iv[i][0];
  return sum;
}

function intersectLength(a: readonly Interval[], b: readonly Interval[]): number {
  let i = 0;
  let j = 0;
  let sum = 0;
  while (i < a.length && j < b.length) {
    const lo = a[i][0] > b[j][0] ? a[i][0] : b[j][0];
    const hi = a[i][1] < b[j][1] ? a[i][1] : b[j][1];
    if (hi > lo) sum += hi - lo;
    if (a[i][1] < b[j][1]) i++;
    else j++;
  }
  return sum;
}

// --- Verify Diff data structures & engine --------------------------------------------------------

export interface VerifyBodySummary {
  readonly name: string;
  readonly originalVolume: number;
  readonly missingVolume: number;
  readonly maxDeviationMm: number;
  readonly meanDeviationMm: number;
  readonly centroid: Vec3;
}

export interface VerifyHotspot {
  readonly kind: "filled" | "missing";
  readonly deviationMm: number;
  readonly point: Vec3;
  readonly body?: string;
}

export interface VerifyDiffInput {
  readonly origBodies: readonly { readonly name: string; readonly positions: Float32Array }[];
  readonly meshPositions: Float32Array;
  readonly meshVolumeOverride?: number;
  readonly gridRes?: number;
  readonly maxSubdivTris?: number;
}

export interface VerifyDiffData {
  /** Sum of individual signed original body volumes (m^3). */
  readonly originalBodiesVolume: number;
  /** Union volume of original bodies (m^3, overlapping regions counted once). */
  readonly originalUnionVolume: number;
  /** Volume of the meshed model (m^3). */
  readonly meshVolume: number;
  /** Intersection volume `orig ∩ mesh` (m^3). */
  readonly overlapVolume: number;
  /** Filled-in / excess volume `mesh \ orig` (m^3). */
  readonly addedVolume: number;
  /** Missing volume `orig \ mesh` (m^3). */
  readonly missingVolume: number;
  /** `meshVolume - originalUnionVolume` (m^3). */
  readonly netDeltaVolume: number;
  /** Filled-in volume as % of `originalUnionVolume`. */
  readonly addedPct: number;
  /** Missing volume as % of `originalUnionVolume`. */
  readonly missingPct: number;
  /** Intersection-over-Union `|orig ∩ mesh| / |orig ∪ mesh|` in `[0, 1]`. */
  readonly iou: number;

  readonly maxOrigToMeshMm: number;
  readonly p99OrigToMeshMm: number;
  readonly meanOrigToMeshMm: number;
  readonly maxMeshToOrigMm: number;
  readonly p99MeshToOrigMm: number;
  readonly meanMeshToOrigMm: number;
  readonly hausdorffMm: number;

  /** Subdivided original surface triangle soup (9 floats per tri). */
  readonly origPositions: Float32Array;
  /** Unsigned distance from each subdivided original tri centroid to mesh surface (metres). */
  readonly origDist: Float32Array;
  /** `-1`: outside mesh (missing), `+1`: inside mesh (covered/filled-over). */
  readonly origSign: Int8Array;
  /** Index into `bodies` for each subdivided original triangle. */
  readonly origBodyIdx: Int32Array;

  /** Subdivided mesh exterior triangle soup (9 floats per tri). */
  readonly meshPositions: Float32Array;
  /** Unsigned distance from each subdivided mesh tri centroid to original surface (metres). */
  readonly meshDist: Float32Array;
  /** `+1`: outside orig (filled-in/excess), `-1`: inside orig (recessed/undercut). */
  readonly meshSign: Int8Array;

  readonly bodies: readonly VerifyBodySummary[];
  readonly hotspots: readonly VerifyHotspot[];
}

function triArea(p: Float32Array, o: number): number {
  const e1x = p[o + 3] - p[o], e1y = p[o + 4] - p[o + 1], e1z = p[o + 5] - p[o + 2];
  const e2x = p[o + 6] - p[o], e2y = p[o + 7] - p[o + 1], e2z = p[o + 8] - p[o + 2];
  const cx = e1y * e2z - e1z * e2y;
  const cy = e1z * e2x - e1x * e2z;
  const cz = e1x * e2y - e1y * e2x;
  return 0.5 * Math.hypot(cx, cy, cz);
}

function weightedStatsMm(dist: Float32Array, areas: Float32Array): { max: number; p99: number; mean: number } {
  const n = dist.length;
  if (n === 0) return { max: 0, p99: 0, mean: 0 };
  let max = 0;
  let areaSum = 0;
  let weightedSum = 0;
  const active: number[] = [];
  for (let i = 0; i < n; i++) {
    const a = areas[i];
    if (a <= 0) continue;
    const d = dist[i];
    if (d > max) max = d;
    areaSum += a;
    weightedSum += d * a;
    active.push(i);
  }
  if (!active.length) return { max: 0, p99: 0, mean: 0 };
  const mean = areaSum > 0 ? weightedSum / areaSum : 0;

  // Area-weighted 99th percentile.
  active.sort((a, b) => dist[a] - dist[b]);
  const target = areaSum * 0.99;
  let acc = 0;
  let p99 = max;
  for (let k = 0; k < active.length; k++) {
    const i = active[k];
    acc += areas[i];
    if (acc >= target) {
      p99 = dist[i];
      break;
    }
  }
  return { max: max * 1000, p99: p99 * 1000, mean: mean * 1000 };
}

function boundsOfSoup(positions: Float32Array, out: [number, number, number, number, number, number]): void {
  for (let i = 0; i + 2 < positions.length; i += 3) {
    const x = positions[i], y = positions[i + 1], z = positions[i + 2];
    if (x < out[0]) out[0] = x; if (x > out[3]) out[3] = x;
    if (y < out[1]) out[1] = y; if (y > out[4]) out[4] = y;
    if (z < out[2]) out[2] = z; if (z > out[5]) out[5] = z;
  }
}

/**
 * Compute full volume diff and bidirectional geometric surface deviation between original input
 * bodies and the final exterior mesh surface.
 */
export function computeVerifyDiff(input: VerifyDiffInput): VerifyDiffData {
  const { origBodies, meshPositions: rawMeshPositions, meshVolumeOverride, gridRes = 128, maxSubdivTris = 36_000 } = input;

  // 1. Per-body exact signed volumes, BVHs, and combined original soup.
  const bodyCount = origBodies.length;
  const origBodyVols = new Float64Array(bodyCount);
  const origBodyBvhs: TriangleBvh[] = [];
  let totalOrigFloats = 0;
  let originalBodiesVolume = 0;
  const combinedBounds: [number, number, number, number, number, number] = [Infinity, Infinity, Infinity, -Infinity, -Infinity, -Infinity];

  for (let b = 0; b < bodyCount; b++) {
    const pos = origBodies[b].positions;
    totalOrigFloats += pos.length;
    const v = signedSoupVolume(pos);
    origBodyVols[b] = v;
    originalBodiesVolume += v;
    origBodyBvhs.push(new TriangleBvh(pos));
    boundsOfSoup(pos, combinedBounds);
  }
  boundsOfSoup(rawMeshPositions, combinedBounds);

  const rawOrigPos = new Float32Array(totalOrigFloats);
  const rawOrigBodyIdx = new Int32Array(Math.floor(totalOrigFloats / 9));
  let fAt = 0;
  let tAt = 0;
  for (let b = 0; b < bodyCount; b++) {
    const pos = origBodies[b].positions;
    rawOrigPos.set(pos, fAt);
    fAt += pos.length;
    const nTris = Math.floor(pos.length / 9);
    rawOrigBodyIdx.fill(b, tAt, tAt + nTris);
    tAt += nTris;
  }

  const origMergedBvh = new TriangleBvh(rawOrigPos);
  const meshBvh = new TriangleBvh(rawMeshPositions);

  const hasGeom = Number.isFinite(combinedBounds[0]) && Number.isFinite(combinedBounds[3]);
  const spanX = hasGeom ? Math.max(combinedBounds[3] - combinedBounds[0], 0) : 0;
  const spanY = hasGeom ? Math.max(combinedBounds[4] - combinedBounds[1], 0) : 0;
  const spanZ = hasGeom ? Math.max(combinedBounds[5] - combinedBounds[2], 0) : 0;
  const diag = Math.hypot(spanX, spanY, spanZ);

  // 2. Scanline ray-slab volume diff (march along shortest non-degenerate axis).
  let scanOrigUnion = 0;
  let scanMeshVol = 0;
  let overlapVolume = 0;
  let addedVolume = 0;
  let missingVolume = 0;
  const bodyMissingVols = new Float64Array(bodyCount);

  if (hasGeom && diag > 1e-12 && gridRes >= 2) {
    const spans = [spanX, spanY, spanZ];
    // Shoot rays along the shortest bbox axis so thin plates are crossed cleanly.
    let axW = 0;
    if (spans[1] < spans[axW]) axW = 1;
    if (spans[2] < spans[axW]) axW = 2;
    const axU = (axW + 1) % 3;
    const axV = (axW + 2) % 3;
    const spanU = spans[axU];
    const spanV = spans[axV];
    const spanW = spans[axW];

    if (spanU > 1e-12 && spanV > 1e-12 && spanW > 1e-12) {
      // Choose (nu, nv) balanced to the aspect ratio with nu * nv ≈ gridRes^2.
      const ratio = Math.sqrt(spanU / spanV);
      const nu = Math.max(8, Math.min(gridRes * 4, Math.round(gridRes * ratio)));
      const nv = Math.max(8, Math.min(gridRes * 4, Math.round((gridRes * gridRes) / nu)));
      const du = spanU / nu;
      const dv = spanV / nv;
      const cellArea = du * dv;
      const wStart = combinedBounds[axW] - Math.max(spanW * 0.1, 1e-3);

      const dir: [number, number, number] = [0, 0, 0];
      dir[axW] = 1;
      const rayOrigin: [number, number, number] = [0, 0, 0];
      rayOrigin[axW] = wStart;

      // Per-cell R2/golden-ratio stratified jitter eliminates axis-aligned thin-plate aliasing
      // where a constant offset would repeatedly hit or miss vertical plates along an entire column.
      const u0 = combinedBounds[axU];
      const v0 = combinedBounds[axV];

      // Pre-extract body U/V bounds for fast per-ray rejection.
      const bodyUmin = new Float64Array(bodyCount);
      const bodyUmax = new Float64Array(bodyCount);
      const bodyVmin = new Float64Array(bodyCount);
      const bodyVmax = new Float64Array(bodyCount);
      for (let b = 0; b < bodyCount; b++) {
        const bb = origBodyBvhs[b].bounds;
        bodyUmin[b] = bb[axU];
        bodyUmax[b] = bb[axU + 3];
        bodyVmin[b] = bb[axV];
        bodyVmax[b] = bb[axV + 3];
      }

      const mb = meshBvh.bounds;
      const meshUmin = mb[axU], meshUmax = mb[axU + 3];
      const meshVmin = mb[axV], meshVmax = mb[axV + 3];

      const robustIntervals = (bvh: TriangleBvh, ox: number, oy: number, oz: number): Interval[] => {
        const signed = bvh.raySignedIntervals([ox, oy, oz], dir);
        if (signed.length > 0) return signed;
        let hits = bvh.rayIntervals([ox, oy, oz], dir);
        if ((hits.length & 1) === 1) {
          const nudged: [number, number, number] = [ox, oy, oz];
          nudged[axU] += du * 1.37e-5;
          nudged[axV] += dv * 2.19e-5;
          hits = bvh.rayIntervals(nudged, dir);
        }
        return hitsToIntervals(hits);
      };

      for (let iu = 0; iu < nu; iu++) {
        for (let iv = 0; iv < nv; iv++) {
          const jU = (iu * 0.6180339887498949 + iv * 0.7548776662466927) % 1;
          const jV = (iu * 0.324717957244746 + iv * 0.5698402909980532) % 1;
          const u = u0 + (iu + jU) * du;
          const v = v0 + (iv + jV) * dv;
          rayOrigin[axU] = u;
          rayOrigin[axV] = v;

          const meshIv =
            meshBvh.triCount > 0 && u >= meshUmin && u <= meshUmax && v >= meshVmin && v <= meshVmax
              ? mergeIntervals(robustIntervals(meshBvh, rayOrigin[0], rayOrigin[1], rayOrigin[2]))
              : [];

          const allOrigIv: Interval[] = [];
          const perBodyIv: { b: number; iv: Interval[] }[] = [];
          for (let b = 0; b < bodyCount; b++) {
            if (origBodyBvhs[b].triCount === 0) continue;
            if (u < bodyUmin[b] || u > bodyUmax[b] || v < bodyVmin[b] || v > bodyVmax[b]) continue;
            const biv = mergeIntervals(robustIntervals(origBodyBvhs[b], rayOrigin[0], rayOrigin[1], rayOrigin[2]));
            if (biv.length > 0) {
              perBodyIv.push({ b, iv: biv });
              for (let k = 0; k < biv.length; k++) allOrigIv.push([biv[k][0], biv[k][1]]);
            }
          }

          if (allOrigIv.length === 0 && meshIv.length === 0) continue;
          const origIv = mergeIntervals(allOrigIv);
          const origLen = intervalsLength(origIv);
          const meshLen = intervalsLength(meshIv);
          const ovLen = origLen > 0 && meshLen > 0 ? intersectLength(origIv, meshIv) : 0;

          scanOrigUnion += origLen * cellArea;
          scanMeshVol += meshLen * cellArea;
          overlapVolume += ovLen * cellArea;
          addedVolume += Math.max(0, meshLen - ovLen) * cellArea;
          missingVolume += Math.max(0, origLen - ovLen) * cellArea;

          for (let k = 0; k < perBodyIv.length; k++) {
            const { b, iv } = perBodyIv[k];
            const bLen = intervalsLength(iv);
            const bOv = meshLen > 0 ? intersectLength(iv, meshIv) : 0;
            bodyMissingVols[b] += Math.max(0, bLen - bOv) * cellArea;
          }
        }
      }
    }
  }

  const exactMeshVol = meshVolumeOverride !== undefined && Number.isFinite(meshVolumeOverride)
    ? meshVolumeOverride
    : signedSoupVolume(rawMeshPositions);
  const meshVolume = exactMeshVol > 0 ? exactMeshVol : scanMeshVol;
  const originalUnionVolume =
    scanOrigUnion > 0 ? Math.min(scanOrigUnion, originalBodiesVolume > 0 ? originalBodiesVolume : scanOrigUnion) : originalBodiesVolume;
  const netDeltaVolume = meshVolume - originalUnionVolume;
  const addedPct = originalUnionVolume > 0 ? (addedVolume / originalUnionVolume) * 100 : 0;
  const missingPct = originalUnionVolume > 0 ? (missingVolume / originalUnionVolume) * 100 : 0;
  const unionVol = overlapVolume + addedVolume + missingVolume;
  const iou = unionVol > 0 ? overlapVolume / unionVol : origMergedBvh.triCount === 0 && meshBvh.triCount === 0 ? 1 : 0;

  // 3. Adaptive subdivision for smooth surface deviation mapping.
  const targetEdge = diag > 1e-12 ? diag / 32 : 0;
  const subOrig = subdivideSoup(rawOrigPos, targetEdge, maxSubdivTris, rawOrigBodyIdx);
  const subMesh = subdivideSoup(rawMeshPositions, targetEdge, maxSubdivTris);
  const origPositions = subOrig.positions;
  const origBodyIdx = subOrig.bodyIdx ?? new Int32Array(Math.floor(origPositions.length / 9));
  const meshPositions = subMesh.positions;

  // 4. Bidirectional surface deviation + inside/outside sign classification.
  const nOrigTris = Math.floor(origPositions.length / 9);
  const origDist = new Float32Array(nOrigTris);
  const origSign = new Int8Array(nOrigTris);
  const origAreas = new Float32Array(nOrigTris);

  // Per-body accumulators.
  const bodyAreaSum = new Float64Array(bodyCount);
  const bodyDistAreaSum = new Float64Array(bodyCount);
  const bodyMaxDist = new Float64Array(bodyCount);
  const bodyCx = new Float64Array(bodyCount);
  const bodyCy = new Float64Array(bodyCount);
  const bodyCz = new Float64Array(bodyCount);

  const contactEps = Math.max(diag * 1e-5, 1e-4);
  for (let i = 0; i < nOrigTris; i++) {
    const o = i * 9;
    const ax = origPositions[o], ay = origPositions[o + 1], az = origPositions[o + 2];
    const bx = origPositions[o + 3], by = origPositions[o + 4], bz = origPositions[o + 5];
    const cx0 = origPositions[o + 6], cy0 = origPositions[o + 7], cz0 = origPositions[o + 8];
    const cx = (ax + bx + cx0) / 3;
    const cy = (ay + by + cy0) / 3;
    const cz = (az + bz + cz0) / 3;
    const b = origBodyIdx[i];

    // Exclude internal plate-to-plate contact/overlap faces that lie buried inside another
    // original body: they are not on the outer boundary of the original assembly union.
    let buried = false;
    let nxUnit = 0, nyUnit = 0, nzUnit = 0;
    let hasNormal = false;
    if (bodyCount > 1) {
      const e1x = bx - ax, e1y = by - ay, e1z = bz - az;
      const e2x = cx0 - ax, e2y = cy0 - ay, e2z = cz0 - az;
      const nx = e1y * e2z - e1z * e2y;
      const ny = e1z * e2x - e1x * e2z;
      const nz = e1x * e2y - e1y * e2x;
      const nLen = Math.hypot(nx, ny, nz);
      if (nLen > 1e-15) {
        nxUnit = nx / nLen;
        nyUnit = ny / nLen;
        nzUnit = nz / nLen;
        hasNormal = true;
        const px = cx + nxUnit * contactEps;
        const py = cy + nyUnit * contactEps;
        const pz = cz + nzUnit * contactEps;
        for (let b2 = 0; b2 < bodyCount; b2++) {
          if (b2 === b) continue;
          if (isPointInsideBvh(origBodyBvhs[b2], px, py, pz)) {
            buried = true;
            break;
          }
        }
      }
    }

    if (buried) {
      origDist[i] = 0;
      origSign[i] = 0;
      origAreas[i] = 0;
      continue;
    }

    let d = meshBvh.triCount > 0 ? meshBvh.closestDistance(cx, cy, cz) : 0;
    const insideMesh = meshBvh.triCount > 0 && isPointInsideBvh(meshBvh, cx, cy, cz);
    // If an original end face sits inside a welded mesh across a narrow gap to another plate,
    // cap its filled-over distance at the actual gap width along its outward normal rather than
    // measuring half the plate thickness to the far exterior mesh skin.
    if (insideMesh && hasNormal && bodyCount > 1 && d > contactEps) {
      const rayO: Vec3 = [cx + nxUnit * contactEps, cy + nyUnit * contactEps, cz + nzUnit * contactEps];
      const rayD: Vec3 = [nxUnit, nyUnit, nzUnit];
      let minOther = d;
      for (let b2 = 0; b2 < bodyCount; b2++) {
        if (b2 === b) continue;
        const hits = origBodyBvhs[b2].rayIntervals(rayO, rayD);
        if (hits.length > 0 && hits[0] + contactEps < minOther) {
          minOther = hits[0] + contactEps;
        }
      }
      d = minOther;
    }
    origDist[i] = d;
    origSign[i] = insideMesh ? 1 : -1;
    const a = triArea(origPositions, o);
    origAreas[i] = a;

    if (b >= 0 && b < bodyCount) {
      const w = a > 0 ? a : 1e-12;
      bodyAreaSum[b] += w;
      bodyDistAreaSum[b] += d * w;
      if (d > bodyMaxDist[b]) bodyMaxDist[b] = d;
      bodyCx[b] += cx * w;
      bodyCy[b] += cy * w;
      bodyCz[b] += cz * w;
    }
  }

  const nMeshTris = Math.floor(meshPositions.length / 9);
  const meshDist = new Float32Array(nMeshTris);
  const meshSign = new Int8Array(nMeshTris);
  const meshAreas = new Float32Array(nMeshTris);

  for (let i = 0; i < nMeshTris; i++) {
    const o = i * 9;
    const cx = (meshPositions[o] + meshPositions[o + 3] + meshPositions[o + 6]) / 3;
    const cy = (meshPositions[o + 1] + meshPositions[o + 4] + meshPositions[o + 7]) / 3;
    const cz = (meshPositions[o + 2] + meshPositions[o + 5] + meshPositions[o + 8]) / 3;
    const d = origMergedBvh.triCount > 0 ? origMergedBvh.closestDistance(cx, cy, cz) : 0;
    meshDist[i] = d;
    let insideOrig = false;
    for (let b = 0; b < bodyCount; b++) {
      if (isPointInsideBvh(origBodyBvhs[b], cx, cy, cz)) {
        insideOrig = true;
        break;
      }
    }
    meshSign[i] = insideOrig ? -1 : 1;
    meshAreas[i] = triArea(meshPositions, o);
  }

  const origStats = weightedStatsMm(origDist, origAreas);
  const meshStats = weightedStatsMm(meshDist, meshAreas);
  const hausdorffMm = Math.max(origStats.max, meshStats.max);

  // 5. Per-body summaries.
  const bodies: VerifyBodySummary[] = [];
  for (let b = 0; b < bodyCount; b++) {
    const aSum = bodyAreaSum[b];
    const bb = origBodyBvhs[b].bounds;
    const centroid: Vec3 =
      aSum > 0
        ? [bodyCx[b] / aSum, bodyCy[b] / aSum, bodyCz[b] / aSum]
        : [(bb[0] + bb[3]) * 0.5, (bb[1] + bb[4]) * 0.5, (bb[2] + bb[5]) * 0.5];
    bodies.push({
      name: origBodies[b].name,
      originalVolume: origBodyVols[b],
      missingVolume: Math.min(origBodyVols[b], bodyMissingVols[b]),
      maxDeviationMm: bodyMaxDist[b] * 1000,
      meanDeviationMm: aSum > 0 ? (bodyDistAreaSum[b] / aSum) * 1000 : 0,
      centroid,
    });
  }

  // 6. Top 20 spatially deduplicated deviation hotspots.
  const minSep = Math.max(diag * 0.04, 0.01);
  const minSepSq = minSep * minSep;
  const candidates: VerifyHotspot[] = [];
  const minHotspotDist = 1e-5; // 0.01 mm floor to avoid noise on exact matches

  for (let i = 0; i < nMeshTris; i++) {
    if (meshSign[i] > 0 && meshDist[i] > minHotspotDist) {
      const o = i * 9;
      candidates.push({
        kind: "filled",
        deviationMm: meshDist[i] * 1000,
        point: [
          (meshPositions[o] + meshPositions[o + 3] + meshPositions[o + 6]) / 3,
          (meshPositions[o + 1] + meshPositions[o + 4] + meshPositions[o + 7]) / 3,
          (meshPositions[o + 2] + meshPositions[o + 5] + meshPositions[o + 8]) / 3,
        ],
      });
    }
  }
  for (let i = 0; i < nOrigTris; i++) {
    if (origSign[i] < 0 && origDist[i] > minHotspotDist) {
      const o = i * 9;
      const b = origBodyIdx[i];
      candidates.push({
        kind: "missing",
        deviationMm: origDist[i] * 1000,
        point: [
          (origPositions[o] + origPositions[o + 3] + origPositions[o + 6]) / 3,
          (origPositions[o + 1] + origPositions[o + 4] + origPositions[o + 7]) / 3,
          (origPositions[o + 2] + origPositions[o + 5] + origPositions[o + 8]) / 3,
        ],
        ...(b >= 0 && b < bodyCount ? { body: origBodies[b].name } : {}),
      });
    }
  }
  candidates.sort((a, b) => b.deviationMm - a.deviationMm);

  const hotspots: VerifyHotspot[] = [];
  for (let i = 0; i < candidates.length && hotspots.length < 20; i++) {
    const c = candidates[i];
    let tooClose = false;
    for (let j = 0; j < hotspots.length; j++) {
      const h = hotspots[j];
      if (h.kind !== c.kind) continue;
      const dx = h.point[0] - c.point[0];
      const dy = h.point[1] - c.point[1];
      const dz = h.point[2] - c.point[2];
      if (dx * dx + dy * dy + dz * dz < minSepSq) {
        tooClose = true;
        break;
      }
    }
    if (!tooClose) hotspots.push(c);
  }

  return {
    originalBodiesVolume,
    originalUnionVolume,
    meshVolume,
    overlapVolume,
    addedVolume,
    missingVolume,
    netDeltaVolume,
    addedPct,
    missingPct,
    iou,
    maxOrigToMeshMm: origStats.max,
    p99OrigToMeshMm: origStats.p99,
    meanOrigToMeshMm: origStats.mean,
    maxMeshToOrigMm: meshStats.max,
    p99MeshToOrigMm: meshStats.p99,
    meanMeshToOrigMm: meshStats.mean,
    hausdorffMm,
    origPositions,
    origDist,
    origSign,
    origBodyIdx,
    meshPositions,
    meshDist,
    meshSign,
    bodies,
    hotspots,
  };
}

// --- Visualization layers & colormap bins --------------------------------------------------------

export type VerifyVisMode =
  | "filled-missing"
  | "dev-on-original"
  | "dev-on-mesh"
  | "signed-on-original"
  | "signed-on-mesh";

export const VERIFY_MODE_LABELS: Readonly<Record<VerifyVisMode, string>> = {
  "filled-missing": "Filled / Missing",
  "dev-on-original": "Deviation on Original",
  "dev-on-mesh": "Deviation on Meshed",
  "signed-on-original": "Signed on Original",
  "signed-on-mesh": "Signed on Meshed",
};

export interface VerifyViewOptions {
  readonly mode: VerifyVisMode;
  readonly tolMm: number;
  readonly maxScaleMm: number | null;
  readonly showFilled: boolean;
  readonly showMissing: boolean;
  readonly showGhost: boolean;
}

export interface VerifyColorBin {
  readonly id: string;
  readonly hex: string;
  /** Linear RGB in 0..1 for viewport overlays. */
  readonly color: readonly [number, number, number];
  readonly shortLabel: string;
}

export interface VerifyOverlayLayer {
  readonly id: string;
  readonly label: string;
  readonly positions: Float32Array;
  readonly color: readonly [number, number, number];
  readonly hex: string;
  readonly opacity: number;
  readonly depthWrite?: boolean;
  readonly renderOrder: number;
}

function srgbChannelToLinear(c: number): number {
  return c <= 0.04045 ? c / 12.92 : Math.pow((c + 0.055) / 1.055, 2.4);
}

function hexToLinear(hex: string): readonly [number, number, number] {
  const v = parseInt(hex.replace("#", ""), 16);
  return [
    srgbChannelToLinear(((v >> 16) & 255) / 255),
    srgbChannelToLinear(((v >> 8) & 255) / 255),
    srgbChannelToLinear((v & 255) / 255),
  ];
}

export const VERIFY_FILLED_HEX = "#f97316";
export const VERIFY_MISSING_HEX = "#38bdf8";
export const VERIFY_GHOST_HEX = "#94a3b8";

const FILLED_RGB = hexToLinear(VERIFY_FILLED_HEX);
const MISSING_RGB = hexToLinear(VERIFY_MISSING_HEX);
const GHOST_RGB = hexToLinear(VERIFY_GHOST_HEX);

/** 7-bin unsigned magnitude colormap: within tol (cool slate/green) -> yellow -> orange -> red -> magenta. */
export const VERIFY_MAG_BINS: readonly VerifyColorBin[] = [
  { id: "mag-0", hex: "#64748b", color: hexToLinear("#64748b"), shortLabel: "≤ tol" },
  { id: "mag-1", hex: "#22c55e", color: hexToLinear("#22c55e"), shortLabel: "low" },
  { id: "mag-2", hex: "#a3e635", color: hexToLinear("#a3e635"), shortLabel: "mild" },
  { id: "mag-3", hex: "#facc15", color: hexToLinear("#facc15"), shortLabel: "moderate" },
  { id: "mag-4", hex: "#f97316", color: hexToLinear("#f97316"), shortLabel: "high" },
  { id: "mag-5", hex: "#ef4444", color: hexToLinear("#ef4444"), shortLabel: "severe" },
  { id: "mag-6", hex: "#d946ef", color: hexToLinear("#d946ef"), shortLabel: "≥ max" },
];

/** 7-bin diverging signed colormap: deep blue (-) -> light neutral (0) -> bright red-orange (+). */
export const VERIFY_SIGNED_BINS: readonly VerifyColorBin[] = [
  { id: "sgn-0", hex: "#1d4ed8", color: hexToLinear("#1d4ed8"), shortLabel: "≤ -max" },
  { id: "sgn-1", hex: "#3b82f6", color: hexToLinear("#3b82f6"), shortLabel: "-med" },
  { id: "sgn-2", hex: "#7dd3fc", color: hexToLinear("#7dd3fc"), shortLabel: "-low" },
  { id: "sgn-3", hex: "#cbd5e1", color: hexToLinear("#cbd5e1"), shortLabel: "±tol" },
  { id: "sgn-4", hex: "#fcd34d", color: hexToLinear("#fcd34d"), shortLabel: "+low" },
  { id: "sgn-5", hex: "#f97316", color: hexToLinear("#f97316"), shortLabel: "+med" },
  { id: "sgn-6", hex: "#dc2626", color: hexToLinear("#dc2626"), shortLabel: "≥ +max" },
];

/** Resolve the upper colorbar bound in mm (manual override or auto from p99/max). */
export function effectiveMaxScaleMm(
  data: Pick<VerifyDiffData, "p99OrigToMeshMm" | "p99MeshToOrigMm" | "hausdorffMm">,
  opts: Pick<VerifyViewOptions, "mode" | "tolMm" | "maxScaleMm">,
): number {
  const tol = Math.max(0, opts.tolMm);
  if (opts.maxScaleMm !== null && Number.isFinite(opts.maxScaleMm) && opts.maxScaleMm > tol) {
    return opts.maxScaleMm;
  }
  const ref =
    opts.mode === "dev-on-original" || opts.mode === "signed-on-original"
      ? data.p99OrigToMeshMm
      : opts.mode === "dev-on-mesh" || opts.mode === "signed-on-mesh"
        ? data.p99MeshToOrigMm
        : Math.max(data.p99OrigToMeshMm, data.p99MeshToOrigMm);
  const auto = ref > tol * 1.5 ? ref : data.hausdorffMm;
  return Math.max(tol * 2, auto, 5);
}

/** Human-readable bin ranges for the UI colorbar legend. */
export function verifyLegendLabels(
  data: Pick<VerifyDiffData, "p99OrigToMeshMm" | "p99MeshToOrigMm" | "hausdorffMm">,
  opts: Pick<VerifyViewOptions, "mode" | "tolMm" | "maxScaleMm">,
): { hex: string; label: string }[] {
  const tol = Math.max(0, opts.tolMm);
  const max = effectiveMaxScaleMm(data, opts);
  const fmt = (v: number) => (v >= 100 ? v.toFixed(0) : v >= 10 ? v.toFixed(1) : v.toFixed(2));
  if (opts.mode === "signed-on-original" || opts.mode === "signed-on-mesh") {
    const span = Math.max(max - tol, 1e-3);
    const t1 = tol + span / 3;
    const t2 = tol + (2 * span) / 3;
    const labels = [
      `≤ -${fmt(t2)} mm`,
      `-${fmt(t2)} .. -${fmt(t1)} mm`,
      `-${fmt(t1)} .. -${fmt(tol)} mm`,
      `±${fmt(tol)} mm`,
      `+${fmt(tol)} .. +${fmt(t1)} mm`,
      `+${fmt(t1)} .. +${fmt(t2)} mm`,
      `≥ +${fmt(t2)} mm`,
    ];
    return VERIFY_SIGNED_BINS.map((b, i) => ({ hex: b.hex, label: labels[i] }));
  }
  const step = Math.max(max - tol, 1e-3) / 5;
  const edges = [tol, tol + step, tol + 2 * step, tol + 3 * step, tol + 4 * step, max];
  const labels = [
    `≤ ${fmt(edges[0])} mm`,
    `${fmt(edges[0])} – ${fmt(edges[1])} mm`,
    `${fmt(edges[1])} – ${fmt(edges[2])} mm`,
    `${fmt(edges[2])} – ${fmt(edges[3])} mm`,
    `${fmt(edges[3])} – ${fmt(edges[4])} mm`,
    `${fmt(edges[4])} – ${fmt(edges[5])} mm`,
    `≥ ${fmt(edges[5])} mm`,
  ];
  return VERIFY_MAG_BINS.map((b, i) => ({ hex: b.hex, label: labels[i] }));
}

function packTriangles(src: Float32Array, indices: readonly number[]): Float32Array {
  const out = new Float32Array(indices.length * 9);
  for (let k = 0; k < indices.length; k++) {
    const s = indices[k] * 9;
    const d = k * 9;
    out[d] = src[s]; out[d + 1] = src[s + 1]; out[d + 2] = src[s + 2];
    out[d + 3] = src[s + 3]; out[d + 4] = src[s + 4]; out[d + 5] = src[s + 5];
    out[d + 6] = src[s + 6]; out[d + 7] = src[s + 7]; out[d + 8] = src[s + 8];
  }
  return out;
}

function concatFloat32(a: Float32Array, b: Float32Array): Float32Array {
  if (!a.length) return b;
  if (!b.length) return a;
  const out = new Float32Array(a.length + b.length);
  out.set(a, 0);
  out.set(b, a.length);
  return out;
}

/** Build the pure overlay layers for the chosen verification visualization mode. */
export function buildVerifyLayers(data: VerifyDiffData, opts: VerifyViewOptions): VerifyOverlayLayer[] {
  const tolM = Math.max(0, opts.tolMm) / 1000;
  const layers: VerifyOverlayLayer[] = [];

  if (opts.mode === "filled-missing") {
    const filledMeshIdx: number[] = [];
    const filledOrigIdx: number[] = [];
    const missingOrigIdx: number[] = [];
    const missingMeshIdx: number[] = [];
    const ghostMeshIdx: number[] = [];
    const ghostOrigIdx: number[] = [];

    for (let i = 0; i < data.meshDist.length; i++) {
      const d = data.meshDist[i];
      if (d > tolM) {
        if (data.meshSign[i] > 0) filledMeshIdx.push(i);
        else missingMeshIdx.push(i);
      } else {
        ghostMeshIdx.push(i);
      }
    }
    for (let i = 0; i < data.origDist.length; i++) {
      if (data.origSign[i] === 0) continue; // buried internal contact face between original bodies
      const d = data.origDist[i];
      if (d > tolM) {
        if (data.origSign[i] > 0) filledOrigIdx.push(i);
        else missingOrigIdx.push(i);
      } else {
        ghostOrigIdx.push(i);
      }
    }

    if (opts.showGhost) {
      const ghostPos = ghostMeshIdx.length ? packTriangles(data.meshPositions, ghostMeshIdx) : packTriangles(data.origPositions, ghostOrigIdx);
      if (ghostPos.length) {
        layers.push({
          id: "ghost",
          label: "Matching geometry",
          positions: ghostPos,
          color: GHOST_RGB,
          hex: VERIFY_GHOST_HEX,
          opacity: 0.16,
          depthWrite: false,
          renderOrder: 5,
        });
      }
    }
    if (opts.showFilled) {
      const filledPos = concatFloat32(packTriangles(data.meshPositions, filledMeshIdx), packTriangles(data.origPositions, filledOrigIdx));
      if (filledPos.length) {
        layers.push({
          id: "filled",
          label: "Filled-in geometry",
          positions: filledPos,
          color: FILLED_RGB,
          hex: VERIFY_FILLED_HEX,
          opacity: 1,
          depthWrite: true,
          renderOrder: 20,
        });
      }
    }
    if (opts.showMissing) {
      const missingPos = concatFloat32(packTriangles(data.origPositions, missingOrigIdx), packTriangles(data.meshPositions, missingMeshIdx));
      if (missingPos.length) {
        layers.push({
          id: "missing",
          label: "Missing geometry",
          positions: missingPos,
          color: MISSING_RGB,
          hex: VERIFY_MISSING_HEX,
          opacity: 1,
          depthWrite: true,
          renderOrder: 21,
        });
      }
    }
    return layers;
  }

  const maxMm = effectiveMaxScaleMm(data, opts);
  const tolMm = Math.max(0, opts.tolMm);

  if (opts.mode === "dev-on-original" || opts.mode === "dev-on-mesh") {
    const onOrig = opts.mode === "dev-on-original";
    const src = onOrig ? data.origPositions : data.meshPositions;
    const dist = onOrig ? data.origDist : data.meshDist;
    const sign = onOrig ? data.origSign : data.meshSign;
    const buckets: number[][] = VERIFY_MAG_BINS.map(() => []);
    const span = Math.max(maxMm - tolMm, 1e-6);

    for (let i = 0; i < dist.length; i++) {
      if (onOrig && sign[i] === 0) continue;
      const dMm = dist[i] * 1000;
      let bin = 0;
      if (dMm <= tolMm) bin = 0;
      else if (dMm >= maxMm) bin = 6;
      else bin = 1 + Math.min(4, Math.floor(((dMm - tolMm) / span) * 5));
      buckets[bin].push(i);
    }

    for (let b = 0; b < VERIFY_MAG_BINS.length; b++) {
      if (!buckets[b].length) continue;
      const def = VERIFY_MAG_BINS[b];
      layers.push({
        id: def.id,
        label: def.shortLabel,
        positions: packTriangles(src, buckets[b]),
        color: def.color,
        hex: def.hex,
        opacity: 1,
        depthWrite: true,
        renderOrder: 20 + b,
      });
    }
    return layers;
  }

  // Diverging signed deviation modes: `signed-on-original` | `signed-on-mesh`.
  const onOrigSigned = opts.mode === "signed-on-original";
  const src = onOrigSigned ? data.origPositions : data.meshPositions;
  const dist = onOrigSigned ? data.origDist : data.meshDist;
  const sign = onOrigSigned ? data.origSign : data.meshSign;
  const buckets: number[][] = VERIFY_SIGNED_BINS.map(() => []);
  const span = Math.max(maxMm - tolMm, 1e-6);
  const t1 = tolMm + span / 3;
  const t2 = tolMm + (2 * span) / 3;

  for (let i = 0; i < dist.length; i++) {
    if (onOrigSigned && sign[i] === 0) continue;
    const dMm = dist[i] * 1000;
    let bin = 3;
    if (dMm <= tolMm) {
      bin = 3;
    } else if (sign[i] < 0) {
      bin = dMm >= t2 ? 0 : dMm >= t1 ? 1 : 2;
    } else {
      bin = dMm >= t2 ? 6 : dMm >= t1 ? 5 : 4;
    }
    buckets[bin].push(i);
  }

  for (let b = 0; b < VERIFY_SIGNED_BINS.length; b++) {
    if (!buckets[b].length) continue;
    const def = VERIFY_SIGNED_BINS[b];
    layers.push({
      id: def.id,
      label: def.shortLabel,
      positions: packTriangles(src, buckets[b]),
      color: def.color,
      hex: def.hex,
      opacity: 1,
      depthWrite: true,
      renderOrder: 20 + b,
    });
  }
  return layers;
}
