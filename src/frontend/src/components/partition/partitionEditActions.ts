// Partition editing from the panes: Delete (in face mode) or the right-click "Remove partition"
// removes the selected internal faces, merging the cells on either side (`partitionEdits.ts`, one
// journal feature each, undone with Ctrl+Z). A boundary face is refused, and the reason shown.

import { usePartitionStore } from "@/state/partition/partitionStore";
import type { TopoRef } from "@/topo/ref";
import { selectedIds, useTopoSelection } from "@/topo/selectionStore";
import { removeFaceRefusal } from "@/utils/partition/partitionEdits";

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
