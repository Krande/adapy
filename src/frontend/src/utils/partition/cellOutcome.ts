// One technique per cell for every pane, legend and list: where a cell's colour comes from.
//
//  1. a cell the user's draft edits changed (or assigned a technique in the journal): the browser's
//     own check (cellClassify.ts) -- "draft check";
//  2. a run with a mesh: what the mesh made of the cell -- "from mesh". The publisher's final
//     outcome when it wrote one (`technique_source: "mesh"`, cells' `technique` / `meshed` /
//     `reason`); else, for older runs, the partition's verdict checked against the cells the
//     volume mesh has elements for: a sweepable cell without elements was rejected by the mesher
//     (quality gate or a conflict with its neighbours);
//  3. else the partition's verdict -- "from partition".
// Pure.

import type { TopoIndex } from "@/topo/model";

import type { CellClass } from "./cellClassify";
import type { CellOverride } from "./journal";
import { displayTechnique, type DisplayTechnique } from "./technique";

export type OutcomeSource = "mesh" | "partition" | "draft";

export const OUTCOME_SOURCE_LABELS: Readonly<Record<OutcomeSource, string>> = {
  mesh: "from mesh",
  partition: "from partition",
  draft: "draft check",
};

export interface OutcomeContext {
  /** The cells the run's volume mesh has elements for; null without one. */
  readonly meshed: ReadonlySet<number> | null;
  /** The run's `technique_source` (report.json / partition.json), when it says. */
  readonly techniqueSource: string | null;
  /** The cells the draft edits made or changed. */
  readonly draftCells: ReadonlySet<number> | null;
  /** The browser's check of each cell. */
  readonly classes: ReadonlyMap<number, CellClass> | null;
}

export interface CellOutcome {
  readonly display: DisplayTechnique;
  readonly source: OutcomeSource;
  readonly reason: string;
}

const REJECTED_REASON = "sweepable but rejected by the mesher (quality gate or a conflict with a neighbour)";

/** The check's technique as a display class. */
function fromClass(k: CellClass, fallback: string | undefined): DisplayTechnique {
  const t = k.technique === "structured" || k.technique === "sweep" ? k.technique : "free";
  return displayTechnique(t, fallback);
}

export function cellOutcome(
  index: TopoIndex,
  overrides: ReadonlyMap<number, CellOverride>,
  fallback: string | undefined,
  ctx: OutcomeContext | null | undefined,
  id: number,
): CellOutcome {
  const cell = index.cell(id);
  const attrs = cell?.attrs ?? {};
  const reason = typeof attrs.reason === "string" ? attrs.reason : "";
  const assigned = overrides.get(id)?.technique;
  if (assigned !== undefined) return { display: displayTechnique(assigned, fallback), source: "partition", reason: "assigned in the journal" };
  const k = ctx?.classes?.get(id);
  if (k && ctx?.draftCells?.has(id)) return { display: fromClass(k, fallback), source: "draft", reason: k.reasons.join(", ") };
  const technique = attrs.technique;
  if (ctx?.techniqueSource === "mesh") {
    if (technique === "not_meshed" || attrs.meshed === false) {
      const rejected = /^sweepable but rejected/i.test(reason);
      return { display: rejected ? "rejected" : "unmeshable", source: "mesh", reason };
    }
    return { display: displayTechnique(technique, fallback), source: "mesh", reason };
  }
  const published = displayTechnique(technique, fallback);
  if (ctx?.meshed) {
    const sweepable = published === "sweep" || published === "structured";
    if (ctx.meshed.has(id)) return { display: sweepable ? published : "sweep", source: "mesh", reason };
    if (sweepable) return { display: "rejected", source: "mesh", reason: REJECTED_REASON };
    return { display: published, source: "mesh", reason };
  }
  return { display: published, source: "partition", reason };
}

/** What the legend says it shows: the source most cells take their colour from. */
export function legendSource(outcomes: Iterable<CellOutcome>): OutcomeSource {
  const n: Record<OutcomeSource, number> = { mesh: 0, partition: 0, draft: 0 };
  for (const o of outcomes) n[o.source]++;
  return n.mesh >= n.partition ? (n.mesh ? "mesh" : n.draft > n.partition ? "draft" : "partition") : "partition";
}

/** The cells of `draft` that are new or bounded by other faces than in `base`. */
export function draftChangedCells(base: TopoIndex, draft: TopoIndex): Set<number> {
  const out = new Set<number>();
  if (base === draft) return out;
  for (const c of draft.model.cells) {
    const was = base.cell(c.id);
    const faces = (x: typeof c) => x.faceRanges.map((r) => r.faceId).sort((a, b) => a - b).join(",");
    if (!was || faces(was) !== faces(c)) out.add(c.id);
  }
  return out;
}
