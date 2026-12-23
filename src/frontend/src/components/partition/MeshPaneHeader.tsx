// The "Hex mesh" pane's header: where the mesh comes from (mesh.vol.bin, else mesh.glb), the element
// counts per type, how many cells have no elements, the switches for the element edges and the
// unmeshed ghost, and an optional colouring by element quality (the mesh-quality worker running the
// native adacpp_meshq module, as the Mesh quality tab does).

import React, { useEffect, useRef, useState } from "react";
import { usePartitionStore } from "@/state/partition/partitionStore";
import { formatTypeCounts, meshedCells, meshTypeCounts, partitionIdMap } from "@/utils/partition/meshPane";
import { COLOUR_BINS, METRIC_LABELS, type Metric } from "@/utils/partition/meshQuality";
import CreateMesh from "./CreateMesh";
import { createMeshQualityBackend, policyBlocks, qualityView, runFile, useMeshRunId, type MeshQualityBackend } from "./meshQualityClient";
import { internalFaceSoup, MESH_VOL_FILE } from "./MeshQualityInspector";

type Colour = "cells" | Exclude<Metric, "inverted">;

export default function MeshPaneHeader() {
  const vol = usePartitionStore((s) => s.meshVol);
  const volError = usePartitionStore((s) => s.meshVolError);
  const glb = usePartitionStore((s) => s.meshGlb);
  const index = usePartitionStore((s) => s.index);
  const show = usePartitionStore((s) => s.show);
  const setShow = usePartitionStore((s) => s.setShow);
  const [colour, setColour] = useState<Colour>("cells");
  const quality = useQualityColour(vol ? colour : "cells");

  if (!vol) {
    const why = volError ? `mesh.vol.bin does not read (${volError})` : glb ? "surface only (mesh.glb): no elements" : "no mesh in this run";
    return (
      <>
        <span className="text-amber-300" data-testid="mesh-source" title={volError ?? undefined}>{why}</span>
        {!volError && !glb ? <CreateMesh /> : null}
      </>
    );
  }
  const meshed = meshedCells(vol);
  const unmeshed = index ? index.model.cells.filter((c) => !meshed.has(c.id)).length : 0;
  const btn = "px-1 rounded hover:bg-gray-700";
  const on = "bg-cyan-800";
  return (
    <>
      <span data-testid="mesh-counts" title={`${vol.elementCount.toLocaleString("en-US")} elements in ${meshed.size} cells, from mesh.vol.bin`}>
        {formatTypeCounts(meshTypeCounts(vol))}
      </span>
      {unmeshed ? <span className="text-amber-300" data-testid="mesh-unmeshed">{unmeshed} unmeshed</span> : null}
      <button className={`${btn} ${show.meshEdges ? on : ""}`} aria-pressed={show.meshEdges} onClick={() => setShow({ meshEdges: !show.meshEdges })} data-testid="mesh-edges-toggle" title="Element edges">
        edges
      </button>
      {unmeshed ? (
        <button className={`${btn} ${show.unmeshed ? on : ""}`} aria-pressed={show.unmeshed} onClick={() => setShow({ unmeshed: !show.unmeshed })} data-testid="mesh-ghost-toggle" title="The cells without elements, as a faint ghost">
          ghost
        </button>
      ) : null}
      <select className="bg-gray-800 rounded px-0.5" value={colour} onChange={(e) => setColour(e.target.value as Colour)} data-testid="mesh-colour" title="Colour the elements">
        <option value="cells">colour: cells</option>
        <option value="sj">{METRIC_LABELS.sj}</option>
        <option value="ar">{METRIC_LABELS.ar}</option>
      </select>
      {quality.note ? <span className="text-gray-400" data-testid="mesh-colour-note">{quality.note}</span> : null}
      {colour !== "cells" && quality.ready ? (
        <span className="flex items-center gap-0.5" data-testid="mesh-colour-legend">
          {COLOUR_BINS[colour].map((b) => (
            <span key={b.label} className="inline-block w-2.5 h-2.5 rounded-sm" style={{ background: b.hex }} title={b.label} />
          ))}
        </span>
      ) : null}
    </>
  );
}

/** Colour the mesh pane by `colour` while it is not "cells"; the overlay is cleared otherwise. */
function useQualityColour(colour: Colour): { ready: boolean; note: string | null } {
  const runId = useMeshRunId();
  const index = usePartitionStore((s) => s.index);
  const backend = useRef<{ runId: string; b: MeshQualityBackend } | null>(null);
  const [state, setState] = useState<{ ready: boolean; note: string | null }>({ ready: false, note: null });

  useEffect(() => {
    if (colour === "cells" || !runId) {
      setState({ ready: false, note: null });
      return;
    }
    const blocked = policyBlocks();
    if (blocked) {
      setState({ ready: false, note: blocked });
      return;
    }
    let live = true;
    void (async () => {
      try {
        if (backend.current?.runId !== runId) {
          backend.current?.b.dispose();
          backend.current = null;
          setState({ ready: false, note: "measuring..." });
          const bytes = await runFile(runId, MESH_VOL_FILE);
          if (!live) return;
          if (!bytes) return setState({ ready: false, note: `no ${MESH_VOL_FILE}` });
          const b = createMeshQualityBackend();
          await b.load(bytes, { cells: index?.model.cells.map((c) => c.id), internal: index ? internalFaceSoup(index) : undefined, tol: index ? index.tol * 10 : 1e-6, cellMap: index ? partitionIdMap(index) : null });
          if (!live) return b.dispose();
          backend.current = { runId, b };
        }
        const draw = await backend.current.b.draw(colour, null);
        if (!live) return;
        const bins = COLOUR_BINS[colour];
        // Over the opaque elements (not faded), writing no depth: the element edges stay on top.
        (await qualityView()).setQualityOverlay(draw.bins.map((tris, i) => ({ tris, color: bins[i].color, depthWrite: false })), false);
        setState({ ready: true, note: null });
      } catch (e) {
        if (live) setState({ ready: false, note: e instanceof Error ? e.message : String(e) });
      }
    })();
    return () => {
      live = false;
      void qualityView().then((m) => m.setQualityOverlay(null));
    };
  }, [colour, runId, index]);

  useEffect(
    () => () => {
      backend.current?.b.dispose();
      backend.current = null;
    },
    [],
  );
  return state;
}
