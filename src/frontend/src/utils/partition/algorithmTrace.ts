// Which algorithm made each modelling change of a partition run, and what it touched. Pure.
//
// The run's report lists its changes: `adjustments` (reconstruction, snapping, virtual topology,
// sketch fill ...), `vcrevices.records` (V-crevice fills) and `crevices` (crevice fills). Each record
// carries an `algorithm` id and an `origin` ("algorithm" | "user") -- stamped by the feed
// (`ada.comms.rest.partition_trace`); a report served without them gets the same ids from the same
// table here (`ALGORITHMS`, mirrored by `partition_trace.ALGORITHMS`). The user's own journal edits
// (the open document's features, and the run's records that came from a journal feature) are
// the "user" group.
//
// The partition view's display-mode dropdown has one entry per algorithm that changed something
// (`traceGroups`); picking one highlights the cells each change touched (`changeCells`) and lists
// the changes with their id, bodies, cells and parameters.

import type { TopoIndex } from "@/topo/model";

import type { JournalFeature } from "./journal";

export type Vec3 = [number, number, number];

export interface AlgorithmDef {
  readonly id: string;
  readonly label: string;
  readonly kinds: readonly string[];
}

/** Record kind -> algorithm. Keep in step with `ada.comms.rest.partition_trace.ALGORITHMS`. */
export const ALGORITHMS: readonly AlgorithmDef[] = [
  { id: "virtual_topology", label: "Mesh virtual topology", kinds: ["virtual_vertex_merge", "short_edge_collapse", "short_chain_collapse", "side_stack"] },
  { id: "input_conditioning", label: "Input conditioning", kinds: ["tolerance_refresh", "sliver_cell_removed", "solid_conditioned", "layer_split"] },
  { id: "snapping", label: "Reconstruction: snapping", kinds: ["orientation_snap", "plane_snap", "edge_snap", "vertex_snap", "edge_align"] },
  { id: "gap_overlap", label: "Reconstruction: gaps and overlaps", kinds: ["overlap_trim", "overlap_cut", "kink_miter", "corner_intersection", "gap_closure"] },
  { id: "face_cleanup", label: "Reconstruction: face cleanup", kinds: ["collinear_removed", "sliver_face_removed"] },
  { id: "face_ops", label: "Face operations", kinds: ["make_coplanar", "extend_face", "extend_face_mirror", "extend_face_fill", "trim_by_plane", "kink_extension", "angled_projection", "project_edge", "extend_and_fuse"] },
  { id: "sketch_fill", label: "Sketch fill", kinds: ["sketch_fill"] },
  { id: "conform_imprint", label: "Conformity: imprint", kinds: ["imprint", "imprint_fuzzy", "face_imprint", "imprint_failed"] },
  { id: "conform_overlap", label: "Conformity: overlaps", kinds: ["overlap_given"] },
  { id: "conform_slivers", label: "Conformity: sliver cells", kinds: ["sliver_cell_merged"] },
  { id: "vcrevice_fill", label: "V-crevice fill", kinds: ["v_crevice"] },
  { id: "crevice_fill", label: "Crevice fill", kinds: ["crevice", "crevice_fill"] },
  { id: "partition_sweep_loop", label: "Partition: sweep loop", kinds: ["partition.sweep_loop.cusp", "partition.sweep_loop.arc_vertex", "partition.sweep_loop.cap_defect"] },
  { id: "partition_cap_plan", label: "Partition: planned cap cuts", kinds: ["partition.cap_plan"] },
  { id: "partition_mesher_loop", label: "Partition: mesher loop", kinds: ["partition.mesher_loop.side_face", "partition.mesher_loop.cap_imprint", "partition.mesher_loop.cap_corner", "partition.mesher_loop.cap_hole"] },
  { id: "partition_solid_levels", label: "Partition: solid levels", kinds: ["partition.solid_levels", "partition.solid_radial"] },
  { id: "partition_plate_envelope", label: "Partition: plate envelope", kinds: ["partition.plate_envelope"] },
  { id: "partition_mirror", label: "Partition: mirror twins", kinds: ["partition.mirror"] },
  { id: "partition_refine", label: "Partition: mesher refine proposals", kinds: ["partition.refine"] },
  { id: "partition_journal", label: "Partition: journal cuts", kinds: ["partition.journal.extend_face", "partition.journal.plane"] },
  { id: "partition_refused", label: "Partition: refused splits", kinds: ["partition.split.refused"] },
  { id: "adjust_coplanar_snap", label: "Adjustment: coplanar snap", kinds: ["adjust.coplanar_snap.applied"] },
  { id: "adjust_coplanar_refused", label: "Adjustment: coplanar snap refused or flagged", kinds: ["adjust.coplanar_snap.refused", "adjust.coplanar_snap.flagged"] },
  { id: "mesh_sweep", label: "Mesh: swept cells", kinds: ["mesh.sweep"] },
  { id: "mesh_unstructured", label: "Mesh: unstructured fallback", kinds: ["mesh.unstructured"] },
  { id: "mesh_cap", label: "Mesh: cap fallbacks", kinds: ["mesh.cap"] },
  { id: "mesh_retry", label: "Mesh: cell retries", kinds: ["mesh.retry"] },
  { id: "mesh_refused", label: "Mesh: refused cells", kinds: ["mesh.refused"] },
  { id: "mesh_refine", label: "Mesh: refine proposals", kinds: ["mesh.refine"] },
];

export const USER_GROUP = "user";

const BY_KIND = new Map(ALGORITHMS.flatMap((a) => a.kinds.map((k) => [k, a.id] as const)));

/** The algorithm id of a record kind; an unknown kind is its own algorithm. */
export function algorithmOfKind(kind: string): string {
  return BY_KIND.get(kind) ?? (kind || "unknown");
}

/** The group of an algorithm id an engine wrote: a group id, an id the table lists, or the closest
 * listed parent of a dotted id (`partition.refine.mesh_quality` -> `partition_refine`); else itself. */
export function algorithmGroup(algorithm: string): string {
  if (ALGORITHMS.some((a) => a.id === algorithm)) return algorithm;
  for (let a = algorithm; a; a = a.includes(".") ? a.slice(0, a.lastIndexOf(".")) : "") {
    const g = BY_KIND.get(a);
    if (g) return g;
  }
  return algorithm;
}

export function algorithmLabel(id: string): string {
  if (id === USER_GROUP) return "User edits";
  return ALGORITHMS.find((a) => a.id === id)?.label ?? id.replace(/_/g, " ");
}

export type ChangeSource = "adjustments" | "vcrevices" | "crevices" | "cuts" | "conform" | "mesh" | "journal";

export interface TraceChange {
  /** Stable within the run: the record's `change_id`, else `<source>:<index>`; a journal feature's id. */
  readonly id: string;
  readonly algorithm: string;
  readonly origin: "algorithm" | "user";
  readonly kind: string;
  readonly source: ChangeSource;
  readonly bodies: readonly string[];
  /** Cell ids the record names (`cell`, `block_cells`, `split_cells`), in the report's id space. */
  readonly cells: readonly number[];
  readonly locator: Vec3 | null;
  readonly status: string;
  /** Size of the change (model units): `max_move`, else `width`. */
  readonly size: number;
  /** The other fields: what the algorithm was given / found. */
  readonly params: Readonly<Record<string, unknown>>;
}

type Rec = Record<string, unknown>;
const isNum = (v: unknown): v is number => typeof v === "number" && Number.isFinite(v);

function vec(v: unknown): Vec3 | null {
  const a = typeof v === "string" ? v.trim().split(/[\s,]+/).map(Number) : Array.isArray(v) ? v : null;
  return a && a.length >= 3 && a.slice(0, 3).every(isNum) ? [a[0], a[1], a[2]] : null;
}

function names(v: unknown): string[] {
  if (Array.isArray(v)) return v.filter((x): x is string => typeof x === "string");
  if (typeof v === "string") return v.split(/[\s,]+/).filter(Boolean);
  return [];
}

function cellsOf(r: Rec): number[] {
  const out: number[] = [];
  for (const k of ["cell", "cells", "block_cells", "split_cells"]) {
    const v = r[k];
    if (isNum(v)) out.push(v);
    else if (Array.isArray(v)) for (const x of v) if (isNum(x)) out.push(x);
  }
  return [...new Set(out)];
}

const OWN = new Set(["kind", "op", "bodies", "locator", "point", "cell", "cells", "block_cells", "split_cells", "status", "algorithm", "origin", "change_id"]);

/** The journal features the run applied (report `journal_applied.entries[*].feature`). */
export function appliedFeatures(report: Rec | null | undefined): Set<string> {
  const ja = report?.journal_applied as { entries?: unknown } | undefined;
  const out = new Set<string>();
  for (const e of Array.isArray(ja?.entries) ? ja.entries : []) if (e && typeof (e as Rec).feature === "string") out.add((e as Rec).feature as string);
  return out;
}

/** Whether a record came from the user's journal rather than an algorithm. */
export function isUserRecord(r: Rec, applied: ReadonlySet<string>): boolean {
  if (r.origin === "user") return true;
  if (r.origin === "algorithm") return false;
  if (r.journal_applied === true) return true;
  const tags = ["added_by", "source", "kind", "status"].map((k) => String(r[k] ?? "").toLowerCase());
  if (tags.some((t) => t === "user" || t === "journal" || t === "journal_applied")) return true;
  return typeof r.feature === "string" && applied.has(r.feature);
}

function change(r: Rec, source: ChangeSource, i: number, applied: ReadonlySet<string>): TraceChange {
  const kind = String(r.kind ?? r.op ?? "unknown");
  const params: Rec = {};
  for (const [k, v] of Object.entries(r)) if (!OWN.has(k) && v !== null && v !== undefined) params[k] = v;
  const own = typeof r.algorithm === "string" && r.algorithm ? r.algorithm : null;
  if (own && algorithmGroup(own) !== own && params.algorithm_id === undefined) params.algorithm_id = own;
  return {
    id: typeof r.change_id === "string" ? r.change_id : `${source}:${i}`,
    algorithm: own ? algorithmGroup(own) : algorithmOfKind(kind),
    origin: isUserRecord(r, applied) ? "user" : "algorithm",
    kind,
    source,
    bodies: names(r.bodies),
    cells: cellsOf(r),
    locator: vec(r.locator) ?? vec(r.point),
    status: String(r.status ?? ""),
    size: isNum(r.max_move) && r.max_move > 0 ? r.max_move : isNum(r.width) ? r.width : 0,
    params,
  };
}

/** Every modelling change of a run: its report's records, then the open journal's enabled features. */
export function traceChanges(report: Rec | null | undefined, journal: readonly JournalFeature[] = []): TraceChange[] {
  const out: TraceChange[] = [];
  const applied = appliedFeatures(report);
  const rows = (v: unknown): Rec[] => (Array.isArray(v) ? v.filter((x): x is Rec => !!x && typeof x === "object") : []);
  rows(report?.adjustments).forEach((r, i) => out.push(change(r, "adjustments", i, applied)));
  rows((report?.vcrevices as Rec | undefined)?.records).forEach((r, i) => out.push(change({ kind: "v_crevice", ...r }, "vcrevices", i, applied)));
  rows(report?.crevices).forEach((r, i) => out.push(change({ kind: "crevice", ...r }, "crevices", i, applied)));
  rows(report?.cuts).forEach((r, i) => out.push(change({ kind: "cut", ...r }, "cuts", i, applied)));
  rows(report?.conform).forEach((r, i) => out.push(change({ kind: "conform", ...r }, "conform", i, applied)));
  rows(report?.mesh).forEach((r, i) => out.push(change({ kind: "mesh", ...r }, "mesh", i, applied)));
  for (const f of journal) {
    if (!f.enabled) continue;
    const p = f.params as Rec;
    out.push({
      id: f.id,
      algorithm: algorithmOfKind(f.op),
      origin: "user",
      kind: f.op,
      source: "journal",
      bodies: names(p.bodies ?? p.plates ?? p.plate),
      cells: [],
      locator: vec(p.locator) ?? vec(p.point),
      status: "",
      size: 0,
      params: { ...p, targets: f.targets },
    });
  }
  return out;
}

/** The group a change is listed under: its algorithm, or "user" for the user's own edits. */
export const groupOf = (c: TraceChange) => (c.origin === "user" ? USER_GROUP : c.algorithm);

export interface TraceGroup {
  readonly id: string;
  readonly label: string;
  readonly count: number;
}

/** One entry per algorithm that changed something (table order, then unknown ones), then the user's. */
export function traceGroups(changes: readonly TraceChange[]): TraceGroup[] {
  const counts = new Map<string, number>();
  for (const c of changes) counts.set(groupOf(c), (counts.get(groupOf(c)) ?? 0) + 1);
  const order = [...ALGORITHMS.map((a) => a.id), ...[...counts.keys()].filter((k) => k !== USER_GROUP && !BY_KIND.has(k) && !ALGORITHMS.some((a) => a.id === k)).sort(), USER_GROUP];
  return order.filter((id) => counts.has(id)).map((id) => ({ id, label: algorithmLabel(id), count: counts.get(id)! }));
}

export const changesOf = (changes: readonly TraceChange[], group: string) => changes.filter((c) => groupOf(c) === group);

type CellBox = readonly [number, number, number, number, number, number];

/**
 * The partition cells change `c` affected: the cells it names (through `mapCell`, the report's id
 * space to the topology's), else the cells of its bodies (`cellsOfBody`) whose box is within reach
 * of its locator -- reach being the change's size, never under `tol`.
 */
export function changeCells(c: TraceChange, mapCell: (id: number) => number | null, cellsOfBody: (body: string) => readonly number[], boxOf: (cell: number) => CellBox | null, tol: number): number[] {
  const named = c.cells.map(mapCell).filter((x): x is number => x !== null);
  if (named.length) return [...new Set(named)];
  if (!c.locator) return [];
  const reach = Math.max(c.size, tol);
  const out = new Set<number>();
  for (const b of c.bodies)
    for (const id of cellsOfBody(b)) {
      const box = boxOf(id);
      if (box && [0, 1, 2].every((k) => c.locator![k] >= box[k] - reach && c.locator![k] <= box[k + 3] + reach)) out.add(id);
    }
  return [...out];
}

/** Every cell a group's changes affected, with the changes that touched each. */
export function groupCells(changes: readonly TraceChange[], cellsOf: (c: TraceChange) => readonly number[]): Map<number, string[]> {
  const out = new Map<number, string[]>();
  for (const c of changes) for (const id of cellsOf(c)) (out.get(id) ?? out.set(id, []).get(id)!).push(c.id);
  return out;
}

/** "max_move 2.3 mm, why: ..." -- a change's parameters as one line (lengths in mm when metres). */
export function paramsText(c: TraceChange, mmPerUnit = 1000): string {
  const parts: string[] = [];
  for (const [k, v] of Object.entries(c.params)) {
    if (k === "targets") continue;
    let s: string;
    if (isNum(v)) s = /move|width|gap|length|offset|tolerance/.test(k) ? `${+(v * mmPerUnit).toPrecision(3)} mm` : `${+v.toPrecision(4)}`;
    else if (typeof v === "string") s = v.length > 160 ? `${v.slice(0, 157)}...` : v;
    else s = JSON.stringify(v).slice(0, 80);
    parts.push(`${k} ${s}`);
  }
  return parts.join("; ");
}

/** A TopoIndex-backed `changeCells` for the open run. */
export function cellResolver(index: TopoIndex, mapCell: (id: number) => number | null, cellsOfBody: (body: string) => readonly number[], tol: number): (c: TraceChange) => number[] {
  const boxes = new Map<number, CellBox | null>();
  const boxOf = (id: number): CellBox | null => {
    if (boxes.has(id)) return boxes.get(id)!;
    const p = index.cell(id)?.positions;
    let b: CellBox | null = null;
    if (p && p.length >= 3) {
      const m = [Infinity, Infinity, Infinity, -Infinity, -Infinity, -Infinity];
      for (let i = 0; i + 2 < p.length; i += 3)
        for (let k = 0; k < 3; k++) {
          m[k] = Math.min(m[k], p[i + k]);
          m[k + 3] = Math.max(m[k + 3], p[i + k]);
        }
      b = m as unknown as CellBox;
    }
    boxes.set(id, b);
    return b;
  };
  const byBody = new Map<string, readonly number[]>();
  const cellsOf = (b: string) => byBody.get(b) ?? byBody.set(b, cellsOfBody(b)).get(b)!;
  return (c) => changeCells(c, mapCell, cellsOf, boxOf, tol);
}
