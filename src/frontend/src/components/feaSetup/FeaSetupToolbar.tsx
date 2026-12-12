// Top toolbar for FEM > FEA Setup mode:
//   - Quick "← Partition" switch back to Partition mode
//   - Unified viewport target layer switch: Mesh | Partitioned | Adjusted
//   - Context-sensitive pick filter: Node | Element | Elem Face (Mesh) or Cell | Face | Edge | Vertex (Geometry)
//   - Glyph visibility toggles (BCs / Loads / Couplings / Mesh edges) + Opacity slider
//   - Save (feed / storage / download), Load JSON, Export .inp, Export ada.FEM JSON

import React, { useRef } from "react";

import { setShellMode } from "@/layout/shellModes";
import { Mode } from "@/layout/modes";
import { feedRunOf, putFeaSetup } from "@/services/partitionFeed";
import { usePartitionStore } from "@/state/partition/partitionStore";
import { useFeaSetupStore } from "@/state/feaSetup/feaSetupStore";
import { buildMeshSurfaceIndex } from "@/utils/feaSetup/resolveTargets";
import { exportFeaSetupToAdaJson, exportFeaSetupToInp } from "@/utils/feaSetup/exportInp";
import {
  FEA_SETUP_SUFFIX,
  GEO_PICK_KINDS,
  MESH_PICK_KINDS,
  serialiseFeaSetupDoc,
  type FeaPickKind,
  type FeaViewLayer,
} from "@/utils/feaSetup/types";

const btn =
  "px-1.5 py-0.5 rounded border border-gray-600 hover:border-gray-400 hover:bg-gray-700 disabled:opacity-40 disabled:hover:bg-transparent";
const on = "bg-cyan-800 border-cyan-500 text-white";

const LAYER_LABELS: Record<FeaViewLayer, string> = {
  mesh: "Mesh",
  partition: "Partitioned",
  adjusted: "Adjusted",
};

const PICK_LABELS: Record<FeaPickKind, string> = {
  node: "Node",
  element: "Element",
  "element-face": "Elem Face",
  solid: "Cell",
  face: "Face",
  edge: "Edge",
  vertex: "Vertex",
};

function downloadText(filename: string, text: string, mime = "text/plain;charset=utf-8"): void {
  const blob = new Blob([text], { type: mime });
  const url = URL.createObjectURL(blob);
  const a = document.createElement("a");
  a.href = url;
  a.download = filename;
  document.body.appendChild(a);
  a.click();
  a.remove();
  window.setTimeout(() => URL.revokeObjectURL(url), 10_000);
}

export default function FeaSetupToolbar() {
  const fileInputRef = useRef<HTMLInputElement>(null);

  const runKey = usePartitionStore((s) => s.key);
  const hasMesh = usePartitionStore((s) => !!s.meshVol || !!s.meshGlb);
  const hasMeshVol = usePartitionStore((s) => !!s.meshVol);
  const hasPartition = usePartitionStore((s) => !!s.index);
  const hasAdjusted = usePartitionStore((s) => !!s.adjustedGlb || !!s.adjustedTopo);

  const layer = useFeaSetupStore((s) => s.layer);
  const pickKind = useFeaSetupStore((s) => s.pickKind);
  const dirty = useFeaSetupStore((s) => s.dirty);
  const note = useFeaSetupStore((s) => s.note);
  const showBcs = useFeaSetupStore((s) => s.showBcs);
  const showLoads = useFeaSetupStore((s) => s.showLoads);
  const showCouplings = useFeaSetupStore((s) => s.showCouplings);
  const showElementEdges = useFeaSetupStore((s) => s.showElementEdges);
  const translucent = useFeaSetupStore((s) => s.translucent);
  const opacity = useFeaSetupStore((s) => s.opacity);
  const canUndo = useFeaSetupStore((s) => s.history.past.length > 0);
  const canRedo = useFeaSetupStore((s) => s.history.future.length > 0);

  const st = useFeaSetupStore.getState();
  const picks: readonly FeaPickKind[] = layer === "mesh" ? MESH_PICK_KINDS : GEO_PICK_KINDS;

  const handleSave = async () => {
    const fea = useFeaSetupStore.getState();
    const ps = usePartitionStore.getState();
    const run = feedRunOf(ps.key);
    try {
      if (run) {
        const payload = JSON.parse(serialiseFeaSetupDoc({ ...fea.doc, runId: run })) as Record<string, unknown>;
        const out = await putFeaSetup(run, payload);
        fea.markSaved(`Saved ${out.path}`);
      } else {
        const text = serialiseFeaSetupDoc(fea.doc);
        downloadText(`${fea.doc.name || "fea"}${FEA_SETUP_SUFFIX}`, text, "application/json");
        fea.markSaved("Downloaded JSON");
      }
    } catch (e) {
      fea.setNote(e instanceof Error ? e.message : String(e));
    }
  };

  const handleExportInp = () => {
    const fea = useFeaSetupStore.getState();
    const ps = usePartitionStore.getState();
    if (!ps.meshVol) {
      fea.setNote("No volume mesh (mesh.vol.bin) loaded for .inp export");
      return;
    }
    try {
      const ctx = { mesh: buildMeshSurfaceIndex(ps.meshVol), partitionTopo: ps.index, adjustedTopo: ps.adjustedTopo };
      const res = exportFeaSetupToInp(fea.doc, ctx);
      const fname = `${fea.doc.name.replace(/[^A-Za-z0-9._-]/g, "_") || "model"}.inp`;
      downloadText(fname, res.text);
      const warn = res.warnings.length ? ` (${res.warnings.length} warning${res.warnings.length === 1 ? "" : "s"})` : "";
      fea.setNote(`Exported ${fname}: ${res.stats.nodes} nodes, ${res.stats.elements} elems, ${res.stats.bcs} BCs, ${res.stats.loads} loads${warn}`);
    } catch (e) {
      fea.setNote(e instanceof Error ? e.message : String(e));
    }
  };

  const handleExportAdaJson = () => {
    const fea = useFeaSetupStore.getState();
    const ps = usePartitionStore.getState();
    try {
      const ctx = {
        mesh: ps.meshVol ? buildMeshSurfaceIndex(ps.meshVol) : null,
        partitionTopo: ps.index,
        adjustedTopo: ps.adjustedTopo,
      };
      const text = exportFeaSetupToAdaJson(fea.doc, ctx);
      const fname = `${fea.doc.name.replace(/[^A-Za-z0-9._-]/g, "_") || "model"}.ada-fem.json`;
      downloadText(fname, text, "application/json");
      fea.setNote(`Exported ${fname}`);
    } catch (e) {
      fea.setNote(e instanceof Error ? e.message : String(e));
    }
  };

  const handleLoadFile = async (file: File | undefined) => {
    if (!file) return;
    try {
      useFeaSetupStore.getState().loadJsonText(await file.text());
    } catch (e) {
      useFeaSetupStore.getState().setNote(e instanceof Error ? e.message : String(e));
    }
  };

  return (
    <div
      className="flex flex-wrap items-center gap-1.5 px-2 py-1 text-[11px] text-white bg-gray-900/95 border-b border-gray-700"
      data-testid="fea-setup-toolbar"
    >
      <button
        type="button"
        className={`${btn} border-blue-500/70 text-blue-200`}
        onClick={() => setShellMode(Mode.FemPartition)}
        title="Return to FEM > Partition mode"
        data-testid="fea-back-partition"
      >
        ← Partition
      </button>

      <span className="h-4 w-px bg-gray-700" />

      {/* Target layer switcher */}
      <span className="flex items-center gap-0.5" role="group" aria-label="Target layer">
        <span className="text-gray-400 mr-0.5">Target:</span>
        {(["mesh", "partition", "adjusted"] as FeaViewLayer[]).map((l) => {
          const disabled = (l === "mesh" && !hasMesh) || (l === "partition" && !hasPartition) || (l === "adjusted" && !hasAdjusted);
          return (
            <button
              key={l}
              type="button"
              className={`${btn} ${layer === l ? on : ""}`}
              disabled={disabled}
              aria-pressed={layer === l}
              onClick={() => st.setLayer(l)}
              data-testid={`fea-layer-${l}`}
            >
              {LAYER_LABELS[l]}
            </button>
          );
        })}
      </span>

      <span className="h-4 w-px bg-gray-700" />

      {/* Pick filter */}
      <span className="flex items-center gap-0.5" role="group" aria-label="Pick filter">
        <span className="text-gray-400 mr-0.5">Pick:</span>
        {picks.map((k) => (
          <button
            key={k}
            type="button"
            className={`${btn} ${pickKind === k ? on : ""}`}
            aria-pressed={pickKind === k}
            disabled={layer === "mesh" && !hasMeshVol}
            onClick={() => st.setPickKind(k)}
            title={`Pick ${PICK_LABELS[k].toLowerCase()} (Tab cycles, Shift+drag box selects)`}
            data-testid={`fea-pick-${k}`}
          >
            {PICK_LABELS[k]}
          </button>
        ))}
        <button
          type="button"
          className={btn}
          onClick={() => st.clearSelection()}
          title="Clear current pick selection (Esc)"
        >
          Clear
        </button>
      </span>

      <span className="h-4 w-px bg-gray-700" />

      {/* Glyphs & display */}
      <span className="flex items-center gap-0.5" role="group" aria-label="Overlays">
        <button type="button" className={`${btn} ${showBcs ? on : ""}`} aria-pressed={showBcs} onClick={() => st.setDisplay({ showBcs: !showBcs })} title="Show boundary condition glyphs">
          BCs
        </button>
        <button type="button" className={`${btn} ${showLoads ? on : ""}`} aria-pressed={showLoads} onClick={() => st.setDisplay({ showLoads: !showLoads })} title="Show active load case arrows">
          Loads
        </button>
        <button type="button" className={`${btn} ${showCouplings ? on : ""}`} aria-pressed={showCouplings} onClick={() => st.setDisplay({ showCouplings: !showCouplings })} title="Show coupling / MPC glyphs">
          Couplings
        </button>
        {layer === "mesh" ? (
          <button type="button" className={`${btn} ${showElementEdges ? on : ""}`} aria-pressed={showElementEdges} onClick={() => st.setDisplay({ showElementEdges: !showElementEdges })} title="Show mesh element edges">
            Edges
          </button>
        ) : null}
      </span>

      {/* Opacity */}
      <span className="flex items-center gap-1">
        <button
          type="button"
          className={`${btn} ${translucent ? on : ""}`}
          aria-pressed={translucent}
          onClick={() => st.setDisplay({ translucent: !translucent })}
          title="Toggle translucent geometry to inspect internal nodes and faces"
        >
          Opacity
        </button>
        <input
          type="range"
          min={0.05}
          max={1}
          step={0.05}
          value={opacity}
          onChange={(e) => {
            const v = Number(e.target.value);
            st.setDisplay({ translucent: v < 0.995, opacity: v });
          }}
          className="w-14 accent-cyan-400 cursor-pointer"
          aria-label="FEA viewport opacity"
        />
      </span>

      <span className="h-4 w-px bg-gray-700" />

      {/* Undo / Redo */}
      <button type="button" className={btn} disabled={!canUndo} onClick={() => st.undo()} title="Undo FEA edit (Ctrl+Z)">
        Undo
      </button>
      <button type="button" className={btn} disabled={!canRedo} onClick={() => st.redo()} title="Redo FEA edit (Ctrl+Y)">
        Redo
      </button>

      <span className="h-4 w-px bg-gray-700" />

      {/* Save / Load / Export */}
      <button
        type="button"
        className={`${btn} border-emerald-600/80 text-emerald-200`}
        disabled={!runKey && !dirty}
        onClick={() => void handleSave()}
        title={feedRunOf(runKey) ? "Save fea_setup.json beside this partition run" : "Download fea-setup JSON"}
        data-testid="fea-save"
      >
        Save{dirty ? " •" : ""}
      </button>
      <button
        type="button"
        className={btn}
        onClick={() => fileInputRef.current?.click()}
        title="Load a saved .fea-setup.json file"
      >
        Load…
      </button>
      <input
        ref={fileInputRef}
        type="file"
        accept=".json"
        className="hidden"
        onChange={(e) => {
          void handleLoadFile(e.target.files?.[0]);
          e.target.value = "";
        }}
      />
      <button
        type="button"
        className={`${btn} border-amber-500/80 text-amber-200`}
        disabled={!hasMeshVol}
        onClick={handleExportInp}
        title="Export ready-to-run Abaqus / CalculiX .inp file with resolved sets, BCs, loads, and couplings"
        data-testid="fea-export-inp"
      >
        Export .inp
      </button>
      <button
        type="button"
        className={btn}
        onClick={handleExportAdaJson}
        title="Export resolved ada.FEM model setup JSON"
        data-testid="fea-export-json"
      >
        Export JSON
      </button>

      {note ? (
        <span className="ml-auto text-cyan-200 truncate max-w-[20rem]" title={note} data-testid="fea-toolbar-note">
          {note}
        </span>
      ) : null}
    </div>
  );
}
