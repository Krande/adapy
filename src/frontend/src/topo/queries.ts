// Topology queries: pure set maths over the adjacency table -- no geometry beyond face normals.
// The answers to "give me the interface between these cells", "all internal faces of plate X",
// "grow by angle" (Abaqus's by-angle selection), coplanar / parallel faces and one-ring growth.

import { dot, unit } from "./ref";
import type { TopoFace, TopoModel } from "./model";

/** Faces shared by two cells of `cells` (the interfaces of a cell set). */
export function facesBetweenCells(model: TopoModel, cells: Iterable<number>): number[] {
  const set = new Set(cells);
  return model.faces.filter((f) => f.cells.length === 2 && set.has(f.cells[0]) && set.has(f.cells[1])).map((f) => f.id);
}

/** Every face of any of `cells` (internal and boundary). */
export function facesOfCells(model: TopoModel, cells: Iterable<number>): number[] {
  const set = new Set(cells);
  return model.faces.filter((f) => f.cells.some((c) => set.has(c))).map((f) => f.id);
}

/** Internal faces touching any of `cells`. */
export function internalFacesOfCells(model: TopoModel, cells: Iterable<number>): number[] {
  const set = new Set(cells);
  return model.faces.filter((f) => f.kind === "internal" && f.cells.some((c) => set.has(c))).map((f) => f.id);
}

/** Cells whose sources include `plate`. */
export function cellsOfPlate(model: TopoModel, plate: string): number[] {
  return model.cells.filter((c) => sourcesOf(c.attrs).includes(plate)).map((c) => c.id);
}

/** Internal faces of the cells of `plate`. */
export function internalFacesOfPlate(model: TopoModel, plate: string): number[] {
  return internalFacesOfCells(model, cellsOfPlate(model, plate));
}

/** The cells sharing a face with any of `cells`, not including them. */
export function neighbourCells(model: TopoModel, cells: Iterable<number>): number[] {
  const set = new Set(cells);
  const out = new Set<number>();
  for (const f of model.faces) {
    if (f.cells.length !== 2) continue;
    const [a, b] = f.cells;
    if (set.has(a) && !set.has(b)) out.add(b);
    if (set.has(b) && !set.has(a)) out.add(a);
  }
  return [...out].sort((x, y) => x - y);
}

/** The faces sharing an edge with any of `faces` (one ring), not including them. */
export function faceRing(model: TopoModel, faces: Iterable<number>): number[] {
  const set = new Set(faces);
  const edges = new Set<number>();
  for (const f of model.faces) if (set.has(f.id)) for (const e of f.edges) edges.add(e);
  const out = new Set<number>();
  for (const e of model.edges) {
    if (!edges.has(e.id)) continue;
    for (const f of e.faces) if (!set.has(f)) out.add(f);
  }
  return [...out].sort((x, y) => x - y);
}

/**
 * Grow from `seed` across edges while the angle between neighbouring planar faces stays under
 * `maxDeg` (Abaqus "by angle"). Curved faces (no normal) are joined to a neighbour and grown
 * through. Only faces of the same cell set as the seed's first cell are reached when
 * `sameCellOnly` -- the outer skin of one cell -- else any.
 */
export function growByAngle(model: TopoModel, seed: number, maxDeg: number, sameCellOnly = false): number[] {
  const byId = new Map(model.faces.map((f) => [f.id, f]));
  const start = byId.get(seed);
  if (!start) return [];
  const cosMax = Math.cos((maxDeg * Math.PI) / 180);
  const edgeFaces = new Map(model.edges.map((e) => [e.id, e.faces]));
  const out = new Set([seed]);
  const queue: TopoFace[] = [start];
  while (queue.length) {
    const f = queue.shift()!;
    for (const e of f.edges) {
      for (const nid of edgeFaces.get(e) ?? []) {
        if (out.has(nid)) continue;
        const n = byId.get(nid);
        if (!n || n.kind !== start.kind) continue;
        if (sameCellOnly && !n.cells.includes(start.cells[0])) continue;
        if (f.normal && n.normal && dot(unit(f.normal), unit(n.normal)) < cosMax) continue;
        out.add(nid);
        queue.push(n);
      }
    }
  }
  return [...out].sort((a, b) => a - b);
}

/** Planar faces in the same plane as `seed` (within `tol` of it, normals parallel). */
export function coplanarFaces(model: TopoModel, seed: number, tol: number): number[] {
  const s = model.faces.find((f) => f.id === seed);
  if (!s?.normal) return [];
  const n = unit(s.normal);
  const d0 = dot(n, s.point);
  return model.faces
    .filter((f) => f.normal && Math.abs(dot(unit(f.normal), n)) > 0.9999 && Math.abs(dot(n, f.point) - d0) <= tol)
    .map((f) => f.id);
}

/** Planar faces parallel to `seed` (either direction). */
export function parallelFaces(model: TopoModel, seed: number): number[] {
  const s = model.faces.find((f) => f.id === seed);
  if (!s?.normal) return [];
  const n = unit(s.normal);
  return model.faces.filter((f) => f.normal && Math.abs(dot(unit(f.normal), n)) > 0.9999).map((f) => f.id);
}

/** The edges of `faces`. */
export function edgesOfFaces(model: TopoModel, faces: Iterable<number>): number[] {
  const set = new Set(faces);
  const out = new Set<number>();
  for (const f of model.faces) if (set.has(f.id)) for (const e of f.edges) out.add(e);
  return [...out].sort((a, b) => a - b);
}

/** A cell's sources (its partition attribute), as strings. */
export function sourcesOf(attrs: Readonly<Record<string, unknown>>): string[] {
  const s = attrs.sources;
  return Array.isArray(s) ? s.filter((x): x is string => typeof x === "string") : [];
}

/** Every source (plate) named by the model's cells, sorted. */
export function platesOf(model: TopoModel): string[] {
  const out = new Set<string>();
  for (const c of model.cells) for (const s of sourcesOf(c.attrs)) out.add(s);
  return [...out].sort();
}

/** `plates` of each face: the union of its cells' sources (when the table did not say). */
export function facePlates(model: TopoModel, face: TopoFace): string[] {
  if (face.plates.length) return [...face.plates];
  const out: string[] = [];
  for (const cid of face.cells) {
    const c = model.cells.find((x) => x.id === cid);
    for (const s of c ? sourcesOf(c.attrs) : []) if (!out.includes(s)) out.push(s);
  }
  return out;
}

/** Geometry diagnostics for the query panel: short edges, small faces, slivers. */
export interface TopoDiagnostics {
  readonly shortEdges: number[];
  readonly smallFaces: number[];
  readonly slivers: number[];
}

/** Edges shorter than `edgeRatio` of the median edge, faces smaller than `faceRatio` of the
 *  median face, cells flagged as slivers by the partition. */
export function diagnostics(model: TopoModel, edgeRatio = 0.1, faceRatio = 0.01): TopoDiagnostics {
  const median = (xs: number[]) => {
    const s = [...xs].sort((a, b) => a - b);
    return s.length ? s[Math.floor(s.length / 2)] : 0;
  };
  const me = median(model.edges.map((e) => e.length).filter((l) => l > 0));
  const mf = median(model.faces.map((f) => f.area).filter((a) => a > 0));
  return {
    shortEdges: model.edges.filter((e) => e.length > 0 && e.length < edgeRatio * me).map((e) => e.id),
    smallFaces: model.faces.filter((f) => f.area > 0 && f.area < faceRatio * mf).map((f) => f.id),
    slivers: model.cells.filter((c) => c.attrs.sliver === true).map((c) => c.id),
  };
}
