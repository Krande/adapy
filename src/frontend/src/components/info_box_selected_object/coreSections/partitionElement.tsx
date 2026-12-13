// The "partition-element" section: the single finite element picked in the Mesh pane ("Element"
// pick mode, or clicked in Mesh quality's worst-elements table), showing its quality metrics
// (scaled Jacobian, aspect ratio, inverted status) and geometry/connectivity properties.

import React, { useState } from "react";

import { usePartitionStore } from "@/state/partition/partitionStore";
import { sourcesOf } from "@/topo/queries";
import { useTopoSelection } from "@/topo/selectionStore";
import { binOf, COLOUR_BINS, type MeshElementInfo } from "@/utils/partition/meshQuality";
import { assetName, elementReferenceLine, fmtPoint } from "@/utils/partition/reference";

const fmtNum = (v: number, sig = 4) => (Number.isFinite(v) ? (Math.abs(v) >= 1000 ? v.toFixed(0) : String(+v.toPrecision(sig))) : "—");
const fmtExp = (v: number) => (Number.isFinite(v) ? (Math.abs(v) > 0 && (Math.abs(v) < 1e-3 || Math.abs(v) >= 1e5) ? v.toExponential(3) : fmtNum(v, 4)) : "—");

export function MeshElementCard({ el }: { el: MeshElementInfo }) {
  const index = usePartitionStore((s) => s.index);
  const key = usePartitionStore((s) => s.key);
  const docName = usePartitionStore((s) => s.doc?.name ?? null);
  const compactRefs = usePartitionStore((s) => s.compactRefs);
  const [showAllNodes, setShowAllNodes] = useState(false);
  const [copied, setCopied] = useState(false);

  const cell = index?.cell(el.cell);
  const plates = cell ? sourcesOf(cell.attrs) : [];
  const sjBin = COLOUR_BINS.sj[binOf("sj", el.sj)];
  const arBin = COLOUR_BINS.ar[binOf("ar", el.ar)];
  const dx = el.bounds[3] - el.bounds[0];
  const dy = el.bounds[4] - el.bounds[1];
  const dz = el.bounds[5] - el.bounds[2];
  const midCount = el.nodeCount - el.cornerCount;
  const u = el.units || "m";

  const copyRef = () => {
    const asset = docName ?? (key ? assetName(key) : "mesh");
    const text = elementReferenceLine(asset, index, el, compactRefs);
    void navigator.clipboard?.writeText(text).catch(() => undefined);
    setCopied(true);
    setTimeout(() => setCopied(false), 1200);
  };

  const row = (label: string, value: React.ReactNode, testId?: string) => (
    <div className="flex gap-2" data-testid={testId}>
      <span className="w-24 shrink-0 text-gray-400">{label}</span>
      <span className="min-w-0 break-words">{value}</span>
    </div>
  );

  return (
    <div className="flex flex-col gap-0.5 text-xs" data-testid="partition-element-info">
      <div className="flex items-center gap-1.5">
        <span className="font-semibold">Element E{el.element}</span>
        {el.label !== null ? <span className="text-gray-400">(#{el.label})</span> : null}
        <code className="px-1 rounded bg-gray-800 text-cyan-300" data-testid="partition-element-type">{el.type}</code>
        {el.inverted ? (
          <span className="px-1 rounded bg-red-900 text-red-200 font-semibold" data-testid="partition-element-inverted">
            inverted
          </span>
        ) : null}
        <button
          className="ml-auto px-1 rounded border border-gray-600 hover:bg-gray-700"
          title="Copy element reference"
          data-testid="partition-element-copy"
          onClick={copyRef}
        >
          {copied ? "copied" : "copy ref"}
        </button>
      </div>
      {row(
        "scaled Jacobian",
        <span className="inline-flex items-center gap-1">
          <span className="inline-block w-2.5 h-2.5 rounded-sm border border-black/40" style={{ background: sjBin.hex }} title={sjBin.label} />
          <span className={el.inverted ? "text-red-300 font-semibold" : ""}>{fmtNum(el.sj)}</span>
          {Math.abs(el.maxSj - el.sj) > 1e-4 ? <span className="text-gray-400">(max {fmtNum(el.maxSj)})</span> : null}
        </span>,
        "partition-element-sj",
      )}
      {row(
        "aspect ratio",
        <span className="inline-flex items-center gap-1">
          <span className="inline-block w-2.5 h-2.5 rounded-sm border border-black/40" style={{ background: arBin.hex }} title={arBin.label} />
          <span>{fmtNum(el.ar)}</span>
        </span>,
        "partition-element-ar",
      )}
      {row(
        "inverted",
        <span className={el.inverted ? "text-red-300 font-semibold" : "text-green-300"}>{el.inverted ? "yes" : "no"}</span>,
      )}
      {row(
        "cell",
        index ? (
          <button
            className="px-1 rounded bg-gray-700 hover:bg-gray-600"
            title={`Select cell C${el.cell}`}
            onClick={() => useTopoSelection.getState().select([{ owner: index.model.owner, kind: "solid", id: el.cell }])}
          >
            C{el.cell}
          </button>
        ) : (
          `C${el.cell}`
        ),
        "partition-element-cell",
      )}
      {plates.length ? row("plate", plates.join(", ")) : null}
      {row("volume", `${fmtExp(el.volume)} ${u}³`)}
      {row("edge length", `${fmtExp(el.minEdgeLength)} .. ${fmtExp(el.maxEdgeLength)} ${u}`)}
      {row("size", `${fmtExp(dx)} × ${fmtExp(dy)} × ${fmtExp(dz)} ${u}`)}
      {row("centroid", fmtPoint(el.centroid))}
      {row(
        "nodes",
        <span>
          {el.nodeCount}
          {midCount > 0 ? <span className="text-gray-400"> ({el.cornerCount} corners, {midCount} mid-side)</span> : null}{" "}
          <button
            className="text-cyan-300 hover:underline"
            onClick={() => setShowAllNodes((v) => !v)}
            data-testid="partition-element-nodes-toggle"
          >
            {showAllNodes ? "hide" : "show"}
          </button>
          {showAllNodes ? (
            <div className="mt-0.5 text-[11px] font-mono text-gray-300 break-all" data-testid="partition-element-nodes-list">
              corners: {el.nodes.slice(0, el.cornerCount).join(", ")}
              {midCount > 0 ? `\nmid-side: ${el.nodes.slice(el.cornerCount).join(", ")}` : ""}
            </div>
          ) : null}
        </span>,
      )}
    </div>
  );
}

export const PartitionElementInfo: React.FC = () => {
  const el = usePartitionStore((s) => s.selectedElement);
  if (!el) return null;
  return <MeshElementCard el={el} />;
};
