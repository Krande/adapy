// The partition mode's left dock: Journal | Cells | Faces | Groups | Quality | Crevices | Micro (when the run reports them).

import React, { useCallback, useMemo, useState } from "react";

import { ASSIGNABLE_TECHNIQUES, techniqueCounts, TECHNIQUE_COLORS, TECHNIQUE_LABELS, TECHNIQUE_ORDER, type DisplayTechnique } from "@/utils/partition/technique";
import { describeFeature, type JournalFeature } from "@/utils/partition/journal";
import { SEED_CONSTRAINT_LABELS, SEED_CONSTRAINTS } from "@/utils/partition/seeding";
import { usePartitionStore } from "@/state/partition/partitionStore";
import { useTopoSelection, selectedIds } from "@/topo/selectionStore";
import EntityTable, { type EntityColumn } from "@/topo/EntityTable";
import { applyDisplayOp, ghostOthers, isolateCells, EMPTY_VIEW, type DisplayOp } from "@/topo/displayGroups";
import { facesBetweenCells, platesOf, sourcesOf } from "@/topo/queries";
import { locatorOf, type TopoCell, type TopoFace } from "@/topo/model";
import { refKey, type TopoRef } from "@/topo/ref";
import type { SeedConstraint } from "@/topo/model";

import { cellTechnique } from "@/utils/partition/cellColours";
import { CHECK_COLORS, CHECK_LABELS, CHECK_ORDER, checkColour, type CheckColour } from "@/utils/partition/cellClassify";
import { meshQualityInspector } from "./qualitySeam";
import { SavedTopoGroups } from "./SavedTopoGroups";
import { creviceFeature, creviceOverride, parseCrevices, WELD_FILL_HEX, type Crevice, type CreviceStatus } from "@/utils/partition/crevices";
import { useCreviceStore } from "@/state/partition/creviceStore";
import { outcomeContextOf } from "@/state/partition/cellOutcomeContext";
import { cellOutcome, legendSource, OUTCOME_SOURCE_LABELS, type CellOutcome } from "@/utils/partition/cellOutcome";

export type TabId = "journal" | "cells" | "faces" | "groups" | "quality" | "crevices" | "micro" | "trace";
export const TABS: readonly { id: TabId; label: string }[] = [
  // The list of the display mode's contacts / crevices / algorithm changes (TracePanel), while one is picked.
  { id: "trace", label: "Trace" },
  { id: "journal", label: "Journal" },
  { id: "cells", label: "Cells" },
  { id: "faces", label: "Faces" },
  { id: "groups", label: "Groups" },
  { id: "quality", label: "Quality" },
  { id: "crevices", label: "Crevices" },
  { id: "micro", label: "Micro" },
];

const fmt = (v: number | null | undefined, digits = 3) => (v === null || v === undefined || !Number.isFinite(v) ? "" : Number(v).toPrecision(digits));
const btn = "px-2 py-0.5 rounded border border-gray-600 hover:border-gray-400 hover:bg-gray-700 disabled:opacity-40 disabled:hover:bg-transparent";
const input = "bg-gray-800 border border-gray-600 rounded px-1 py-0.5 w-16";

const EMPTY_CELL_OVERRIDES = new Map();

function useEffective() {
  const index = usePartitionStore((s) => s.index);
  const replay = usePartitionStore((s) => s.replay);
  const fallback = usePartitionStore((s) => s.doc?.options.mesh?.fallback);
  const overrides = replay?.cells ?? EMPTY_CELL_OVERRIDES;
  // The one source every pane and list colours by: the mesh's outcome, else the partition's.
  const ctx = usePartitionStore((s) => outcomeContextOf(s));
  const outcome = useCallback(
    (id: number) => (index ? cellOutcome(index, overrides, fallback, ctx, id) : null),
    [index, overrides, fallback, ctx],
  );
  const tech = useCallback(
    (id: number): DisplayTechnique => outcome(id)?.display ?? "none",
    [outcome],
  );
  return { index, replay, tech, outcome };
}

function select(refs: TopoRef[], e: React.MouseEvent) {
  useTopoSelection.getState().select(refs, e.shiftKey || e.ctrlKey || e.metaKey ? "toggle" : "replace");
}

export function TechniqueChip({ t }: { t: DisplayTechnique }) {
  return (
    <span className="inline-flex items-center gap-1">
      <span className="inline-block w-2.5 h-2.5 rounded-sm" style={{ background: TECHNIQUE_COLORS[t] }} />
      {TECHNIQUE_LABELS[t]}
    </span>
  );
}

// --- Cells ---------------------------------------------------------------------------------------

export function CellsTab() {
  const { index, tech } = useEffective();
  const items = useTopoSelection((s) => s.items);
  const owner = index?.model.owner ?? "";
  const anyUnmeshed = !!index?.model.cells.some((c) => ["unmeshable", "free"].includes(tech(c.id)));
  const [unmeshedOnly, setUnmeshedOnly] = useState<boolean | null>(null);
  const [text, setText] = useState("");
  const only = unmeshedOnly ?? anyUnmeshed;
  const rows = useMemo(
    () =>
      (index?.model.cells ?? []).filter((c) => {
        if (only && !["unmeshable", "free"].includes(tech(c.id))) return false;
        if (!text) return true;
        const t = text.toLowerCase();
        return `c${c.id}` === t || String(c.id) === t || sourcesOf(c.attrs).some((s) => s.toLowerCase().includes(t)) || String(c.attrs.reason ?? "").toLowerCase().includes(t);
      }),
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [index, only, text, usePartitionStore.getState().replay],
  );
  const columns = useMemo<EntityColumn<TopoCell>[]>(
    () => [
      { key: "id", label: "Id", width: "3.2rem", render: (c) => `C${c.id}`, sort: (c) => c.id },
      { key: "sources", label: "Plate", width: "minmax(4rem,1fr)", render: (c) => sourcesOf(c.attrs).join(", "), sort: (c) => sourcesOf(c.attrs).join(",") },
      { key: "tech", label: "Technique", width: "7.5rem", render: (c) => <TechniqueChip t={tech(c.id)} />, sort: (c) => tech(c.id) },
      { key: "reason", label: "Reason", width: "minmax(5rem,1.4fr)", render: (c) => <span title={String(c.attrs.reason ?? "")}>{String(c.attrs.reason ?? "")}</span> },
      { key: "vol", label: "Volume", width: "4.2rem", align: "right", render: (c) => fmt(c.volume), sort: (c) => c.volume },
      { key: "layers", label: "Lay.", width: "2.4rem", align: "right", render: (c) => String(c.attrs.n_layers ?? ""), sort: (c) => Number(c.attrs.n_layers ?? 0) },
      { key: "sliver", label: "Sl.", width: "1.8rem", render: (c) => (c.attrs.sliver === true ? "yes" : "") },
    ],
    [tech],
  );
  const selected = useMemo(() => new Set(items.filter((r) => r.owner === owner).map(refKey)), [items, owner]);
  if (!index) return null;
  return (
    <div className="flex flex-col gap-1 min-h-0">
      <div className="flex items-center gap-2 px-2 pt-1 text-xs">
        <label className="flex items-center gap-1">
          <input type="checkbox" checked={only} onChange={(e) => setUnmeshedOnly(e.target.checked)} /> Unmeshed only
        </label>
        <input className={`${input} w-28`} placeholder="Filter id / plate / reason" value={text} onChange={(e) => setText(e.target.value)} />
        <span className="text-gray-400 ml-auto">{rows.length} / {index.model.cells.length}</span>
      </div>
      <EntityTable
        testId="partition-cells"
        rows={rows}
        columns={columns}
        rowKey={(c) => refKey({ owner, kind: "solid", id: c.id })}
        selected={selected}
        onHover={(c) => useTopoSelection.getState().setHover(c ? { owner, kind: "solid", id: c.id } : null)}
        onSelect={(c, e) => select([{ owner, kind: "solid", id: c.id }], e)}
        onFrame={(c) => usePartitionStore.getState().frameRefs([{ owner, kind: "solid", id: c.id }])}
        height={320}
      />
    </div>
  );
}

// --- Faces ---------------------------------------------------------------------------------------

const FACE_COLUMNS: EntityColumn<TopoFace>[] = [
  { key: "id", label: "Id", width: "3.4rem", render: (f) => `F${f.id}`, sort: (f) => f.id },
  { key: "cells", label: "Cells", width: "5rem", render: (f) => f.cells.map((c) => `C${c}`).join(" | ") },
  { key: "kind", label: "Kind", width: "4rem", render: (f) => f.kind },
  { key: "plates", label: "Plates", width: "minmax(4rem,1fr)", render: (f) => f.plates.join(", ") },
  { key: "role", label: "Role", width: "2.6rem", render: (f) => (f.sweepRole === "other" ? "" : f.sweepRole) },
  { key: "area", label: "Area", width: "4.2rem", align: "right", render: (f) => fmt(f.area), sort: (f) => f.area },
];

export function FacesTab() {
  const index = usePartitionStore((s) => s.index);
  const items = useTopoSelection((s) => s.items);
  const owner = index?.model.owner ?? "";
  const [cellText, setCellText] = useState("");
  const [plate, setPlate] = useState("");
  const [internal, setInternal] = useState(true);
  const [boundary, setBoundary] = useState(false);
  const [role, setRole] = useState("");
  const [useSelection, setUseSelection] = useState(false);
  const selCells = selectedIds(items, owner, "solid");
  const rows = useMemo(() => {
    if (!index) return [];
    const cells = new Set(
      useSelection
        ? selCells
        : cellText
            .split(/[\s,]+/)
            .map((s) => Number(s.replace(/^c/i, "")))
            .filter((n) => Number.isFinite(n) && cellText.trim() !== ""),
    );
    return index.model.faces.filter(
      (f) =>
        ((internal && f.kind === "internal") || (boundary && f.kind === "boundary")) &&
        (!cells.size || f.cells.some((c) => cells.has(c))) &&
        (!plate || f.plates.includes(plate)) &&
        (!role || f.sweepRole === role),
    );
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [index, cellText, plate, internal, boundary, role, useSelection, items]);
  const plates = useMemo(() => (index ? platesOf(index.model) : []), [index]);
  const selected = useMemo(() => new Set(items.filter((r) => r.owner === owner).map(refKey)), [items, owner]);
  if (!index) return null;
  return (
    <div className="flex flex-col gap-1 min-h-0">
      <div className="flex flex-wrap items-center gap-2 px-2 pt-1 text-xs">
        <input className={`${input} w-24`} placeholder="Cells: 12, 40" value={cellText} disabled={useSelection} onChange={(e) => setCellText(e.target.value)} />
        <label className="flex items-center gap-1" title="Faces of the selected cells">
          <input type="checkbox" checked={useSelection} onChange={(e) => setUseSelection(e.target.checked)} /> of selection
        </label>
        <select className={`${input} w-24`} value={plate} onChange={(e) => setPlate(e.target.value)}>
          <option value="">Any plate</option>
          {plates.map((p) => (
            <option key={p}>{p}</option>
          ))}
        </select>
        <label className="flex items-center gap-1">
          <input type="checkbox" checked={internal} onChange={(e) => setInternal(e.target.checked)} /> internal
        </label>
        <label className="flex items-center gap-1">
          <input type="checkbox" checked={boundary} onChange={(e) => setBoundary(e.target.checked)} /> boundary
        </label>
        <select className={`${input} w-20`} value={role} onChange={(e) => setRole(e.target.value)} title="Sweep role">
          <option value="">Any role</option>
          <option value="end">end</option>
          <option value="side">side</option>
        </select>
        <span className="text-gray-400 ml-auto">{rows.length}</span>
      </div>
      <EntityTable
        testId="partition-faces"
        rows={rows}
        columns={FACE_COLUMNS}
        rowKey={(f) => refKey({ owner, kind: "face", id: f.id })}
        selected={selected}
        onHover={(f) => useTopoSelection.getState().setHover(f ? { owner, kind: "face", id: f.id } : null)}
        onSelect={(f, e) => select([{ owner, kind: "face", id: f.id }], e)}
        onFrame={(f) => usePartitionStore.getState().frameRefs([{ owner, kind: "face", id: f.id }])}
        height={300}
      />
    </div>
  );
}

// --- Journal -------------------------------------------------------------------------------------

export function JournalTab({ editable }: { editable: boolean }) {
  const doc = usePartitionStore((s) => s.doc);
  const replay = usePartitionStore((s) => s.replay);
  const index = usePartitionStore((s) => s.index);
  const history = usePartitionStore((s) => s.journalHistory);
  const items = useTopoSelection((s) => s.items);
  const st = usePartitionStore.getState();
  const owner = index?.model.owner ?? "";
  const [technique, setTechnique] = useState<string>("sweep");
  const [seedBy, setSeedBy] = useState<"n" | "size">("n");
  const [seedValue, setSeedValue] = useState("4");
  const [constraint, setConstraint] = useState<SeedConstraint>("free");
  const [even, setEven] = useState(true);
  const [layers, setLayers] = useState("2");
  if (!doc || !index) return null;
  const cells = selectedIds(items, owner, "solid");
  const edges = selectedIds(items, owner, "edge");
  const loc = (kind: "solid" | "edge", id: number) => locatorOf(index, { kind, id })!;
  const outcome = (f: JournalFeature) => replay?.outcomes.find((o) => o.id === f.id);
  const statusColour = { ok: "text-green-400", failed: "text-red-400", suppressed: "text-gray-500", pending: "text-amber-300" } as const;
  return (
    <div className="flex flex-col gap-2 px-2 py-1 text-xs" data-testid="partition-journal">
      <div className="flex items-center gap-2">
        <span className="font-semibold">Features</span>
        <button className={btn} disabled={!editable || !history.past.length} onClick={() => st.undoJournal()} title="Undo the last journal edit">
          Undo
        </button>
        <button className={btn} disabled={!editable || !history.future.length} onClick={() => st.redoJournal()}>
          Redo
        </button>
      </div>
      <ol className="flex flex-col gap-1">
        {doc.journal.map((f, i) => {
          const o = outcome(f);
          return (
            <li key={f.id} className="rounded bg-gray-800/70 px-2 py-1">
              <div className="flex items-center gap-2">
                <span className="text-gray-500 w-4">{i}</span>
                <span className="flex-1 truncate" title={describeFeature(f)}>{describeFeature(f)}</span>
                <span className={statusColour[o?.status ?? "ok"]}>{o?.status === "failed" ? "FAIL" : o?.status ?? ""}</span>
                {f.op !== "auto_partition" ? (
                  <>
                    <button className={btn} disabled={!editable} onClick={() => st.setFeatureEnabled(f.id, !f.enabled)} title={f.enabled ? "Suppress" : "Resume"}>
                      {f.enabled ? "Suppress" : "Resume"}
                    </button>
                    <button className={btn} disabled={!editable} onClick={() => st.removeFeature(f.id)} title="Delete the feature">
                      ✕
                    </button>
                  </>
                ) : null}
              </div>
              {o?.status === "failed" ? (
                <div className="mt-1 text-red-300">
                  {o.message}
                  {o.problems?.map((p) =>
                    p.candidates.length ? (
                      <div key={p.target} className="flex flex-wrap gap-1 mt-1">
                        <span className="text-gray-400">Pick one:</span>
                        {p.candidates.map((cid) => {
                          const kind = f.targets[p.target].kind;
                          return (
                            <button
                              key={cid}
                              className={btn}
                              disabled={!editable}
                              onMouseEnter={() => useTopoSelection.getState().setHover({ owner, kind, id: cid })}
                              onMouseLeave={() => useTopoSelection.getState().setHover(null)}
                              onClick={() => st.pickCandidate(f.id, p.target, locatorOf(index, { kind, id: cid })!)}
                            >
                              {kind === "solid" ? "C" : kind[0].toUpperCase()}
                              {cid}
                            </button>
                          );
                        })}
                      </div>
                    ) : null,
                  )}
                </div>
              ) : o?.status === "pending" ? (
                <div className="mt-1 text-amber-200">{o.message}</div>
              ) : null}
            </li>
          );
        })}
      </ol>
      {!editable ? <div className="text-gray-400">Read only: you may edit your own partitions (administrators any).</div> : null}
      <fieldset disabled={!editable} className="flex flex-col gap-2 border-t border-gray-700 pt-2">
        <div className="flex flex-wrap items-center gap-2">
          <span className="w-20 text-gray-300">Technique</span>
          <select className={`${input} w-24`} value={technique} onChange={(e) => setTechnique(e.target.value)}>
            {ASSIGNABLE_TECHNIQUES.map((t) => (
              <option key={t}>{t}</option>
            ))}
          </select>
          <button
            className={btn}
            disabled={!cells.length}
            data-testid="apply-technique"
            onClick={() => st.addFeature({ op: "set_technique", targets: cells.map((c) => loc("solid", c)), params: { technique } })}
          >
            Apply to {cells.length} cell{cells.length === 1 ? "" : "s"}
          </button>
        </div>
        <div className="flex flex-wrap items-center gap-2">
          <span className="w-20 text-gray-300">Seed edges</span>
          <select className={`${input} w-16`} value={seedBy} onChange={(e) => setSeedBy(e.target.value as "n" | "size")}>
            <option value="n">by n</option>
            <option value="size">by size</option>
          </select>
          <input className={input} value={seedValue} onChange={(e) => setSeedValue(e.target.value)} />
          <select className={`${input} w-28`} value={constraint} onChange={(e) => setConstraint(e.target.value as SeedConstraint)}>
            {SEED_CONSTRAINTS.map((c) => (
              <option key={c} value={c}>
                {SEED_CONSTRAINT_LABELS[c]}
              </option>
            ))}
          </select>
          <label className="flex items-center gap-1" title="hex20: an even count through the thickness">
            <input type="checkbox" checked={even} onChange={(e) => setEven(e.target.checked)} /> even through thickness
          </label>
          <button
            className={btn}
            disabled={!edges.length || !(Number(seedValue) > 0)}
            onClick={() =>
              st.addFeature({
                op: "seed_edges",
                targets: edges.map((e) => loc("edge", e)),
                params: { [seedBy]: Number(seedValue), constraint, even },
              })
            }
          >
            Seed {edges.length} edge{edges.length === 1 ? "" : "s"}
          </button>
          <button className={btn} disabled={seedBy !== "size" || !(Number(seedValue) > 0)} onClick={() => st.addFeature({ op: "seed_part", targets: [], params: { size: Number(seedValue), even } })} title="Seed every edge without a user seed by size">
            Seed part
          </button>
        </div>
        <div className="flex flex-wrap items-center gap-2">
          <span className="w-20 text-gray-300">Layers</span>
          <input className={input} value={layers} onChange={(e) => setLayers(e.target.value)} />
          <button className={btn} disabled={!cells.length || !(Number(layers) >= 1)} onClick={() => st.addFeature({ op: "layers", targets: cells.map((c) => loc("solid", c)), params: { n_layers: Number(layers) } })}>
            Set on {cells.length} cell{cells.length === 1 ? "" : "s"}
          </button>
        </div>
        <div className="flex flex-wrap items-center gap-2">
          <span className="w-20 text-gray-300">Sweep path</span>
          <button
            className={btn}
            disabled={cells.length !== 1 || edges.length !== 1}
            onClick={() => st.addFeature({ op: "set_sweep_path", targets: [loc("solid", cells[0]), loc("edge", edges[0])], params: {} })}
            title="Select one cell and one edge"
          >
            Use the selected edge
          </button>
        </div>
      </fieldset>
    </div>
  );
}

// --- Groups --------------------------------------------------------------------------------------

export function GroupsTab() {
  const index = usePartitionStore((s) => s.index);
  const view = usePartitionStore((s) => s.view);
  const items = useTopoSelection((s) => s.items);
  const { tech } = useEffective();
  const [op, setOp] = useState<DisplayOp>("replace");
  const [plate, setPlate] = useState("");
  if (!index) return null;
  const owner = index.model.owner;
  const all = index.model.cells.map((c) => c.id);
  const st = usePartitionStore.getState();
  const apply = (cells: number[]) => st.setView(applyDisplayOp(all, view, cells, op));
  const selCells = selectedIds(items, owner, "solid");
  const selFaces = selectedIds(items, owner, "face");
  const faceCells = [...new Set(selFaces.flatMap((f) => index.face(f)?.cells ?? []))];
  return (
    <div className="flex flex-col gap-2 px-2 py-1 text-xs" data-testid="partition-groups">
      <div className="flex items-center gap-2">
        <span className="text-gray-300">Display group</span>
        {(["replace", "add", "remove", "intersect"] as DisplayOp[]).map((o) => (
          <label key={o} className="flex items-center gap-1">
            <input type="radio" name="display-op" checked={op === o} onChange={() => setOp(o)} /> {o}
          </label>
        ))}
      </div>
      <div className="flex flex-wrap gap-1">
        {TECHNIQUE_ORDER.map((t) => (
          <button key={t} className={btn} onClick={() => apply(all.filter((c) => tech(c) === t))}>
            <TechniqueChip t={t} />
          </button>
        ))}
      </div>
      <div className="flex items-center gap-2">
        <select className={`${input} w-32`} value={plate} onChange={(e) => setPlate(e.target.value)}>
          <option value="">Plate…</option>
          {platesOf(index.model).map((p) => (
            <option key={p}>{p}</option>
          ))}
        </select>
        <button className={btn} disabled={!plate} onClick={() => apply(all.filter((c) => sourcesOf(index.cell(c)!.attrs).includes(plate)))}>
          Apply plate
        </button>
        <button className={btn} disabled={!selCells.length && !faceCells.length} onClick={() => apply([...selCells, ...faceCells])}>
          Apply selection
        </button>
      </div>
      <div className="flex flex-wrap items-center gap-1 border-t border-gray-700 pt-2">
        <button className={btn} disabled={!selCells.length} onClick={() => st.setView(isolateCells(all, selCells))}>Isolate</button>
        <button className={btn} disabled={!selCells.length} onClick={() => st.setView(ghostOthers(all, view, selCells))}>Ghost others</button>
        <button className={btn} disabled={!selCells.length} onClick={() => useTopoSelection.getState().select(facesBetweenCells(index.model, selCells).map((id) => ({ owner, kind: "face", id })))}>
          Faces between
        </button>
        <button className={btn} onClick={() => st.setView(EMPTY_VIEW)}>Show all</button>
        <span className="ml-auto text-gray-400">{view.hidden.size} hidden, {view.ghost.size} ghosted</span>
      </div>
      <SavedTopoGroups />
    </div>
  );
}

// --- Quality -------------------------------------------------------------------------------------

export function QualityTab() {
  const { index, tech } = useEffective();
  const key = usePartitionStore((s) => s.key);
  const doc = usePartitionStore((s) => s.doc);
  const unmeshed = useMemo(
    () => (index ? index.model.cells.filter((c) => ["unmeshable", "free"].includes(tech(c.id))) : []),
    [index, tech],
  );
  const columns = useMemo<EntityColumn<TopoCell>[]>(
    () => [
      { key: "id", label: "Id", width: "3.2rem", render: (c) => `C${c.id}`, sort: (c) => c.id },
      { key: "tech", label: "Technique", width: "7.5rem", render: (c) => <TechniqueChip t={tech(c.id)} /> },
      { key: "reason", label: "Reason", width: "1fr", render: (c) => <span title={String(c.attrs.reason ?? "")}>{String(c.attrs.reason ?? "—")}</span>, sort: (c) => String(c.attrs.reason ?? "") },
    ],
    [tech],
  );
  if (!index) return null;
  const owner = index.model.owner;
  const Inspector = meshQualityInspector();
  const pick = (id: number) => {
    useTopoSelection.getState().select([{ owner, kind: "solid", id }]);
    usePartitionStore.getState().frameRefs([{ owner, kind: "solid", id }]);
  };
  return (
    <div className="flex flex-col gap-2 text-xs" data-testid="partition-quality">
      {Inspector ? (
        <Inspector owner={key ?? owner} meshKey={doc?.result.mesh_glb} onPickCell={pick} />
      ) : (
        <div className="px-2 pt-1 text-gray-400">No mesh-quality inspector is installed. The cells that will not mesh:</div>
      )}
      <EntityTable
        testId="partition-unmeshed"
        rows={unmeshed}
        columns={columns}
        rowKey={(c) => `u${c.id}`}
        onHover={(c) => useTopoSelection.getState().setHover(c ? { owner, kind: "solid", id: c.id } : null)}
        onSelect={(c) => pick(c.id)}
        empty="Every cell meshes."
        height={260}
      />
    </div>
  );
}

/** The legend under the panes: Abaqus colours with counts. */
export function TechniqueLegend() {
  const { index, outcome } = useEffective();
  if (!index) return null;
  const all = index.model.cells.map((c) => outcome(c.id)).filter((o): o is CellOutcome => !!o);
  const counts = techniqueCounts(all.map((o) => o.display));
  const source = legendSource(all);
  const drafts = all.filter((o) => o.source === "draft").length;
  return (
    <div className="flex flex-wrap items-center gap-3 text-xs" data-testid="technique-legend">
      <span className="text-gray-400" data-testid="technique-legend-source" title="Where the cell colours come from: the run's mesh, the partition's verdict, or the browser's check of cells the draft edits changed">
        {OUTCOME_SOURCE_LABELS[source]}
        {drafts && source !== "draft" ? ` + ${drafts} draft check` : ""}
      </span>
      {TECHNIQUE_ORDER.map((t) => (
        <span key={t} className={counts[t] ? "" : "opacity-50"}>
          <TechniqueChip t={t} /> <span className="text-gray-400">{counts[t]}</span>
        </span>
      ))}
    </div>
  );
}

/** The legend of the cell check (Abaqus colours, with counts); clicking a class selects its cells. */
export function CheckLegend() {
  const index = usePartitionStore((s) => s.index);
  const classes = usePartitionStore((s) => s.cellClasses);
  if (!index || !classes) return null;
  const by: Record<CheckColour, number[]> = { structured: [], sweep: [], free: [], no_hex: [] };
  for (const [id, c] of classes) by[checkColour(c)].push(id);
  const owner = index.model.owner;
  return (
    <div className="flex flex-wrap items-center gap-3 text-xs" data-testid="check-legend">
      <span className="text-gray-400">Cell check</span>
      {CHECK_ORDER.map((t) => (
        <button key={t} className={`flex items-center gap-1 ${by[t].length ? "" : "opacity-50"}`} disabled={!by[t].length} title="Select these cells" onClick={() => useTopoSelection.getState().select(by[t].map((id) => ({ owner, kind: "solid" as const, id })))}>
          <span className="inline-block w-3 h-3 rounded-sm border border-black/40" style={{ background: CHECK_COLORS[t] }} />
          {CHECK_LABELS[t]} <span className="text-gray-400">{by[t].length}</span>
        </button>
      ))}
    </div>
  );
}

// --- Crevices ------------------------------------------------------------------------------------

/** Zoom the partition pane to a crevice (the Studio binding loads on use). */
const zoomTo = (at: number) => void import("./studioBinding").then((m) => m.frameCrevice(at));

export function CrevicesTab({ editable }: { editable: boolean }) {
  const index = usePartitionStore((s) => s.index);
  const report = usePartitionStore((s) => s.feed?.report);
  const journal = usePartitionStore((s) => s.doc?.journal);
  const picked = useCreviceStore((s) => s.selected);
  const crevices = useMemo(() => parseCrevices(report) ?? [], [report]);
  if (!index) return null;
  const b = index.bounds;
  const tol = index.tol * 10 + Math.hypot(b[3] - b[0], b[4] - b[1], b[5] - b[2]) * 1e-4;
  const set = (cr: Crevice, status: CreviceStatus) => usePartitionStore.getState().addFeature(creviceFeature(cr, status));
  const filled = crevices.filter((cr) => (creviceOverride(cr, journal ?? [], tol) ?? cr.status) === "filled").length;
  return (
    <div className="text-xs flex flex-col gap-1" data-testid="crevices-tab">
      <div className="text-gray-400 flex items-center gap-2">
        <span className="inline-block w-2.5 h-2.5 rounded-sm" style={{ background: WELD_FILL_HEX }} /> filled {filled}
        <span className="inline-block w-2.5 h-2.5 rounded-sm border" style={{ borderColor: WELD_FILL_HEX }} /> skipped {crevices.length - filled}
      </div>
      {!crevices.length ? <div className="text-gray-500">No crevice candidates in this run.</div> : null}
      <table className="w-full [&_td]:px-1 [&_th]:px-1 [&_td]:py-0.5">
        <thead className="text-gray-400 text-left">
          <tr>
            <th>#</th>
            <th>Status</th>
            <th>Bodies</th>
            <th>Width</th>
            <th>Added vol.</th>
            <th>Reason</th>
            {editable ? <th /> : null}
          </tr>
        </thead>
        <tbody>
          {crevices.map((cr) => {
            const user = creviceOverride(cr, journal ?? [], tol);
            const status = user ?? cr.status;
            return (
              <tr
                key={cr.index}
                className={`cursor-pointer hover:bg-gray-700 ${picked === cr.index ? "bg-gray-700" : ""}`}
                onClick={() => {
                  useCreviceStore.getState().select(cr.index);
                  zoomTo(cr.index);
                }}
                title="Zoom to this crevice"
                data-testid={`crevice-${cr.index}`}
              >
                <td>{cr.index + 1}</td>
                <td>
                  {status}
                  {user && user !== cr.status ? <span className="text-cyan-300"> (yours)</span> : null}
                </td>
                <td className="truncate max-w-[8rem]" title={cr.bodies.join(", ")}>{cr.bodies.join(", ")}</td>
                <td>{fmt(cr.width)}</td>
                <td>{fmt(cr.addedVolume)}</td>
                <td className="truncate max-w-[8rem]" title={cr.reason}>{cr.reason}</td>
                {editable ? (
                  <td onClick={(e) => e.stopPropagation()}>
                    <button className={btn} disabled={status === "filled"} onClick={() => set(cr, "filled")} title="Journal: fill_crevice at its locator">Fill</button>
                    <button className={btn} disabled={status === "skipped"} onClick={() => set(cr, "skipped")} title="Journal: skip_crevice at its locator">Skip</button>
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