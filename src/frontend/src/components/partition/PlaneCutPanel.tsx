// "Partition cell: plane" (Abaqus' Partition Cell: Define Cutting Plane), over the partition panes.
// Methods: Point & normal (default), 3 points, Normal to edge. The prompt line says what the next
// click in the partition pane gives (a vertex / a point on an edge / on a face, a straight edge or a
// face for the normal, an edge); every point and the normal can be typed too. The plane is previewed
// live as the section of the chosen cells (translucent) with its cut lines. Apply adds ONE journal
// feature (`partition_cells_by_plane`): planar cells split at once as a draft (and are checked
// again), curved ones are split by the partition engine on its next run. Ctrl+Z undoes it.

import React, { useEffect, useMemo } from "react";

import { usePartitionStore } from "@/state/partition/partitionStore";
import { nextSlot, promptFor, usePlaneCutStore, type PlaneCutSlot } from "@/state/partition/planeCutStore";
import type { Vec3 } from "@/topo/ref";
import { fanTriangles, planeInBox } from "@/utils/partition/faceOps";
import { planeCutFeature, planeCutPreview, resolvePlane, type CutPreview, type PlaneMethod } from "@/utils/partition/planeSplit";

const btn = "px-2 py-0.5 rounded border border-gray-600 hover:border-gray-400 hover:bg-gray-700 disabled:opacity-40";
const on = "bg-cyan-800 border-cyan-400";
const METHOD_LABELS: Record<PlaneMethod, string> = { point_normal: "Point & normal", three_points: "3 points", normal_to_edge: "Normal to edge" };
const binding = () => import("./studioBinding");

function VecInput({ label, value, slot, onChange, testId }: { label: string; value: Vec3 | null; slot: PlaneCutSlot; onChange: (v: Vec3 | null) => void; testId: string }) {
  const picking = usePlaneCutStore((s) => s.picking);
  const set = (k: number, text: string) => {
    const x = Number(text);
    if (text.trim() === "" || !Number.isFinite(x)) return;
    const v: [number, number, number] = value ? [value[0], value[1], value[2]] : [0, 0, 0];
    v[k] = x;
    onChange(v);
  };
  return (
    <div className="flex items-center gap-1" data-testid={testId}>
      <span className="w-14 shrink-0 text-gray-300">{label}</span>
      {[0, 1, 2].map((k) => (
        <input
          key={`${k}:${value ? value[k] : ""}`}
          className="w-[5.5rem] min-w-0 bg-gray-900 border border-gray-600 rounded px-1"
          defaultValue={value ? String(+value[k].toPrecision(7)) : ""}
          placeholder={"xyz"[k]}
          aria-label={`${label} ${"xyz"[k]}`}
          onBlur={(e) => set(k, e.target.value)}
          onKeyDown={(e) => e.key === "Enter" && set(k, (e.target as HTMLInputElement).value)}
        />
      ))}
      <button className={`${btn} ${picking === slot ? on : ""}`} onClick={() => usePlaneCutStore.getState().setPicking(picking === slot ? null : slot)} title="Pick it in the partition pane" data-testid={`${testId}-pick`}>
        Pick
      </button>
    </div>
  );
}

export default function PlaneCutPanel() {
  const st = usePlaneCutStore();
  const index = usePartitionStore((s) => s.index);
  const plane = useMemo(() => (index && st.open ? resolvePlane(index, st) : null), [index, st.open, st.method, st.point, st.normal, st.points, st.edge]);
  const preview: CutPreview | null = useMemo(() => (index && plane && typeof plane !== "string" && st.cells.length ? planeCutPreview(index, st.cells, plane) : null), [index, plane, st.cells]);

  // The live preview: the section of the cells; with no cell yet, the plane across the model.
  useEffect(() => {
    if (!st.open) return;
    let p: { cap: Float32Array; lines: Float32Array } | null = null;
    if (preview) p = preview;
    else if (index && plane && typeof plane !== "string") p = { cap: fanTriangles([planeInBox({ n: plane.normal, d: plane.normal[0] * plane.point[0] + plane.normal[1] * plane.point[1] + plane.normal[2] * plane.point[2] }, index.bounds)]), lines: new Float32Array(0) };
    if (index && plane && typeof plane !== "string") {
      // A small arrow along the normal, at the plane's point.
      const b = index.bounds;
      const len = Math.hypot(b[3] - b[0], b[4] - b[1], b[5] - b[2]) * 0.04;
      const [o, n] = [plane.point, plane.normal];
      const tip = [o[0] + n[0] * len, o[1] + n[1] * len, o[2] + n[2] * len];
      const side = Math.abs(n[2]) < 0.9 ? [0, 0, 1] : [1, 0, 0];
      const barb = (s: number) => [tip[0] - n[0] * len * 0.3 + side[0] * s * len * 0.15, tip[1] - n[1] * len * 0.3 + side[1] * s * len * 0.15, tip[2] - n[2] * len * 0.3 + side[2] * s * len * 0.15];
      const arrow = [...o, ...tip, ...tip, ...barb(1), ...tip, ...barb(-1)];
      const base = p ?? { cap: new Float32Array(0), lines: new Float32Array(0) };
      p = { cap: base.cap, lines: new Float32Array([...base.lines, ...arrow]) };
    }
    void binding().then((m) => m.setPlaneCutPreview(p)).catch(() => undefined);
  }, [st.open, preview, plane, index]);
  useEffect(() => () => void binding().then((m) => m.setPlaneCutPreview(null)).catch(() => undefined), []);
  useEffect(() => {
    if (!st.open) void binding().then((m) => m.setPlaneCutPreview(null)).catch(() => undefined);
  }, [st.open]);
  // Escape: stop picking, then close.
  useEffect(() => {
    if (!st.open) return;
    const key = (e: KeyboardEvent) => {
      if (e.key !== "Escape") return;
      const s = usePlaneCutStore.getState();
      if (s.picking) s.setPicking(null);
      else s.close();
    };
    window.addEventListener("keydown", key);
    return () => window.removeEventListener("keydown", key);
  }, [st.open]);

  if (!st.open) return null;
  const step = st.picking ?? nextSlot(st);
  const prompt = step ? promptFor(step, st.normalFrom) : "Ready: Apply partitions the cells";
  const split = preview?.cells.filter((c) => c.status === "split").length ?? 0;
  const later = preview?.cells.filter((c) => c.status === "curved" || c.status === "complex") ?? [];
  const missed = preview?.cells.filter((c) => c.status === "miss") ?? [];
  const canApply = !!index && !!plane && typeof plane !== "string" && st.cells.length > 0 && (split > 0 || later.length > 0);
  const setPoint = (k: number) => (v: Vec3 | null) => {
    const points = [...st.points] as [Vec3 | null, Vec3 | null, Vec3 | null];
    points[k] = v;
    st.put({ points });
  };
  const apply = () => {
    if (!canApply || typeof plane === "string" || !plane) return;
    const ps = usePartitionStore.getState();
    const run = ps.feed?.runId ?? ps.doc?.name ?? "";
    const f = planeCutFeature(run, index!, st.cells, {
      method: st.method,
      plane,
      ...(st.method === "three_points" ? { points: st.points.filter((p): p is Vec3 => !!p) } : {}),
      ...(st.method === "normal_to_edge" && st.edge ? { edge: st.edge } : {}),
    });
    ps.addFeature(f);
    const out = usePartitionStore.getState().replay?.outcomes.at(-1);
    usePartitionStore.setState({ editNote: out ? `Partition by plane: ${out.message ?? out.status}` : "Partition by plane added" });
    st.close();
  };

  return (
    <div data-partition-menu="true" className="absolute right-3 top-12 z-40 w-[27rem] max-w-[92%] rounded border border-gray-600 bg-gray-800/95 p-2 text-xs shadow-lg pointer-events-auto flex flex-col gap-1.5" data-testid="plane-cut-panel">
      <div className="flex items-center justify-between">
        <span className="font-semibold">Partition cell: plane</span>
        <button className="px-1 text-gray-400 hover:text-white" onClick={() => st.close()} aria-label="Close">
          ✕
        </button>
      </div>
      <div className="rounded bg-gray-900/80 border border-cyan-700 px-1.5 py-1 text-cyan-100" data-testid="plane-cut-prompt">
        {prompt}
      </div>
      <div className="flex items-center gap-1" data-testid="plane-cut-cells">
        <span className="w-14 shrink-0 text-gray-300">Cells</span>
        <span className="flex-1 truncate" title={st.cells.map((c) => `C${c}`).join(", ")}>
          {st.cells.length ? `${st.cells.slice(0, 8).map((c) => `C${c}`).join(", ")}${st.cells.length > 8 ? ` … (${st.cells.length})` : ""}` : "none"}
        </span>
        <button className={`${btn} ${st.picking === "cells" ? on : ""}`} onClick={() => st.setPicking(st.picking === "cells" ? null : "cells")} title="Click cells in the partition pane to add or remove them" data-testid="plane-cut-cells-pick">
          Pick
        </button>
      </div>
      <div className="flex gap-0.5" role="tablist">
        {(Object.keys(METHOD_LABELS) as PlaneMethod[]).map((m) => (
          <button key={m} role="tab" aria-selected={st.method === m} className={`${btn} ${st.method === m ? on : ""}`} onClick={() => st.put({ method: m })} data-testid={`plane-method-${m}`}>
            {METHOD_LABELS[m]}
          </button>
        ))}
      </div>
      {st.method === "point_normal" ? (
        <>
          <VecInput label="Point" value={st.point} slot="point" onChange={(point) => st.put({ point })} testId="plane-point" />
          <VecInput label="Normal" value={st.normal} slot="normal" onChange={(normal) => st.put({ normal })} testId="plane-normal" />
          <div className="flex items-center gap-0.5 pl-[3.75rem]">
            {(["X", "Y", "Z"] as const).map((a, k) => (
              <button key={a} className={btn} onClick={() => st.put({ normal: [k === 0 ? 1 : 0, k === 1 ? 1 : 0, k === 2 ? 1 : 0] })} title={`Normal along ${a}`}>
                {a}
              </button>
            ))}
            <button className={btn} disabled={!st.normal} onClick={() => st.normal && st.put({ normal: [-st.normal[0] || 0, -st.normal[1] || 0, -st.normal[2] || 0] })} title="Flip the normal (which side keeps the cell's id)">
              Flip
            </button>
            <span className="ml-auto text-gray-400">pick from</span>
            {(["edge", "face"] as const).map((k) => (
              <button key={k} className={`${btn} ${st.normalFrom === k ? on : ""}`} onClick={() => st.setNormalFrom(k)} title={k === "edge" ? "The normal is a straight edge's direction (edge mode)" : "The normal is a face's (face mode)"} data-testid={`plane-normal-from-${k}`}>
                {k}
              </button>
            ))}
          </div>
        </>
      ) : null}
      {st.method === "three_points" ? [0, 1, 2].map((k) => <VecInput key={k} label={`Point ${k + 1}`} value={st.points[k]} slot={`p${k + 1}` as PlaneCutSlot} onChange={setPoint(k)} testId={`plane-p${k + 1}`} />) : null}
      {st.method === "normal_to_edge" ? (
        <div className="flex items-center gap-1" data-testid="plane-edge">
          <span className="w-14 shrink-0 text-gray-300">Edge</span>
          <span className="w-12">{st.edge ? `E${st.edge.id}` : "—"}</span>
          <span className="text-gray-400">at</span>
          <input
            key={st.edge ? `${st.edge.id}:${st.edge.param}` : "none"}
            className="w-16 bg-gray-900 border border-gray-600 rounded px-1"
            disabled={!st.edge}
            defaultValue={st.edge ? String(+(st.edge.param * 100).toFixed(2)) : ""}
            aria-label="Position along the edge, %"
            onBlur={(e) => st.edge && Number.isFinite(Number(e.target.value)) && st.put({ edge: { id: st.edge.id, param: Math.min(1, Math.max(0, Number(e.target.value) / 100)) } })}
            onKeyDown={(e) => e.key === "Enter" && (e.target as HTMLInputElement).blur()}
          />
          <span className="text-gray-400">% of its length</span>
          <button className={`${btn} ml-auto ${st.picking === "edge" ? on : ""}`} onClick={() => st.setPicking(st.picking === "edge" ? null : "edge")} data-testid="plane-edge-pick">
            Pick
          </button>
        </div>
      ) : null}
      <div className="text-gray-300" data-testid="plane-cut-status">
        {typeof plane === "string" ? (
          <span className="text-gray-400">{plane}</span>
        ) : plane ? (
          <>
            <span>
              Plane through ({plane.point.map((v) => +v.toPrecision(5)).join(", ")}), normal ({plane.normal.map((v) => +v.toFixed(4)).join(", ")})
            </span>
            {preview ? (
              <div>
                {split} cell{split === 1 ? "" : "s"} split now (draft)
                {later.length ? `; ${later.map((c) => `C${c.cell}`).join(", ")}: the section does not close, split on the next run` : ""}
                {missed.length ? `; the plane misses ${missed.map((c) => `C${c.cell}`).join(", ")}` : ""}
              </div>
            ) : null}
          </>
        ) : null}
      </div>
      <div className="flex justify-end gap-1 pt-0.5">
        <button className={btn} onClick={() => st.close()}>
          Cancel
        </button>
        <button className={btn} disabled={!canApply} onClick={apply} data-testid="plane-cut-apply" title="Add to the journal (Ctrl+Z undoes it)">
          Apply
        </button>
      </div>
    </div>
  );
}
