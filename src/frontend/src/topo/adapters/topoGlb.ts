// Adapter: an `ada.topo@1` topology GLB (`ada.cadit.topo_glb`, later adacpp's native writer)
// -> `TopoModel`. The contract, from `scenes[0].extras`:
//
//   id_hierarchy        {nid: [name, parent]}; cells are `cell:<id>` under the root `partition`
//   draw_ranges_node0   {nid: [start, len]}            index units into mesh `node0`
//   face_ranges_node0   {nid: [[start, len, faceId, seq]]}  relative to the node's draw range;
//                        an internal face appears under BOTH cells with the same faceId
//   edge_ranges         {nid: [[start, len, edgeId]]}  absolute, in the `edges` LINES primitive
//   ADA_topology        the table: schema "ada.topo@1", build, cells, faces, edges, vertices

import { readAccessor, walkNodes, type Glb } from "../glb";
import { TOPO_SCHEMA, type CellFaceRange, type TopoCell, type TopoEdge, type TopoFace, type TopoModel, type TopoVertex } from "../model";
import type { Vec3 } from "../ref";

export const TOPO_EXTRAS_KEY = "ADA_topology";

type Rec = Record<string, unknown>;

/** Whether a GLB carries the topology contract. */
export function isTopoGlb(glb: Glb): boolean {
  const t = glb.json.scenes?.[glb.json.scene ?? 0]?.extras?.[TOPO_EXTRAS_KEY] as Rec | undefined;
  return !!t && t.schema === TOPO_SCHEMA;
}

const vec = (v: unknown): Vec3 => (Array.isArray(v) && v.length >= 3 ? [Number(v[0]), Number(v[1]), Number(v[2])] : [0, 0, 0]);
const vecOrNull = (v: unknown): Vec3 | null => (Array.isArray(v) && v.length >= 3 ? vec(v) : null);
const nums = (v: unknown): number[] => (Array.isArray(v) ? v.map(Number).filter(Number.isFinite) : []);
const strs = (v: unknown): string[] => (Array.isArray(v) ? v.filter((s): s is string => typeof s === "string") : []);

export function topoModelFromGlb(glb: Glb, owner: string): TopoModel {
  const extras = (glb.json.scenes?.[glb.json.scene ?? 0]?.extras ?? {}) as Rec;
  const table = extras[TOPO_EXTRAS_KEY] as Rec | undefined;
  if (!table || table.schema !== TOPO_SCHEMA) throw new Error(`not an ${TOPO_SCHEMA} topology GLB`);
  const hierarchy = (extras.id_hierarchy ?? {}) as Record<string, [string, unknown]>;
  const draw = (extras.draw_ranges_node0 ?? {}) as Record<string, [number, number]>;
  const faceRanges = (extras.face_ranges_node0 ?? {}) as Record<string, [number, number, number, number][]>;
  const edgeRanges = (extras.edge_ranges ?? {}) as Record<string, [number, number, number][]>;

  let triPos: Float32Array | null = null;
  let triIdx: Uint32Array | null = null;
  let linePos: Float32Array | null = null;
  let lineIdx: Uint32Array | null = null;
  for (const { node } of walkNodes(glb)) {
    if (node.mesh === undefined) continue;
    const prim = glb.json.meshes?.[node.mesh]?.primitives[0];
    if (!prim) continue;
    const pos = readAccessor(glb, prim.attributes.POSITION) as Float32Array;
    const idx = prim.indices !== undefined ? (readAccessor(glb, prim.indices) as Uint32Array) : Uint32Array.from({ length: pos.length / 3 }, (_, i) => i);
    if ((prim.mode ?? 4) === 4 && node.name === "node0") {
      triPos = pos;
      triIdx = idx;
    } else if (prim.mode === 1) {
      linePos = pos;
      lineIdx = idx;
    }
  }

  const tableCells = (Array.isArray(table.cells) ? table.cells : []) as Rec[];
  const cellById = new Map(tableCells.map((c) => [Number(c.id), c]));
  const cells: TopoCell[] = [];
  const edgePolylines = new Map<number, Float32Array>();
  for (const [nid, entry] of Object.entries(hierarchy)) {
    const m = /^cell:(\d+)$/.exec(String(entry?.[0] ?? ""));
    if (!m) continue;
    const id = Number(m[1]);
    const row = cellById.get(id) ?? {};
    const [start, len] = draw[nid] ?? [0, 0];
    const positions = new Float32Array(len * 3);
    if (triPos && triIdx) {
      for (let i = 0; i < len; i++) {
        const v = triIdx[start + i];
        positions[i * 3] = triPos[v * 3];
        positions[i * 3 + 1] = triPos[v * 3 + 1];
        positions[i * 3 + 2] = triPos[v * 3 + 2];
      }
    }
    const ranges: CellFaceRange[] = (faceRanges[nid] ?? [])
      .map(([s, l, faceId]) => ({ start: Math.floor(s / 3), count: Math.floor(l / 3), faceId: Number(faceId) }))
      .sort((a, b) => a.start - b.start);
    const { id: _id, point, centroid, volume, ...attrs } = row;
    void _id;
    cells.push({
      id,
      name: `cell:${id}`,
      positions,
      faceRanges: ranges,
      centroid: vec(centroid),
      point: vec(point ?? centroid),
      volume: Number(volume ?? 0),
      attrs,
    });
    if (linePos && lineIdx) {
      for (const [s, l, edgeId] of edgeRanges[nid] ?? []) {
        // Segments i -> i+1 of one polyline: the first index, then every second one.
        const pts: number[] = [];
        for (let k = s; k < s + l; k += 2) {
          if (k === s) pts.push(lineIdx[k]);
          pts.push(lineIdx[k + 1]);
        }
        const poly = new Float32Array(pts.length * 3);
        pts.forEach((v, i) => poly.set([linePos![v * 3], linePos![v * 3 + 1], linePos![v * 3 + 2]], i * 3));
        edgePolylines.set(Number(edgeId), poly);
      }
    }
  }
  cells.sort((a, b) => a.id - b.id);

  const faces: TopoFace[] = ((Array.isArray(table.faces) ? table.faces : []) as Rec[]).map((f) => {
    const cellsOf = nums(f.cells);
    const role = f.sweep_role;
    return {
      id: Number(f.id),
      cells: cellsOf,
      kind: cellsOf.length > 1 ? "internal" : "boundary",
      surface: String(f.surface ?? "other"),
      area: Number(f.area ?? 0),
      centroid: vec(f.centroid),
      point: vec(f.point ?? f.centroid),
      normal: vecOrNull(f.normal),
      sweepRole: role === "end" || role === "side" ? role : "other",
      plates: strs(f.plates),
      edges: nums(f.edges),
    };
  });
  const edges: TopoEdge[] = ((Array.isArray(table.edges) ? table.edges : []) as Rec[]).map((e) => {
    const seed = e.seed as Rec | undefined;
    const c = seed?.constraint;
    return {
      id: Number(e.id),
      faces: nums(e.faces),
      length: Number(e.length ?? 0),
      mid: vecOrNull(e.mid),
      curve: String(e.curve ?? "other"),
      verts: nums(e.verts),
      polyline: edgePolylines.get(Number(e.id)) ?? new Float32Array(0),
      ...(seed
        ? {
            seed: {
              n: Number(seed.n ?? 1),
              role: String(seed.role ?? "other"),
              source: seed.source === "user" ? ("user" as const) : ("auto" as const),
              constraint: c === "min" || c === "fixed" ? c : ("free" as const),
            },
          }
        : {}),
    };
  });
  const vertices: TopoVertex[] = ((Array.isArray(table.vertices) ? table.vertices : []) as Rec[]).map((v) => ({ id: Number(v.id), p: vec(v.p) }));
  return {
    schema: TOPO_SCHEMA,
    owner,
    build: String(table.build ?? ""),
    units: String(table.units ?? "m"),
    cells,
    faces,
    edges,
    vertices,
    origin: "topo-glb",
  };
}
