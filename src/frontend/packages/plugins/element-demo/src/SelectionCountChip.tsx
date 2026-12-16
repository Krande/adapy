// The element itself: a chip that says how many objects are selected and clears the selection on a
// click. Everything it knows comes from `@/viewer-core/state` -- the selection snapshot, and a
// command run as an element -- so no core refactor of the stores can break it.

import React from "react";

import { core } from "@/viewer-core/state";

/** The command it drives (also in the root facade's `CORE_COMMAND_IDS.clearSelection`). */
export const CLEAR_SELECTION_COMMAND = "core:clear-selection";

/** The chip's words for `count` selected objects; null hides the chip. */
export function chipLabel(count: number): string | null {
  return count > 0 ? `${count} selected` : null;
}

export const SelectionCountChip: React.FC = () => {
  const { count } = core.useSelection(); // a stable snapshot, not a raw store
  const label = chipLabel(count);
  if (!label) return null;
  return (
    <button
      type="button"
      data-testid="element-demo-selection-count"
      title="Clear the selection"
      onClick={() => core.run(CLEAR_SELECTION_COMMAND)}
      className="pointer-events-auto rounded-full border border-[var(--ada-panel-border)] bg-[var(--ada-panel-bg)] px-2.5 py-0.5 text-[11px] text-[var(--ada-panel-text)] shadow hover:bg-white/10"
    >
      {label}
    </button>
  );
};
