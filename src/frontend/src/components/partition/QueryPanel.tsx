// The partition mode's query panel (Abaqus Tools > Query): the primary selection's id, plate,
// adjacent entities (click to select), locator, status and reason; topology growth for faces; the
// model's geometry diagnostics; and "Copy reference" (Ctrl+Shift+C) for the whole selection.

import React, { useMemo, useState } from "react";

import { usePartitionStore } from "@/state/partition/partitionStore";
import { coplanarFaces, diagnostics, facesBetweenCells, growByAngle, neighbourCells, sourcesOf } from "@/topo/queries";
import { locatorOf } from "@/topo/model";
import { refKey, type TopoKind, type TopoRef } from "@/topo/ref";
import { useTopoSelection } from "@/topo/selectionStore";
import { adjacency, assetName, copyReference, elementReferenceLine, entityId, fmtPoint, shortBodyName } from "@/utils/partition/reference";
import { MeshElementCard } from "@/components/info_box_selected_object/coreSections/partitionElement";
import { TECHNIQUE_LABELS } from "@/utils/partition/technique";
import { OUTCOME_SOURCE_LABELS } from "@/utils/partition/cellOutcome";
import { cellOutcomeOf } from "@/state/partition/cellOutcomeContext";

import { cellTechnique } from "@/utils/partition/cellColours";
import { inputInfoRows, inputReferenceLine, parseQueryIds } from "@/utils/partition/inputTopo";

const btn = "px-2 py-0.5 rounded border border-gray-600 hover:border-gray-400 hover:bg-gray-700 disabled:opacity-40";

/** The selection's reference text, or null with nothing selected. */
export function selectionReference(): string | null {
  const s = usePartitionStore.getState();
  const { items: sel, primary } = useTopoSelection.getState();
  if (!s.index || !s.key) return null;
  const compact = s.compactRefs;
  // Solids picked directly in the Input or Adjusted pane (no primary partition cell/face/edge/vertex).
  if (s.inputSelection.length > 0 && !primary && !s.selectedElement) {
    return s.inputSelection.map((n) => (compact ? shortBodyName(n) : n)).join("\n");
  }
  const mine = sel.filter((r) => r.owner === s.index!.model.owner);
  const it = s.inputTopo;
  const at = s.adjustedTopo;
  const input = [
    ...(it ? sel.filter((r) => r.owner === it.owner).map((r) => inputReferenceLine(it, r, compact)) : []),
    ...(at ? sel.filter((r) => r.owner === at.owner).map((r) => inputReferenceLine(at, r, compact)) : []),
  ];
  const elem = s.selectedElement ? [elementReferenceLine(s.doc?.name ?? assetName(s.key), s.index, s.selectedElement, compact)] : [];
  if (!mine.length && !input.length && !elem.length) return null;
  const overrides = s.replay?.cells ?? new Map();
  const head = mine.length ? [copyReference(s.doc?.name ?? assetName(s.key), s.index, mine, (c) => cellTechnique(s.index!, overrides, c), compact)] : [];
  return [...head, ...input, ...elem].join("\n");
}

/** Put the selection's reference on the clipboard; returns what was copied. */
export async function copySelectionReference(): Promise<string | null> {
  const text = selectionReference();
  if (!text) return null;
  try {
    await navigator.clipboard.writeText(text);
  } catch {
    // A page without clipboard permission: the caller shows the text to copy by hand.
  }
  return text;
}

/** Show this many chips of a long list until "+N more" is clicked. */
export const CHIPS_SHOWN = 12;

function Chips({ kind, ids, owner }: { kind: TopoKind; ids: readonly number[]; owner: string }) {
  const [all, setAll] = useState(false);
  if (!ids.length) return <span className="text-gray-500">—</span>;
  const shown = all ? ids : ids.slice(0, CHIPS_SHOWN);
  return (
    <span className="flex flex-wrap gap-1">
      {shown.map((id) => (
        <button
          key={id}
          className="px-1 rounded bg-gray-700 hover:bg-gray-600"
          onMouseEnter={() => useTopoSelection.getState().setHover({ owner, kind, id })}
          onMouseLeave={() => useTopoSelection.getState().setHover(null)}
          onClick={(e) => useTopoSelection.getState().select([{ owner, kind, id }], e.shiftKey || e.ctrlKey ? "toggle" : "replace")}
        >
          {entityId({ kind, id })}
        </button>
      ))}
      {ids.length > CHIPS_SHOWN ? (
        <button className="px-1 rounded text-cyan-300 hover:bg-gray-700" onClick={() => setAll((v) => !v)} data-testid="chips-more">
          {all ? "less" : `+${ids.length - CHIPS_SHOWN} more`}
        </button>
      ) : null}
    </span>
  );
}

export default function QueryPanel() {
  const index = usePartitionStore((s) => s.index);
  const replay = usePartitionStore((s) => s.replay);
  const doc = usePartitionStore((s) => s.doc);
  const items = useTopoSelection((s) => s.items);
  const primary = useTopoSelection((s) => s.primary);
  const notes = usePartitionStore((s) => s.notes);
  const compactRefs = usePartitionStore((s) => s.compactRefs);
  const setCompactRefs = usePartitionStore((s) => s.setCompactRefs);
  const selectedElement = usePartitionStore((s) => s.selectedElement);
  const inputSelection = usePartitionStore((s) => s.inputSelection);
  const [copied, setCopied] = useState<string | null>(null);
  const [angle, setAngle] = useState("20");
  const [find, setFind] = useState("");
  const inputTopo = usePartitionStore((s) => s.inputTopo);
  const adjustedTopo = usePartitionStore((s) => s.adjustedTopo);
  const diag = useMemo(() => (index ? diagnostics(index.model) : null), [index]);
  if (!index) return <div className="p-2 text-xs text-gray-400">No partition open.</div>;
  const owner = index.model.owner;
  const activeInputTopo = adjustedTopo && primary && primary.owner === adjustedTopo.owner ? adjustedTopo : inputTopo && primary && primary.owner === inputTopo.owner ? inputTopo : null;
  const ip: TopoRef | null = activeInputTopo && primary ? primary : null;
  const p: TopoRef | null = primary && primary.owner === owner ? primary : null;
  const adj = p ? adjacency(index, p) : null;
  const loc = p ? locatorOf(index, p) : null;
  const overrides = replay?.cells ?? new Map();
  const selCells = items.filter((r) => r.owner === owner && r.kind === "solid").map((r) => Number(r.id));
  const sel = (kind: TopoKind, ids: number[]) => useTopoSelection.getState().select(ids.map((id) => ({ owner, kind, id })));
  const row = (label: string, value: React.ReactNode) => (
    <div className="flex gap-2">
      <span className="w-20 shrink-0 text-gray-400">{label}</span>
      <span className="min-w-0 break-words">{value}</span>
    </div>
  );
  return (
    <div className="flex flex-col gap-2 p-2 text-xs" data-testid="partition-query">
      <div className="flex items-center gap-2">
        <span className="font-semibold">Query</span>
        <span className="text-gray-400">
          {inputSelection.length && !primary && !selectedElement
            ? `${inputSelection.length} selected`
            : `${items.filter((r) => r.owner === owner || r.owner === inputTopo?.owner || r.owner === adjustedTopo?.owner).length} selected`}
        </span>
        <label
          className="ml-auto flex items-center gap-1 text-[11px] text-gray-300 cursor-pointer select-none"
          title="Use shortened reference identifiers (strips long prefixes, build hash, and extra metadata)"
        >
          <input
            type="checkbox"
            className="accent-cyan-400"
            checked={compactRefs}
            onChange={(e) => setCompactRefs(e.target.checked)}
            data-testid="compact-reference-toggle"
          />
          Short
        </label>
        <button
          className={btn}
          disabled={!selectedElement && !inputSelection.length && !items.some((r) => r.owner === owner || r.owner === inputTopo?.owner || r.owner === adjustedTopo?.owner)}
          onClick={() => void copySelectionReference().then(setCopied)}
          title="Copy a reference to the selection (Ctrl+Shift+C)"
          data-testid="copy-reference"
        >
          Copy reference
        </button>
      </div>
      <form
        className="flex items-center gap-1"
        onSubmit={(e) => {
          e.preventDefault();
          const refs = parseQueryIds(find, index, inputTopo);
          if (refs.length) useTopoSelection.getState().select(refs);
        }}
      >
        <input
          className="flex-1 min-w-0 bg-gray-900 border border-gray-600 rounded px-1 py-0.5"
          value={find}
          onChange={(e) => setFind(e.target.value)}
          placeholder={inputTopo ? "Ids: F12 C3 base_plate:F3 ..." : "Ids: F12 C3 E7 V2"}
          title="Select by id: partition ids (C/F/E/V + number) and input ids (<body>:F<k>, :E<k>, :V<k>), separated by spaces or commas"
          data-testid="query-find"
        />
        <button className={btn} type="submit" data-testid="query-find-go">Select</button>
      </form>
      {ip && activeInputTopo ? (
        <div className="flex flex-col gap-1 rounded bg-gray-800/70 p-2" data-testid="query-input-entity">
          {inputInfoRows(activeInputTopo, ip).map(([k, v], i) => (i === 0 ? <div key={k} className="text-sm font-semibold">{v}</div> : <React.Fragment key={k}>{row(k, v)}</React.Fragment>))}
          {row(
            "note",
            <textarea
              key={refKey(ip)}
              className="w-full bg-gray-900 border border-gray-600 rounded px-1 py-0.5 text-xs"
              rows={2}
              placeholder="A note on this input entity (sent with the feedback)"
              defaultValue={notes.get(refKey(ip))?.text ?? ""}
              onBlur={(e) => usePartitionStore.getState().setNote(ip, e.target.value)}
            />,
          )}
        </div>
      ) : null}      {copied ? <pre className="whitespace-pre-wrap bg-gray-900 rounded p-1 text-[11px] text-gray-200 select-all">{copied}</pre> : null}
      {selectedElement ? (
        <div className="rounded bg-gray-800/70 p-2" data-testid="query-mesh-element">
          <MeshElementCard el={selectedElement} />
        </div>
      ) : null}
      {p && adj ? (
        <div className="flex flex-col gap-1 rounded bg-gray-800/70 p-2">
          <div className="text-sm font-semibold">{entityId(p)}</div>
          {p.kind === "solid" ? (
            <>
              {row("plate", sourcesOf(index.cell(Number(p.id))!.attrs).join(", ") || "—")}
              {(() => {
                const o = cellOutcomeOf(usePartitionStore.getState(), Number(p.id));
                return (
                  <>
                    {row("technique", o ? `${TECHNIQUE_LABELS[o.display]} (${OUTCOME_SOURCE_LABELS[o.source]})` : "—")}
                    {row("reason", o?.reason || String(index.cell(Number(p.id))!.attrs.reason ?? "") || "—")}
                  </>
                );
              })()}
              {row("volume", index.cell(Number(p.id))!.volume.toPrecision(4))}
              {row("layers", String(overrides.get(Number(p.id))?.nLayers ?? index.cell(Number(p.id))!.attrs.n_layers ?? "—"))}
              {row("sliver", index.cell(Number(p.id))!.attrs.sliver === true ? "yes" : "no")}
              {row("neighbours", <Chips kind="solid" ids={neighbourCells(index.model, [Number(p.id)])} owner={owner} />)}
            </>
          ) : null}
          {p.kind === "face" ? (
            <>
              {row("kind", `${index.face(Number(p.id))!.kind} (${index.face(Number(p.id))!.surface})`)}
              {row("plates", index.face(Number(p.id))!.plates.join(", ") || "—")}
              {row("area", index.face(Number(p.id))!.area.toPrecision(4))}
              {row("sweep role", index.face(Number(p.id))!.sweepRole)}
            </>
          ) : null}
          {p.kind === "edge" ? (
            <>
              {row("length", index.edge(Number(p.id))!.length.toPrecision(4))}
              {row("seed", (() => {
                const s = replay?.seeds.get(Number(p.id));
                return s ? `n=${s.n} (${s.source}, ${s.constraint}${s.role === "sweep" ? ", through thickness" : ""})` : "—";
              })())}
            </>
          ) : null}
          {p.kind !== "solid" ? row("cells", <Chips kind="solid" ids={adj.cells} owner={owner} />) : null}
          {p.kind !== "face" ? row("faces", <Chips kind="face" ids={adj.faces} owner={owner} />) : null}
          {p.kind !== "edge" ? row("edges", <Chips kind="edge" ids={adj.edges} owner={owner} />) : null}
          {p.kind !== "vertex" ? row("vertices", <Chips kind="vertex" ids={adj.vertices} owner={owner} />) : null}
          {loc ? row("locator", `${fmtPoint(loc.point)}${loc.normal ? ` n ${fmtPoint(loc.normal)}` : ""}`) : null}
          {row(
            "note",
            <textarea
              key={refKey(p)}
              className="w-full bg-gray-900 border border-gray-600 rounded px-1 py-0.5 text-xs"
              rows={2}
              placeholder="A note on this entity (sent with the feedback)"
              defaultValue={notes.get(refKey(p))?.text ?? ""}
              onBlur={(e) => usePartitionStore.getState().setNote(p, e.target.value)}
              data-testid="entity-note"
            />,
          )}
          {p.kind === "face" ? (
            <div className="flex flex-wrap items-center gap-1 pt-1">
              <button className={btn} onClick={() => sel("face", growByAngle(index.model, Number(p.id), Number(angle) || 20))}>
                Grow by angle
              </button>
              <input className="bg-gray-800 border border-gray-600 rounded px-1 w-10" value={angle} onChange={(e) => setAngle(e.target.value)} />°
              <button className={btn} onClick={() => sel("face", coplanarFaces(index.model, Number(p.id), index.tol))}>
                Coplanar
              </button>
            </div>
          ) : null}
        </div>
      ) : ip || selectedElement ? null : (
        <div className="text-gray-400">Pick a cell, face, edge, vertex or mesh element (filter in the toolbar, Tab to cycle).</div>
      )}
      {selCells.length >= 2 ? (
        <button className={btn} onClick={() => sel("face", facesBetweenCells(index.model, selCells))}>
          Faces between the {selCells.length} selected cells
        </button>
      ) : null}
      {diag ? (
        <div className="flex flex-col gap-1 border-t border-gray-700 pt-2">
          <span className="font-semibold">Diagnostics</span>
          {row("short edges", <Chips kind="edge" ids={diag.shortEdges} owner={owner} />)}
          {row("small faces", <Chips kind="face" ids={diag.smallFaces} owner={owner} />)}
          {row("slivers", <Chips kind="solid" ids={diag.slivers} owner={owner} />)}
        </div>
      ) : null}
    </div>
  );
}
