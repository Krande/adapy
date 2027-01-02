// The models in the scene with nothing stored behind them that this user could load again: those opened
// from the user's DISK (File -> Open, a drop on the view), loaded under their file name, and copies
// shared with a report (utils/feedback/sharedCopy.ts), loaded under the file's own name.
//
// A stored file is loaded under its storage key, and the two can look alike ("deck.glb" is a valid
// key), so the scene's source name alone cannot tell a saved group whether a member's model has a
// source in the store. The local-open path marks the names it loads; a load from storage clears
// the mark for its key.

import {useMemo} from "react";
import {create} from "zustand";

const local = new Map<string, {size: number | null; file: File | null}>();
const copies = new Set<string>();

/** What `shownSource` answers for a stored file, and for a copy shared with a report. */
export const STORED_SOURCE = "stored";
const COPY_SOURCE = "copy";
/** What the last load that finished put in the scene under a name. The marks above run ahead of it: a file from
 *  disk is marked before it loads, with a stored one of its name still there. */
const shown = new Map<string, unknown>();
const taken = new Set<(name: string, before: unknown) => void>();
/** Hear of a name that means another source in the scene than it did (`before`, as `shownSource` had it), once the
 *  load is done and before the model is listed. Returns the stop. */
export function onSourceTaken(listener: (name: string, before: unknown) => void): () => void {
  taken.add(listener);
  return () => void taken.delete(listener);
}
/** `change` the marks to what a load has put in the scene under `name`. */
function show(name: string, change: () => void): void {
  const before = shownSource(name);
  change();
  const now = marked(name);
  shown.set(name, now);
  if (now !== before) for (const listener of taken) listener(name, before);
}
const marked = (name: string): unknown => (copies.has(name) ? COPY_SOURCE : (local.get(name) ?? STORED_SOURCE));

/** Which source is in the scene under `name`, or was there last: two that share a name are told apart by comparing
 *  this (each opening of a file from disk is one of its own). */
export const shownSource = (name: string): unknown => shown.get(name) ?? marked(name);

/** Counts the changes of the marks: a model loaded in place of another of its name changes nothing else. */
export const useSourceMarks = create<{changes: number}>()(() => ({changes: 0}));
const changed = () => useSourceMarks.setState((s) => ({changes: s.changes + 1}));

/** `name` was just loaded from the user's disk; `size`: the file's, in bytes; `file`: the file itself. The
 *  result takes the mark back, for a load that failed: what was there before still is. */
export function markLocalSource(name: string, size: number | null = null, file: File | null = null): () => void {
  const before = local.get(name);
  local.set(name, { size, file });
  changed();
  return () => {
    if (before) local.set(name, before);
    else local.delete(name);
    changed();
  };
}

/** The size in bytes of the file opened from disk under `name`, or null when it is not known. */
export function localSourceSize(name: string): number | null {
  return local.get(name)?.size ?? null;
}

/** The file opened from disk under `name` on this page, or null. */
export function localSourceFile(name: string): File | null {
  return local.get(name)?.file ?? null;
}

/** What is in the scene under `name` from here on is a stored file, whatever it was; whether it was none.
 *  Said at the end of a load, by `loadModel` and by the loads that don't go through it. */
export function noteStoredSource(name: string): boolean {
  const was = hasNoStoredSource(name);
  show(name, () => {
    local.delete(name);
    copies.delete(name);
  });
  if (was) changed();
  return was;
}

/** Whether the model loaded under `name` came from the user's disk. */
export function isLocalSource(name: string): boolean {
  return local.has(name);
}

/** Every load says whether what is now in the scene under `name` is a copy shared with a report. */
export function noteSharedCopy(name: string, is: boolean): void {
  const same = is === copies.has(name) && !(is && local.has(name));
  show(name, () => {
    if (is) {
      copies.add(name);
      local.delete(name);
    } else copies.delete(name);
  });
  if (!same) changed();
}

/** Whether the model loaded under `name` is a copy shared with a report. */
export function isSharedCopy(name: string): boolean {
  return copies.has(name);
}

/** Whether nothing the user can browse is behind the model loaded under `name`. */
export const hasNoStoredSource = (name: string): boolean => isLocalSource(name) || isSharedCopy(name);

/** Why nothing can be done on the server with the model loaded under `name`, which has no stored source. */
export const noStoredSourceNote = (name: string, what: "converted again" | "checked" | "used"): string =>
  `${isSharedCopy(name) ? "A shared copy from a report" : "Opened from your computer"}: it can't be ${what} here.`;

/** `name` where a stored file is behind the model loaded under it, else null; re-renders when that changes. */
export function useStoredSource(name: string | null): string | null {
  useSourceMarks();
  return name !== null && hasNoStoredSource(name) ? null : name;
}

/** Those of the loaded `names` with a stored file behind them (`names` itself when all have); re-renders
 *  when that changes. What asks whether a stored file is loaded asks this set, not the scene's names. */
export function useStoredSources(names: ReadonlySet<string>): ReadonlySet<string> {
  const changes = useSourceMarks((s) => s.changes);
  return useMemo(() => {
    const stored = [...names].filter((n) => !hasNoStoredSource(n));
    return stored.length === names.size ? names : new Set(stored);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [names, changes]);
}
