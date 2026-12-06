// P2 -- the topology selection: what is picked (cells, faces, edges, vertices of any owner), the
// pick filter, the hover pre-highlight and the pick-through cycle under the cursor.
//
// Every change to WHAT IS SELECTED is one viewer undo step (`recordViewerAction("topo-select")`,
// Ctrl+Z / Ctrl+Y), like a selection in the 3D view. Hover and the pick-through cycle are
// transient and never recorded.
//
// Owner-scoped, so one store serves several consumers at once: the partition mode selects with
// its document key as owner; the cell builder (v2) will select with `CELL_BUILDER_OWNER` through
// `adapters/cellBuilder.ts` and keep its gizmo and tool state to itself.
//
// Modifiers follow Studio's 3D view (`isAdditiveClick`): a click replaces, Shift or Ctrl toggles
// what it hits in or out. (An Abaqus key scheme -- Shift adds, Ctrl removes -- is a v2 setting.)

import { create } from "zustand";

import { recordViewerAction, type StateSlice } from "@/utils/scene/viewerHistory";
import { isAdditiveClick } from "@/utils/mesh_select/additiveClick";

import { nextKind, refKey, sameRef, type TopoKind, type TopoRef } from "./ref";

export type SelectOp = "replace" | "add" | "toggle" | "remove";

/** The candidates under the cursor, depth ordered, and which one is highlighted (Alt+click). */
export interface PickCycle {
  readonly x: number;
  readonly y: number;
  readonly candidates: readonly TopoRef[];
  readonly index: number;
}

export interface TopoSelectionState {
  filter: TopoKind;
  items: readonly TopoRef[];
  primary: TopoRef | null;
  hover: TopoRef | null;
  cycle: PickCycle | null;
  setFilter: (kind: TopoKind) => void;
  /** Tab / Shift+Tab. */
  cycleFilter: (backwards?: boolean) => void;
  /** Change the selection as one undo step. */
  select: (refs: readonly TopoRef[], op?: SelectOp) => void;
  /** Clear the selection (of one owner, or all) as one undo step. */
  clear: (owner?: string) => void;
  setHover: (ref: TopoRef | null) => void;
  startCycle: (x: number, y: number, candidates: readonly TopoRef[]) => void;
  /** Alt+wheel: step through the candidates. */
  stepCycle: (delta: number) => void;
  endCycle: () => void;
}

/** The selection after `op` with `refs`. Order is kept: first selected first. */
export function applySelection(items: readonly TopoRef[], refs: readonly TopoRef[], op: SelectOp): TopoRef[] {
  if (op === "replace") return dedupe(refs);
  const keys = new Set(items.map(refKey));
  if (op === "add") return [...items, ...dedupe(refs).filter((r) => !keys.has(refKey(r)))];
  const hit = new Set(refs.map(refKey));
  if (op === "remove") return items.filter((r) => !hit.has(refKey(r)));
  // toggle: what was in goes out, what was out comes in
  return [...items.filter((r) => !hit.has(refKey(r))), ...dedupe(refs).filter((r) => !keys.has(refKey(r)))];
}

function dedupe(refs: readonly TopoRef[]): TopoRef[] {
  const seen = new Set<string>();
  const out: TopoRef[] = [];
  for (const r of refs) {
    const k = refKey(r);
    if (seen.has(k)) continue;
    seen.add(k);
    out.push(r);
  }
  return out;
}

/** The op a click in the view means. */
export function opForClick(e: Pick<MouseEvent, "shiftKey" | "ctrlKey" | "metaKey">): SelectOp {
  return isAdditiveClick(e) ? "toggle" : "replace";
}

/** Step a cycle's index by `delta`, wrapping. */
export function stepIndex(cycle: PickCycle, delta: number): number {
  const n = cycle.candidates.length;
  return n ? (((cycle.index + delta) % n) + n) % n : 0;
}

export const useTopoSelection = create<TopoSelectionState>((set, get) => ({
  filter: "solid",
  items: [],
  primary: null,
  hover: null,
  cycle: null,
  setFilter: (filter) => set({ filter, cycle: null }),
  cycleFilter: (backwards) => set((s) => ({ filter: nextKind(s.filter, backwards), cycle: null })),
  select: (refs, op = "replace") =>
    recordViewerAction(
      "topo-select",
      () => {
        const items = applySelection(get().items, refs, op);
        const last = refs[refs.length - 1] ?? null;
        const primary = op === "remove" || !last || !items.some((r) => sameRef(r, last)) ? (items[items.length - 1] ?? null) : last;
        set({ items, primary });
      },
      { slices: topoSelectionSlices },
    ),
  clear: (owner) =>
    recordViewerAction(
      "topo-select",
      () => {
        const items = owner ? get().items.filter((r) => r.owner !== owner) : [];
        if (items.length === get().items.length) return;
        set({ items, primary: items[items.length - 1] ?? null });
      },
      { slices: topoSelectionSlices },
    ),
  setHover: (hover) => {
    if (!sameRef(hover, get().hover) && !(hover === null && get().hover === null)) set({ hover });
  },
  startCycle: (x, y, candidates) => set({ cycle: candidates.length ? { x, y, candidates, index: 0 } : null, hover: candidates[0] ?? null }),
  stepCycle: (delta) => {
    const c = get().cycle;
    if (!c) return;
    const index = stepIndex(c, delta);
    set({ cycle: { ...c, index }, hover: c.candidates[index] ?? null });
  },
  endCycle: () => set({ cycle: null }),
}));

/** The store state an undo step puts back: the items and the primary, by reference. */
export const topoSelectionSlices: StateSlice[] = [
  { get: () => useTopoSelection.getState().items, set: (v) => useTopoSelection.setState({ items: v as TopoRef[] }) },
  { get: () => useTopoSelection.getState().primary, set: (v) => useTopoSelection.setState({ primary: v as TopoRef | null }) },
];

/** The selected refs of one owner (and kind). */
export function selectedOf(items: readonly TopoRef[], owner: string, kind?: TopoKind): TopoRef[] {
  return items.filter((r) => r.owner === owner && (!kind || r.kind === kind));
}

/** The ids of one owner's selected entities of `kind`, as numbers. */
export function selectedIds(items: readonly TopoRef[], owner: string, kind: TopoKind): number[] {
  return selectedOf(items, owner, kind).map((r) => Number(r.id));
}
