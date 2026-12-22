// The selection "Open in FEA Studio" is loading into FEM > Partition: shown over the panes from the
// click until its run is open (components/partition/SelectionOpening). One at a time: a newer request
// takes the place of the one before it, whose run is then not opened over it.

import { create } from "zustand";

export interface SelectionOpening {
  readonly token: number;
  readonly label: string;
  /** How many selected items are being opened; a level selected whole is one. */
  readonly count: number;
  /** What the job is doing, in its own words. */
  readonly stage: string;
  /** 0..1; null while there is no job yet. */
  readonly progress: number | null;
  /** Why it failed; null while it runs. */
  readonly error: string | null;
}

export const useSelectionOpenStore = create<{ opening: SelectionOpening | null }>(() => ({ opening: null }));

let last = 0;

/** A selection starts opening. Returns the token the calls below name it by. */
export function beginSelectionOpen(label: string, count: number): number {
  const token = ++last;
  useSelectionOpenStore.setState({ opening: { token, label, count, stage: "Reading the selection", progress: null, error: null } });
  return token;
}

/** Whether `token` is still the one shown: neither replaced by a newer request nor dismissed. */
export function isSelectionOpening(token: number): boolean {
  return useSelectionOpenStore.getState().opening?.token === token;
}

export function updateSelectionOpen(token: number, patch: Partial<Omit<SelectionOpening, "token">>): void {
  const { opening } = useSelectionOpenStore.getState();
  if (opening?.token === token) useSelectionOpenStore.setState({ opening: { ...opening, ...patch } });
}

/** `token` is open, or was given up. */
export function endSelectionOpen(token: number): void {
  if (isSelectionOpening(token)) useSelectionOpenStore.setState({ opening: null });
}
