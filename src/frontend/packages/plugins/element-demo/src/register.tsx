// Element demo: the smallest complete example of a UI element built on the core state surface.
//
//   * It READS core state only through `@/viewer-core/state` (`core.useSelection()`), never a raw
//     store, so it keeps working when core's stores are refactored.
//   * It ACTS only through commands (`core.run("core:clear-selection")`), which `command.ran`
//     reports with source "element".
//   * It LISTENS through the core event bus (`core.events.on("selection.changed", ...)`), here
//     only to count changes for the console, the way a guided tour would wait for a step.
//   * It is PLACED through today's viewport overlay registry (`registerViewportOverlay`), which
//     both the classic and the Desktop UI draw.
//
// TODO(element contract): once `defineElement` lands (`@/viewer-core/elements`), declare this as an
// element -- job "status", a "chip" variant at a corner placement, `reads: ["selection"]`,
// `drives: ["core:clear-selection"]` -- instead of registering the overlay by hand.
//
// Dormant unless enabled: `?plugins=element-demo`, or "element-demo" in localStorage `ada:plugins`.

import React from "react";

import { registerPlugin, registerViewportOverlay } from "@/viewer-core";
import { core } from "@/viewer-core/state";

import { SelectionCountChip } from "./SelectionCountChip";

export const ELEMENT_DEMO_ID = "element-demo";
export const SELECTION_CHIP_OVERLAY_ID = "element-demo:selection-count";

/** Whether the demo is on for this session (opt-in, like the scaffold demo plugin). */
export function isElementDemoEnabled(): boolean {
  try {
    if ((globalThis as Record<string, unknown>).__ADA_ELEMENT_DEMO__ === true) return true;
    const pick = (raw: string | null) => (raw ?? "").split(",").map((s) => s.trim()).includes(ELEMENT_DEMO_ID);
    if (typeof window !== "undefined" && window.location && pick(new URLSearchParams(window.location.search).get("plugins"))) return true;
    if (typeof localStorage !== "undefined" && pick(localStorage.getItem("ada:plugins"))) return true;
  } catch {
    // No DOM or no storage: not enabled.
  }
  return false;
}

let offSelectionLog: (() => void) | null = null;

export function register(): void {
  registerPlugin({
    id: ELEMENT_DEMO_ID,
    version: "0.1.0",
    coreApiRange: ">=1.50 <2.0",
    schemaVersion: 1,
    activationPredicate: () => isElementDemoEnabled(),
  });
  registerViewportOverlay(
    {
      id: SELECTION_CHIP_OVERLAY_ID,
      anchor: "bottom-left",
      render: () => <SelectionCountChip />,
      when: () => isElementDemoEnabled(),
    },
    ELEMENT_DEMO_ID,
  );
  if (!offSelectionLog && isElementDemoEnabled()) {
    let changes = 0;
    offSelectionLog = core.events.on("selection.changed", ({ count }) => {
      changes++;
      console.debug(`[element-demo] selection changed (${changes}): ${count} selected`);
    });
  }
}
