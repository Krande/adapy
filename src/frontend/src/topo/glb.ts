// A minimal GLB reader for the topology adapters: the JSON chunk, and accessors read out of the
// BIN chunk as typed arrays, with node transforms applied to positions. Enough for the cell GLBs
// and the `ada.topo@1` topology GLB (POSITION + optional indices, no sparse accessors, no
// compression). No three.js: node-testable.

export interface GltfJson {
  readonly asset?: unknown;
  readonly scenes?: { nodes?: number[]; extras?: Record<string, unknown> }[];
  readonly scene?: number;
  readonly nodes?: GltfNode[];
  readonly meshes?: { name?: string; primitives: GltfPrimitive[] }[];
  readonly accessors?: { bufferView?: number; byteOffset?: number; componentType: number; count: number; type: string }[];
  readonly bufferViews?: { buffer: number; byteOffset?: number; byteLength: number; byteStride?: number }[];
}

export interface GltfNode {
  name?: string;
  extras?: Record<string, unknown>;
  mesh?: number;
  children?: number[];
  matrix?: number[];
  translation?: number[];
  rotation?: number[];
  scale?: number[];
}

export interface GltfPrimitive {
  attributes: Record<string, number>;
  indices?: number;
  mode?: number;
  material?: number;
}

export interface Glb {
  readonly json: GltfJson;
  readonly bin: Uint8Array | null;
}

const MAGIC = 0x46546c67;
const CHUNK_JSON = 0x4e4f534a;
const CHUNK_BIN = 0x004e4942;

export function parseGlb(buffer: ArrayBuffer | Uint8Array): Glb {
  const bytes = buffer instanceof Uint8Array ? buffer : new Uint8Array(buffer);
  const dv = new DataView(bytes.buffer, bytes.byteOffset, bytes.byteLength);
  if (bytes.byteLength < 20 || dv.getUint32(0, true) !== MAGIC) throw new Error("not a GLB file");
  let off = 12;
  let json: GltfJson | null = null;
  let bin: Uint8Array | null = null;
  while (off + 8 <= bytes.byteLength) {
    const len = dv.getUint32(off, true);
    const type = dv.getUint32(off + 4, true);
    const body = bytes.subarray(off + 8, off + 8 + len);
    if (type === CHUNK_JSON) json = JSON.parse(new TextDecoder().decode(body)) as GltfJson;
    else if (type === CHUNK_BIN) bin = body;
    off += 8 + len;
  }
  if (!json) throw new Error("GLB has no JSON chunk");
  return { json, bin };
}

const COMPONENTS: Record<string, number> = { SCALAR: 1, VEC2: 2, VEC3: 3, VEC4: 4, MAT4: 16 };

/** An accessor's elements as a fresh typed array (float32 or uint32). */
export function readAccessor(glb: Glb, index: number): Float32Array | Uint32Array {
  const acc = glb.json.accessors?.[index];
  if (!acc) throw new Error(`no accessor ${index}`);
  const n = COMPONENTS[acc.type] ?? 1;
  const count = acc.count * n;
  if (acc.bufferView === undefined || !glb.bin) return acc.componentType === 5126 ? new Float32Array(count) : new Uint32Array(count);
  const bv = glb.json.bufferViews![acc.bufferView];
  const base = (bv.byteOffset ?? 0) + (acc.byteOffset ?? 0);
  const size = acc.componentType === 5126 || acc.componentType === 5125 ? 4 : acc.componentType === 5123 ? 2 : 1;
  const stride = bv.byteStride && bv.byteStride !== n * size ? bv.byteStride : n * size;
  const dv = new DataView(glb.bin.buffer, glb.bin.byteOffset + base);
  const out = acc.componentType === 5126 ? new Float32Array(count) : new Uint32Array(count);
  for (let e = 0; e < acc.count; e++) {
    for (let c = 0; c < n; c++) {
      const at = e * stride + c * size;
      out[e * n + c] =
        acc.componentType === 5126
          ? dv.getFloat32(at, true)
          : acc.componentType === 5125
            ? dv.getUint32(at, true)
            : acc.componentType === 5123
              ? dv.getUint16(at, true)
              : dv.getUint8(at);
    }
  }
  return out;
}

/** A primitive's triangles as a soup (9 floats per triangle), transformed by `matrix`. */
export function primitiveSoup(glb: Glb, prim: GltfPrimitive, matrix: Mat4 | null): Float32Array {
  const pos = readAccessor(glb, prim.attributes.POSITION) as Float32Array;
  const idx = prim.indices !== undefined ? readAccessor(glb, prim.indices) : null;
  const n = idx ? idx.length : pos.length / 3;
  const out = new Float32Array(n * 3);
  for (let i = 0; i < n; i++) {
    const v = idx ? idx[i] : i;
    out[i * 3] = pos[v * 3];
    out[i * 3 + 1] = pos[v * 3 + 1];
    out[i * 3 + 2] = pos[v * 3 + 2];
  }
  if (matrix) applyMatrix(out, matrix);
  return out;
}

export type Mat4 = Float64Array;

export function nodeMatrix(node: GltfNode): Mat4 | null {
  if (node.matrix && node.matrix.length === 16) return Float64Array.from(node.matrix);
  if (!node.translation && !node.rotation && !node.scale) return null;
  const [tx, ty, tz] = node.translation ?? [0, 0, 0];
  const [qx, qy, qz, qw] = node.rotation ?? [0, 0, 0, 1];
  const [sx, sy, sz] = node.scale ?? [1, 1, 1];
  const x2 = qx + qx, y2 = qy + qy, z2 = qz + qz;
  const xx = qx * x2, xy = qx * y2, xz = qx * z2, yy = qy * y2, yz = qy * z2, zz = qz * z2;
  const wx = qw * x2, wy = qw * y2, wz = qw * z2;
  // Column-major, as glTF.
  return Float64Array.from([
    (1 - (yy + zz)) * sx, (xy + wz) * sx, (xz - wy) * sx, 0,
    (xy - wz) * sy, (1 - (xx + zz)) * sy, (yz + wx) * sy, 0,
    (xz + wy) * sz, (yz - wx) * sz, (1 - (xx + yy)) * sz, 0,
    tx, ty, tz, 1,
  ]);
}

export function multiply(a: Mat4 | null, b: Mat4 | null): Mat4 | null {
  if (!a) return b;
  if (!b) return a;
  const out = new Float64Array(16);
  for (let c = 0; c < 4; c++) for (let r = 0; r < 4; r++) {
    let s = 0;
    for (let k = 0; k < 4; k++) s += a[k * 4 + r] * b[c * 4 + k];
    out[c * 4 + r] = s;
  }
  return out;
}

export function applyMatrix(p: Float32Array, m: Mat4): void {
  for (let i = 0; i + 2 < p.length; i += 3) {
    const x = p[i], y = p[i + 1], z = p[i + 2];
    p[i] = m[0] * x + m[4] * y + m[8] * z + m[12];
    p[i + 1] = m[1] * x + m[5] * y + m[9] * z + m[13];
    p[i + 2] = m[2] * x + m[6] * y + m[10] * z + m[14];
  }
}

/** Every node of the default scene with its world matrix, depth first. */
export function walkNodes(glb: Glb): { index: number; node: GltfNode; world: Mat4 | null; parent: number | null }[] {
  const out: { index: number; node: GltfNode; world: Mat4 | null; parent: number | null }[] = [];
  const nodes = glb.json.nodes ?? [];
  const scene = glb.json.scenes?.[glb.json.scene ?? 0];
  const roots = scene?.nodes ?? nodes.map((_, i) => i);
  const visit = (i: number, parentWorld: Mat4 | null, parent: number | null) => {
    const node = nodes[i];
    if (!node) return;
    const world = multiply(parentWorld, nodeMatrix(node));
    out.push({ index: i, node, world, parent });
    for (const c of node.children ?? []) visit(c, world, i);
  };
  for (const r of roots) visit(r, null, null);
  return out;
}
