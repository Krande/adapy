// The volume mesh of a partition run: `mesh.vol.bin`, schema `ada.hexpipe/mesh-vol@1`. What the
// mesh-quality inspector reads (the native adacpp_meshq module needs nodes and connectivity; the
// run's mesh.glb has surface triangles only). Little-endian:
//
//   bytes 0..7    magic "ADAMVOL1"
//   bytes 8..11   u32 H, the header's length in bytes
//   bytes 12..    the header, UTF-8 JSON (H bytes)
//   data          from D = 12 + H rounded up to a multiple of 8; every offset below is from D
//
//   header = {
//     "schema": "ada.hexpipe/mesh-vol@1",
//     "units": "m",
//     "build": "<the topology build hash the cell ids belong to>",   (optional)
//     "nodes":  {"offset": o, "count": N},                           float64 x, y, z per node
//     "blocks": [{"type": "hex8" | "hex20" | "wedge6" | "wedge15" | "tet4" | "tet10",
//                 "cell": <partition cell id>, "offset": o, "count": E,
//                 "ids": o2}],                                       (optional: int32 element labels)
//   }
//
// A block's connectivity is int32, `count * nodes-per-element`, 0-based node indices in gmsh order.
// Elements are numbered in block order from 0: block b's element i is `first(b) + i`. A block's
// offsets are multiples of 4 (int32) or 8 (float64). Pure: decoded and encoded here (the encoder is
// the reference for the publisher and builds the test fixtures).

export const MESH_VOL_SCHEMA = "ada.hexpipe/mesh-vol@1";
export const MESH_VOL_MAGIC = "ADAMVOL1";

export const NODES_PER_ELEMENT = { hex8: 8, hex20: 20, wedge6: 6, wedge15: 15, tet4: 4, tet10: 10 } as const;
export type ElementType = keyof typeof NODES_PER_ELEMENT;
/** The corner nodes each type's faces are drawn and keyed by (gmsh order: corners first). */
export const CORNERS: Readonly<Record<ElementType, number>> = { hex8: 8, hex20: 8, wedge6: 6, wedge15: 6, tet4: 4, tet10: 4 };

export interface MeshBlock {
  readonly type: ElementType;
  readonly cell: number;
  readonly conn: Int32Array;
  readonly count: number;
  /** The global index of the block's first element. */
  readonly first: number;
  /** The elements' own labels, when the file has them. */
  readonly ids: Int32Array | null;
}

export interface MeshVol {
  readonly units: string;
  readonly build: string | null;
  readonly nodes: Float64Array;
  readonly blocks: readonly MeshBlock[];
  readonly elementCount: number;
}

const align8 = (n: number) => (n + 7) & ~7;

/** Decode `mesh.vol.bin`; throws with the reason on anything malformed. */
export function decodeMeshVol(buf: ArrayBuffer | Uint8Array): MeshVol {
  const bytes = buf instanceof Uint8Array ? buf : new Uint8Array(buf);
  if (bytes.byteLength < 12 || new TextDecoder().decode(bytes.subarray(0, 8)) !== MESH_VOL_MAGIC) throw new Error("not a mesh.vol.bin (no ADAMVOL1 magic)");
  const view = new DataView(bytes.buffer, bytes.byteOffset, bytes.byteLength);
  const h = view.getUint32(8, true);
  if (12 + h > bytes.byteLength) throw new Error("mesh.vol.bin: header runs past the end");
  const header = JSON.parse(new TextDecoder().decode(bytes.subarray(12, 12 + h))) as Record<string, unknown>;
  if (header.schema !== MESH_VOL_SCHEMA) throw new Error(`mesh.vol.bin: schema ${String(header.schema)}, expected ${MESH_VOL_SCHEMA}`);
  const data = align8(12 + h);
  // Copies: the arrays are then aligned and outlive (and can be transferred apart from) the file.
  const f64 = (offset: number, n: number) => {
    const at = data + offset;
    if (offset % 8 || at + n * 8 > bytes.byteLength) throw new Error(`mesh.vol.bin: float64 array at ${offset} (${n}) is out of range`);
    return new Float64Array(bytes.slice(at, at + n * 8).buffer);
  };
  const i32 = (offset: number, n: number) => {
    const at = data + offset;
    if (offset % 4 || at + n * 4 > bytes.byteLength) throw new Error(`mesh.vol.bin: int32 array at ${offset} (${n}) is out of range`);
    return new Int32Array(bytes.slice(at, at + n * 4).buffer);
  };
  const n = header.nodes as { offset: number; count: number } | undefined;
  if (!n || !Number.isInteger(n.count)) throw new Error("mesh.vol.bin: no nodes");
  const nodes = f64(n.offset, n.count * 3);
  let first = 0;
  const blocks: MeshBlock[] = [];
  for (const raw of (header.blocks as Record<string, unknown>[] | undefined) ?? []) {
    const type = raw.type as ElementType;
    const npe = NODES_PER_ELEMENT[type];
    if (!npe) throw new Error(`mesh.vol.bin: unknown element type ${String(raw.type)}`);
    const count = Number(raw.count);
    const conn = i32(Number(raw.offset), count * npe);
    for (const k of conn) if (k < 0 || k >= n.count) throw new Error(`mesh.vol.bin: a ${type} block of cell ${String(raw.cell)} names node ${k} of ${n.count}`);
    blocks.push({ type, cell: Number(raw.cell), conn, count, first, ids: raw.ids !== undefined ? i32(Number(raw.ids), count) : null });
    first += count;
  }
  return { units: String(header.units ?? "m"), build: typeof header.build === "string" ? header.build : null, nodes, blocks, elementCount: first };
}

/** Encode a mesh as `mesh.vol.bin` (the publisher's reference; test fixtures). */
export function encodeMeshVol(mesh: { units?: string; build?: string; nodes: ArrayLike<number>; blocks: readonly { type: ElementType; cell: number; conn: ArrayLike<number>; ids?: ArrayLike<number> }[] }): Uint8Array {
  const parts: Uint8Array[] = [];
  let at = 0;
  const put = (a: Float64Array | Int32Array) => {
    const offset = at;
    const b = new Uint8Array(a.buffer, a.byteOffset, a.byteLength);
    const padded = new Uint8Array(align8(b.byteLength));
    padded.set(b);
    parts.push(padded);
    at += padded.byteLength;
    return offset;
  };
  const header = {
    schema: MESH_VOL_SCHEMA,
    units: mesh.units ?? "m",
    ...(mesh.build ? { build: mesh.build } : {}),
    nodes: { offset: put(Float64Array.from(mesh.nodes)), count: mesh.nodes.length / 3 },
    blocks: mesh.blocks.map((b) => ({
      type: b.type,
      cell: b.cell,
      count: b.conn.length / NODES_PER_ELEMENT[b.type],
      offset: put(Int32Array.from(b.conn)),
      ...(b.ids ? { ids: put(Int32Array.from(b.ids)) } : {}),
    })),
  };
  const json = new TextEncoder().encode(JSON.stringify(header));
  const data = align8(12 + json.byteLength);
  const out = new Uint8Array(data + at);
  out.set(new TextEncoder().encode(MESH_VOL_MAGIC), 0);
  new DataView(out.buffer).setUint32(8, json.byteLength, true);
  out.set(json, 12);
  let p = data;
  for (const part of parts) {
    out.set(part, p);
    p += part.byteLength;
  }
  return out;
}

/** The block and local index of global element `e`. */
export function blockOf(vol: MeshVol, e: number): { block: MeshBlock; local: number } | null {
  for (const b of vol.blocks) if (e >= b.first && e < b.first + b.count) return { block: b, local: e - b.first };
  return null;
}
