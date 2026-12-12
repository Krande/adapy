// A GLB in the layout ADA Studio's model loader reads (what `ada.cadit.step.glb_spill` writes): so
// the partition panes are ordinary models in the Studio viewport -- the same renderer, materials,
// lighting, picking, camera, Scene tree and selected-object panel as any model.
//
//   nodes      root (named `rootName`) -> one node `node<m>` per material, one merged TRIANGLES
//              primitive each (non-indexed soup, indices 0..n-1)
//   extras     id_hierarchy {nid: [name, parent]} (root "0", parent "*"; each body a node under it),
//              draw_ranges_node<m> {nid: [start, len]} (index units in material m's buffer),
//              face_ranges_node<m> {nid: [[start, len, faceId, seq]]} (relative, optional) --
//              the Studio face picking contract
//   extension  ADA_EXT_data: assembly_guid + design_objects[{name, object_guids, object_metadata}],
//              so the Properties panel shows each body's metadata (`registerLineageFromExtension`)
//
// No three.js: node-testable.

export interface StudioBody {
  /** The node name: what the Scene tree, the picks and the Properties panel call it. */
  readonly name: string;
  /** Triangle soup, 9 floats per triangle. */
  readonly positions: Float32Array;
  /** sRGB 0..1. */
  readonly color: readonly [number, number, number];
  /** Per-face sub-ranges, in triangles from the body's start. */
  readonly faceRanges?: readonly { start: number; count: number; faceId: number }[];
  /** Shown in the Properties panel (type, plate, thickness, technique...). */
  readonly metadata?: Readonly<Record<string, unknown>>;
}

export interface StudioGlbOptions {
  readonly rootName: string;
  /** A stable id for the model (`ADA_EXT_data.assembly_guid`); object guids derive from it. */
  readonly assemblyGuid: string;
  /** More scene extras (e.g. `ADA_topology`). */
  readonly extras?: Readonly<Record<string, unknown>>;
}

const pad4 = (n: number) => (4 - (n % 4)) % 4;

export function encodeStudioGlb(bodies: readonly StudioBody[], opts: StudioGlbOptions): Uint8Array {
  // Materials by colour.
  const matOf = new Map<string, number>();
  const colors: (readonly [number, number, number])[] = [];
  const bodyMat = bodies.map((b) => {
    const k = b.color.map((c) => c.toFixed(4)).join(",");
    let m = matOf.get(k);
    if (m === undefined) {
      m = colors.length;
      matOf.set(k, m);
      colors.push(b.color);
    }
    return m;
  });
  const hierarchy: Record<string, [string, string]> = { "0": [opts.rootName, "*"] };
  const draw: Record<string, Record<string, [number, number]>> = {};
  const faces: Record<string, Record<string, [number, number, number, number][]>> = {};
  // Pre-size one Float32Array per material instead of pushing boxed JS floats into number[].
  const matLengths = new Uint32Array(colors.length);
  for (let i = 0; i < bodies.length; i++) matLengths[bodyMat[i]] += bodies[i].positions.length;
  const perMat: Float32Array[] = colors.map((_, m) => new Float32Array(matLengths[m]));
  const matCursors = new Uint32Array(colors.length);
  const objectGuids: Record<string, string> = {};
  const objectMetadata: Record<string, Record<string, unknown>> = {};
  let seq = 0;
  bodies.forEach((b, i) => {
    const nid = String(i + 1);
    const m = bodyMat[i];
    hierarchy[nid] = [b.name, "0"];
    const cursor = matCursors[m];
    const start = cursor / 3;
    perMat[m].set(b.positions, cursor);
    matCursors[m] = cursor + b.positions.length;
    const len = Math.floor(b.positions.length / 3);
    (draw[`draw_ranges_node${m}`] ??= {})[nid] = [start, len];
    if (b.faceRanges?.length) (faces[`face_ranges_node${m}`] ??= {})[nid] = b.faceRanges.map((r) => [r.start * 3, r.count * 3, r.faceId, seq++]);
    objectGuids[b.name] = `${opts.assemblyGuid}-${i + 1}`;
    if (b.metadata) objectMetadata[b.name] = { ...b.metadata };
  });

  interface MatWritePlan {
    readonly positions: Float32Array;
    readonly count: number;
    readonly u16: boolean;
    readonly idxByteOffset: number;
    readonly posByteOffset: number;
  }
  const plans: MatWritePlan[] = [];
  const bufferViews: object[] = [];
  const accessors: object[] = [];
  const meshes: object[] = [];
  const nodes: object[] = [{ name: opts.rootName, children: [] as number[] }];
  const materials: object[] = [];
  let off = 0;
  perMat.forEach((p, m) => {
    if (!p.length) return;
    const n = p.length / 3;
    const u16 = n <= 65535;
    let minX = Infinity, minY = Infinity, minZ = Infinity;
    let maxX = -Infinity, maxY = -Infinity, maxZ = -Infinity;
    for (let i = 0; i < p.length; i += 3) {
      const x = p[i], y = p[i + 1], z = p[i + 2];
      if (x < minX) minX = x;
      if (y < minY) minY = y;
      if (z < minZ) minZ = z;
      if (x > maxX) maxX = x;
      if (y > maxY) maxY = y;
      if (z > maxZ) maxZ = z;
    }
    const min = [minX, minY, minZ];
    const max = [maxX, maxY, maxZ];

    const idxByteLen = n * (u16 ? 2 : 4);
    const idxByteOffset = off;
    const bvI = bufferViews.length;
    bufferViews.push({ buffer: 0, byteOffset: idxByteOffset, byteLength: idxByteLen });
    off += idxByteLen + pad4(idxByteLen);
    accessors.push({ bufferView: bvI, componentType: u16 ? 5123 : 5125, count: n, type: "SCALAR", min: [0], max: [n - 1] });
    const accI = accessors.length - 1;

    const posByteLen = p.byteLength;
    const posByteOffset = off;
    const bvP = bufferViews.length;
    bufferViews.push({ buffer: 0, byteOffset: posByteOffset, byteLength: posByteLen });
    off += posByteLen + pad4(posByteLen);
    accessors.push({ bufferView: bvP, componentType: 5126, count: n, type: "VEC3", min, max });
    const accP = accessors.length - 1;

    plans.push({ positions: p, count: n, u16, idxByteOffset, posByteOffset });
    meshes.push({ name: `node${m}`, primitives: [{ attributes: { POSITION: accP }, indices: accI, mode: 4, material: materials.length }] });
    const [r, g, b] = colors[m];
    materials.push({ name: `mat${m}`, pbrMetallicRoughness: { baseColorFactor: [r, g, b, 1], metallicFactor: 0.1, roughnessFactor: 0.7 }, doubleSided: true });
    (nodes[0] as { children: number[] }).children.push(nodes.length);
    nodes.push({ name: `node${m}`, mesh: meshes.length - 1 });
  });

  const json = {
    asset: { version: "2.0", generator: "ada-partition-studio" },
    scene: 0,
    scenes: [{ nodes: [0], extras: { id_hierarchy: hierarchy, ...draw, ...faces, ...(opts.extras ?? {}) } }],
    nodes,
    meshes,
    accessors,
    bufferViews,
    buffers: [{ byteLength: off }],
    materials,
    extensionsUsed: ["ADA_EXT_data"],
    extensions: {
      ADA_EXT_data: {
        version: "1.2.0",
        assembly_guid: opts.assemblyGuid,
        simulation_objects: [],
        design_objects: [{ name: opts.rootName, object_guids: objectGuids, object_metadata: objectMetadata }],
      },
    },
  };

  // Single pre-sized output buffer: write JSON + indices + positions directly with zero intermediate chunk copies.
  const enc = new TextEncoder().encode(JSON.stringify(json));
  const jsonPad = pad4(enc.length);
  const jsonLen = enc.length + jsonPad;
  const total = 12 + 8 + jsonLen + (off ? 8 + off : 0);
  const out = new Uint8Array(total);
  const dv = new DataView(out.buffer);
  dv.setUint32(0, 0x46546c67, true);
  dv.setUint32(4, 2, true);
  dv.setUint32(8, total, true);
  dv.setUint32(12, jsonLen, true);
  dv.setUint32(16, 0x4e4f534a, true);
  out.set(enc, 20);
  for (let i = 0; i < jsonPad; i++) out[20 + enc.length + i] = 0x20;
  if (off) {
    const binHeader = 20 + jsonLen;
    dv.setUint32(binHeader, off, true);
    dv.setUint32(binHeader + 4, 0x004e4942, true);
    const binBase = binHeader + 8;
    for (const plan of plans) {
      const idxStart = binBase + plan.idxByteOffset;
      if (plan.u16) {
        const u16View = new Uint16Array(out.buffer, idxStart, plan.count);
        for (let i = 0; i < plan.count; i++) u16View[i] = i;
      } else {
        const u32View = new Uint32Array(out.buffer, idxStart, plan.count);
        for (let i = 0; i < plan.count; i++) u32View[i] = i;
      }
      out.set(new Uint8Array(plan.positions.buffer, plan.positions.byteOffset, plan.positions.byteLength), binBase + plan.posByteOffset);
    }
  }
  return out;
}

export function assembleGlb(json: object, binChunks: readonly Uint8Array[]): Uint8Array {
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

/** "#rrggbb" -> sRGB 0..1. */
export function hexRgb(hex: string): [number, number, number] {
  const v = parseInt(hex.replace("#", ""), 16);
  return [((v >> 16) & 255) / 255, ((v >> 8) & 255) / 255, (v & 255) / 255];
}
