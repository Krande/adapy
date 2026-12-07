// The "Micro-features (N)" tab: what the run's report flags as micro (faces microns wide, edges
// microns long, vertex pairs microns apart, cells whose caps differ by such a feature). A row
// frames and selects it; the quick actions write existing ops, as pending edits (Ctrl+Z):
//   Cut off   trim_by_plane at the plane of the largest neighbouring face
//   Flush     make_coplanar of its faces onto that face (fill and cut)
//   Fill gap  fill_crevice at its locator (edges, vertex pairs)
//   Ignore    the feed's excludes for a single tiny body (as the Ignore menu does)
// Runs without the field show no tab. Show > "Micro-features" draws them on the partition pane.

import React, { useMemo, useState } from "react";

import { usePartitionStore } from "@/state/partition/partitionStore";
import { platesOf } from "@/topo/queries";
import { mmPerUnit } from "@/utils/partition/faceOps";
import { ignoreChange } from "@/utils/partition/excludes";
import { microActions, microCounts, microFaces, type MicroFeature } from "@/utils/partition/microFeatures";

import { changeExcludes } from "./ignoreActions";

const btn = "px-1.5 py-0.5 rounded border border-gray-600 hover:border-gray-400 hover:bg-gray-700 disabled:opacity-40 disabled:hover:bg-transparent";
const KIND_LABELS: Record<string, string> = { face: "face", edge: "edge", vertex_pair: "vertex pair", cell_caps_differ_by_micro: "caps differ" };

const frame = (m: MicroFeature) => void import("./studioBinding").then((b) => b.frameMicro(m));

export default function MicroTab({ editable }: { editable: boolean }) {
  const micro = usePartitionStore((s) => s.micro);
  const index = usePartitionStore((s) => s.baseIndex);
  const feed = usePartitionStore((s) => s.feed);
  const doc = usePartitionStore((s) => s.doc);
  const excludes = usePartitionStore((s) => s.excludes);
  const show = usePartitionStore((s) => s.show.micro);
  const [kind, setKind] = useState<string>("all");
  const [picked, setPicked] = useState<number | null>(null);
  const items = micro ?? [];
  const counts = useMemo(() => microCounts(items), [items]);
  const flagged = useMemo(() => (index ? microFaces(items, index) : new Set<number>()), [items, index]);
  const bodies = useMemo(() => (index ? platesOf(index.model) : []), [index]);
  if (!index) return null;
  const run = feed?.runId ?? doc?.name ?? "";
  const um = mmPerUnit(index.model.units) * 1000;
  const shown = kind === "all" ? items : items.filter((m) => m.kind === kind);
  const add = (f: ReturnType<typeof microActions>["cutOff"], what: string) => {
    if (!f) return;
    usePartitionStore.getState().addFeature(f);
    const out = usePartitionStore.getState().replay?.outcomes.at(-1);
    usePartitionStore.setState({ editNote: `${what}: ${out?.message ?? out?.status ?? "added"}` });
  };
  return (
    <div className="text-xs flex flex-col gap-1" data-testid="micro-tab">
      <div className="flex flex-wrap items-center gap-1 text-gray-300">
        <select className="bg-gray-800 border border-gray-600 rounded px-1" value={kind} onChange={(e) => setKind(e.target.value)} aria-label="Kind">
          <option value="all">All ({items.length})</option>
          {Object.entries(counts).map(([k, n]) => (
            <option key={k} value={k}>
              {KIND_LABELS[k] ?? k} ({n})
            </option>
          ))}
        </select>
        <label className="flex items-center gap-1" title="Draw them on the partition pane (Show group)">
          <input type="checkbox" checked={show} onChange={(e) => usePartitionStore.getState().setShow({ micro: e.target.checked })} /> show
        </label>
      </div>
      {!items.length ? <div className="text-gray-500">No micro-features in this run.</div> : null}
      <table className="w-full [&_td]:px-1 [&_th]:px-1 [&_td]:py-0.5">
        <thead className="text-gray-400 text-left">
          <tr>
            <th>#</th>
            <th>Kind</th>
            <th className="text-right">Size (µm)</th>
            <th>Cells</th>
            <th>Reason</th>
            {editable ? <th /> : null}
          </tr>
        </thead>
        <tbody>
          {shown.map((m) => {
            const acts = editable ? microActions(run, m, index, flagged, bodies) : null;
            return (
              <tr
                key={m.index}
                className={`cursor-pointer hover:bg-gray-700 ${picked === m.index ? "bg-gray-700" : ""}`}
                onClick={() => {
                  setPicked(m.index);
                  frame(m);
                }}
                title="Zoom to it and select it"
                data-testid={`micro-${m.index}`}
              >
                <td>{m.index + 1}</td>
                <td>{KIND_LABELS[m.kind] ?? m.kind}</td>
                <td className="text-right">{m.size === null ? "" : (m.size * um).toPrecision(3)}</td>
                <td className="truncate max-w-[5rem]" title={m.cells.map((c) => `C${c}`).join(", ")}>
                  {m.cells.map((c) => `C${c}`).join(", ")}
                </td>
                <td className="truncate max-w-[5rem]" title={m.reason}>
                  {m.reason}
                </td>
                {acts ? (
                  <td className="whitespace-nowrap" onClick={(e) => e.stopPropagation()}>
                    <button className={btn} disabled={!acts.cutOff} onClick={() => add(acts.cutOff, "Cut off")} title="trim_by_plane at the plane of the largest neighbouring face">
                      Cut
                    </button>
                    <button className={btn} disabled={!acts.fuse} onClick={() => add(acts.fuse, "Flush")} title="make_coplanar onto the largest neighbouring face (fill + cut)">
                      Flush
                    </button>
                    <button className={btn} disabled={!acts.fillGap} onClick={() => add(acts.fillGap, "Fill gap")} title="fill_crevice at its locator">
                      Fill
                    </button>
                    <button
                      className={btn}
                      disabled={!acts.ignoreBody || excludes === null}
                      onClick={() => acts.ignoreBody && excludes && void changeExcludes(ignoreChange(excludes, [acts.ignoreBody], `micro-feature: ${m.reason}`))}
                      title={acts.ignoreBody ? `Ignore ${acts.ignoreBody} (the feed's excludes)` : "Only for a single body"}
                    >
                      Ignore
                    </button>
                  </td>
                ) : null}
              </tr>
            );
          })}
        </tbody>
      </table>
    </div>
  );
}
