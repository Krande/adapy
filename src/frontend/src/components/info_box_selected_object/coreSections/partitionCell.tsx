// The "partition-cell" section: the partition cell picked in the partition mode, with its cell check
// (`cellClassify.ts`): the best permitted mesh technique in Abaqus's colour, what else is permitted,
// and why the better techniques are out. A picked face shows the check of the cells on its sides.

import React from "react";

import { usePartitionStore } from "@/state/partition/partitionStore";
import type { TopoRef } from "@/topo/ref";
import { useTopoSelection } from "@/topo/selectionStore";
import { cellOutcomeOf, outcomeContextOf } from "@/state/partition/cellOutcomeContext";
import { CHECK_COLORS, CHECK_LABELS, checkColour, type CellClass } from "@/utils/partition/cellClassify";
import { OUTCOME_SOURCE_LABELS } from "@/utils/partition/cellOutcome";
import { TECHNIQUE_COLORS, TECHNIQUE_LABELS } from "@/utils/partition/technique";

import { setPartitionCellProbe } from "./match";

/** The partition cells the primary pick names (a cell, or the cells of a face), or none. */
function pickedCells(p: TopoRef | null): number[] {
  const s = usePartitionStore.getState();
  if (!s.index || !p || p.owner !== s.index.model.owner) return [];
  if (p.kind === "solid") return [Number(p.id)];
  if (p.kind === "face") return [...(s.index.face(Number(p.id))?.cells ?? [])];
  return [];
}

setPartitionCellProbe(() => {
  const s = usePartitionStore.getState();
  return !!s.cellClasses && pickedCells(useTopoSelection.getState().primary).some((c) => s.cellClasses!.has(c));
});

function CellCheck({ id, cls }: { id: number; cls: CellClass }) {
  const colour = checkColour(cls);
  const merged = usePartitionStore((s) => s.index?.cell(id)?.attrs.merged_from) as number[] | undefined;
  // What the panes colour the cell by (the mesh's outcome, the partition's verdict or this check).
  // (Subscribed through its inputs: the outcome is a new object per call.)
  usePartitionStore((s) => outcomeContextOf(s));
  usePartitionStore((s) => s.replay);
  const outcome = cellOutcomeOf(usePartitionStore.getState(), id);
  return (
    <div className="flex flex-col gap-0.5" data-testid="partition-cell-check">
      <div className="flex items-center gap-2">
        <span className="font-semibold">Cell C{id}</span>
        <span className="inline-block w-3 h-3 rounded-sm border border-black/40" style={{ background: CHECK_COLORS[colour] }} />
        <span data-testid="partition-cell-class">{CHECK_LABELS[colour]}</span>
        <code className="text-gray-400">{cls.technique}</code>
      </div>
      {outcome ? (
        <div className="flex gap-2" data-testid="partition-cell-outcome">
          <span className="w-16 shrink-0 text-gray-400">outcome</span>
          <span className="min-w-0 break-words">
            <span className="inline-block w-2.5 h-2.5 mr-1 rounded-sm border border-black/40" style={{ background: TECHNIQUE_COLORS[outcome.display] }} />
            {TECHNIQUE_LABELS[outcome.display]} ({OUTCOME_SOURCE_LABELS[outcome.source]}){outcome.reason ? `: ${outcome.reason}` : ""}
          </span>
        </div>
      ) : null}
      <div className="flex gap-2">
        <span className="w-16 shrink-0 text-gray-400">permitted</span>
        <span className="min-w-0 break-words">{cls.permitted.join(", ")}</span>
      </div>
      {cls.reasons.length ? (
        <div className="flex gap-2">
          <span className="w-16 shrink-0 text-gray-400">reasons</span>
          <span className="min-w-0 break-words" data-testid="partition-cell-reasons">{cls.reasons.join("; ")}</span>
        </div>
      ) : null}
      {cls.sweep_dir ? (
        <div className="flex gap-2">
          <span className="w-16 shrink-0 text-gray-400">sweep dir</span>
          <span>{cls.sweep_dir.map((v) => +v.toFixed(3)).join(", ")}</span>
        </div>
      ) : null}
      {Array.isArray(merged) && merged.length > 1 ? (
        <div className="flex gap-2">
          <span className="w-16 shrink-0 text-gray-400">merged</span>
          <span>{merged.map((c) => `C${c}`).join(" + ")} (pending edit)</span>
        </div>
      ) : null}
    </div>
  );
}

export const PartitionCellCheck: React.FC = () => {
  const p = useTopoSelection((s) => s.primary);
  const classes = usePartitionStore((s) => s.cellClasses);
  usePartitionStore((s) => s.index);
  if (!classes) return null;
  const cells = pickedCells(p).filter((c) => classes.has(c));
  if (!cells.length) return null;
  return (
    <div className="flex flex-col gap-1 text-xs" data-testid="partition-cell-info">
      {cells.map((c) => (
        <CellCheck key={c} id={c} cls={classes.get(c)!} />
      ))}
    </div>
  );
};
