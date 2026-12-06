// Where the partition panes are shown: IN the Studio view's area, over it, so the mode has no
// fourth view. On WebGPU the stage is opaque and holds the three windows (the Studio scene behind is
// not drawn into: the mode's scene scope keeps it empty), with splitters between them; on the WebGL
// fallback the Studio view itself shows the panes and the stage lets the pointer through to it.
// The toolbar runs along its top and the legend along its bottom. It goes when the mode does, and
// the Studio view is as it was.

import React, { useEffect, useState } from "react";
import { createPortal } from "react-dom";

import { usePerfStore } from "@/state/perfStore";

import PartitionPanes from "./PartitionPanes";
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

  if (!host) return null;
  return createPortal(
    <div className="flex flex-col h-full min-h-0 text-white">
      <div className="pointer-events-auto shrink-0">
        <PartitionToolbar editable={editable} />
      </div>
      <div className="flex-1 min-h-0">
        <PartitionPanes />
      </div>
      <div className="pointer-events-auto shrink-0 px-2 py-0.5 bg-gray-900/90 border-t border-gray-700">
        <TechniqueLegend />
      </div>
    </div>,
    host,
  );
}
