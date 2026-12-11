// The topology of one build of a cell model (a partitioned solid), as the viewer holds it: the
// `ada.topo@1` table plus the per-cell triangles, with face ranges whose ids are shared across
// internal faces. Built from a topology GLB (`adapters/topoGlb.ts`) or derived from plain per-cell
// meshes (`derive.ts`). Implements `LocatorIndex` so persisted locators resolve against it.
//
// No three.js: node-testable.

import type { LocatorIndex, TopoRef, Vec3 } from "./ref";

export const TOPO_SCHEMA = "ada.topo@1";

/** A face's triangles inside its cell's soup, in TRIANGLES (not floats, not indices). */
export interface CellFaceRange {
  readonly start: number;
  readonly count: number;
  readonly faceId: number;
}

export interface TopoCell {
  readonly id: number;
  /** The cell's node name (`cell:<id>`, or the source GLB's node name). */
  readonly name: string;
  /** Triangle soup, outward wound, grouped by face (9 floats per triangle). */
  readonly positions: Float32Array;
  readonly faceRanges: readonly CellFaceRange[];
  readonly centroid: Vec3;
  /** A point strictly inside: the cell's locator. */
  readonly point: Vec3;
  readonly volume: number;
  /** What else the table says about the cell (a partition's technique, sources, reason...). */
  readonly attrs: Readonly<Record<string, unknown>>;
}

export type FaceKind = "internal" | "boundary";

export interface TopoFace {
  readonly id: number;
  /** One cell for a boundary face, two for an internal one. */
  readonly cells: readonly number[];
  readonly kind: FaceKind;
  readonly surface: string;
  readonly area: number;
  readonly centroid: Vec3;
  /** A point on the face: its locator. */
  readonly point: Vec3;
  /** Outward from `cells[0]`, planar faces only. */
  readonly normal: Vec3 | null;
  /** The surface normal at `point` (curved faces too), when the run published it. */
  readonly normalAtPoint?: Vec3 | null;
  readonly sweepRole: "end" | "side" | "other";
  readonly plates: readonly string[];
  readonly edges: readonly number[];
}

export type SeedConstraint = "free" | "min" | "fixed";

export interface EdgeSeed {
  readonly n: number;
  readonly role: string;
  readonly source: "auto" | "user";
  readonly constraint: SeedConstraint;
}

export interface TopoEdge {
  readonly id: number;
  readonly faces: readonly number[];
  readonly length: number;
  /** The midpoint by arc length: the edge's locator. */
  readonly mid: Vec3 | null;
  readonly curve: string;
  readonly verts: readonly number[];
  /** 3 floats per point. */
  readonly polyline: Float32Array;
  readonly seed?: EdgeSeed;
}

export interface TopoVertex {
  readonly id: number;
  readonly p: Vec3;
}

export interface TopoModel {
  readonly schema: typeof TOPO_SCHEMA;
  /** Who owns the entities (`TopoRef.owner`): the partition document key, a model key... */
  readonly owner: string;
  /** Ids are valid within this build only. */
  readonly build: string;
  readonly units: string;
  readonly cells: readonly TopoCell[];
  readonly faces: readonly TopoFace[];
  readonly edges: readonly TopoEdge[];
  readonly vertices: readonly TopoVertex[];
  /** Where it came from: a topology GLB, or derived from per-cell meshes (faces by angle). */
  readonly origin: "topo-glb" | "derived";
  /** What the cell classifier should know of the run that built it (the mesher's sizes). */
  readonly classifyHints?: ClassifyHints;
}

/** The mesher's sizes of a run (partition.json `options.mesh`, report.json
 *  `mesh_virtual_topology.tol`): with `element_size` the cell classifier runs the mesher's repair
 *  rounds. */
export interface ClassifyHints {
  readonly element_size?: number;
  readonly layer_size?: number;
  readonly min_layers?: number;
  readonly merge_tol?: number;
}

/** Look-ups over a model, built once. */
export interface TopoIndex extends LocatorIndex {
  readonly model: TopoModel;
  cell(id: number): TopoCell | undefined;
  face(id: number): TopoFace | undefined;
  edge(id: number): TopoEdge | undefined;
  /** Every (cell, range) that draws a face: both sides of an internal face. */
  faceRanges(faceId: number): readonly { cell: number; range: CellFaceRange }[];
  /** The face a cell's triangle belongs to. */
  faceAtTriangle(cellId: number, tri: number): number | null;
  /** A model-relative tolerance for locators. */
  readonly tol: number;
  /** The model's axis-aligned bounds `[minx, miny, minz, maxx, maxy, maxz]`. */
  readonly bounds: readonly [number, number, number, number, number, number];
}

export function indexTopo(model: TopoModel): TopoIndex {
  const cells = new Map(model.cells.map((c) => [c.id, c]));
  const faces = new Map(model.faces.map((f) => [f.id, f]));
  const edges = new Map(model.edges.map((e) => [e.id, e]));
  const byFace = new Map<number, { cell: number; range: CellFaceRange }[]>();
  for (const c of model.cells) {
    for (const r of c.faceRanges) {
      let list = byFace.get(r.faceId);
      if (!list) byFace.set(r.faceId, (list = []));
      list.push({ cell: c.id, range: r });
    }
  }
  const bounds = boundsOf(model);
  const extent = Math.hypot(bounds[3] - bounds[0], bounds[4] - bounds[1], bounds[5] - bounds[2]);
  const tol = Math.max(extent * 1e-4, 1e-7);
  const faceSoupCache = new Map<number, Float32Array>();
  const faceSoup = (id: number): Float32Array => {
    let s = faceSoupCache.get(id);
    if (s) return s;
    const first = byFace.get(id)?.[0];
    if (!first) return new Float32Array(0);
    const c = cells.get(first.cell)!;
    s = c.positions.subarray(first.range.start * 9, (first.range.start + first.range.count) * 9);
    faceSoupCache.set(id, s);
    return s;
  };
  return {
    model,
    tol,
    bounds,
    cell: (id) => cells.get(id),
    face: (id) => faces.get(id),
    edge: (id) => edges.get(id),
    faceRanges: (id) => byFace.get(id) ?? [],
    faceAtTriangle(cellId, tri) {
      const c = cells.get(cellId);
      if (!c) return null;
      // Ranges are sorted by start: binary search.
      let lo = 0;
      let hi = c.faceRanges.length - 1;
      while (lo <= hi) {
        const mid = (lo + hi) >> 1;
        const r = c.faceRanges[mid];
        if (tri < r.start) hi = mid - 1;
        else if (tri >= r.start + r.count) lo = mid + 1;
        else return r.faceId;
      }
      return null;
    },
    *cellSoups() {
      for (const c of model.cells) yield [c.id, c.positions] as const;
    },
    *faceSoups() {
      for (const f of model.faces) yield [f.id, faceSoup(f.id), f.normal] as const;
    },
    *edgePolylines() {
      for (const e of model.edges) yield [e.id, e.polyline] as const;
    },
    *vertices() {
      for (const v of model.vertices) yield [v.id, v.p] as const;
    },
  };
}

export function boundsOf(model: Pick<TopoModel, "cells">): [number, number, number, number, number, number] {
  const b: [number, number, number, number, number, number] = [Infinity, Infinity, Infinity, -Infinity, -Infinity, -Infinity];
  for (const c of model.cells) {
    const p = c.positions;
    for (let i = 0; i < p.length; i += 3) {
      if (p[i] < b[0]) b[0] = p[i];
      if (p[i + 1] < b[1]) b[1] = p[i + 1];
      if (p[i + 2] < b[2]) b[2] = p[i + 2];
      if (p[i] > b[3]) b[3] = p[i];
      if (p[i + 1] > b[4]) b[4] = p[i + 1];
      if (p[i + 2] > b[5]) b[5] = p[i + 2];
    }
  }
  if (!Number.isFinite(b[0])) return [0, 0, 0, 0, 0, 0];
  return b;
}

/** The locator of a ref in this model (what is persisted for it). */
export function locatorOf(index: TopoIndex, ref: Pick<TopoRef, "kind" | "id">): { kind: TopoRef["kind"]; point: Vec3; normal?: Vec3 } | null {
  const id = Number(ref.id);
  switch (ref.kind) {
    case "solid": {
      const c = index.cell(id);
      return c ? { kind: "solid", point: c.point } : null;
    }
    case "face": {
      const f = index.face(id);
      return f ? (f.normal ? { kind: "face", point: f.point, normal: f.normal } : { kind: "face", point: f.point }) : null;
    }
    case "edge": {
      const e = index.edge(id);
      return e?.mid ? { kind: "edge", point: e.mid } : null;
    }
    case "vertex": {
      const v = index.model.vertices.find((x) => x.id === id);
      return v ? { kind: "vertex", point: v.p } : null;
    }
  }
}

/** Volume and centroid of a closed, outward-wound triangle soup (divergence theorem). */
export function soupVolume(soup: ArrayLike<number>): { volume: number; centroid: Vec3 } {
  let v = 0;
  let cx = 0;
  let cy = 0;
  let cz = 0;
  for (let i = 0; i + 8 < soup.length; i += 9) {
    const ax = soup[i], ay = soup[i + 1], az = soup[i + 2];
    const bx = soup[i + 3], by = soup[i + 4], bz = soup[i + 5];
    const qx = soup[i + 6], qy = soup[i + 7], qz = soup[i + 8];
    const d = (ax * (by * qz - bz * qy) - ay * (bx * qz - bz * qx) + az * (bx * qy - by * qx)) / 6;
    v += d;
    cx += d * (ax + bx + qx) / 4;
    cy += d * (ay + by + qy) / 4;
    cz += d * (az + bz + qz) / 4;
  }
  if (Math.abs(v) < 1e-30) {
    // Not closed (or flat): the vertex average.
    let n = 0;
    for (let i = 0; i + 2 < soup.length; i += 3) {
      cx += soup[i];
      cy += soup[i + 1];
      cz += soup[i + 2];
      n++;
    }
    return { volume: 0, centroid: n ? [cx / n, cy / n, cz / n] : [0, 0, 0] };
  }
  return { volume: Math.abs(v), centroid: [cx / v, cy / v, cz / v] };
}
