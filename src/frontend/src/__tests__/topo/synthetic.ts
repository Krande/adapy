// Synthetic joints for the topology tests: boxes as outward-wound triangle soups, and a minimal
// GLB writer (one node per cell, or the `ada.topo@1` layout) to feed the adapters. No real data.

import type { TopoModel } from "@/topo/model";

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

/** An `ada.topo@1` topology GLB of `m`; `rowAttrs` adds `attrs` to its face / edge / vertex rows. */
export function encodeTopoGlb(m: TopoModel, rowAttrs?: (kind: "face" | "edge" | "vertex", id: number) => Record<string, unknown> | null): Uint8Array {
  const at = (kind: "face" | "edge" | "vertex", id: number) => {
    const a = rowAttrs?.(kind, id);
    return a ? { attrs: a } : {};
  };
  const pos: number[] = [];
  const draw: Record<string, [number, number]> = {};
  const faces: Record<string, [number, number, number, number][]> = {};
  const hierarchy: Record<string, [string, number | null]> = { "0": ["partition", null] };
  let seq = 0;
  m.cells.forEach((c, i) => {
    const nid = String(i + 1);
    hierarchy[nid] = [`cell:${c.id}`, 0];
    const start = pos.length / 3;
    pos.push(...c.positions);
    draw[nid] = [start, c.positions.length / 3];
    faces[nid] = c.faceRanges.map((r) => [r.start * 3, r.count * 3, r.faceId, seq++]);
  });
  const lp: number[] = [];
  const li: number[] = [];
  const edgeRanges: Record<string, [number, number, number][]> = {};
  for (const e of m.edges) {
    const base = lp.length / 3;
    lp.push(...e.polyline);
    const start = li.length;
    for (let k = 0; k + 1 < e.polyline.length / 3; k++) li.push(base + k, base + k + 1);
    (edgeRanges["1"] ??= []).push([start, li.length - start, e.id]);
  }
  const f32 = (a: number[]) => new Uint8Array(new Float32Array(a).buffer);
  const u32 = (a: number[]) => new Uint8Array(new Uint32Array(a).buffer);
  const triIdx = u32(pos.map((_, i) => i).slice(0, pos.length / 3));
  const parts = [triIdx, f32(pos), u32(li), f32(lp)];
  let off = 0;
  const views = parts.map((p) => {
    const v = { buffer: 0, byteOffset: off, byteLength: p.length };
    off += p.length;
    return v;
  });
  const table = {
    schema: "ada.topo@1",
    build: "b1",
    units: "m",
    cells: m.cells.map((c) => ({ id: c.id, point: c.point, centroid: c.centroid, volume: c.volume, ...c.attrs })),
    faces: m.faces.map((f) => ({ id: f.id, cells: f.cells, kind: f.kind, surface: f.surface, area: f.area, centroid: f.centroid, point: f.point, normal: f.normal, sweep_role: f.sweepRole, plates: f.plates, edges: f.edges, ...at("face", f.id) })),
    edges: m.edges.map((e) => ({ id: e.id, faces: e.faces, length: e.length, mid: e.mid, curve: e.curve, verts: e.verts, ...at("edge", e.id) })),
    vertices: m.vertices.map((v) => ({ id: v.id, p: v.p, ...at("vertex", v.id) })),
  };
  return glb(
    {
      asset: { version: "2.0" },
      scene: 0,
      scenes: [{ nodes: [0], extras: { id_hierarchy: hierarchy, draw_ranges_node0: draw, face_ranges_node0: faces, edge_ranges: edgeRanges, ADA_topology: table } }],
      nodes: [{ name: "partition", children: [1, 2] }, { name: "node0", mesh: 0 }, { name: "edges", mesh: 1 }],
      meshes: [
        { name: "node0", primitives: [{ attributes: { POSITION: 1 }, indices: 0, mode: 4 }] },
        { name: "edges", primitives: [{ attributes: { POSITION: 3 }, indices: 2, mode: 1 }] },
      ],
      accessors: [
        { bufferView: 0, componentType: 5125, count: pos.length / 3, type: "SCALAR" },
        { bufferView: 1, componentType: 5126, count: pos.length / 3, type: "VEC3" },
        { bufferView: 2, componentType: 5125, count: li.length, type: "SCALAR" },
        { bufferView: 3, componentType: 5126, count: lp.length / 3, type: "VEC3" },
      ],
      bufferViews: views,
      buffers: [{ byteLength: off }],
    },
    parts,
  );
}
