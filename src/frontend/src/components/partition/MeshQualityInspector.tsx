// The mesh-quality inspector in the partition mode's Quality tab (plugged in through qualitySeam.ts):
// the run's volume mesh (mesh.vol.bin) measured by the native adacpp_meshq module in a worker --
// scaled Jacobian, aspect ratio, inverted elements. Colour the mesh by one of them, filter by a
// threshold, list the worst elements (zoom to one), pick an element in the view to read its values,
// and check for cracks: element faces with no partner where two cells meet (the client's own check
// and the run's `mesh_interfaces`). Runs under the `fem_quality` execution-policy family, which
// only the native module serves.

import React, { useEffect, useMemo, useRef, useState } from "react";

import { usePartitionStore } from "@/state/partition/partitionStore";
import { useTopoSelection } from "@/topo/selectionStore";
import type { TopoIndex } from "@/topo/model";
import { COLOUR_BINS, DEFAULT_THRESHOLD, METRIC_LABELS, parseMeshInterfaces, type Metric } from "@/utils/partition/meshQuality";
import { partitionIdMap } from "@/utils/partition/meshPane";
import type { ElementRow, QualityQuery, QualitySummary } from "@/utils/partition/meshQualitySession";

import { createMeshQualityBackend, policyBlocks, qualityView, runFile, useMeshRunId, type MeshQualityBackend } from "./meshQualityClient";
import { registerMeshQualityInspector, type MeshQualityInspectorProps } from "./qualitySeam";

export const MESH_VOL_FILE = "mesh.vol.bin";
const btn = "px-2 py-0.5 rounded border border-gray-600 hover:border-gray-400 hover:bg-gray-700 disabled:opacity-40";
const fmt = (v: number) => (Number.isFinite(v) ? (Math.abs(v) >= 100 ? v.toFixed(0) : String(+v.toPrecision(3))) : "—");

/** The partition's internal faces as triangles, each with its face id (the crack check's input). */
export function internalFaceSoup(index: TopoIndex): { soup: Float32Array; faceOf: Int32Array } {
  const soup: number[] = [];
  const faceOf: number[] = [];
  for (const f of index.model.faces) {
    if (f.kind !== "internal") continue;
    const [first] = index.faceRanges(f.id);
    if (!first) continue;
    const p = index.cell(first.cell)!.positions;
    for (let t = first.range.start; t < first.range.start + first.range.count; t++) {
      for (let k = 0; k < 9; k++) soup.push(p[t * 9 + k]);
      faceOf.push(f.id);
    }
  }
  return { soup: new Float32Array(soup), faceOf: new Int32Array(faceOf) };
}

type State =
  | { kind: "idle"; note: string }
  | { kind: "loading" }
  | { kind: "error"; message: string }
  | { kind: "ready"; summary: QualitySummary };

export default function MeshQualityInspector({ owner, onPickCell }: MeshQualityInspectorProps) {
  const index = usePartitionStore((s) => s.index);
  const feed = usePartitionStore((s) => s.feed);
  const runId = useMeshRunId();
  const [state, setState] = useState<State>({ kind: "idle", note: "" });
  const [metric, setMetric] = useState<Metric>("sj");
  const [threshold, setThreshold] = useState<number>(DEFAULT_THRESHOLD.sj);
  const [colour, setColour] = useState(true);
  const [onlyFailing, setOnlyFailing] = useState(false);
  const [picking, setPicking] = useState(false);
  const [topN, setTopN] = useState(25);
  const [query, setQuery] = useState<QualityQuery | null>(null);
  const [picked, setPicked] = useState<ElementRow | null>(null);
  const backend = useRef<MeshQualityBackend | null>(null);

  // Load the run's volume mesh (once per run and topology).
  useEffect(() => {
    if (!runId) {
      setState({ kind: "idle", note: "Mesh quality reads a run's volume mesh: open a selection with Open in FEA Studio and create its mesh." });
      return;
    }
    const blocked = policyBlocks();
    if (blocked) {
      setState({ kind: "error", message: blocked });
      return;
    }
    let live = true;
    setState({ kind: "loading" });
    setPicked(null);
    void (async () => {
      try {
        const bytes = await runFile(runId, MESH_VOL_FILE);
        if (!live) return;
        if (!bytes) {
          setState({ kind: "idle", note: `No ${MESH_VOL_FILE} in this run: the volume mesh the quality check needs.` });
          return;
        }
        backend.current ??= createMeshQualityBackend();
        const summary = await backend.current.load(bytes, {
          cells: index?.model.cells.map((c) => c.id),
          internal: index ? internalFaceSoup(index) : undefined,
          tol: index ? index.tol * 10 : 1e-6,
          // The blocks are numbered by the partition's cell ids: as the topology numbers them.
          cellMap: index ? partitionIdMap(index) : null,
        });
        if (live) setState({ kind: "ready", summary });
      } catch (e) {
        if (live) setState({ kind: "error", message: e instanceof Error ? e.message : String(e) });
      }
    })();
    return () => {
      live = false;
    };
  }, [runId, index]);

  useEffect(
    () => () => {
      backend.current?.dispose();
      backend.current = null;
      void qualityView().then((m) => {
        m.setQualityOverlay(null);
        m.setQualityHighlight(null);
      });
    },
    [],
  );

  const ready = state.kind === "ready";
  const filter = onlyFailing ? threshold : null;

  // The worst elements and how many are past the threshold.
  useEffect(() => {
    if (!ready || !backend.current) return;
    let live = true;
    void backend.current.query(metric, threshold, topN).then((q) => live && setQuery(q));
    return () => {
      live = false;
    };
  }, [ready, metric, threshold, topN]);

  // Colour the elements in the view (the mesh pane, else the partition pane).
  useEffect(() => {
    if (!ready || !backend.current) return;
    let live = true;
    void (async () => {
      const m = await qualityView();
      if (!colour && filter === null) return m.setQualityOverlay(null);
      const draw = await backend.current!.draw(metric, filter);
      if (!live) return;
      const bins = COLOUR_BINS[metric];
      m.setQualityOverlay(
        [
          ...(colour ? draw.bins.map((tris, i) => ({ tris, color: bins[i].color, opacity: filter === null ? 1 : 0.25, ...(filter === null ? { depthWrite: false } : {}) })) : []),
          ...(draw.failing ? [{ tris: draw.failing, color: [0.86, 0.1, 0.11] as const, opacity: 0.9, onTop: true }] : []),
        ],
        filter !== null,
      );
    })();
    return () => {
      live = false;
    };
  }, [ready, metric, colour, filter]);


  // Pick an element in the view.
  useEffect(() => {
    if (!ready || !picking) return;
    let stop: (() => void) | null = null;
    let live = true;
    void qualityView().then((m) => {
      if (!live) return;
      stop = m.hookQualityPresses((x, y) => {
        const ray = m.qualityRay(x, y);
        if (ray && backend.current) void backend.current.pick(ray.origin, ray.dir, metric, filter).then(highlight);
      });
    });
    return () => {
      live = false;
      stop?.();
    };
  }, [ready, picking, metric, filter]);

  /** Show `row` as the picked element, highlighted in the view (its own layer, drawn once here: a
   *  drawing added to an empty window may fit that window's camera, so never after a zoom). */
  const highlight = async (row: ElementRow | null) => {
    setPicked(row);
    usePartitionStore.getState().selectElement(row ? row.element : null);
    const tris = row ? await backend.current?.triangles([row.element]) : null;
    (await qualityView()).setQualityHighlight(tris ?? null);
  };

  const zoomTo = async (row: ElementRow) => {
    // Its cell selected, the camera on the element (not on the whole cell: onPickCell frames that).
    useTopoSelection.getState().select([{ owner, kind: "solid", id: row.cell }]);
    await highlight(row);
    const box = await backend.current?.box([row.element]);
    const view = await qualityView();
    if (box) view.frameQualityBox(box[0], box[1]);
  };

  const interfaces = useMemo(() => parseMeshInterfaces(feed?.report as { mesh_interfaces?: unknown } | null), [feed?.report]);

  if (state.kind === "idle") return <div className="px-2 pt-1 text-gray-400" data-testid="meshq-idle">{state.note}</div>;
  if (state.kind === "loading") return <div className="px-2 pt-1 text-gray-400" data-testid="meshq-loading">Measuring the mesh (native wasm, in a worker)…</div>;
  if (state.kind === "error") return <div className="px-2 pt-1 text-red-300" data-testid="meshq-error">Mesh quality: {state.message}</div>;
  const s = state.summary;
  const cellsWorst = [...s.cells].sort((a, b) => (metric === "sj" ? a.minSj - b.minSj : metric === "ar" ? b.maxAr - a.maxAr : b.inverted - a.inverted)).slice(0, 12);

  return (
    <div className="flex flex-col gap-2 px-2 pt-1" data-testid="meshq">
      <div className="text-gray-300">
        {s.elements} elements · {s.nodes} nodes · {s.cells.length} cells meshed
        {s.unmeshedCells.length ? <span className="text-orange-300"> · {s.unmeshedCells.length} without elements</span> : null}
      </div>
      <div className="flex flex-wrap items-center gap-1">
        <select
          className="bg-gray-800 border border-gray-600 rounded px-1"
          value={metric}
          onChange={(e) => {
            const m = e.target.value as Metric;
            setMetric(m);
            setThreshold(DEFAULT_THRESHOLD[m]);
          }}
          data-testid="meshq-metric"
        >
          {(Object.keys(METRIC_LABELS) as Metric[]).map((m) => (
            <option key={m} value={m}>{METRIC_LABELS[m]}</option>
          ))}
        </select>
        <label className="flex items-center gap-1" title={metric === "sj" ? "Elements below this fail" : "Elements above this fail"}>
          {metric === "sj" ? "below" : "above"}
          <input className="bg-gray-800 border border-gray-600 rounded px-1 w-14" type="number" step="0.05" value={threshold} onChange={(e) => setThreshold(Number(e.target.value))} data-testid="meshq-threshold" />
        </label>
        <span className={query?.failing ? "text-orange-300" : "text-gray-400"} data-testid="meshq-failing">{query ? `${query.failing} failing` : ""}</span>
      </div>
      <div className="flex flex-wrap items-center gap-1">
        <button className={`${btn} ${colour ? "bg-cyan-800" : ""}`} onClick={() => setColour((v) => !v)} aria-pressed={colour}>Colour mesh</button>
        <button className={`${btn} ${onlyFailing ? "bg-cyan-800" : ""}`} onClick={() => setOnlyFailing((v) => !v)} aria-pressed={onlyFailing} title="Show the failing elements whole, the rest faint">Failing only</button>
        <button className={`${btn} ${picking ? "bg-cyan-800" : ""}`} onClick={() => setPicking((v) => !v)} aria-pressed={picking} title="Click an element in the view">Pick element</button>
      </div>
      <div className="flex flex-wrap gap-2 text-gray-300" data-testid="meshq-legend">
        {COLOUR_BINS[metric].map((b) => (
          <span key={b.label} className="inline-flex items-center gap-1">
            <span className="inline-block w-2.5 h-2.5 rounded-sm" style={{ background: b.hex }} /> {b.label}
          </span>
        ))}
      </div>
      {picked ? (
        <div className="rounded bg-gray-800 p-1" data-testid="meshq-picked">
          E{picked.element}
          {picked.label !== null ? ` (label ${picked.label})` : ""} · {picked.type} · cell C{picked.cell} · SJ {fmt(picked.sj)} · AR {fmt(picked.ar)}
          {picked.inverted ? <span className="text-red-300"> · inverted</span> : null}
        </div>
      ) : null}
      <div>
        <div className="flex items-center gap-1 text-gray-400">
          Worst
          <select className="bg-gray-800 border border-gray-600 rounded px-1" value={topN} onChange={(e) => setTopN(Number(e.target.value))}>
            {[10, 25, 50, 100].map((n) => (
              <option key={n} value={n}>{n}</option>
            ))}
          </select>
          by {METRIC_LABELS[metric].toLowerCase()}
        </div>
        <table className="w-full [&_td]:px-1 [&_th]:px-1" data-testid="meshq-worst">
          <thead className="text-gray-400 text-left">
            <tr><th>Element</th><th>Cell</th><th>Type</th><th>SJ</th><th>AR</th></tr>
          </thead>
          <tbody>
            {(query?.worst ?? []).map((r) => (
              <tr key={r.element} className={`cursor-pointer hover:bg-gray-700 ${picked?.element === r.element ? "bg-gray-700" : ""}`} onClick={() => void zoomTo(r)} title="Zoom to this element">
                <td>E{r.element}</td>
                <td>C{r.cell}</td>
                <td>{r.type}</td>
                <td className={r.sj <= 0 ? "text-red-300" : ""}>{fmt(r.sj)}</td>
                <td>{fmt(r.ar)}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      <div>
        <div className="text-gray-400">Cells by worst element</div>
        <div className="flex flex-wrap gap-1" data-testid="meshq-cells">
          {cellsWorst.map((c) => (
            <button key={c.cell} className="px-1 rounded bg-gray-700 hover:bg-gray-600" onClick={() => onPickCell(c.cell)} title={`${c.elements} elements, ${c.types.join("/")}`}>
              C{c.cell}: {metric === "sj" ? fmt(c.minSj) : metric === "ar" ? fmt(c.maxAr) : c.inverted}
            </button>
          ))}
        </div>
      </div>
      {s.unmeshedCells.length ? (
        <div data-testid="meshq-unmeshed">
          <div className="text-gray-400">Cells without elements</div>
          <div className="flex flex-wrap gap-1">
            {s.unmeshedCells.map((c) => (
              <button key={c} className="px-1 rounded bg-gray-700 hover:bg-gray-600" onClick={() => onPickCell(c)}>C{c}</button>
            ))}
          </div>
        </div>
      ) : null}
      <div data-testid="meshq-cracks">
        <div className="text-gray-400">Crack check (element faces with no partner where two cells meet)</div>
        {s.cracks.length ? (
          <div className="flex flex-wrap gap-1">
            {s.cracks.map(([face, n]) => (
              <button
                key={face}
                className="px-1 rounded bg-red-900 hover:bg-red-800"
                onClick={() => {
                  useTopoSelection.getState().select([{ owner, kind: "face", id: face }]);
                  usePartitionStore.getState().frameRefs([{ owner, kind: "face", id: face }]);
                }}
              >
                F{face}: {n}
              </button>
            ))}
          </div>
        ) : (
          <div className="text-green-300">None: the mesh is connected across every internal face.</div>
        )}
        {interfaces ? (
          <div className="mt-1" data-testid="meshq-interfaces">
            <div className="text-gray-400">The run's report (mesh_interfaces): {interfaces.filter((i) => (i.freeFaces ?? 0) > 0 || /crack|fail|unmatched/i.test(i.status)).length} of {interfaces.length} flagged</div>
            {interfaces
              .filter((i) => (i.freeFaces ?? 0) > 0 || /crack|fail|unmatched/i.test(i.status))
              .map((i, k) => (
                <button key={k} className="px-1 mr-1 rounded bg-red-900 hover:bg-red-800" onClick={() => i.cells[0] !== undefined && onPickCell(i.cells[0])} title={i.reason}>
                  {i.cells.map((c) => `C${c}`).join("/")}
                  {i.face !== null ? ` F${i.face}` : ""}: {i.status}
                  {i.freeFaces !== null ? ` (${i.freeFaces})` : ""}
                </button>
              ))}
          </div>
        ) : null}
      </div>
    </div>
  );
}

registerMeshQualityInspector(MeshQualityInspector);
