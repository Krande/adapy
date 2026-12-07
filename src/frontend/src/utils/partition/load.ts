// A partition's topology from what is stored: the `ada.topo@1` topology GLB when there is one,
// else the pipeline's per-cell GLB with the topology derived from it. The `partition@1` result
// supplies each cell's attributes (technique, reason, sources, sweep, layers, sliver) -- by the
// cell id in the node name, else by locator -- and its edge seeds, by locator.
//
// No stores, no three.js: node-testable.

import type { PartitionResult } from "@/assets/partitions";
import { cellMeshesFromGlb } from "@/topo/adapters/cellsGlb";
import { isTopoGlb, topoModelFromGlb } from "@/topo/adapters/topoGlb";
import { deriveTopology, type CellMeshInput } from "@/topo/derive";
import { parseGlb } from "@/topo/glb";
import { indexTopo, type EdgeSeed, type TopoCell, type TopoFace, type TopoModel } from "@/topo/model";
import { dot, locate, pointInSoup, unit, type Vec3 } from "@/topo/ref";
import { sourcesOf } from "@/topo/queries";

export interface LoadInput {
  readonly owner: string;
  readonly result?: PartitionResult | null;
  /** A topology GLB (`ada.topo@1`) or the pipeline's per-cell GLB. */
  readonly glb: ArrayBuffer | Uint8Array;
}

export interface Unresolved {
  readonly kind: "cell" | "seed";
  readonly what: string;
  readonly status: "ambiguous" | "none";
  readonly candidates: readonly number[];
}

export interface LoadedPartition {
  readonly model: TopoModel;
  readonly unresolved: readonly Unresolved[];
}

export function loadPartitionTopology({ owner, result, glb }: LoadInput): LoadedPartition {
  const parsed = parseGlb(glb);
  if (isTopoGlb(parsed)) {
    // The table already carries the partition's attributes and seeds.
    return { model: withFaceAttributes(topoModelFromGlb(parsed, owner)), unresolved: [] };
  }
  const meshes = cellMeshesFromGlb(parsed);
  const unresolved: Unresolved[] = [];
  const withAttrs = result ? attachCellAttributes(meshes, result, unresolved) : meshes;
  let model = deriveTopology(withAttrs, { owner, units: result?.units ?? "m", build: buildTag(withAttrs) });
  if (result?.seeds.length) model = attachSeeds(model, result, unresolved);
  return { model: withFaceAttributes(model), unresolved };
}

/** A cheap build tag for a derived model: cell count and a hash of the vertex data. */
function buildTag(cells: readonly CellMeshInput[]): string {
  let h = 2166136261;
  for (const c of cells) {
    h = Math.imul(h ^ c.id, 16777619) >>> 0;
    const p = c.positions;
    for (let i = 0; i < p.length; i += 97) h = Math.imul(h ^ Math.round(p[i] * 1e6), 16777619) >>> 0;
  }
  return `d${cells.length}-${h.toString(16)}`;
}

function attachCellAttributes(meshes: readonly CellMeshInput[], result: PartitionResult, unresolved: Unresolved[]): CellMeshInput[] {
  const byId = new Map(result.cells.map((c) => [c.id, c]));
  const used = new Set<number>();
  const out = meshes.map((m) => {
    const pc = byId.get(m.id);
    if (pc && pointInSoup(m.positions, pc.point)) {
      used.add(pc.id);
      return { ...m, attrs: { ...m.attrs, ...cellAttrs(pc) } };
    }
    return m;
  });
  // Cells whose id did not match: by locator.
  for (const pc of result.cells) {
    if (used.has(pc.id)) continue;
    const hits = out.filter((m) => pointInSoup(m.positions, pc.point));
    if (hits.length !== 1) {
      unresolved.push({ kind: "cell", what: `cell ${pc.id}`, status: hits.length ? "ambiguous" : "none", candidates: hits.map((h) => h.id) });
      continue;
    }
    const i = out.indexOf(hits[0]);
    out[i] = { ...hits[0], attrs: { ...hits[0].attrs, ...cellAttrs(pc) } };
  }
  return out;
}

function cellAttrs(pc: PartitionResult["cells"][number]): Record<string, unknown> {
  return {
    partition_id: pc.id,
    technique: pc.technique,
    sources: [...pc.sources],
    reason: pc.reason ?? "",
    sliver: pc.sliver === true,
    sweep_dir: pc.sweep_dir ?? null,
    thickness: pc.thickness ?? null,
    n_layers: pc.n_layers ?? null,
    sweep_edge_point: pc.sweep_edge ?? null,
  };
}

function attachSeeds(model: TopoModel, result: PartitionResult, unresolved: Unresolved[]): TopoModel {
  const index = indexTopo(model);
  const seeds = new Map<number, EdgeSeed>();
  for (const s of result.seeds) {
    const r = locate(index, { kind: "edge", point: s.point }, index.tol);
    if (r.status !== "ok") {
      unresolved.push({ kind: "seed", what: `seed at (${s.point.map((v) => +v.toPrecision(4)).join(", ")})`, status: r.status, candidates: r.candidates });
      continue;
    }
    seeds.set(r.id, { n: s.n, role: s.role ?? "other", source: "auto", constraint: "free" });
  }
  // The sweep edge of each cell, by locator.
  const cells = model.cells.map((c): TopoCell => {
    const p = c.attrs.sweep_edge_point as Vec3 | null | undefined;
    if (!p) return c;
    const r = locate(index, { kind: "edge", point: p }, index.tol);
    return r.status === "ok" ? { ...c, attrs: { ...c.attrs, sweep_edge: r.id } } : c;
  });
  return { ...model, cells, edges: model.edges.map((e) => (seeds.has(e.id) ? { ...e, seed: seeds.get(e.id) } : e)) };
}

/** `plates` (the union of a face's cells' sources) and `sweepRole` (a planar face of a swept
 *  cell: an end when its normal is along the sweep, a side when across), where the table did not
 *  say. */
export function withFaceAttributes(model: TopoModel): TopoModel {
  const cells = new Map(model.cells.map((c) => [c.id, c]));
  const faces = model.faces.map((f): TopoFace => {
    const plates = f.plates.length ? f.plates : [...new Set(f.cells.flatMap((c) => sourcesOf(cells.get(c)?.attrs ?? {})))];
    let sweepRole = f.sweepRole;
    if (sweepRole === "other" && f.normal) {
      const dir = cells.get(f.cells[0])?.attrs.sweep_dir as Vec3 | null | undefined;
      if (dir) {
        const d = Math.abs(dot(unit(f.normal), unit(dir)));
        sweepRole = d > 0.99 ? "end" : d < 0.01 ? "side" : "other";
      }
    }
    return plates === f.plates && sweepRole === f.sweepRole ? f : { ...f, plates, sweepRole };
  });
  return { ...model, faces };
}
