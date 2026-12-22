// Where the partition panes are shown: IN the Studio view's area, over it, so the mode has no
// fourth view. On WebGPU the stage is opaque and holds the three windows (the Studio scene behind is
// not drawn into: the mode's scene scope keeps it empty), with splitters between them; on the WebGL
// fallback the Studio view itself shows the panes and the stage lets the pointer through to it.
// The toolbar runs along its top and the legend along its bottom. It goes when the mode does, and
// the Studio view is as it was.

import React, { useEffect, useRef, useState } from "react";
import { createPortal } from "react-dom";

import { TRACE_COLORS } from "@/utils/partition/cellColours";
import { traceModeOf } from "@/utils/partition/traceView";

/** The trace modes' legend: picked, touched, the rest. */
function TraceLegend() {
  const items: [string, string][] = [[TRACE_COLORS.picked, "picked"], [TRACE_COLORS.touched, "touched"], [TRACE_COLORS.rest, "not touched"]];
  return (
    <span className="flex gap-3 text-xs">
      {items.map(([c, l]) => (
        <span key={l} className="flex items-center gap-1">
          <span className="inline-block w-2.5 h-2.5 rounded-sm" style={{ background: c }} />
          {l}
        </span>
      ))}
    </span>
  );
}

import { usePerfStore } from "@/state/perfStore";
import { usePartitionStore } from "@/state/partition/partitionStore";
import { useFaceOpsStore } from "@/state/partition/faceOpsStore";
import type { TopoRef } from "@/topo/ref";
import { useTopoSelection } from "@/topo/selectionStore";
import { ignoreAction } from "@/utils/partition/excludes";
import { faceOpTargets } from "@/utils/partition/faceOps";

import SpaceMouseConnectChip from "@/components/viewer/SpaceMouseConnectChip";

import FaceOpsDialog from "./FaceOpsDialog";
import PlaneCutPanel from "./PlaneCutPanel";
import { mergePreview, mergeSelectedCells, planeCutTargets } from "./partitionEditActions";
import { CHECK_COLORS, CHECK_LABELS } from "@/utils/partition/cellClassify";
import { usePlaneCutStore } from "@/state/partition/planeCutStore";

import { toggleIgnoreSelected, useIgnoreTargets } from "./ignoreActions";
import { removalRefusal, removalTargets, removeFaces } from "./partitionEditActions";

import SelectionOpening from "./SelectionOpening";
import PartitionPanes, { viewerDrawsWebGpu } from "./PartitionPanes";
import PartitionToolbar from "./PartitionToolbar";
import { CheckLegend, TechniqueLegend } from "./PartitionTabs";

/** The element the Studio view fills (its canvas's container), whichever viewport is up. */
export function studioViewArea(doc: Document = document): HTMLElement | null {
  const native = doc.querySelector<HTMLElement>('[data-native-viewport-host="true"]');
  return (native ?? doc.getElementById("canvasParent"))?.parentElement ?? null;
}

export default function PaneStage({ editable }: { editable: boolean }) {
  const backend = usePerfStore((s) => s.renderBackend);
  const colourBy = usePartitionStore((s) => s.colourBy);
  const [host, setHost] = useState<HTMLElement | null>(null);
  const [menu, setMenu] = useState<{ x: number; y: number; face?: TopoRef | null; cell?: number | null } | null>(null);

  // Right-click in the panes: what is under the pointer is selected (unless it is already), then a
  // menu to Ignore / Un-ignore the selected bodies -- a picked cell names its body. Never the
  // camera's: the view does not orbit or pan on it, and the Scene's own menu does not open.
  useEffect(() => {
    if (!host?.parentElement) return;
    const area = host.parentElement;
    // Where the right button went down: a right DRAG (a pan, on Windows followed by a contextmenu on
    // release) opens no menu.
    let down: { x: number; y: number } | null = null;
    const press = (e: PointerEvent) => {
      if (e.button === 2) down = { x: e.clientX, y: e.clientY };
    };
    const open = (e: MouseEvent) => {
      if ((e.target as HTMLElement | null)?.closest?.("[data-partition-menu]")) return;
      e.preventDefault();
      e.stopPropagation();
      const dragged = down && Math.hypot(e.clientX - down.x, e.clientY - down.y) > 5;
      down = null;
      if (dragged) return;
      const r = area.getBoundingClientRect();
      const at = { x: e.clientX - r.left, y: e.clientY - r.top };
      void import("./studioBinding")
        .then(async (m) => {
          // The face under the pointer (selected if it was not): the control of a face op.
          const cell = m.cellUnderPointer(e.target as Element | null, e.clientX, e.clientY);
          const face = m.faceUnderPointer(e.target as Element | null, e.clientX, e.clientY);
          await m.selectUnderPointer(e.target as Element | null, e.clientX, e.clientY);
          return { face, cell };
        })
        .catch(() => ({ face: null, cell: null }))
        .then(({ face, cell }) => setMenu({ ...at, face, cell }));
    };
    const close = (e: PointerEvent) => {
      if (!(e.target as HTMLElement | null)?.closest?.("[data-partition-menu]")) setMenu(null);
    };
    const escape = (e: KeyboardEvent) => e.key === "Escape" && setMenu(null);
    area.addEventListener("pointerdown", press, { capture: true });
    area.addEventListener("contextmenu", open, { capture: true });
    window.addEventListener("pointerdown", close, { capture: true });
    window.addEventListener("keydown", escape);
    return () => {
      area.removeEventListener("pointerdown", press, { capture: true });
      area.removeEventListener("contextmenu", open, { capture: true });
      window.removeEventListener("pointerdown", close, { capture: true });
      window.removeEventListener("keydown", escape);
    };
  }, [host]);

  // The Studio view mounts on its own schedule (and remounts on a backend switch): follow it.
  useEffect(() => {
    let stage: HTMLDivElement | null = null;
    let timer: number | null = null;
    let observer: MutationObserver | null = null;
    const stopWatching = () => {
      if (timer !== null) {
        window.clearInterval(timer);
        timer = null;
      }
      if (observer) {
        observer.disconnect();
        observer = null;
      }
    };
    const place = (): boolean => {
      const area = studioViewArea();
      if (!area) return false;
      if (stage?.parentElement === area) {
        stopWatching();
        return true;
      }
      stage?.remove();
      stage = document.createElement("div");
      stage.dataset.partitionStage = "true";
      Object.assign(stage.style, { position: "absolute", inset: "0", zIndex: "15", pointerEvents: "none" });
      if (getComputedStyle(area).position === "static") area.style.position = "relative";
      area.appendChild(stage);
      setHost(stage);
      stopWatching();
      return true;
    };
    if (!place()) {
      if (typeof MutationObserver !== "undefined" && document.body) {
        observer = new MutationObserver(() => {
          place();
        });
        observer.observe(document.body, { childList: true, subtree: true });
      } else {
        timer = window.setInterval(place, 500);
      }
    }
    return () => {
      stopWatching();
      stage?.remove();
      setHost(null);
    };
  }, [backend]);

  // On the WebGL fallback the Studio view itself shows the panes: its canvas is fitted between the
  // toolbar and the legend, so neither covers the model or the view's own corner widgets.
  const top = useRef<HTMLDivElement>(null);
  const bottom = useRef<HTMLDivElement>(null);
  const fallback = !viewerDrawsWebGpu(backend);
  useEffect(() => {
    const canvas = document.getElementById("canvasParent");
    if (!host || !fallback || !canvas || !top.current || !bottom.current) return;
    const fit = () => {
      const t = top.current?.offsetHeight ?? 0;
      const b = bottom.current?.offsetHeight ?? 0;
      Object.assign(canvas.style, { top: `${t}px`, height: `calc(100% - ${t + b}px)` });
    };
    fit();
    const ro = typeof ResizeObserver === "undefined" ? null : new ResizeObserver(fit);
    ro?.observe(top.current);
    ro?.observe(bottom.current);
    return () => {
      ro?.disconnect();
      Object.assign(canvas.style, { top: "", height: "" });
    };
  }, [host, fallback]);

  if (!host) return null;
  return createPortal(
    <div className="relative flex flex-col h-full min-h-0 text-white">
      <div ref={top} className="pointer-events-auto shrink-0">
        <PartitionToolbar editable={editable} />
      </div>
      <div className="relative flex-1 min-h-0">
        <PartitionPanes />
        <SelectionOpening />
      </div>
      <div ref={bottom} className="pointer-events-auto shrink-0 px-2 py-0.5 bg-gray-900/90 border-t border-gray-700" data-testid="partition-legend">
        {colourBy === "check" ? <CheckLegend /> : traceModeOf(colourBy) ? <TraceLegend /> : <TechniqueLegend />}
      </div>
      {menu ? <IgnoreMenu x={menu.x} y={menu.y} face={menu.face ?? null} cell={menu.cell ?? null} onClose={() => setMenu(null)} /> : null}
      <FaceOpsDialog />
      <PlaneCutPanel />
      <EditNoteToast />
      {/* The main viewer's 3D-mouse chip (same device connection): the stage covers the one under it. */}
      <SpaceMouseConnectChip />
    </div>,
    host,
  );
}

/** What the last edit or check did ("C143 cut into C143 + C152", "Checked 153 cells: ..."), over
 *  the panes for a few seconds: the toolbar's note may be folded away in a narrow window. */
function EditNoteToast() {
  const note = usePartitionStore((s) => s.editNote);
  const [shown, setShown] = useState<string | null>(null);
  useEffect(() => {
    if (!note) return;
    setShown(note);
    const t = window.setTimeout(() => setShown(null), 6000);
    return () => window.clearTimeout(t);
  }, [note]);
  if (!shown) return null;
  return (
    <div className="absolute bottom-10 left-1/2 z-40 -translate-x-1/2 max-w-[80%] rounded border border-amber-500 bg-gray-900/95 px-3 py-1.5 text-xs text-amber-100 shadow-lg pointer-events-none" role="status" data-testid="edit-toast">
      {shown}
    </div>
  );
}

/** The right-click menu: Ignore / Un-ignore the selected bodies (greyed, with why, when it cannot),
 *  and the "Select ignored" switch. */
export function IgnoreMenu({ x, y, face = null, cell = null, onClose }: { x: number; y: number; face?: TopoRef | null; cell?: number | null; onClose: () => void }) {
  const items = useTopoSelection((s) => s.items);
  const owner = usePartitionStore((s) => s.index?.model.owner);
  const inputOwner = usePartitionStore((s) => s.inputTopo?.owner);
  const ops = faceOpTargets(items, face, owner ?? null, inputOwner ?? null);
  const bodies = useIgnoreTargets();
  const excludes = usePartitionStore((s) => s.excludes);
  const selectIgnored = usePartitionStore((s) => s.selectIgnored);
  const act = ignoreAction(bodies, excludes);
  usePartitionStore((s) => s.index); // (the refusal below reads the model shown now)
  const removable = removalTargets(items, face, owner ?? null);
  const removeWhy = removalRefusal(removable);
  const cutCells = planeCutTargets(items, cell, owner ?? null);
  const merge = mergePreview(items, owner ?? null);
  const item ="block w-full text-left px-3 py-1 hover:bg-gray-700 disabled:opacity-50 disabled:hover:bg-transparent";
  return (
    <div data-partition-menu="true" className="absolute z-40 min-w-[14rem] max-w-[22rem] rounded border border-gray-600 bg-gray-800 py-1 text-xs shadow-lg pointer-events-auto" style={{ left: x, top: y }} role="menu">
      <button
        className={item}
        role="menuitem"
        disabled={!!act.disabled}
        title={act.disabled ?? undefined}
        data-testid="menu-ignore"
        onClick={() => {
          onClose();
          void toggleIgnoreSelected();
        }}
      >
        {act.label} <span className="text-gray-500">I</span>
      </button>
      {act.disabled ? <div className="px-3 pb-1 text-gray-400" data-testid="menu-ignore-why">{act.disabled}</div> : null}
      <button
        className={item}
        role="menuitemcheckbox"
        aria-checked={selectIgnored}
        disabled={excludes === null}
        onClick={() => {
          onClose();
          usePartitionStore.getState().set({ selectIgnored: !selectIgnored });
        }}
      >
        {selectIgnored ? "✓ " : ""}Select ignored
      </button>
      <div className="my-1 border-t border-gray-700" />
      <button
        className={item}
        role="menuitem"
        disabled={!ops.coplanar}
        title={ops.coplanar ? undefined : "Select two or more faces (partition or input pane)"}
        data-testid="menu-coplanar"
        onClick={() => {
          onClose();
          if (ops.coplanar) useFaceOpsStore.getState().open({ kind: "coplanar", ...ops.coplanar });
        }}
      >
        Make coplanar with…
      </button>
      <button
        className={item}
        role="menuitem"
        disabled={!ops.extend}
        title={ops.extend ? undefined : "Select a face, then one or more cells"}
        data-testid="menu-extend"
        onClick={() => {
          onClose();
          if (ops.extend) useFaceOpsStore.getState().open({ kind: "extend", ...ops.extend });
        }}
      >
        Extend face into cell(s)…
      </button>
      <button
        className={item}
        role="menuitem"
        disabled={!ops.extend}
        title={ops.extend ? "Cut the bodies at the face's plane and remove the selected cells" : "Select the cells to remove, then right-click the face whose plane cuts"}
        data-testid="menu-trim"
        onClick={() => {
          onClose();
          if (ops.extend) useFaceOpsStore.getState().open({ kind: "trim", ...ops.extend });
        }}
      >
        Remove cells at plane of face…
      </button>
      <div className="my-1 border-t border-gray-700" />
      <button
        className={item}
        role="menuitem"
        disabled={!owner}
        title="Cut the cells with a plane: point & normal, 3 points or normal to an edge"
        data-testid="menu-plane-cut"
        onClick={() => {
          onClose();
          usePlaneCutStore.getState().start(cutCells);
        }}
      >
        Partition cell{cutCells.length > 1 ? `s (${cutCells.length})` : ""} by plane…
      </button>
      <button
        className={item}
        role="menuitem"
        disabled={!!merge.why}
        title={merge.why ?? "Remove every face between the selected cells: one cell (one journal entry, Ctrl+Z undoes it)"}
        data-testid="menu-merge"
        onClick={() => {
          onClose();
          mergeSelectedCells(merge.cells);
        }}
      >
        {merge.cells.length >= 2 ? `Merge ${merge.cells.length} cells` : "Merge cells"}
        {merge.technique ? (
          <span>
            {" → "}
            <span className="inline-block w-2 h-2 rounded-sm align-middle" style={{ background: CHECK_COLORS[merge.technique] }} /> {CHECK_LABELS[merge.technique].toLowerCase()}
          </span>
        ) : null}
      </button>
      {merge.why && merge.cells.length >= 2 ? <div className="px-3 pb-1 text-gray-400" data-testid="menu-merge-why">{merge.why}</div> : null}
      <button
        className={item}
        role="menuitem"
        disabled={!!removeWhy}
        title={removeWhy ?? "Remove the face and merge the two cells (Delete in face mode)"}
        data-testid="menu-remove-partition"
        onClick={() => {
          onClose();
          removeFaces(removable);
        }}
      >
        Remove partition{removable.length > 1 ? ` (${removable.length} faces)` : ""} <span className="text-gray-500">Del</span>
      </button>
      {removeWhy && removable.length ? <div className="px-3 pb-1 text-gray-400" data-testid="menu-remove-why">{removeWhy}</div> : null}
    </div>
  );
}