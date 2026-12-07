// The partition journal: the user's edits as an ordered list of features (Abaqus's feature
// list), each naming its targets by LOCATOR (`TopoLocator`, the `findAt` idea), replayed over the
// current build.
//
// v1 operations:
//   auto_partition   always feature 0: the pipeline's own partition (its options in params)
//   set_technique    cells -> {technique: sweep | free | structured | unmeshed}
//   seed_edges       edges -> {n} | {size}, constraint free | min | fixed, even (hex20 rule)
//   seed_part        -     -> {size, even}: every edge without a user seed
//   set_sweep_path   [cell, edge] -> the edge the cell is swept along
//   layers           cells -> {n_layers} through the thickness
//
// Designed for v2 and recorded already (replay resolves its locators, then marks it PENDING: a
// cut needs the partition engine to recompute):
//   cut_cell_by_edge_extrusion  [cell, edge, target_face?] -> {direction?: [x, y, z]}
//       Abaqus "partition cell: extend / sweep edge": extrude `edge` (along `direction`, else onto
//       `target_face`, else along the cell's sweep direction) onto the cell's opposite face, so
//       the cell splits in two across the extruded face.
//
// Asked of the partition engine, named by params (no topology targets; replay marks them PENDING):
//   make_coplanar  {control: {run, face, locator, normal}, targets: [{run, face, locator}],
//                  mode: "fill_and_cut"}: the target faces onto the control face's plane
//   extend_face    {face: {run, face, locator, normal}, into: [{run, cell, locator}],
//                  mode: "partition" | "fill_and_partition", mirror?: "auto" | {plane}}
//   `face` is a partition face id (`F<n>`, of that run's build) or a stable input id, `cell` a
//   cell id (`C<n>`); the locators find them again in another build.
//
// Applied in the viewer, as a draft over the published run (`partitionEdits.ts`):
//   remove_partition_face  {run, face, locator, normal, cells: ["C<a>", "C<b>"]}: the internal
//                  face goes and its two cells merge into one
//   partition_cells_by_plane  {run, method: "point_normal" | "three_points" | "normal_to_edge",
//                  point, normal, points?, edge?: {run, edge, locator, param}, cells: [{run, cell,
//                  locator}]}: each cell split by the plane (always the resolved point + normal);
//                  split at once as a draft, curved faces by their tessellation (`planeSplit.ts`)
//   trim_by_plane  {control: {run, face, locator, normal}, bodies: [...], remove_side: {cells:
//                  [{run, cell, locator}]}}: the bodies cut at the control face's plane and the
//                  cells on the remove side dropped (the draft drops the cells)
//   merge_cells    {run, cells: [{cell, locator}], faces: [{face, locator, normal}]}: every face
//                  between the cells removed, the cells one (one feature, one undo step); a face
//                  already gone on replay is skipped
//
// Any op may carry `params.input_refs`: stable input ids (`<body>:F<k>` / `:E<k>` / `:V<k>`,
// the run's `input_topo.glb`, see `inputTopo.ts`) of the input geometry it is about.
//
// A feature whose locator matches nothing, or more than one entity, FAILS -- loudly, with the
// candidates kept so the panel can offer them to pick from -- and changes nothing; the rest of
// the journal still replays (Abaqus marks the feature failed and goes on).
//
// No stores, no three.js: node-testable.

import type { EdgeSeed, TopoIndex } from "@/topo/model";
import { locate, type TopoKind, type TopoLocator } from "@/topo/ref";

import { seedCountFromSize, seedFor, type SeedRequest } from "./seeding";

export const JOURNAL_OPS = ["auto_partition", "set_technique", "seed_edges", "seed_part", "set_sweep_path", "layers", "cut_cell_by_edge_extrusion", "fill_crevice", "skip_crevice", "make_coplanar", "extend_face", "remove_partition_face", "partition_cells_by_plane", "trim_by_plane", "merge_cells"] as const;
export type JournalOp = (typeof JOURNAL_OPS)[number];

export interface JournalFeature {
  readonly id: string;
  readonly op: JournalOp;
  readonly enabled: boolean;
  readonly targets: readonly TopoLocator[];
  readonly params: Readonly<Record<string, unknown>>;
}

export type FeatureStatus = "ok" | "failed" | "suppressed" | "pending";

/** A locator of a feature that did not resolve, with what it matched. */
export interface FeatureProblem {
  readonly target: number;
  readonly status: "ambiguous" | "none" | "wrong-kind";
  readonly candidates: readonly number[];
}

export interface FeatureOutcome {
  readonly id: string;
  readonly status: FeatureStatus;
  readonly message?: string;
  readonly problems?: readonly FeatureProblem[];
}

/** What a cell ends up with after the journal. */
export interface CellOverride {
  readonly technique?: string;
  readonly sweepEdge?: number;
  readonly nLayers?: number;
  /** The feature that set it last. */
  readonly by?: string;
}

export interface ReplayResult {
  readonly outcomes: readonly FeatureOutcome[];
  readonly cells: ReadonlyMap<number, CellOverride>;
  readonly seeds: ReadonlyMap<number, EdgeSeed>;
}

/** The kind each op's targets must be (by position; the last entry repeats). */
const TARGET_KINDS: Readonly<Record<JournalOp, readonly TopoKind[]>> = {
  auto_partition: [],
  set_technique: ["solid"],
  seed_edges: ["edge"],
  seed_part: [],
  set_sweep_path: ["solid", "edge"],
  layers: ["solid"],
  cut_cell_by_edge_extrusion: ["solid", "edge", "face"],
  // A crevice is named by its locator point (params.locator), not by a topology target.
  fill_crevice: [],
  skip_crevice: [],
  // Named by params (faces, cells with their locators), not by topology targets.
  make_coplanar: [],
  extend_face: [],
  // Named by params (the face's locator); applied to the topology by `partitionEdits.ts`.
  remove_partition_face: [],
  partition_cells_by_plane: [],
  trim_by_plane: [],
  merge_cells: [],
};

/** The labels a feature list shows. */
export function describeFeature(f: JournalFeature): string {
  const n = f.targets.length;
  const p = f.params;
  switch (f.op) {
    case "auto_partition":
      return "Auto partition";
    case "set_technique":
      return `Technique ${String(p.technique)} on ${n} cell${n === 1 ? "" : "s"}`;
    case "seed_edges":
      return `Seed ${n} edge${n === 1 ? "" : "s"}: ${p.n !== undefined ? `n=${p.n}` : `size ${p.size}`}${p.constraint && p.constraint !== "free" ? ` (${p.constraint})` : ""}${p.even ? ", even" : ""}`;
    case "seed_part":
      return `Seed part: size ${p.size}${p.even ? ", even through thickness" : ""}`;
    case "set_sweep_path":
      return "Sweep path";
    case "layers":
      return `${p.n_layers} layer${p.n_layers === 1 ? "" : "s"} on ${n} cell${n === 1 ? "" : "s"}`;
    case "cut_cell_by_edge_extrusion":
      return `Cut cell by extruding an edge${n > 2 ? " onto a face" : Array.isArray(p.direction) ? " along a direction" : ""}`;
    case "fill_crevice":
    case "skip_crevice":
      return `${f.op === "fill_crevice" ? "Fill" : "Skip"} crevice at ${Array.isArray(p.locator) ? `(${(p.locator as number[]).map((v) => Number(v).toPrecision(4)).join(", ")})` : "?"}`;
    case "make_coplanar": {
      const k = Array.isArray(p.targets) ? p.targets.length : 0;
      return `Make ${k} face${k === 1 ? "" : "s"} coplanar with ${String((p.control as Record<string, unknown> | undefined)?.face ?? "?")} (fill + cut)`;
    }
    case "remove_partition_face":
      return `Remove partition ${String(p.face ?? "?")}${Array.isArray(p.cells) ? ` (merge ${(p.cells as unknown[]).join(" + ")})` : ""}`;
    case "partition_cells_by_plane": {
      const k = Array.isArray(p.cells) ? p.cells.length : 0;
      const how = p.method === "three_points" ? "3 points" : p.method === "normal_to_edge" ? `normal to ${String((p.edge as Record<string, unknown> | undefined)?.edge ?? "an edge")}` : "point and normal";
      return `Partition ${k} cell${k === 1 ? "" : "s"} by plane (${how})`;
    }
    case "merge_cells": {
      const cells = Array.isArray(p.cells) ? (p.cells as { cell?: unknown }[]).map((c) => String(c?.cell ?? "?")) : [];
      return `Merge ${cells.length} cells (${cells.slice(0, 6).join(" + ")}${cells.length > 6 ? " + ..." : ""})`;
    }
    case "trim_by_plane": {
      const cells = (p.remove_side as { cells?: unknown[] } | undefined)?.cells;
      const k = Array.isArray(cells) ? cells.length : 0;
      return `Remove ${k} cell${k === 1 ? "" : "s"} at the plane of ${String((p.control as Record<string, unknown> | undefined)?.face ?? "?")}`;
    }
    case "extend_face": {
      const k = Array.isArray(p.into) ? p.into.length : 0;
      return `Extend ${String((p.face as Record<string, unknown> | undefined)?.face ?? "?")} into ${k} cell${k === 1 ? "" : "s"}${p.mode === "fill_and_partition" ? ", fill gaps" : ""}${p.mirror ? ", mirrored" : ""}`;
    }
  }
}

/** Replay `journal` over `index` from its own (auto) seeds and techniques. */
export function replayJournal(index: TopoIndex, journal: readonly JournalFeature[]): ReplayResult {
  const cells = new Map<number, CellOverride>();
  const seeds = new Map<number, EdgeSeed>();
  for (const e of index.model.edges) if (e.seed) seeds.set(e.id, e.seed);
  const outcomes: FeatureOutcome[] = [];

  for (const f of journal) {
    if (!f.enabled) {
      outcomes.push({ id: f.id, status: "suppressed" });
      continue;
    }
    if (!JOURNAL_OPS.includes(f.op)) {
      outcomes.push({ id: f.id, status: "failed", message: `unknown operation "${f.op}"` });
      continue;
    }
    // Resolve every target first: a feature either applies whole or not at all.
    const kinds = TARGET_KINDS[f.op];
    const ids: number[] = [];
    const problems: FeatureProblem[] = [];
    f.targets.forEach((loc, i) => {
      const want = kinds.length ? kinds[Math.min(i, kinds.length - 1)] : null;
      if (want && loc.kind !== want) {
        problems.push({ target: i, status: "wrong-kind", candidates: [] });
        return;
      }
      const r = locate(index, loc, index.tol);
      if (r.status === "ok") ids.push(r.id);
      else problems.push({ target: i, status: r.status, candidates: r.candidates });
    });
    if (problems.length) {
      const first = problems[0];
      const loc = f.targets[first.target];
      const message =
        first.status === "ambiguous"
          ? `${loc.kind === "solid" ? "cell" : loc.kind} locator ${first.target + 1} is ambiguous: ${first.candidates.length} candidates -- pick one`
          : first.status === "wrong-kind"
            ? `target ${first.target + 1} is a ${loc.kind}, this feature needs a ${kinds[Math.min(first.target, kinds.length - 1)]}`
            : `${loc.kind === "solid" ? "cell" : loc.kind} locator ${first.target + 1} matches nothing in this build`;
      outcomes.push({ id: f.id, status: "failed", message, problems });
      continue;
    }

    const p = f.params;
    if (f.op === "cut_cell_by_edge_extrusion") {
      outcomes.push({ id: f.id, status: "pending", message: "a cut: needs the partition engine to recompute (v2)" });
      continue;
    }
    if (f.op === "make_coplanar" || f.op === "extend_face") {
      const ok = f.op === "make_coplanar" ? !!(p.control as Record<string, unknown> | undefined)?.locator && Array.isArray(p.targets) && p.targets.length > 0 : !!(p.face as Record<string, unknown> | undefined)?.locator && Array.isArray(p.into) && p.into.length > 0;
      outcomes.push(ok ? { id: f.id, status: "pending", message: "applied by the partition engine on its next run" } : { id: f.id, status: "failed", message: f.op === "make_coplanar" ? "needs a control face and at least one target" : "needs a face and at least one cell" });
      continue;
    }
    if (f.op === "remove_partition_face" || f.op === "partition_cells_by_plane" || f.op === "trim_by_plane" || f.op === "merge_cells") {
      // Applied to the topology before this replay (`applyTopologyEdits`), which gives its outcome.
      outcomes.push({ id: f.id, status: "ok" });
      continue;
    }
    if (f.op === "fill_crevice" || f.op === "skip_crevice") {
      const loc = p.locator;
      if (!Array.isArray(loc) || loc.length < 3 || !loc.slice(0, 3).every((v) => typeof v === "number")) outcomes.push({ id: f.id, status: "failed", message: "a crevice needs a locator point [x, y, z]" });
      else outcomes.push({ id: f.id, status: "pending", message: "applied by the partition engine on its next run" });
      continue;
    }
    switch (f.op) {
      case "auto_partition":
        break;
      case "set_technique":
        for (const id of ids) cells.set(id, { ...cells.get(id), technique: String(p.technique), by: f.id });
        break;
      case "layers": {
        const n = Math.max(1, Math.round(Number(p.n_layers)));
        for (const id of ids) cells.set(id, { ...cells.get(id), nLayers: n, by: f.id });
        break;
      }
      case "set_sweep_path":
        if (ids.length >= 2) cells.set(ids[0], { ...cells.get(ids[0]), sweepEdge: ids[1], by: f.id });
        break;
      case "seed_edges": {
        const req = p as SeedRequest;
        for (const id of ids) {
          const e = index.edge(id);
          if (e) seeds.set(id, seedFor(e.length, seeds.get(id), req));
        }
        break;
      }
      case "seed_part": {
        const size = Number(p.size);
        for (const e of index.model.edges) {
          const cur = seeds.get(e.id);
          if (cur?.source === "user") continue;
          if (!(e.length > 0)) continue;
          seeds.set(e.id, {
            n: evenIf(seedCountFromSize(e.length, size), p.even === true && cur?.role === "sweep"),
            role: cur?.role ?? "other",
            source: "auto",
            constraint: cur?.constraint ?? "free",
          });
        }
        break;
      }
    }
    outcomes.push({ id: f.id, status: "ok" });
  }
  return { outcomes, cells, seeds };
}

const evenIf = (n: number, even: boolean) => (even && n % 2 ? n + 1 : n);

/** A new feature id not used in `journal`. */
export function nextFeatureId(journal: readonly JournalFeature[]): string {
  let max = 0;
  for (const f of journal) {
    const m = /^f(\d+)$/.exec(f.id);
    if (m) max = Math.max(max, Number(m[1]));
  }
  return `f${max + 1}`;
}

/** `journal` with feature `id`'s target `target` replaced by `loc` (a candidate picked). */
export function retarget(journal: readonly JournalFeature[], id: string, target: number, loc: TopoLocator): JournalFeature[] {
  return journal.map((f) => (f.id === id ? { ...f, targets: f.targets.map((t, i) => (i === target ? loc : t)) } : f));
}
