// The partition runs opened from a selection ("Open in FEA Studio"), by the key they are open under:
// what they were asked for with, so that a mesh of the same bodies can be asked for, and how far
// that is.

import { create } from "zustand";

export interface SelectionRun {
  readonly scope: string;
  /** The from-selection request the run answered. */
  readonly body: Readonly<Record<string, unknown>>;
  readonly label: string;
}

export interface MeshRequest {
  /** What the job is doing, in its own words. */
  readonly stage: string;
  /** 0..1; null while there is no job yet. */
  readonly progress: number | null;
  /** Why it failed; null while it runs. */
  readonly error: string | null;
  /** Where the meshed run is, once it is there and not opened yet. */
  readonly ready: string | null;
}

export const useSelectionRunStore = create<{
  runs: Readonly<Record<string, SelectionRun>>;
  meshes: Readonly<Record<string, MeshRequest>>;
}>(() => ({ runs: {}, meshes: {} }));

export function rememberSelectionRun(key: string, run: SelectionRun): void {
  useSelectionRunStore.setState((s) => ({ runs: { ...s.runs, [key]: run } }));
}

/** Set, or with null forget, the mesh request of the run open under `key`. */
export function setMeshRequest(key: string, request: MeshRequest | null): void {
  useSelectionRunStore.setState((s) => {
    const meshes = { ...s.meshes };
    if (request) meshes[key] = request;
    else delete meshes[key];
    return { meshes };
  });
}
