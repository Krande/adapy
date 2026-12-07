// Ignoring input bodies, without the panel or the renderer: the feed's excludes.json kept in the
// store, what the selection names (input bodies; a picked cell names its body), and the toggle the
// toolbar, the I key, the right-click menu and the "Ignored bodies" panel share.

import { useEffect, useMemo, useState } from "react";

import { getExcludes, putExcludes } from "@/services/partitionFeed";
import { useMeStore } from "@/state/meStore";
import { usePartitionStore } from "@/state/partition/partitionStore";
import { useTopoSelection } from "@/topo/selectionStore";
import { applyChange, bodiesToIgnore, ignoreAction, ignoreChange, unignoreChange, type ExcludesChange } from "@/utils/partition/excludes";
import { platesOfCells } from "@/utils/partition/studioPanes";
/** Send a change; the store shows it at once and then the server's merged document. */
export async function changeExcludes(change: ExcludesChange): Promise<void> {
  const st = usePartitionStore.getState();
  if (!change.upsert.length && !change.remove.length) return;
  const me = useMeStore.getState();
  st.set({ excludes: applyChange(st.excludes ?? [], change, me.email ?? me.sub ?? "") });
  const doc = await putExcludes(change);
  usePartitionStore.getState().set({ excludes: doc.entries });
}

/** The input bodies the selection names: the input pane's picks and the bodies of picked cells. */
export function ignoreTargets(): string[] {
  const s = usePartitionStore.getState();
  if (!s.index) return [...s.inputSelection];
  const owner = s.index.model.owner;
  const cells = useTopoSelection
    .getState()
    .items.filter((r) => r.owner === owner && r.kind === "solid")
    .map((r) => Number(r.id));
  return bodiesToIgnore(s.inputSelection, cells, (ids) => platesOfCells(s.index!, ids));
}

/** `ignoreTargets()`, kept current as the selections change. */
export function useIgnoreTargets(): string[] {
  const inputSelection = usePartitionStore((s) => s.inputSelection);
  const index = usePartitionStore((s) => s.index);
  const items = useTopoSelection((s) => s.items);
  return useMemo(() => ignoreTargets(), [inputSelection, index, items]);
}

/** Ignore the selected bodies, or un-ignore them when they all are. */
export async function toggleIgnoreSelected(reason = ""): Promise<void> {
  const { excludes } = usePartitionStore.getState();
  const bodies = ignoreTargets();
  if (!bodies.length || excludes === null) return;
  const { action } = ignoreAction(bodies, excludes);
  await changeExcludes(action === "unignore" ? unignoreChange(excludes, bodies) : ignoreChange(excludes, bodies, reason));
}

/** Keep the feed's excludes.json in the store while a feed run is open (whether or not the
 *  "Ignored bodies" section is open: the right-click menu, the I key and the toolbar need it). */
export function useExcludesLoader(runId: string | null): string | null {
  const [note, setNote] = useState<string | null>(null);
  useEffect(() => {
    if (!runId) return;
    let stop = false;
    getExcludes()
      .then((doc) => !stop && (usePartitionStore.getState().set({ excludes: doc ? doc.entries : null }), setNote(null)))
      .catch((e) => !stop && setNote(e instanceof Error ? e.message : String(e)));
    return () => {
      stop = true;
    };
  }, [runId]);
  return note;
}
