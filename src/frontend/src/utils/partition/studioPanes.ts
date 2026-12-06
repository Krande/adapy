// The three partition panes as ordinary Studio models (`topo/studioGlb.ts`): what each pane's GLB
// holds, so the regular model renderer draws them and the regular selection and Properties panel
// work on them.
//
//   input solids  one body per source solid, KEEPING its node name (the source entity's name)
//                 and node extras; from `input.glb` when the run has one, else the partition's
//                 cells merged per plate (an approximation). Metadata: type / thickness from
//                 partition@1 `sources`, the node's own extras, and the cell count.
//   partitioned   one body per cell, `cell:<id>`, with the topology face ranges (Studio face
//                 picking returns the topology face id) and the cell's attributes as metadata.
//   hex mesh      the mesh GLB's nodes, one per cell, `cell:<id>`.
//
// No three.js, no stores: node-testable.

import type { PartitionResult } from "@/assets/partitions";
import { parseCellNodeName } from "@/topo/adapters/cellsGlb";
import { parseGlb, primitiveSoup, walkNodes } from "@/topo/glb";
import type { TopoIndex } from "@/topo/model";
import { sourcesOf } from "@/topo/queries";
import { hexRgb, type StudioBody } from "@/topo/studioGlb";

import type { CellOverride } from "./journal";
import { entityId } from "./reference";

export const CELL_PREFIX = "cell:";
const CELL_GREY: [number, number, number] = [0.62, 0.64, 0.66];
const PALETTE = ["#5b8def", "#e07b39", "#4fb286", "#c05ec9", "#d6b43a", "#47b5c9", "#e05a6b", "#8c8c3e", "#7a6be0", "#5fa04e"];

export const cellNodeName = (id: number) => `${CELL_PREFIX}${id}`;

/** The cell id a node name means, or null. */
export function cellIdOfName(name: string | null | undefined): number | null {
  if (!name) return null;
  const m = /^cell:(\d+)$/.exec(name);
  return m ? Number(m[1]) : null;
}

/** A body's colour by its order: the same palette for the same run. */
export function bodyColor(i: number): [number, number, number] {
  return hexRgb(PALETTE[i % PALETTE.length]);
}

export function cellBodies(index: TopoIndex, overrides: ReadonlyMap<number, CellOverride>): StudioBody[] {
  return index.model.cells.map((c) => {
    const a = c.attrs;
    const technique = overrides.get(c.id)?.technique ?? (a.technique as string | undefined);
    const metadata: Record<string, unknown> = {
      type: "Partition cell",
      id: entityId({ kind: "solid", id: c.id }),
      plate: sourcesOf(a).join(", "),
      technique: technique ?? "",
      reason: (a.reason as string) || (a.report_reason as string) || "",
      volume: +c.volume.toPrecision(6),
      layers: overrides.get(c.id)?.nLayers ?? a.n_layers ?? null,
      sliver: a.sliver === true,
      locator: c.point.map((v) => +v.toPrecision(6)),
    };
    if (a.report_status) metadata.status = a.report_status;
    return { name: cellNodeName(c.id), positions: c.positions, color: CELL_GREY, faceRanges: c.faceRanges, metadata };
  });
}

/** The input solids: from `input.glb` (node names and extras kept), else cells merged per plate. */
export function inputBodies(inputGlb: Uint8Array | ArrayBuffer | null, index: TopoIndex, result: PartitionResult | null): StudioBody[] {
  const sources = result?.sources ?? {};
  const cellsPer = new Map<string, number>();
  for (const c of index.model.cells) for (const s of sourcesOf(c.attrs)) cellsPer.set(s, (cellsPer.get(s) ?? 0) + 1);
  const meta = (name: string, extras?: Record<string, unknown>): Record<string, unknown> => {
    const src = sources[name];
    return {
      type: src?.kind ? src.kind.charAt(0).toUpperCase() + src.kind.slice(1) : "Solid",
      ...(src?.thickness !== undefined ? { thickness: src.thickness } : {}),
      ...(extras ?? {}),
      partition_cells: cellsPer.get(name) ?? 0,
    };
  };
  if (inputGlb) {
    const glb = parseGlb(inputGlb);
    const out: StudioBody[] = [];
    for (const { node, world } of walkNodes(glb)) {
      if (node.mesh === undefined) continue;
      const mesh = glb.json.meshes?.[node.mesh];
      if (!mesh) continue;
      const soups = mesh.primitives.filter((p) => (p.mode ?? 4) === 4 && p.attributes.POSITION !== undefined).map((p) => primitiveSoup(glb, p, world));
      if (!soups.length) continue;
      const positions = new Float32Array(soups.reduce((s, a) => s + a.length, 0));
      let at = 0;
      for (const s of soups) {
        positions.set(s, at);
        at += s.length;
      }
      const name = node.name ?? mesh.name ?? `body ${out.length}`;
      out.push({ name, positions, color: bodyColor(out.length), metadata: meta(name, node.extras) });
    }
    return out;
  }
  // No input.glb: merge the cells of each plate (first source) into one body.
  const byPlate = new Map<string, Float32Array[]>();
  for (const c of index.model.cells) {
    const plate = sourcesOf(c.attrs)[0] ?? "unassigned";
    (byPlate.get(plate) ?? byPlate.set(plate, []).get(plate)!).push(c.positions);
  }
  return [...byPlate.entries()].map(([name, parts], i) => {
    const positions = new Float32Array(parts.reduce((s, a) => s + a.length, 0));
    let at = 0;
    for (const p of parts) {
      positions.set(p, at);
      at += p.length;
    }
    return { name, positions, color: bodyColor(i), metadata: { ...meta(name), note: "merged from the partition's cells (the run has no input.glb)" } };
  });
}

/** The hex mesh GLB's nodes as cells (`cell:<id>` from the node name). */
export function meshBodies(meshGlb: Uint8Array | ArrayBuffer): StudioBody[] {
  const glb = parseGlb(meshGlb);
  const out: StudioBody[] = [];
  for (const { node, world } of walkNodes(glb)) {
    if (node.mesh === undefined) continue;
    const mesh = glb.json.meshes?.[node.mesh];
    if (!mesh) continue;
    const soups = mesh.primitives.filter((p) => (p.mode ?? 4) === 4).map((p) => primitiveSoup(glb, p, world));
    if (!soups.length) continue;
    const positions = new Float32Array(soups.reduce((s, a) => s + a.length, 0));
    let at = 0;
    for (const s of soups) {
      positions.set(s, at);
      at += s.length;
    }
    const id = parseCellNodeName(node.name).id ?? out.length;
    out.push({ name: cellNodeName(id), positions, color: CELL_GREY, metadata: { type: "Mesh block", id: entityId({ kind: "solid", id }) } });
  }
  return out;
}

/** The cells a plate (an input body's name) was split into, and the plates of cells. */
export function cellsOfPlates(index: TopoIndex, plates: Iterable<string>): number[] {
  const want = new Set(plates);
  return index.model.cells.filter((c) => sourcesOf(c.attrs).some((s) => want.has(s))).map((c) => c.id);
}

export function platesOfCells(index: TopoIndex, cells: Iterable<number>): string[] {
  const out = new Set<string>();
  for (const id of cells) for (const s of sourcesOf(index.cell(id)?.attrs ?? {})) out.add(s);
  return [...out];
}
