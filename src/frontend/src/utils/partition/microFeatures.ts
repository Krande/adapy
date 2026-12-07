// Micro-features a run reports (report.json `micro_features`): faces a few microns wide, edges a
// few microns long, vertex pairs microns apart, cells whose caps differ only by such a feature.
// Each item names its cells, faces, edges and vertices, a locator, a size (model units) and why.
//
// CELL ids: a run with `cell_ids` unified uses the topology's ids; an older run numbers cells by
// the partition, mapped to the topology through `attrs.partition_id` (as the mesh blocks are).
// Face / edge / vertex ids are the topology table's.
//
// The quick actions write existing journal ops: Cut off = trim_by_plane at the plane of the
// largest neighbouring face; Fuse / flush = make_coplanar onto that face (fill and cut);
// Fill gap = fill_crevice at the locator. "Ignore body" goes to the feed's excludes.
//
// No stores, no three.js: node-testable.

import { unifiedCellIds, type FeedReport } from "@/services/partitionFeed";
import type { TopoIndex } from "@/topo/model";
import type { Vec3 } from "@/topo/ref";

import { makeCoplanarFeature, trimFeature } from "./feedback";
import type { JournalFeature } from "./journal";

export type MicroKind = "face" | "edge" | "vertex_pair" | "cell_caps_differ_by_micro" | string;

export interface MicroFeature {
  readonly index: number;
  readonly kind: MicroKind;
  /** Topology cell ids. */
  readonly cells: readonly number[];
  readonly faces: readonly number[];
  readonly edges: readonly number[];
  readonly vertices: readonly number[];
  readonly locator: Vec3 | null;
  readonly size: number | null;
  readonly reason: string;
  readonly bodies: readonly string[];
}

const ids = (v: unknown): number[] => (Array.isArray(v) ? v.filter((x): x is number => typeof x === "number" && Number.isInteger(x)) : []);
const isVec3 = (v: unknown): v is Vec3 => Array.isArray(v) && v.length === 3 && v.every((x) => typeof x === "number" && Number.isFinite(x));

/** Partition cell id -> topology cell id: the identity for a unified run, else by `attrs.partition_id`. */
export function cellIdMapper(index: TopoIndex, report: Pick<FeedReport, "cell_ids"> | null | undefined): (id: number) => number | null {
  if (unifiedCellIds(report)) return (id) => (index.cell(id) ? id : null);
  const map = new Map<number, number>();
  for (const c of index.model.cells) if (typeof c.attrs.partition_id === "number") map.set(c.attrs.partition_id, c.id);
  return (id) => map.get(id) ?? (map.size ? null : index.cell(id) ? id : null);
}

/** The run's micro-features on `index`, or null when the report has none (the list is not shown). */
export function parseMicroFeatures(report: (FeedReport & { micro_features?: unknown }) | null | undefined, index: TopoIndex): MicroFeature[] | null {
  const raw = report?.micro_features;
  if (!Array.isArray(raw)) return null;
  const cellOf = cellIdMapper(index, report);
  const known = <T>(list: number[], has: (id: number) => T | undefined) => list.filter((id) => has(id) !== undefined);
  const vertexIds = new Set(index.model.vertices.map((v) => v.id));
  return raw.flatMap((r, i) => {
    if (!r || typeof r !== "object") return [];
    const o = r as Record<string, unknown>;
    return [
      {
        index: i,
        kind: String(o.kind ?? "?"),
        cells: ids(o.cells).map(cellOf).filter((c): c is number => c !== null),
        faces: known(ids(o.faces), index.face),
        edges: known(ids(o.edges), index.edge),
        vertices: ids(o.vertices).filter((v) => vertexIds.has(v)),
        locator: isVec3(o.locator) ? [...o.locator] : null,
        size: typeof o.size === "number" ? o.size : null,
        reason: typeof o.reason === "string" ? o.reason : "",
        bodies: Array.isArray(o.bodies) ? o.bodies.map(String) : [],
      },
    ];
  });
}

/** The faces that ARE the feature (a "face" item's); other kinds list their neighbouring faces. */
export const ownFaces = (m: MicroFeature): readonly number[] => (m.kind === "face" ? m.faces : []);

/** How many of each kind. */
export function microCounts(items: readonly MicroFeature[]): Record<string, number> {
  const out: Record<string, number> = {};
  for (const m of items) out[m.kind] = (out[m.kind] ?? 0) + 1;
  return out;
}

/** The faces flagged micro (the faces of "face" items -- an edge item's faces are its neighbours --, and `topology.faces[i].micro` when the model kept it). */
export function microFaces(items: readonly MicroFeature[], index: TopoIndex): Set<number> {
  const out = new Set(items.flatMap((m) => ownFaces(m)));
  for (const f of index.model.faces) if ((f as { micro?: unknown }).micro === true) out.add(f.id);
  return out;
}

/** The input body a report names (it may give the short name: the end of the body's name). */
export function resolveBody(name: string, bodies: readonly string[]): string | null {
  if (bodies.includes(name)) return name;
  const hits = bodies.filter((b) => b.endsWith(name) || b.endsWith(`_${name}`));
  return hits.length === 1 ? hits[0] : null;
}

/** The control a Cut off / Fuse acts against: the largest planar face sharing an edge with the
 *  item's faces (not one of them, not micro itself), else the largest planar face of its cells. */
export function controlFace(item: MicroFeature, index: TopoIndex, micro: ReadonlySet<number>): number | null {
  const own = new Set(ownFaces(item));
  const edges = new Set(ownFaces(item).flatMap((f) => index.face(f)?.edges ?? []).concat(item.edges));
  let best: { id: number; area: number } | null = null;
  const consider = (id: number) => {
    const f = index.face(id);
    if (!f?.normal || own.has(id) || micro.has(id)) return;
    if (!best || f.area > best.area) best = { id, area: f.area };
  };
  for (const e of edges) for (const f of index.edge(e)?.faces ?? []) consider(f);
  if (!best) for (const c of item.cells) for (const r of index.cell(c)?.faceRanges ?? []) consider(r.faceId);
  return best ? (best as { id: number }).id : null;
}

export interface MicroActions {
  readonly cutOff: Omit<JournalFeature, "id" | "enabled"> | null;
  readonly fuse: Omit<JournalFeature, "id" | "enabled"> | null;
  readonly fillGap: Omit<JournalFeature, "id" | "enabled"> | null;
  /** The input body "Ignore body" would ignore (a single tiny body), or null. */
  readonly ignoreBody: string | null;
}

/** The quick actions an item offers (null: not for this item). */
export function microActions(run: string, item: MicroFeature, index: TopoIndex, micro: ReadonlySet<number>, inputBodies: readonly string[]): MicroActions {
  const control = item.kind === "face" || item.kind === "edge" || item.kind === "cell_caps_differ_by_micro" ? controlFace(item, index, micro) : null;
  const owner = index.model.owner;
  const pf = (id: number) => ({ ref: { owner, kind: "face" as const, id }, index });
  return {
    cutOff: control !== null && item.cells.length ? trimFeature(run, pf(control), item.cells, index) : null,
    fuse: control !== null && ownFaces(item).length ? makeCoplanarFeature(run, pf(control), ownFaces(item).map(pf)) : null,
    fillGap: (item.kind === "vertex_pair" || item.kind === "edge") && item.locator ? { op: "fill_crevice", targets: [], params: { locator: [...item.locator], bodies: [...item.bodies], micro: item.kind } } : null,
    ignoreBody: item.bodies.length === 1 ? resolveBody(item.bodies[0], inputBodies) : null,
  };
}
