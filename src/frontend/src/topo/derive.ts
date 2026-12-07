// Topology DERIVED from plain per-cell meshes (a GLB with one node per cell and no face ids --
// what the partition pipeline writes today), so face picking, internal faces and edge seeds work
// before a topology GLB (`ada.topo@1`, `adapters/topoGlb.ts`) is available.
//
//  1. Vertices are welded over the whole model (a tolerance relative to its size).
//  2. In each cell, edge-adjacent triangles whose normals differ by less than `angleDeg` form one
//     face (so a plane is one face and a tessellated cylinder one face; a box's sides are six).
//  3. A face of one cell and a face of another with the same welded vertex set (shared
//     tessellation) -- or failing that, the same centroid and area with opposite normals -- are
//     ONE internal face: one id, drawn in both cells.
//  4. Edges are where faces meet: the boundary segments of each face, grouped by the set of faces
//     that share them, chained into polylines. Vertices are the chains' ends.
//
// A heuristic: two coplanar faces of one cell that touch along an edge merge into one. The
// topology GLB carries the B-rep faces and is preferred whenever it is there.
//
// No three.js: node-testable.

import { pointInSoup, type Vec3 } from "./ref";
import { boundsOf, soupVolume, TOPO_SCHEMA, type CellFaceRange, type TopoCell, type TopoEdge, type TopoFace, type TopoModel, type TopoVertex } from "./model";

export interface CellMeshInput {
  readonly id: number;
  readonly name: string;
  /** Triangle soup, 9 floats per triangle, outward wound. */
  readonly positions: Float32Array;
  readonly attrs?: Readonly<Record<string, unknown>>;
}

export interface DeriveOptions {
  /** Owner of the refs (`TopoRef.owner`). */
  readonly owner: string;
  readonly build?: string;
  readonly units?: string;
  /** Adjacent triangles bending less than this are one face. Default 20 degrees. */
  readonly angleDeg?: number;
}

interface LocalFace {
  tris: number[];
  area: number;
  centroid: [number, number, number];
  normal: [number, number, number];
  planar: boolean;
  vkey: string;
  globalId: number;
}

export function deriveTopology(cells: readonly CellMeshInput[], opts: DeriveOptions): TopoModel {
  const bounds = boundsOf({ cells: cells as unknown as TopoCell[] });
  const extent = Math.hypot(bounds[3] - bounds[0], bounds[4] - bounds[1], bounds[5] - bounds[2]) || 1;
  const weld = extent * 1e-6;
  const cosJoin = Math.cos(((opts.angleDeg ?? 20) * Math.PI) / 180);
  const cosPlanar = Math.cos((1 * Math.PI) / 180);

  // 1. Global vertex welding.
  const vid = new Map<string, number>();
  const vpos: number[] = [];
  const keyOf = (x: number, y: number, z: number) => `${Math.round(x / weld)},${Math.round(y / weld)},${Math.round(z / weld)}`;
  const weldVertex = (x: number, y: number, z: number): number => {
    const k = keyOf(x, y, z);
    let id = vid.get(k);
    if (id === undefined) {
      id = vpos.length / 3;
      vid.set(k, id);
      vpos.push(x, y, z);
    }
    return id;
  };

  // 2. Faces per cell.
  const cellTris: Int32Array[] = [];
  const cellFaces: LocalFace[][] = [];
  const cellTriFace: Int32Array[] = [];
  for (const cell of cells) {
    const p = cell.positions;
    const nt = Math.floor(p.length / 9);
    const tv = new Int32Array(nt * 3);
    const nrm = new Float64Array(nt * 3);
    const area = new Float64Array(nt);
    for (let t = 0; t < nt; t++) {
      const o = t * 9;
      for (let k = 0; k < 3; k++) tv[t * 3 + k] = weldVertex(p[o + k * 3], p[o + k * 3 + 1], p[o + k * 3 + 2]);
      const ux = p[o + 3] - p[o], uy = p[o + 4] - p[o + 1], uz = p[o + 5] - p[o + 2];
      const vx = p[o + 6] - p[o], vy = p[o + 7] - p[o + 1], vz = p[o + 8] - p[o + 2];
      const nx = uy * vz - uz * vy, ny = uz * vx - ux * vz, nz = ux * vy - uy * vx;
      const len = Math.hypot(nx, ny, nz);
      area[t] = len / 2;
      if (len > 0) {
        nrm[t * 3] = nx / len;
        nrm[t * 3 + 1] = ny / len;
        nrm[t * 3 + 2] = nz / len;
      }
    }
    // Union-find over edge-adjacent, nearly coplanar triangles.
    const parent = new Int32Array(nt).map((_, i) => i);
    const find = (i: number): number => {
      while (parent[i] !== i) i = parent[i] = parent[parent[i]];
      return i;
    };
    const edgeTri = new Map<string, number>();
    for (let t = 0; t < nt; t++) {
      for (let k = 0; k < 3; k++) {
        const a = tv[t * 3 + k];
        const b = tv[t * 3 + ((k + 1) % 3)];
        const key = a < b ? `${a}_${b}` : `${b}_${a}`;
        const other = edgeTri.get(key);
        if (other === undefined) {
          edgeTri.set(key, t);
          continue;
        }
        const c = nrm[t * 3] * nrm[other * 3] + nrm[t * 3 + 1] * nrm[other * 3 + 1] + nrm[t * 3 + 2] * nrm[other * 3 + 2];
        const degenerate = area[t] === 0 || area[other] === 0;
        if (c >= cosJoin || degenerate) {
          const ra = find(t);
          const rb = find(other);
          if (ra !== rb) parent[ra] = rb;
        }
      }
    }
    const groups = new Map<number, number[]>();
    for (let t = 0; t < nt; t++) {
      const r = find(t);
      let g = groups.get(r);
      if (!g) groups.set(r, (g = []));
      g.push(t);
    }
    const faces: LocalFace[] = [];
    const triFace = new Int32Array(nt);
    for (const tris of groups.values()) {
      let a = 0;
      const c = [0, 0, 0];
      const n = [0, 0, 0];
      const verts = new Set<number>();
      for (const t of tris) {
        const o = t * 9;
        a += area[t];
        for (let k = 0; k < 3; k++) {
          c[k] += (area[t] * (p[o + k] + p[o + 3 + k] + p[o + 6 + k])) / 3;
          n[k] += area[t] * nrm[t * 3 + k];
        }
        for (let k = 0; k < 3; k++) verts.add(tv[t * 3 + k]);
      }
      const nl = Math.hypot(n[0], n[1], n[2]) || 1;
      const normal: [number, number, number] = [n[0] / nl, n[1] / nl, n[2] / nl];
      let planar = true;
      for (const t of tris) {
        const d = nrm[t * 3] * normal[0] + nrm[t * 3 + 1] * normal[1] + nrm[t * 3 + 2] * normal[2];
        if (area[t] > 0 && d < cosPlanar) {
          planar = false;
          break;
        }
      }
      const idx = faces.length;
      for (const t of tris) triFace[t] = idx;
      faces.push({
        tris,
        area: a,
        centroid: a > 0 ? [c[0] / a, c[1] / a, c[2] / a] : [p[tris[0] * 9], p[tris[0] * 9 + 1], p[tris[0] * 9 + 2]],
        normal,
        planar,
        vkey: [...verts].sort((x, y) => x - y).join(","),
        globalId: -1,
      });
    }
    cellTris.push(tv);
    cellFaces.push(faces);
    cellTriFace.push(triFace);
  }

  // 3. Global face ids: shared vertex set first, else centroid + area with opposite normals.
  const byVkey = new Map<string, { cell: number; face: LocalFace }>();
  const bySpot = new Map<string, { cell: number; face: LocalFace }[]>();
  const spotTol = weld * 100;
  const coarse = (f: LocalFace) => f.centroid.map((v) => Math.round(v / spotTol)).join(",");
  const faceRows: { id: number; cells: number[]; first: LocalFace }[] = [];
  cells.forEach((_, ci) => {
    for (const f of cellFaces[ci]) {
      let match = byVkey.get(f.vkey);
      if (!match || match.cell === ci) {
        const near = bySpot.get(coarse(f)) ?? [];
        match = near.find(
          (m) =>
            m.cell !== ci &&
            Math.abs(m.face.area - f.area) <= 1e-3 * Math.max(m.face.area, f.area) &&
            m.face.normal[0] * f.normal[0] + m.face.normal[1] * f.normal[1] + m.face.normal[2] * f.normal[2] < -0.99,
        );
      }
      if (match && match.cell !== ci && faceRows[match.face.globalId].cells.length === 1) {
        f.globalId = match.face.globalId;
        faceRows[f.globalId].cells.push(ci);
        continue;
      }
      f.globalId = faceRows.length;
      faceRows.push({ id: f.globalId, cells: [ci], first: f });
      byVkey.set(f.vkey, { cell: ci, face: f });
      const ck = coarse(f);
      const list = bySpot.get(ck);
      if (list) list.push({ cell: ci, face: f });
      else bySpot.set(ck, [{ cell: ci, face: f }]);
    }
  });

  // 4. Edges: boundary segments of each face, keyed by the faces sharing them.
  const segFaces = new Map<string, Set<number>>();
  cells.forEach((_, ci) => {
    const tv = cellTris[ci];
    const triFace = cellTriFace[ci];
    const segCount = new Map<string, { face: number; n: number }[]>();
    for (let t = 0; t < triFace.length; t++) {
      for (let k = 0; k < 3; k++) {
        const a = tv[t * 3 + k];
        const b = tv[t * 3 + ((k + 1) % 3)];
        const key = a < b ? `${a}_${b}` : `${b}_${a}`;
        const lf = triFace[t];
        let list = segCount.get(key);
        if (!list) segCount.set(key, (list = []));
        const hit = list.find((x) => x.face === lf);
        if (hit) hit.n++;
        else list.push({ face: lf, n: 1 });
      }
    }
    for (const [key, list] of segCount) {
      // A segment inside one face (used twice by it) is not an edge.
      const boundary = list.filter((x) => x.n === 1);
      if (boundary.length === 0) continue;
      let set = segFaces.get(key);
      if (!set) segFaces.set(key, (set = new Set()));
      for (const x of boundary) set.add(cellFaces[ci][x.face].globalId);
    }
  });
  const groupsByFaces = new Map<string, [number, number][]>();
  for (const [key, set] of segFaces) {
    const fk = [...set].sort((a, b) => a - b).join(",");
    const [a, b] = key.split("_").map(Number);
    let g = groupsByFaces.get(fk);
    if (!g) groupsByFaces.set(fk, (g = []));
    g.push([a, b]);
  }
  const edges: TopoEdge[] = [];
  const faceEdges = new Map<number, number[]>();
  const vertexIds = new Map<number, number>();
  const vertices: TopoVertex[] = [];
  const vertexOf = (v: number): number => {
    let id = vertexIds.get(v);
    if (id === undefined) {
      id = vertices.length;
      vertexIds.set(v, id);
      vertices.push({ id, p: [vpos[v * 3], vpos[v * 3 + 1], vpos[v * 3 + 2]] });
    }
    return id;
  };
  for (const [fk, segs] of groupsByFaces) {
    const faceIds = fk.split(",").map(Number);
    for (const chain of chainSegments(segs)) {
      const poly = new Float32Array(chain.length * 3);
      chain.forEach((v, i) => poly.set([vpos[v * 3], vpos[v * 3 + 1], vpos[v * 3 + 2]], i * 3));
      const { length, mid } = polylineLengthAndMid(poly);
      const closed = chain.length > 2 && chain[0] === chain[chain.length - 1];
      const id = edges.length;
      edges.push({
        id,
        faces: faceIds,
        length,
        mid,
        curve: chain.length === 2 ? "line" : "polyline",
        verts: closed ? [] : [vertexOf(chain[0]), vertexOf(chain[chain.length - 1])],
        polyline: poly,
      });
      for (const f of faceIds) {
        let list = faceEdges.get(f);
        if (!list) faceEdges.set(f, (list = []));
        list.push(id);
      }
    }
  }

  // Cells: triangles regrouped by face, with face ranges.
  const outCells: TopoCell[] = cells.map((cell, ci) => {
    const src = cell.positions;
    const out = new Float32Array(src.length - (src.length % 9));
    const ranges: CellFaceRange[] = [];
    let at = 0;
    for (const f of cellFaces[ci]) {
      const start = at;
      for (const t of f.tris) {
        out.set(src.subarray(t * 9, t * 9 + 9), at * 9);
        at++;
      }
      ranges.push({ start, count: f.tris.length, faceId: f.globalId });
    }
    const { volume, centroid } = soupVolume(out);
    return {
      id: cell.id,
      name: cell.name,
      positions: out,
      faceRanges: ranges,
      centroid,
      point: insidePoint(out, centroid, cellFaces[ci]),
      volume,
      attrs: cell.attrs ?? {},
    };
  });

  const faces: TopoFace[] = faceRows.map((r) => {
    const f = r.first;
    const cellIds = r.cells.map((ci) => cells[ci].id);
    return {
      id: r.id,
      cells: cellIds,
      kind: cellIds.length > 1 ? "internal" : "boundary",
      surface: f.planar ? "plane" : "other",
      area: f.area,
      centroid: f.centroid,
      point: largestTriangleCentroid(cells[r.cells[0]].positions, f.tris),
      normal: f.planar ? f.normal : null,
      sweepRole: "other",
      plates: [],
      edges: faceEdges.get(r.id) ?? [],
    };
  });

  return {
    schema: TOPO_SCHEMA,
    owner: opts.owner,
    build: opts.build ?? "",
    units: opts.units ?? "m",
    cells: outCells,
    faces,
    edges,
    vertices,
    origin: "derived",
  };
}

/** Segments (vertex pairs) chained into polylines; a closed loop repeats its first vertex. */
export function chainSegments(segs: readonly (readonly [number, number])[]): number[][] {
  const adj = new Map<number, number[]>();
  segs.forEach(([a, b], i) => {
    (adj.get(a) ?? adj.set(a, []).get(a)!).push(i);
    (adj.get(b) ?? adj.set(b, []).get(b)!).push(i);
  });
  const used = new Uint8Array(segs.length);
  const chains: number[][] = [];
  const walk = (start: number): number[] => {
    const chain = [start];
    let cur = start;
    for (;;) {
      const next = (adj.get(cur) ?? []).find((i) => !used[i]);
      if (next === undefined) break;
      used[next] = 1;
      const [a, b] = segs[next];
      cur = a === cur ? b : a;
      chain.push(cur);
    }
    return chain;
  };
  // Open chains first, from their ends (a vertex used by one segment), then the closed loops.
  for (const [v, list] of adj) {
    if (list.length !== 1 || used[list[0]]) continue;
    chains.push(walk(v));
  }
  for (let i = 0; i < segs.length; i++) {
    if (used[i]) continue;
    chains.push(walk(segs[i][0]));
  }
  return chains.filter((c) => c.length >= 2);
}

export function polylineLengthAndMid(poly: Float32Array): { length: number; mid: Vec3 | null } {
  const n = poly.length / 3;
  if (n < 2) return { length: 0, mid: null };
  const seg: number[] = [];
  let length = 0;
  for (let i = 0; i < n - 1; i++) {
    const d = Math.hypot(poly[i * 3 + 3] - poly[i * 3], poly[i * 3 + 4] - poly[i * 3 + 1], poly[i * 3 + 5] - poly[i * 3 + 2]);
    seg.push(d);
    length += d;
  }
  let half = length / 2;
  for (let i = 0; i < seg.length; i++) {
    if (half <= seg[i] || i === seg.length - 1) {
      const t = seg[i] > 0 ? Math.min(1, half / seg[i]) : 0;
      return {
        length,
        mid: [
          poly[i * 3] + (poly[i * 3 + 3] - poly[i * 3]) * t,
          poly[i * 3 + 1] + (poly[i * 3 + 4] - poly[i * 3 + 1]) * t,
          poly[i * 3 + 2] + (poly[i * 3 + 5] - poly[i * 3 + 2]) * t,
        ],
      };
    }
    half -= seg[i];
  }
  return { length, mid: null };
}

function largestTriangleCentroid(p: Float32Array, tris: readonly number[]): Vec3 {
  let best = tris[0];
  let bestA = -1;
  for (const t of tris) {
    const o = t * 9;
    const ux = p[o + 3] - p[o], uy = p[o + 4] - p[o + 1], uz = p[o + 5] - p[o + 2];
    const vx = p[o + 6] - p[o], vy = p[o + 7] - p[o + 1], vz = p[o + 8] - p[o + 2];
    const a = Math.hypot(uy * vz - uz * vy, uz * vx - ux * vz, ux * vy - uy * vx);
    if (a > bestA) {
      bestA = a;
      best = t;
    }
  }
  const o = best * 9;
  return [(p[o] + p[o + 3] + p[o + 6]) / 3, (p[o + 1] + p[o + 4] + p[o + 7]) / 3, (p[o + 2] + p[o + 5] + p[o + 8]) / 3];
}

/** The centroid when inside, else the first midpoint between it and a face point that is. */
function insidePoint(soup: Float32Array, centroid: Vec3, faces: readonly LocalFace[]): Vec3 {
  if (pointInSoup(soup, centroid)) return centroid;
  for (const f of faces) {
    const q: Vec3 = [(centroid[0] + f.centroid[0]) / 2, (centroid[1] + f.centroid[1]) / 2, (centroid[2] + f.centroid[2]) / 2];
    if (pointInSoup(soup, q)) return q;
  }
  return centroid;
}
