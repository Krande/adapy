// The partition store's facts every pane, legend and list colours its cells by (cellOutcome.ts):
// the meshed cells of the run's volume mesh, the run's `technique_source`, the cells the draft
// edits changed and the browser's check. Built once per change of those, not per call.

import { cellOutcome, draftChangedCells, type CellOutcome, type OutcomeContext } from "@/utils/partition/cellOutcome";
import { meshedCells } from "@/utils/partition/meshPane";

import type { PartitionState } from "./partitionStore";

type Inputs = Pick<PartitionState, "meshVol" | "baseIndex" | "index" | "cellClasses" | "feed" | "result">;

let last: { key: unknown[]; ctx: OutcomeContext } | null = null;

const sourceOf = (s: Inputs): string | null => {
  const fromReport = (s.feed?.report as { technique_source?: unknown } | null | undefined)?.technique_source;
  const fromResult = (s.result as { technique_source?: unknown } | null | undefined)?.technique_source;
  const v = fromReport ?? fromResult;
  return typeof v === "string" ? v : null;
};

export function outcomeContextOf(s: Inputs): OutcomeContext {
  const key = [s.meshVol, s.baseIndex, s.index, s.cellClasses, s.feed?.report, s.result];
  if (last && last.key.every((k, i) => k === key[i])) return last.ctx;
  const ctx: OutcomeContext = {
    meshed: s.meshVol ? meshedCells(s.meshVol) : null,
    techniqueSource: sourceOf(s),
    draftCells: s.baseIndex && s.index ? draftChangedCells(s.baseIndex, s.index) : null,
    classes: s.cellClasses,
  };
  last = { key, ctx };
  return ctx;
}

/** Cell `id`'s outcome under the store's state. */
export function cellOutcomeOf(s: Inputs & Pick<PartitionState, "replay" | "doc">, id: number): CellOutcome | null {
  if (!s.index) return null;
  return cellOutcome(s.index, s.replay?.cells ?? new Map(), s.doc?.options.mesh?.fallback, outcomeContextOf(s), id);
}
