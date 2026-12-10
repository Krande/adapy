// The face-op dialogs (right-click on a face selection in the partition or input pane):
//
//   Make coplanar with...      the selected faces, one marked as the CONTROL (the face right-clicked;
//                              any other can be picked instead); each target's max deviation from the
//                              control plane (mm) and its angle, before it is added.
//   Extend face into cell(s)... a face and the selected cells; "fill gaps", "Mirror (auto)"; the
//                              extended plane previewed as a translucent quad clipped to each cell.
//
// "Add to journal" adds the op (`make_coplanar` / `extend_face`, `utils/partition/feedback.ts`);
// Save sends the journal to the feed (the journal POST), as every other edit.

import React, { useEffect, useMemo, useState } from "react";

import { useFaceOpsStore } from "@/state/partition/faceOpsStore";
import { usePartitionStore } from "@/state/partition/partitionStore";
import { refKey, type TopoRef } from "@/topo/ref";
import { coplanarPreview, extendPreview, facePlane, fanTriangles, mmPerUnit, planeInBox, soupBox } from "@/utils/partition/faceOps";
import { extendFaceFeature, faceName, makeCoplanarFeature, trimFeature, type PaneFace } from "@/utils/partition/feedback";
import { cellPlaneDistances } from "@/utils/partition/partitionEdits";

const btn = "px-2 py-0.5 rounded border border-gray-600 hover:border-gray-400 hover:bg-gray-700 disabled:opacity-40";

/** A selected face as a journal op names it: the pane's index, and the input topology for input faces. */
export function paneFace(ref: TopoRef): PaneFace | null {
  const s = usePartitionStore.getState();
  if (s.inputTopo && ref.owner === s.inputTopo.owner) return { ref, index: s.inputTopo.index, input: s.inputTopo };
  if (s.adjustedTopo && ref.owner === s.adjustedTopo.owner) return { ref, index: s.adjustedTopo.index, input: s.adjustedTopo };
  return s.index && ref.owner === s.index.model.owner ? { ref, index: s.index } : null;
}

const runOf = () => {
  const s = usePartitionStore.getState();
  return s.feed?.runId ?? s.doc?.name ?? "";
};

export default function FaceOpsDialog() {
  const dialog = useFaceOpsStore((s) => s.dialog);
  const close = () => useFaceOpsStore.getState().open(null);
  if (!dialog) return null;
  return (
    <div data-partition-menu="true" className="absolute right-3 top-12 z-40 w-[26rem] max-w-[90%] rounded border border-gray-600 bg-gray-800/95 p-2 text-xs shadow-lg pointer-events-auto" data-testid="face-ops-dialog">
      {dialog.kind === "coplanar" ? (
        <Coplanar faces={dialog.faces} control={dialog.control} onClose={close} />
      ) : dialog.kind === "trim" ? (
        <Trim face={dialog.face} cells={dialog.cells} onClose={close} />
      ) : (
        <Extend face={dialog.face} cells={dialog.cells} onClose={close} />
      )}
    </div>
  );
}

function Coplanar({ faces, control: first, onClose }: { faces: readonly TopoRef[]; control: TopoRef; onClose: () => void }) {
  const [control, setControl] = useState(first);
  const items = faces.map(paneFace).filter((f): f is PaneFace => !!f);
  const c = items.find((f) => refKey(f.ref) === refKey(control)) ?? items[0];
  const plane = c ? facePlane(c.index, Number(c.ref.id)) : null;
  const targets = items.filter((f) => f !== c);
  return (
    <div className="flex flex-col gap-1">
      <div className="font-semibold">Make coplanar (fill + cut)</div>
      {!plane ? <div className="text-amber-300">The control face has no plane.</div> : null}
      <table className="w-full">
        <thead className="text-gray-400">
          <tr>
            <th className="text-left font-normal">control</th>
            <th className="text-left font-normal">face</th>
            <th className="text-right font-normal">max dev (mm)</th>
            <th className="text-right font-normal">angle (°)</th>
          </tr>
        </thead>
        <tbody>
          {items.map((f) => {
            const isC = f === c;
            const pv = !isC && plane ? coplanarPreview(plane, f.index, Number(f.ref.id)) : null;
            return (
              <tr key={refKey(f.ref)} data-testid="coplanar-row">
                <td>
                  <input type="radio" name="coplanar-control" checked={isC} onChange={() => setControl(f.ref)} aria-label={`control ${faceName(f)}`} />
                </td>
                <td className={isC ? "text-cyan-300" : ""}>{faceName(f)}{isC ? " (control)" : ""}</td>
                <td className="text-right">{isC ? "—" : pv ? pv.maxDeviationMm.toFixed(2) : "?"}</td>
                <td className="text-right">{isC ? "—" : pv ? pv.angleDeg.toFixed(2) : "?"}</td>
              </tr>
            );
          })}
        </tbody>
      </table>
      <div className="flex justify-end gap-1 pt-1">
        <button className={btn} onClick={onClose}>Cancel</button>
        <button
          className={btn}
          disabled={!plane || !targets.length}
          data-testid="coplanar-add"
          onClick={() => {
            usePartitionStore.getState().addFeature(makeCoplanarFeature(runOf(), c!, targets));
            onClose();
          }}
        >
          Add to journal
        </button>
      </div>
    </div>
  );
}

/** "Remove cells at plane of face...": the control face's plane (a translucent quad over the
 *  cells), the cells to remove in red, each with its largest distance from the plane. */
function Trim({ face, cells, onClose }: { face: TopoRef; cells: readonly number[]; onClose: () => void }) {
  const index = usePartitionStore((s) => s.index);
  const pf = paneFace(face);
  const plane = pf ? facePlane(pf.index, Number(pf.ref.id)) : null;
  const rows = useMemo(() => (plane && index ? cellPlaneDistances(index, cells, plane.n, plane.d) : []), [plane?.d, plane?.n[0], plane?.n[1], plane?.n[2], index, cells]);
  const mm = index ? mmPerUnit(index.model.units) : 1;
  useEffect(() => {
    if (!plane || !index) return;
    // The plane over the cells' box (a little larger), and the cells' own triangles.
    const box = soupBox(new Float32Array(cells.flatMap((c) => Array.from(index.cell(c)?.positions ?? []))));
    const pad = box ? Math.max(box[3] - box[0], box[4] - box[1], box[5] - box[2]) * 0.15 : 0;
    const quad = box ? fanTriangles([planeInBox(plane, [box[0] - pad, box[1] - pad, box[2] - pad, box[3] + pad, box[4] + pad, box[5] + pad])]) : null;
    const red = new Float32Array(cells.flatMap((c) => Array.from(index.cell(c)?.positions ?? [])));
    const show = (a: Float32Array | null, b: Float32Array | null) => void import("./studioBinding").then((m) => m.setFaceOpsPreview(a, b)).catch(() => undefined);
    show(quad, red);
    return () => show(null, null);
  }, [plane?.d, plane?.n[0], plane?.n[1], plane?.n[2], index, cells]);
  return (
    <div className="flex flex-col gap-1">
      <div className="font-semibold">Remove cells at the plane of {pf ? faceName(pf) : "?"}</div>
      {!plane ? <div className="text-amber-300">The face has no plane.</div> : null}
      <table className="w-full">
        <thead className="text-gray-400">
          <tr>
            <th className="text-left font-normal">cell</th>
            <th className="text-right font-normal">max distance (mm)</th>
            <th className="text-right font-normal">side</th>
          </tr>
        </thead>
        <tbody>
          {rows.map((r) => (
            <tr key={r.cell} data-testid="trim-row">
              <td className="text-red-300">C{r.cell}</td>
              <td className="text-right">{(r.max * mm).toFixed(2)}</td>
              <td className="text-right">{r.side === "+" ? "along normal" : "against normal"}</td>
            </tr>
          ))}
        </tbody>
      </table>
      <div className="text-gray-400">The bodies are cut at the plane on the next run; the cells in red go now (draft).</div>
      <div className="flex justify-end gap-1 pt-1">
        <button className={btn} onClick={onClose}>Cancel</button>
        <button
          className={btn}
          disabled={!plane || !pf || !index || !cells.length}
          data-testid="trim-add"
          onClick={() => {
            usePartitionStore.getState().addFeature(trimFeature(runOf(), pf!, cells, index!));
            const out = usePartitionStore.getState().replay?.outcomes.at(-1);
            usePartitionStore.setState({ editNote: `Trim: ${out?.message ?? out?.status ?? "added"}` });
            onClose();
          }}
        >
          Remove cells
        </button>
      </div>
    </div>
  );
}

function Extend({ face, cells, onClose }: { face: TopoRef; cells: readonly number[]; onClose: () => void }) {
  const [fillGaps, setFillGaps] = useState(false);
  const [mirrorAuto, setMirrorAuto] = useState(false);
  const index = usePartitionStore((s) => s.index);
  const pf = paneFace(face);
  const plane = pf ? facePlane(pf.index, Number(pf.ref.id)) : null;
  const tris = useMemo(() => (plane && index ? extendPreview(plane, index, cells) : null), [plane?.d, plane?.n[0], plane?.n[1], plane?.n[2], index, cells]);
  useEffect(() => {
    // The binding is loaded with the panes (`PaneStage` imports it lazily too).
    const show = (x: Float32Array | null) => void import("./studioBinding").then((m) => m.setFaceOpsPreview(x)).catch(() => undefined);
    show(tris);
    return () => show(null);
  }, [tris]);
  return (
    <div className="flex flex-col gap-1">
      <div className="font-semibold">Extend face into cell{cells.length === 1 ? "" : "s"}</div>
      <div>
        {pf ? faceName(pf) : "?"} into {cells.map((c) => `C${c}`).join(", ")}
      </div>
      {!plane ? <div className="text-amber-300">The face has no plane.</div> : null}
      <label className="flex items-center gap-1">
        <input type="checkbox" checked={fillGaps} onChange={(e) => setFillGaps(e.target.checked)} data-testid="extend-fill" /> fill gaps
      </label>
      <label className="flex items-center gap-1">
        <input type="checkbox" checked={mirrorAuto} onChange={(e) => setMirrorAuto(e.target.checked)} data-testid="extend-mirror" /> Mirror (auto)
      </label>
      <div className="flex justify-end gap-1 pt-1">
        <button className={btn} onClick={onClose}>Cancel</button>
        <button
          className={btn}
          disabled={!plane || !pf || !index || !cells.length}
          data-testid="extend-add"
          onClick={() => {
            usePartitionStore.getState().addFeature(extendFaceFeature(runOf(), pf!, cells, index!, { fillGaps, mirrorAuto }));
            onClose();
          }}
        >
          Add to journal
        </button>
      </div>
    </div>
  );
}
