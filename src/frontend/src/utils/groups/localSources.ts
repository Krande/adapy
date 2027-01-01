// The models in the scene with nothing stored behind them that this user could load again: those opened
// from the user's DISK (File -> Open, a drop on the view), loaded under their file name, and copies
// shared with a report (utils/feedback/sharedCopy.ts), loaded under the file's own name.
//
// A stored file is loaded under its storage key, and the two can look alike ("deck.glb" is a valid
// key), so the scene's source name alone cannot tell a saved group whether a member's model has a
// source in the store. The local-open path marks the names it loads; a load from storage clears
// the mark for its key.

import {create} from "zustand";

const local = new Map<string, {size: number | null; file: File | null}>();
const copies = new Set<string>();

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

/** `name` was loaded from storage: whatever was opened from disk under it before is gone. */
export function forgetLocalSource(name: string): void {
  if (local.delete(name)) changed();
}

/** What is in the scene under `name` from here on is a stored file, whatever it was; whether it was none.
 *  For the loads that don't go through `loadModel`. */
export function noteStoredSource(name: string): boolean {
  const was = hasNoStoredSource(name);
  local.delete(name);
  copies.delete(name);
  if (was) changed();
  return was;
}

/** Whether the model loaded under `name` came from the user's disk. */
export function isLocalSource(name: string): boolean {
  return local.has(name);
}

/** Every load says whether what is now in the scene under `name` is a copy shared with a report. */
export function noteSharedCopy(name: string, is: boolean): void {
  if (is === copies.has(name) && !(is && local.has(name))) return;
  if (is) {
    copies.add(name);
    local.delete(name);
  } else copies.delete(name);
  changed();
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
