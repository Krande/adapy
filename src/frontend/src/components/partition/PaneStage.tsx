// Where the partition panes are shown: IN the Studio view's area, over it, so the mode has no
// fourth view. On WebGPU the stage is opaque and holds the three windows (the Studio scene behind is
// not drawn into: the mode's scene scope keeps it empty), with splitters between them; on the WebGL
// fallback the Studio view itself shows the panes and the stage lets the pointer through to it.
// The toolbar runs along its top and the legend along its bottom. It goes when the mode does, and
// the Studio view is as it was.

import React, { useEffect, useRef, useState } from "react";
import { createPortal } from "react-dom";

import { usePerfStore } from "@/state/perfStore";
import { usePartitionStore } from "@/state/partition/partitionStore";
import { isIgnored } from "@/utils/partition/excludes";

import { toggleIgnoreSelected } from "./IgnorePanel";

import PartitionPanes, { viewerDrawsWebGpu } from "./PartitionPanes";
import PartitionToolbar from "./PartitionToolbar";
import { TechniqueLegend } from "./PartitionTabs";

/** The element the Studio view fills (its canvas's container), whichever viewport is up. */
export function studioViewArea(doc: Document = document): HTMLElement | null {
  const native = doc.querySelector<HTMLElement>('[data-native-viewport-host="true"]');
  return (native ?? doc.getElementById("canvasParent"))?.parentElement ?? null;
}

export default function PaneStage({ editable }: { editable: boolean }) {
  const backend = usePerfStore((s) => s.renderBackend);
  const [host, setHost] = useState<HTMLElement | null>(null);
  const [menu, setMenu] = useState<{ x: number; y: number } | null>(null);
  const selection = usePartitionStore((s) => s.inputSelection);
  const excludes = usePartitionStore((s) => s.excludes);

  // Right-click over the panes with input bodies selected: Ignore / Un-ignore them.
  useEffect(() => {
    if (!host?.parentElement) return;
    const area = host.parentElement;
    const open = (e: MouseEvent) => {
      const s = usePartitionStore.getState();
      if (!s.inputSelection.length || s.excludes === null) return;
      e.preventDefault();
      e.stopPropagation();
      const r = area.getBoundingClientRect();
      setMenu({ x: e.clientX - r.left, y: e.clientY - r.top });
    };
    const close = (e: PointerEvent) => {
      if (!(e.target as HTMLElement | null)?.closest?.("[data-partition-menu]")) setMenu(null);
    };
    area.addEventListener("contextmenu", open, { capture: true });
    window.addEventListener("pointerdown", close, { capture: true });
    return () => {
      area.removeEventListener("contextmenu", open, { capture: true });
      window.removeEventListener("pointerdown", close, { capture: true });
    };
  }, [host]);

  // The Studio view mounts on its own schedule (and remounts on a backend switch): follow it.
  useEffect(() => {
    let stage: HTMLDivElement | null = null;
    const place = () => {
      const area = studioViewArea();
      if (!area || stage?.parentElement === area) return;
      stage?.remove();
      stage = document.createElement("div");
      stage.dataset.partitionStage = "true";
      Object.assign(stage.style, { position: "absolute", inset: "0", zIndex: "15", pointerEvents: "none" });
      if (getComputedStyle(area).position === "static") area.style.position = "relative";
      area.appendChild(stage);
      setHost(stage);
    };
    place();
    const timer = window.setInterval(place, 500);
    return () => {
      window.clearInterval(timer);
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
      <div className="flex-1 min-h-0">
        <PartitionPanes />
      </div>
      <div ref={bottom} className="pointer-events-auto shrink-0 px-2 py-0.5 bg-gray-900/90 border-t border-gray-700" data-testid="partition-legend">
        <TechniqueLegend />
      </div>
      {menu ? (
        <div
          data-partition-menu="true"
          className="absolute z-40 min-w-[12rem] rounded border border-gray-600 bg-gray-800 py-1 text-xs shadow-lg pointer-events-auto"
          style={{ left: menu.x, top: menu.y }}
          role="menu"
        >
          <div className="px-3 py-1 text-gray-400">{selection.length} input bod{selection.length === 1 ? "y" : "ies"}</div>
          <button className="block w-full text-left px-3 py-1 hover:bg-gray-700" onClick={() => { setMenu(null); void toggleIgnoreSelected(); }}>
            {excludes && selection.every((n) => isIgnored(excludes, n)) ? "Un-ignore" : "Ignore"} <span className="text-gray-500">I</span>
          </button>
          <button className="block w-full text-left px-3 py-1 hover:bg-gray-700" onClick={() => { setMenu(null); usePartitionStore.getState().set({ selectIgnored: !usePartitionStore.getState().selectIgnored }); }}>
            {usePartitionStore.getState().selectIgnored ? "✓ " : ""}Select ignored
          </button>
        </div>
      ) : null}
    </div>,
    host,
  );
}
