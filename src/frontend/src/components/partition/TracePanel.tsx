// The side panel's list for a trace mode of the display-mode dropdown: the contacts or crevices of the
// run's input bodies (with the crevice limits, in mm and degrees, and a re-run), or one algorithm's
// changes (or the user's edits) with their id, bodies, cells and parameters. A row click picks it
// and frames it in the partition pane; its cells are coloured apart.
import React, { useEffect } from "react";

import { usePartitionStore } from "@/state/partition/partitionStore";
import { useTraceStore } from "@/state/partition/traceStore";
import { TRACE_COLORS } from "@/utils/partition/cellColours";
import { traceModeLabel } from "@/utils/partition/traceView";

import { ensureTraceRun, traceContext } from "./traceContext";

const btn = "px-2 py-0.5 rounded border border-gray-600 hover:border-gray-400 hover:bg-gray-700 disabled:opacity-40";
const input = "bg-gray-800 border border-gray-600 rounded px-1 py-0.5 w-14";
const frame = (id: string) => void import("./studioBinding").then((m) => m.frameTrace(id));

function Limits() {
  const maxGapMm = useTraceStore((t) => t.maxGapMm);
  const maxAngleDeg = useTraceStore((t) => t.maxAngleDeg);
  const status = useTraceStore((t) => t.status);
  const engine = useTraceStore((t) => t.engine);
  const ms = useTraceStore((t) => t.ms);
  const note = useTraceStore((t) => t.note);
  const set = (p: { maxGapMm?: number; maxAngleDeg?: number }) => {
    useTraceStore.getState().setLimits(p);
    ensureTraceRun();
  };
  return (
    <div className="flex flex-wrap items-center gap-1 px-1 py-1 border-b border-gray-700" data-testid="trace-limits">
      <label className="flex items-center gap-1" title="A crevice: near-parallel faces of two bodies, overlapping, with a gap above 0 and up to this">
        gap ≤
        <input className={input} type="number" min={0.01} step={0.5} defaultValue={maxGapMm} key={`g${maxGapMm}`} onBlur={(e) => set({ maxGapMm: Number(e.target.value) })} onKeyDown={(e) => e.key === "Enter" && set({ maxGapMm: Number((e.target as HTMLInputElement).value) })} data-testid="trace-max-gap" />
        mm
      </label>
      <label className="flex items-center gap-1" title="Or: faces of two bodies touching along a line, opening at under this angle, with no joint recorded there">
        angle &lt;
        <input className={input} type="number" min={1} max={179} step={5} defaultValue={maxAngleDeg} key={`a${maxAngleDeg}`} onBlur={(e) => set({ maxAngleDeg: Number(e.target.value) })} onKeyDown={(e) => e.key === "Enter" && set({ maxAngleDeg: Number((e.target as HTMLInputElement).value) })} data-testid="trace-max-angle" />
        °
      </label>
      <button className={btn} disabled={status === "running"} onClick={() => ensureTraceRun(true)} title="Check the input bodies again">
        {status === "running" ? "Checking..." : "Re-check"}
      </button>
      <span className="text-gray-400" data-testid="trace-engine">
        {status === "done" && engine ? `${engine === "wasm" ? "convex contact (wasm)" : "face check (no wasm module)"}${ms !== null ? `, ${Math.round(ms)} ms` : ""}` : ""}
      </span>
      {note ? <span className="text-red-300">{note}</span> : null}
    </div>
  );
}

export default function TracePanel() {
  // Subscribed so the list follows the mode, the run, the journal and the check.
  const colourBy = usePartitionStore((s) => s.colourBy);
  const feed = usePartitionStore((s) => s.feed);
  // The list on screen is what asks for the check (a no-op once it ran on this run and limits).
  useEffect(() => ensureTraceRun(), [colourBy, feed]);
  usePartitionStore((s) => s.doc);
  usePartitionStore((s) => s.index);
  useTraceStore((t) => t.contacts);
  useTraceStore((t) => t.crevices);
  const picked = useTraceStore((t) => t.selected);
  const ctx = traceContext();
  if (!ctx) return <div className="p-2 text-xs text-gray-400">Pick Contacts, Crevices or an algorithm in the display mode.</div>;
  const { mode, rows, highlight } = ctx;
  const touched = highlight.cells.size + highlight.picked.size;
  return (
    <div className="text-xs flex flex-col" data-testid="trace-panel">
      {mode.kind !== "algo" ? <Limits /> : null}
      <div className="flex items-center gap-2 px-1 py-1 text-gray-300">
        <span className="font-semibold">{traceModeLabel(mode)}</span>
        <span data-testid="trace-count">{rows.length}</span>
        <span className="text-gray-500">
          <span className="inline-block w-2.5 h-2.5 rounded-sm align-middle mr-0.5" style={{ background: TRACE_COLORS.touched }} />
          {touched} cell{touched === 1 ? "" : "s"}
        </span>
      </div>
      {!rows.length ? <div className="px-1 text-gray-500">{mode.kind === "algo" ? "No changes by this algorithm in this run." : useTraceStore.getState().status === "running" ? "Checking..." : `No ${mode.kind} found.`}</div> : null}
      <ul className="flex flex-col">
        {rows.slice(0, 2000).map((r) => {
          const hot = r.id === picked;
          return (
            <li key={r.id} className={`px-1 py-0.5 border-b border-gray-800 cursor-pointer ${hot ? "bg-gray-700" : "hover:bg-gray-800"}`} onClick={() => frame(r.id)} title="Pick and frame it" data-testid="trace-row">
              <div className="flex gap-2">
                <span className="font-mono" style={{ color: hot ? TRACE_COLORS.picked : undefined }}>
                  {r.title}
                </span>
              </div>
              <div className="text-gray-400 truncate">{r.detail}</div>
              {hot ? (
                <div className="text-gray-300 whitespace-pre-wrap break-words" data-testid="trace-params">
                  {r.cells.length ? `cells ${r.cells.join(", ")}\n` : ""}
                  {r.params}
                </div>
              ) : null}
            </li>
          );
        })}
      </ul>
      {rows.length > 2000 ? <div className="px-1 text-gray-500">... {rows.length - 2000} more (all coloured)</div> : null}
    </div>
  );
}
