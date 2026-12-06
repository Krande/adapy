// The three partition panes as ordinary Studio models (`topo/studioGlb.ts`): what each pane's GLB
// holds, so the regular model renderer draws them and the regular selection and Properties panel
// work on them.
//
//   input solids  one body per source solid, KEEPING its name (the source entity's name), from
//                 `input.glb` when the run has one, else the partition's cells merged per plate (an
//                 approximation). Metadata, first found wins per field: the GLB's own
//                 `ADA_EXT_data.object_metadata`, its node extras, then type / thickness from
//                 partition@1 `sources`, and the cell count.
//   partitioned   one body per cell, `cell:<id>`, with the topology face ranges and the cell's
//                 attributes as metadata.
//   hex mesh      the run's `mesh.glb` (Studio layout, a body `mesh:<cell id>` per meshed cell, or
//                 one node per cell), kept as `mesh:<id>`.
//
// Both GLB layouts are read: the Studio layout (`id_hierarchy` + `draw_ranges_node<m>`) and one
// body per node.
//
// No three.js, no stores: node-testable.

import type { PartitionResult } from "@/assets/partitions";
import { parseCellNodeName } from "@/topo/adapters/cellsGlb";
import { parseGlb, primitiveSoup, readAccessor, walkNodes } from "@/topo/glb";
import type { TopoIndex } from "@/topo/model";
import { sourcesOf } from "@/topo/queries";
import { hexRgb, type StudioBody } from "@/topo/studioGlb";

import type { CellOverride } from "./journal";
import { entityId } from "./reference";

export const CELL_PREFIX = "cell:";
const CELL_GREY: [number, number, number] = [0.62, 0.64, 0.66];
const PALETTE = ["#5b8def", "#e07b39", "#4fb286", "#c05ec9", "#d6b43a", "#47b5c9", "#e05a6b", "#8c8c3e", "#7a6be0", "#5fa04e"];

export const cellNodeName = (id: number) => `${CELL_PREFIX}${id}`;
/** A mesh block's name: the cell it meshes. */
export const meshNodeName = (id: number) => `mesh:${id}`;

/** The cell id a body name means (`cell:<id>` or `mesh:<id>`), or null. */
export function cellIdOfName(name: string | null | undefined): number | null {
  if (!name) return null;
  const m = /^(?:cell|mesh):(\d+)$/.exec(name);
  return m ? Number(m[1]) : null;
}

/** A body's colour by its order: the same palette for the same run. */
export function bodyColor(i: number): [number, number, number] {
  return hexRgb(PALETTE[i % PALETTE.length]);
}

export interface GlbBody {
  readonly name: string;
  readonly positions: Float32Array;
  readonly extras?: Record<string, unknown>;
}

function concat(parts: readonly Float32Array[]): Float32Array {
  if (parts.length === 1) return parts[0];
  const out = new Float32Array(parts.reduce((s, a) => s + a.length, 0));
  let at = 0;
  for (const p of parts) {
    out.set(p, at);
    at += p.length;
  }
  return out;
}

/** A GLB's bodies by name, from either layout (a name drawn in several ranges is one body). */
export function glbBodies(bytes: Uint8Array | ArrayBuffer): GlbBody[] {
  const glb = parseGlb(bytes);
  const extras = (glb.json.scenes?.[glb.json.scene ?? 0]?.extras ?? {}) as Record<string, unknown>;
  const hierarchy = extras.id_hierarchy as Record<string, [string, unknown]> | undefined;
  const drawKeys = Object.keys(extras).filter((k) => k.startsWith("draw_ranges_node"));
  if (hierarchy && drawKeys.length) {
    // The merged primitive of each material node `node<m>`.
    const merged = new Map<string, { pos: Float32Array; idx: Uint32Array | null }>();
    for (const { node } of walkNodes(glb)) {
      if (node.mesh === undefined || !node.name) continue;
      const prim = glb.json.meshes?.[node.mesh]?.primitives[0];
      if (!prim || (prim.mode ?? 4) !== 4 || prim.attributes.POSITION === undefined) continue;
      merged.set(node.name, {
        pos: readAccessor(glb, prim.attributes.POSITION) as Float32Array,
        idx: prim.indices !== undefined ? (readAccessor(glb, prim.indices) as Uint32Array) : null,
      });
    }
    const byName = new Map<string, Float32Array[]>();
    for (const key of drawKeys) {
      const buf = merged.get(key.slice("draw_ranges_".length));
      if (!buf) continue;
      for (const [nid, [start, len]] of Object.entries(extras[key] as Record<string, [number, number]>)) {
        const name = String(hierarchy[nid]?.[0] ?? `node ${nid}`);
        const soup = new Float32Array(len * 3);
        for (let i = 0; i < len; i++) {
          const v = buf.idx ? buf.idx[start + i] : start + i;
          soup[i * 3] = buf.pos[v * 3];
          soup[i * 3 + 1] = buf.pos[v * 3 + 1];
          soup[i * 3 + 2] = buf.pos[v * 3 + 2];
        }
        (byName.get(name) ?? byName.set(name, []).get(name)!).push(soup);
      }
    }
    return [...byName].map(([name, parts]) => ({ name, positions: concat(parts) }));
  }
  const out: GlbBody[] = [];
  for (const { node, world } of walkNodes(glb)) {
    if (node.mesh === undefined) continue;
    const mesh = glb.json.meshes?.[node.mesh];
    if (!mesh) continue;
    const soups = mesh.primitives.filter((p) => (p.mode ?? 4) === 4 && p.attributes.POSITION !== undefined).map((p) => primitiveSoup(glb, p, world));
    if (!soups.length) continue;
    out.push({ name: node.name ?? mesh.name ?? `body ${out.length}`, positions: concat(soups), ...(node.extras ? { extras: node.extras } : {}) });
  }
  return out;
}

/** A GLB's `ADA_EXT_data.design_objects[*].object_metadata`, merged, by object name; {} without. */
export function glbObjectMetadata(bytes: Uint8Array | ArrayBuffer): Record<string, Record<string, unknown>> {
  type Ext = { extensions?: { ADA_EXT_data?: { design_objects?: { object_metadata?: Record<string, Record<string, unknown>> }[] } } };
  const ext = (parseGlb(bytes).json as Ext).extensions?.ADA_EXT_data;
  const out: Record<string, Record<string, unknown>> = {};
  for (const d of ext?.design_objects ?? []) Object.assign(out, d?.object_metadata ?? {});
  return out;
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

/** The input solids: from `input.glb` (names, object metadata and extras kept), else cells merged
 *  per plate. */
export function inputBodies(
  inputGlb: Uint8Array | ArrayBuffer | null,
  index: TopoIndex,
  result: PartitionResult | null,
  reportBodies?: readonly { name: string; status?: string; reason?: string }[],
): StudioBody[] {
  const sources = result?.sources ?? {};
  const cellsPer = new Map<string, number>();
  for (const c of index.model.cells) for (const s of sourcesOf(c.attrs)) cellsPer.set(s, (cellsPer.get(s) ?? 0) + 1);
  const runState = (name: string): Record<string, unknown> => {
    const r = reportBodies?.find((b) => b.name === name);
    return r?.status ? { run_status: r.status, ...(r.reason ? { run_reason: r.reason } : {}) } : {};
  };
  const meta = (name: string, own?: Record<string, unknown>): Record<string, unknown> => {
    const src = sources[name];
    return {
      type: src?.kind ? src.kind.charAt(0).toUpperCase() + src.kind.slice(1) : "Solid",
      ...(src?.thickness !== undefined ? { thickness: src.thickness } : {}),
      // The publisher's own metadata wins over what is derived here.
      ...(own ?? {}),
      partition_cells: cellsPer.get(name) ?? 0,
      // What this run did with the body (the run report's `bodies`): excluded, dropped, ...
      ...runState(name),
    };
  };
  if (inputGlb) {
    const objectMeta = glbObjectMetadata(inputGlb);
    return glbBodies(inputGlb).map((b, i) => ({
      name: b.name,
      positions: b.positions,
      color: bodyColor(i),
      metadata: meta(b.name, { ...(b.extras ?? {}), ...(objectMeta[b.name] ?? {}) }),
    }));
  }
  // No input.glb: merge the cells of each plate (first source) into one body.
  const byPlate = new Map<string, Float32Array[]>();
  for (const c of index.model.cells) {
    const plate = sourcesOf(c.attrs)[0] ?? "unassigned";
    (byPlate.get(plate) ?? byPlate.set(plate, []).get(plate)!).push(c.positions);
  }
  return [...byPlate.entries()].map(([name, parts], i) => ({
    name,
    positions: concat(parts),
    color: bodyColor(i),
    metadata: { ...meta(name), note: "merged from the partition's cells (the run has no input.glb)" },
  }));
}

/** The hex mesh: one body per meshed cell, `mesh:<cell id>` (from `mesh:<id>`, `cell:<id>` or the
 *  pipeline's `<...>/<id>/<technique>` names), with the GLB's object metadata when it has some. */
export function meshBodies(meshGlb: Uint8Array | ArrayBuffer): StudioBody[] {
  const objectMeta = glbObjectMetadata(meshGlb);
  return glbBodies(meshGlb).map((b, i) => {
    const id = cellIdOfName(b.name) ?? parseCellNodeName(b.name).id ?? i;
    return {
      name: meshNodeName(id),
      positions: b.positions,
      color: CELL_GREY,
      metadata: { type: "Mesh block", id: entityId({ kind: "solid", id }), ...(objectMeta[b.name] ?? {}), ...(b.extras ?? {}) },
    };
  });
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
