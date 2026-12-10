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
//     "node_order": "gmsh" | "vtk",       (optional: the quadratic elements' mid-side node order)
//     "nodes":  {"offset": o, "count": N},                           float64 x, y, z per node
//     "blocks": [{"type": "hex8" | "hex20" | "wedge6" | "wedge15" | "tet4" | "tet10",
//                 "cell": <partition cell id>, "offset": o, "count": E,
//                 "ids": o2}],                                       (optional: int32 element labels)
//   }
//
// A block's connectivity is int32, `count * nodes-per-element`, 0-based node indices in gmsh order.
// Files written before `node_order` existed may hold the quadratic elements' mid-side nodes in VTK
// (Abaqus) order instead: without the field the decoder tells the two apart per block by where the
// mid-side nodes sit, and always hands out gmsh order (`MeshBlock.sourceOrder` says what was read).
// Elements are numbered in block order from 0: block b's element i is `first(b) + i`. A block's
// offsets are multiples of 4 (int32) or 8 (float64). Pure: decoded and encoded here (the encoder is
// the reference for the publisher and builds the test fixtures).

export const MESH_VOL_SCHEMA = "ada.hexpipe/mesh-vol@1";
export const MESH_VOL_MAGIC = "ADAMVOL1";

export const NODES_PER_ELEMENT = { hex8: 8, hex20: 20, wedge6: 6, wedge15: 15, pyramid5: 5, pyramid13: 13, tet4: 4, tet10: 10 } as const;
export type ElementType = keyof typeof NODES_PER_ELEMENT;
/** The corner nodes each type's faces are drawn and keyed by (gmsh order: corners first). */
export const CORNERS: Readonly<Record<ElementType, number>> = { hex8: 8, hex20: 8, wedge6: 6, wedge15: 6, pyramid5: 5, pyramid13: 5, tet4: 4, tet10: 4 };

export interface MeshBlock {
  readonly type: ElementType;
  readonly cell: number;
  readonly conn: Int32Array;
  readonly count: number;
  /** The global index of the block's first element. */
  readonly first: number;
  /** The elements' own labels, when the file has them. */
  readonly ids: Int32Array | null;
  /** The mid-side node order the file held the block in (`conn` is gmsh order either way). */
  readonly sourceOrder: NodeOrder;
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
  // (Uint8Array's own slice: a Node Buffer's slice is a view into a shared pool, not a copy.)
  const copy = (at: number, len: number) => Uint8Array.prototype.slice.call(bytes, at, at + len).buffer;
  const f64 = (offset: number, n: number) => {
    const at = data + offset;
    if (offset % 8 || at + n * 8 > bytes.byteLength) throw new Error(`mesh.vol.bin: float64 array at ${offset} (${n}) is out of range`);
    return new Float64Array(copy(at, n * 8));
  };
  const i32 = (offset: number, n: number) => {
    const at = data + offset;
    if (offset % 4 || at + n * 4 > bytes.byteLength) throw new Error(`mesh.vol.bin: int32 array at ${offset} (${n}) is out of range`);
    return new Int32Array(copy(at, n * 4));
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
    const declared = header.node_order;
    if (declared !== undefined && declared !== "gmsh" && declared !== "vtk") throw new Error(`mesh.vol.bin: node_order ${String(declared)}, expected gmsh or vtk`);
    const sourceOrder: NodeOrder = declared ?? detectNodeOrder(type, conn, nodes);
    if (sourceOrder === "vtk") toGmshOrder(type, conn);
    blocks.push({ type, cell: Number(raw.cell), conn, count, first, ids: raw.ids !== undefined ? i32(Number(raw.ids), count) : null, sourceOrder });
    first += count;
  }
  // Which order the quadratic blocks were read in, once per file.
  if (header.node_order === undefined && typeof console !== "undefined") {
    const tally = new Map<string, number>();
    for (const b of blocks) if (MID_EDGES.gmsh[b.type]) tally.set(`${b.type} ${b.sourceOrder}`, (tally.get(`${b.type} ${b.sourceOrder}`) ?? 0) + 1);
    if (tally.size) console.info(`mesh.vol.bin: no node_order; mid-side node order detected per block: ${[...tally].map(([k, n]) => `${n} ${k}`).join(", ")}`);
  }
  return { units: String(header.units ?? "m"), build: typeof header.build === "string" ? header.build : null, nodes, blocks, elementCount: first };
}

/** Encode a mesh as `mesh.vol.bin` (the publisher's reference; test fixtures). */
export function encodeMeshVol(mesh: { units?: string; build?: string; nodeOrder?: NodeOrder; nodes: ArrayLike<number>; blocks: readonly { type: ElementType; cell: number; conn: ArrayLike<number>; ids?: ArrayLike<number> }[] }): Uint8Array {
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
    ...(mesh.nodeOrder ? { node_order: mesh.nodeOrder } : {}),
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

// --- mid-side node order --------------------------------------------------------------------------

export type NodeOrder = "gmsh" | "vtk";
type Pair = readonly [number, number];

/** The edges (local corners) whose mid-side nodes follow the corners, in each order. */
export const MID_EDGES: Readonly<Record<NodeOrder, Readonly<Partial<Record<ElementType, readonly Pair[]>>>>> = {
  gmsh: {
    hex20: [[0, 1], [0, 3], [0, 4], [1, 2], [1, 5], [2, 3], [2, 6], [3, 7], [4, 5], [4, 7], [5, 6], [6, 7]],
    wedge15: [[0, 1], [0, 2], [0, 3], [1, 2], [1, 4], [2, 5], [3, 4], [3, 5], [4, 5]],
    pyramid13: [[0, 1], [0, 3], [0, 4], [1, 2], [1, 4], [2, 3], [2, 4], [3, 4]],
    tet10: [[0, 1], [1, 2], [2, 0], [3, 0], [3, 2], [3, 1]],
  },
  vtk: {
    hex20: [[0, 1], [1, 2], [2, 3], [3, 0], [4, 5], [5, 6], [6, 7], [7, 4], [0, 4], [1, 5], [2, 6], [3, 7]],
    wedge15: [[0, 1], [1, 2], [2, 0], [3, 4], [4, 5], [5, 3], [0, 3], [1, 4], [2, 5]],
    pyramid13: [[0, 1], [1, 2], [2, 3], [3, 0], [0, 4], [1, 4], [2, 4], [3, 4]],
    tet10: [[0, 1], [1, 2], [2, 0], [0, 3], [1, 3], [2, 3]],
  },
};

const sameEdge = (a: Pair, b: Pair) => (a[0] === b[0] && a[1] === b[1]) || (a[0] === b[1] && a[1] === b[0]);

/** For each gmsh mid-side slot k, the VTK slot holding the same edge's node. */
function vtkToGmsh(type: ElementType): number[] | null {
  const g = MID_EDGES.gmsh[type];
  const v = MID_EDGES.vtk[type];
  return g && v ? g.map((e) => v.findIndex((x) => sameEdge(x, e))) : null;
}

/** Reorder a block's VTK-ordered mid-side nodes to gmsh order, in place. */
export function toGmshOrder(type: ElementType, conn: Int32Array): void {
  const map = vtkToGmsh(type);
  if (!map) return;
  const npe = NODES_PER_ELEMENT[type];
  const c = CORNERS[type];
  const tmp = new Int32Array(npe - c);
  for (let base = 0; base < conn.length; base += npe) {
    for (let k = 0; k < tmp.length; k++) tmp[k] = conn[base + c + map[k]];
    conn.set(tmp, base + c);
  }
}

/** How far (relative to the edge length, mean over a sample of elements) a block's mid-side nodes
 *  sit from their edges' midpoints, read in `order`. */
export function midNodeMisfit(type: ElementType, conn: Int32Array, nodes: Float64Array, order: NodeOrder, sample = 256): number {
  const edges = MID_EDGES[order][type];
  if (!edges) return 0;
  const npe = NODES_PER_ELEMENT[type];
  const c = CORNERS[type];
  const count = conn.length / npe;
  const step = Math.max(1, Math.floor(count / sample));
  let sum = 0;
  let n = 0;
  for (let e = 0; e < count; e += step) {
    const base = e * npe;
    edges.forEach(([a, b], k) => {
      const na = conn[base + a] * 3;
      const nb = conn[base + b] * 3;
      const nm = conn[base + c + k] * 3;
      let d2 = 0;
      let l2 = 0;
      for (let i = 0; i < 3; i++) {
        d2 += (nodes[nm + i] - (nodes[na + i] + nodes[nb + i]) / 2) ** 2;
        l2 += (nodes[nb + i] - nodes[na + i]) ** 2;
      }
      sum += Math.sqrt(d2 / Math.max(l2, 1e-300));
      n++;
    });
  }
  return n ? sum / n : 0;
}

/** The order a block without a declared `node_order` is in: the one its mid-side nodes fit. */
export function detectNodeOrder(type: ElementType, conn: Int32Array, nodes: Float64Array): NodeOrder {
  if (!MID_EDGES.gmsh[type] || !conn.length) return "gmsh";
  const g = midNodeMisfit(type, conn, nodes, "gmsh");
  const v = midNodeMisfit(type, conn, nodes, "vtk");
  return v < g ? "vtk" : "gmsh";
}

/** The mesh with its blocks' cell ids put through `map`: the publisher numbers the blocks by the
 *  partition's cell ids (partition.json `cells[].id`), which need not be the topology's (the viewer
 *  matches them by locator: a topology cell's `attrs.partition_id`). A cell id `map` does not know
 *  becomes `-1 - id`, so it never stands for another cell. */
export function remapMeshCells(vol: MeshVol, map: ReadonlyMap<number, number> | readonly (readonly [number, number])[] | null | undefined): MeshVol {
  if (!map) return vol;
  const m = map instanceof Map ? map : new Map(map as readonly (readonly [number, number])[]);
  if (!m.size || vol.blocks.every((b) => m.get(b.cell) === b.cell)) return vol;
  return { ...vol, blocks: vol.blocks.map((b) => ({ ...b, cell: m.get(b.cell) ?? -1 - b.cell })) };
}

/** The block and local index of global element `e`. */
export function blockOf(vol: MeshVol, e: number): { block: MeshBlock; local: number } | null {
  for (const b of vol.blocks) if (e >= b.first && e < b.first + b.count) return { block: b, local: e - b.first };
  return null;
}
