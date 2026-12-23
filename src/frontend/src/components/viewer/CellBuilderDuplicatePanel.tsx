import React from "react";
import { useShallow } from "zustand/react/shallow";

import { useCellBuilderStore } from "@/state/cellBuilderStore";
import CopyPanel, { RiderChecks, shouldCancelOnEscape } from "./CopyPanel";

const apply = () => void useCellBuilderStore.getState().applyDuplicate();
const cancel = () => useCellBuilderStore.getState().cancelDuplicate();

/**
 * Does Enter, pressed while the panel is open, duplicate: yes on the page body or the canvas (where
 * the focus is after Shift+D) and in the panel -- no on a button or a link, the panel's own Cancel
 * included, which Enter presses, nor in a field elsewhere.
 */
export function shouldApplyOnEnter(target: Element | null, panel: Element | null): boolean {
  if (target?.tagName === "BUTTON" || target?.tagName === "A") return false;
  return shouldCancelOnEscape(target, panel);
}

// The Duplicate window: which kinds of what belongs to the selected spaces (equipment, openings,
// a plugin's rows) come along, then Duplicate or Enter (a copy in place, selected and armed to Move)
// or Cancel/Escape/X (no change at all). `startDuplicate()` opens it (Shift+D, the 3D context menu),
// and only when there is something to choose. Non-modal, like the Mirror window: it asks about the
// selection as it is, so picking something else while it is open changes what it offers.
const CellBuilderDuplicatePanel: React.FC = () => {
  const draft = useCellBuilderStore((s) => s.duplicateDraft);
  return draft ? <DuplicateWindow /> : null;
};

const DuplicateWindow: React.FC = () => {
  // What `duplicateRiderKinds()` reads: it is worked out again only when one of these changes.
  const inputs = useCellBuilderStore(
    useShallow((s) => [s.duplicateDraft, s.cells, s.groups, s.docExtras, s.selection, s.selectedCellIds, s.selectedRefIds]),
  );
  const { kinds, canCopy } = React.useMemo(() => {
    const s = useCellBuilderStore.getState();
    return { kinds: s.duplicateRiderKinds(), canCopy: !!s.selection || s.selectedCellIds.length + s.selectedRefIds.length > 0 };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [inputs]);
  const boxRef = React.useRef<HTMLDivElement>(null);

  React.useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      // Taken already: an entry or a move in progress in the builder has its own Enter and Escape.
      if (e.defaultPrevented) return;
      const target = e.target as Element | null;
      if (e.key === "Escape") {
        if (!shouldCancelOnEscape(target, boxRef.current)) return;
        cancel();
      } else if (e.key === "Enter" && !e.ctrlKey && !e.metaKey && !e.altKey && !e.shiftKey) {
        if (!shouldApplyOnEnter(target, boxRef.current)) return;
        apply();
      } else return;
      e.preventDefault();
      e.stopPropagation();
    };
    window.addEventListener("keydown", onKey, true);
    return () => window.removeEventListener("keydown", onKey, true);
  }, []);

  return (
    <CopyPanel title="Duplicate" width="w-72" boxRef={boxRef} onClose={cancel}>
      <RiderChecks heading="Also copy" kinds={kinds} onChange={useCellBuilderStore.getState().setDuplicateRiderEnabled} />
      <div className="flex justify-end gap-2">
        <button type="button" className="rounded-sm bg-gray-700 px-2 py-1 text-gray-200 hover:bg-gray-600" onClick={cancel}>
          Cancel
        </button>
        <button type="button" className="rounded-sm bg-blue-600 px-2 py-1 text-white hover:bg-blue-500" disabled={!canCopy} onClick={apply}>
          Duplicate
        </button>
      </div>
    </CopyPanel>
  );
};

export default CellBuilderDuplicatePanel;
