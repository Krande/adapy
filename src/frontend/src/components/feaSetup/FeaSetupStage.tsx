// Portal stage for FEM > FEA Setup mode: mounts the toolbar, unified viewport, and legend directly
// over the Studio viewport area (`studioViewArea`), matching Partition mode's `PaneStage.tsx`.

import React, { useEffect, useState } from "react";
import { createPortal } from "react-dom";

import { studioViewArea } from "@/components/partition/PaneStage";
import SpaceMouseConnectChip from "@/components/viewer/SpaceMouseConnectChip";
import { usePerfStore } from "@/state/perfStore";
import { useFeaSetupStore } from "@/state/feaSetup/feaSetupStore";
import type { FeaPickKind } from "@/utils/feaSetup/types";

import FeaSetupToolbar from "./FeaSetupToolbar";
import FeaSetupViewport from "./FeaSetupViewport";

const PROMPTS: Record<FeaPickKind, string> = {
  node: "Click mesh nodes (Shift/Ctrl multi-select, Shift+drag box select, Tab cycles pick mode)",
  element: "Click mesh elements (Shift/Ctrl multi-select, Shift+drag box select, Alt+click cycles behind)",
  "element-face": "Click mesh element faces for pressure / traction / BCs (Shift/Ctrl multi-select, Shift+drag box select)",
  solid: "Click cells / bodies (Shift/Ctrl multi-select, Shift+drag box select)",
  face: "Click geometry faces (auto-resolved to mesh nodes & skin faces; Shift+drag box select, Alt+click pick-through)",
  edge: "Click geometry edges (auto-resolved to mesh nodes along edge; Shift+drag box select)",
  vertex: "Click geometry vertices (auto-resolved to nearest mesh node)",
};

const LEGEND_ITEMS: readonly [string, string][] = [
  ["#ff3b30", "BC"],
  ["#2ecc71", "Force / Traction"],
  ["#34d399", "Pressure"],
  ["#22d3ee", "Moment"],
  ["#f59e0b", "Gravity"],
  ["#00b0ff", "Master"],
  ["#d500f9", "Slave"],
  ["#38bdf8", "Selection"],
];

export default function FeaSetupStage() {
  const backend = usePerfStore((s) => s.renderBackend);
  const pickKind = useFeaSetupStore((s) => s.pickKind);
  const [host, setHost] = useState<HTMLElement | null>(null);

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
      stage.dataset.feaSetupStage = "true";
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
        timer = window.setInterval(place, 400);
      }
    }
    return () => {
      stopWatching();
      stage?.remove();
      setHost(null);
    };
  }, [backend]);

  if (!host) return null;
  return createPortal(
    <div className="relative flex flex-col h-full min-h-0 text-white" data-testid="fea-setup-stage">
      <div className="pointer-events-auto shrink-0">
        <FeaSetupToolbar />
      </div>
      <div className="flex-1 min-h-0">
        <FeaSetupViewport />
      </div>
      <div className="pointer-events-auto shrink-0 flex flex-wrap items-center justify-between gap-2 px-2 py-0.5 text-[11px] bg-gray-900/95 border-t border-gray-700">
        <span className="text-cyan-200 truncate">{PROMPTS[pickKind]}</span>
        <span className="flex flex-wrap items-center gap-2.5 text-gray-300">
          {LEGEND_ITEMS.map(([color, label]) => (
            <span key={label} className="flex items-center gap-1">
              <span className="inline-block h-2.5 w-2.5 rounded-sm" style={{ background: color }} />
              {label}
            </span>
          ))}
        </span>
      </div>
      <SpaceMouseConnectChip />
    </div>,
    host,
  );
}
