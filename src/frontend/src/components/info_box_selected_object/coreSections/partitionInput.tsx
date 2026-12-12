// The "partition-input" section: the input-pane face / edge / vertex picked in the partition mode
// (`input_topo.glb`): its stable id (`base_plate:F3`) with a copy button, its body, and the face's
// area, normal and plane, the edge's length or the vertex's xyz.

import React, { useState } from "react";

import { usePartitionStore } from "@/state/partition/partitionStore";
import type { TopoRef } from "@/topo/ref";
import { useTopoSelection } from "@/topo/selectionStore";
import { inputInfoRows } from "@/utils/partition/inputTopo";

import { setPartitionInputProbe } from "./match";

/** The picked input or adjusted entity (not a body: Object info describes those already), or null. */
export function inputPrimary(): TopoRef | null {
  const s = usePartitionStore.getState();
  const p = useTopoSelection.getState().primary;
  if (!p || p.kind === "solid") return null;
  if (s.inputTopo && p.owner === s.inputTopo.owner) return p;
  if (s.adjustedTopo && p.owner === s.adjustedTopo.owner) return p;
  return null;
}

setPartitionInputProbe(() => inputPrimary() !== null);

export const PartitionInputEntity: React.FC = () => {
  const inputTopo = usePartitionStore((s) => s.inputTopo);
  const adjustedTopo = usePartitionStore((s) => s.adjustedTopo);
  const p = useTopoSelection((s) => s.primary);
  const [copied, setCopied] = useState(false);
  const isAdjusted = !!(adjustedTopo && p && p.owner === adjustedTopo.owner);
  const it = isAdjusted ? adjustedTopo : inputTopo;
  if (!it || !p || p.owner !== it.owner || p.kind === "solid") return null;
  const rows = inputInfoRows(it, p);
  const id = rows[0][1];
  return (
    <div className="flex flex-col gap-0.5 text-xs" data-testid="input-entity-info">
      <div className="flex items-center gap-2">
        <span className="font-semibold">{isAdjusted ? "Adjusted" : "Input"} {p.kind}</span>
        <code className="text-cyan-300" data-testid="input-entity-id">{id}</code>
        <button
          className="ml-auto px-1 rounded border border-gray-600 hover:bg-gray-700"
          title="Copy the id"
          data-testid="input-entity-copy"
          onClick={() => {
            void navigator.clipboard?.writeText(id).catch(() => undefined);
            setCopied(true);
            setTimeout(() => setCopied(false), 1200);
          }}
        >
          {copied ? "copied" : "copy id"}
        </button>
      </div>
      {rows.slice(1).map(([k, v]) => (
        <div key={k} className="flex gap-2">
          <span className="w-16 shrink-0 text-gray-400">{k}</span>
          <span className="min-w-0 break-words">{v}</span>
        </div>
      ))}
    </div>
  );
};
