// Partition editing from the panes: Delete (in face mode) or the right-click "Remove partition"
// removes the selected internal faces, merging the cells on either side (`partitionEdits.ts`, one
// journal feature each, undone with Ctrl+Z). A boundary face is refused, and the reason shown.

import { usePartitionStore } from "@/state/partition/partitionStore";
import type { TopoRef } from "@/topo/ref";
import { selectedIds, topoSelectionSlices, useTopoSelection } from "@/topo/selectionStore";
import { recordViewerAction } from "@/utils/scene/viewerHistory";
import { mergeCells, mergeCellsFeature, mergeRefusal, removeFaceRefusal } from "@/utils/partition/partitionEdits";
import { cellTopology, checkColour, classifyCell, type CheckColour } from "@/utils/partition/cellClassify";

/** The partition faces a removal would act on: `face` (under the pointer) or the selected faces. */
export function removalTargets(items: readonly TopoRef[], face: TopoRef | null, owner: string | null): number[] {
  if (!owner) return [];
  const sel = selectedIds(items, owner, "face");
  if (face && face.owner === owner && face.kind === "face") {
    const id = Number(face.id);
    return sel.includes(id) ? sel : [id];
  }
  return sel;
}

/** The cells "Partition cell by plane" starts with: the selected cells (and the cells of selected
 *  faces), else the cell under the pointer, else none (the panel then asks for them). */
export function planeCutTargets(items: readonly TopoRef[], underPointer: number | null, owner: string | null): number[] {
  if (!owner) return [];
  const index = usePartitionStore.getState().index;
  const cells = selectedIds(items, owner, "solid");
  const ofFaces = selectedIds(items, owner, "face").flatMap((f) => index?.face(f)?.cells ?? []);
  const all = [...new Set([...cells, ...ofFaces])];
  return all.length ? all : underPointer !== null ? [underPointer] : [];
}

/** "Merge cells" for the selected cells: why not (greyed), else what the merged cell would be
 *  (the check's colour class). */
export function mergePreview(items: readonly TopoRef[], owner: string | null): { cells: number[]; why: string | null; technique: CheckColour | null } {
  const index = usePartitionStore.getState().index;
  const cells = owner ? selectedIds(items, owner, "solid") : [];
  if (!index) return { cells, why: "nothing is open", technique: null };
  const why = mergeRefusal(index.model, cells);
  if (why) return { cells, why, technique: null };
  const out = mergeCells(index.model, cells);
  if ("error" in out) return { cells, why: out.error, technique: null };
  const t = cellTopology(out.model, out.keep);
  return { cells, why: null, technique: t ? checkColour(classifyCell(t)) : null };
}

/** Merge `cells` into one: ONE journal feature (`merge_cells`), one undo step; the selection is cleared. */
export function mergeSelectedCells(cells: readonly number[]): string | null {
  const s = usePartitionStore.getState();
  if (!s.index || !s.doc) return "nothing is open";
  const why = mergeRefusal(s.index.model, cells);
  if (why) {
    usePartitionStore.setState({ editNote: why });
    return why;
  }
  s.addFeature(mergeCellsFeature(s.feed?.runId ?? s.doc.name, s.index, cells));
  const out = usePartitionStore.getState().replay?.outcomes.at(-1);
  usePartitionStore.setState({ editNote: `Merge: ${out?.message ?? out?.status ?? "added"}` });
  useTopoSelection.getState().select([], "replace");
  return out?.status === "ok" ? null : (out?.message ?? "not applied");
}

/** Why none of `faces` can be removed (the first reason), or null when one can. */
export function removalRefusal(faces: readonly number[]): string | null {
  const index = usePartitionStore.getState().index;
  if (!index) return "nothing is open";
  if (!faces.length) return "Select an internal face (face mode)";
  const reasons = faces.map((f) => removeFaceRefusal(index.model, f));
  return reasons.every((r) => r) ? reasons[0] : null;
}

/** Remove `faces` one after another; the selection is cleared. The first refusal, or null. */
export function removeFaces(faces: readonly number[]): string | null {
  let first: string | null = null;
  let done = 0;
  for (const f of faces) {
    const why = usePartitionStore.getState().removePartitionFace(f);
    if (why) first ??= why;
    else done++;
  }
  if (done) useTopoSelection.getState().select([], "replace");
  // A refusal says why, unless another face of the selection went.
  if (first && !done) usePartitionStore.setState({ editNote: first });
  return done ? null : first;
}

/** Delete in face mode: remove the selected partition faces. Whether the key was used. */
export function deleteSelectedFaces(): boolean {
  const owner = usePartitionStore.getState().index?.model.owner ?? null;
  const sel = useTopoSelection.getState();
  if (sel.filter !== "face" || !owner) return false;
  const faces = removalTargets(sel.items, null, owner);
  if (!faces.length) return false;
  removeFaces(faces);
  return true;
}

/** Clear every pane's selection -- cells, faces, edges, vertices (partition and input ids) and the
 *  picked input bodies -- as ONE step of the viewer's undo history. Whether anything was selected. */
export function clearPaneSelection(): boolean {
  const s = usePartitionStore.getState();
  const had = useTopoSelection.getState().items.length > 0 || s.inputSelection.length > 0 || s.selectedElement !== null;
  if (!had) return false;
  recordViewerAction(
    "topo-select",
    () => {
      useTopoSelection.getState().select([], "replace");
      usePartitionStore.setState({ inputSelection: [], selectedElement: null });
    },
    {
      slices: [
        ...topoSelectionSlices,
        { get: () => usePartitionStore.getState().inputSelection, set: (v) => usePartitionStore.setState({ inputSelection: v as readonly string[] }) },
        { get: () => usePartitionStore.getState().selectedElement, set: (v) => usePartitionStore.setState({ selectedElement: v as typeof s.selectedElement }) },
      ],
    },
  );
  return true;
}