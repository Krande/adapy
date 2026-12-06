// Synthetic joints for the topology tests: boxes as outward-wound triangle soups, and a minimal
// GLB writer (one node per cell, or the `ada.topo@1` layout) to feed the adapters. No real data.

export type Box = readonly [x0: number, y0: number, z0: number, x1: number, y1: number, z1: number];

/** A box as 12 outward-wound triangles (9 floats each). */
export function boxSoup([x0, y0, z0, x1, y1, z1]: Box): Float32Array {
  const v = (x: number, y: number, z: number) => [x, y, z];
  const quad = (a: number[], b: number[], c: number[], d: number[]) => [...a, ...b, ...c, ...a, ...c, ...d];
  return new Float32Array([
    ...quad(v(x0, y0, z0), v(x0, y1, z0), v(x1, y1, z0), v(x1, y0, z0)), // -z
    ...quad(v(x0, y0, z1), v(x1, y0, z1), v(x1, y1, z1), v(x0, y1, z1)), // +z
    ...quad(v(x0, y0, z0), v(x1, y0, z0), v(x1, y0, z1), v(x0, y0, z1)), // -y
    ...quad(v(x0, y1, z0), v(x0, y1, z1), v(x1, y1, z1), v(x1, y1, z0)), // +y
    ...quad(v(x0, y0, z0), v(x0, y0, z1), v(x0, y1, z1), v(x0, y1, z0)), // -x
    ...quad(v(x1, y0, z0), v(x1, y1, z0), v(x1, y1, z1), v(x1, y0, z1)), // +x
  ]);
}

/** Two unit cubes side by side along x: one internal face at x = 1. */
export const TWO_CELLS: readonly Box[] = [
  [0, 0, 0, 1, 1, 1],
  [1, 0, 0, 2, 1, 1],
];

/** Three cells in a row along x: two internal faces. */
export const THREE_CELLS: readonly Box[] = [
  [0, 0, 0, 1, 1, 1],
  [1, 0, 0, 2, 1, 1],
  [2, 0, 0, 3, 1, 1],
];

function pad4(n: number): number {
  return (4 - (n % 4)) % 4;
}

/** A GLB: `nodes` named, each with non-indexed TRIANGLES positions. */
export function cellsGlb(cells: readonly { name: string; positions: Float32Array }[]): Uint8Array {
  const views: object[] = [];
  const accessors: object[] = [];
  const meshes: object[] = [];
  const nodes: object[] = [];
  const chunks: Uint8Array[] = [];
  let off = 0;
  cells.forEach((c, i) => {
    const bytes = new Uint8Array(c.positions.buffer.slice(c.positions.byteOffset, c.positions.byteOffset + c.positions.byteLength));
    views.push({ buffer: 0, byteOffset: off, byteLength: bytes.length });
    accessors.push({ bufferView: i, componentType: 5126, count: c.positions.length / 3, type: "VEC3" });
    meshes.push({ name: c.name, primitives: [{ attributes: { POSITION: i } }] });
    nodes.push({ name: c.name, mesh: i });
    chunks.push(bytes, new Uint8Array(pad4(bytes.length)));
    off += bytes.length + pad4(bytes.length);
  });
  return glb({ asset: { version: "2.0" }, scene: 0, scenes: [{ nodes: cells.map((_, i) => i) }], nodes, meshes, accessors, bufferViews: views, buffers: [{ byteLength: off }] }, chunks);
}

/** Assemble a GLB from its JSON and BIN pieces. */
export function glb(json: object, binChunks: readonly Uint8Array[]): Uint8Array {
  const enc = new TextEncoder().encode(JSON.stringify(json));
  const jsonBytes = new Uint8Array(enc.length + pad4(enc.length)).fill(0x20);
  jsonBytes.set(enc);
  const binLen = binChunks.reduce((s, c) => s + c.length, 0);
  const total = 12 + 8 + jsonBytes.length + (binLen ? 8 + binLen : 0);
  const out = new Uint8Array(total);
  const dv = new DataView(out.buffer);
  dv.setUint32(0, 0x46546c67, true);
  dv.setUint32(4, 2, true);
  dv.setUint32(8, total, true);
  dv.setUint32(12, jsonBytes.length, true);
  dv.setUint32(16, 0x4e4f534a, true);
  out.set(jsonBytes, 20);
  if (binLen) {
    let at = 20 + jsonBytes.length;
    dv.setUint32(at, binLen, true);
    dv.setUint32(at + 4, 0x004e4942, true);
    at += 8;
    for (const c of binChunks) {
      out.set(c, at);
      at += c.length;
    }
  }
  return out;
}
