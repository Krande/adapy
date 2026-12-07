// "Partition cell: plane" (Abaqus' Partition Cell: Define Cutting Plane), open over the partition
// panes: the cells to cut, the method and its inputs, and which input the next click in a pane gives
// (`picking`). See `components/partition/PlaneCutPanel.tsx`; the split is `utils/partition/planeSplit.ts`.

import { create } from "zustand";

import type { TopoKind, TopoRef, Vec3 } from "@/topo/ref";
import { useTopoSelection } from "@/topo/selectionStore";
import type { PlaneMethod } from "@/utils/partition/planeSplit";

/** What a click in a pane fills in. */
export type PlaneCutSlot = "point" | "normal" | "p1" | "p2" | "p3" | "edge" | "cells";

export interface PlaneCutInputs {
  readonly method: PlaneMethod;
  readonly cells: readonly number[];
  readonly point: Vec3 | null;
  readonly normal: Vec3 | null;
  readonly points: readonly [Vec3 | null, Vec3 | null, Vec3 | null];
  /** normal_to_edge: an edge of the partition model shown now, and where on it (0..1 by length). */
  readonly edge: { readonly id: number; readonly param: number } | null;
}

/** The method's inputs in the order they are asked for. */
export const SLOTS: Readonly<Record<PlaneMethod, readonly PlaneCutSlot[]>> = {
  point_normal: ["point", "normal"],
  three_points: ["p1", "p2", "p3"],
  normal_to_edge: ["edge"],
};

/** The first input of the method still missing (what the prompt asks for), or null when complete. */
export function nextSlot(s: PlaneCutInputs): PlaneCutSlot | null {
  const filled = (k: PlaneCutSlot) =>
    k === "point" ? !!s.point : k === "normal" ? !!s.normal : k === "edge" ? !!s.edge : k === "cells" ? s.cells.length > 0 : !!s.points[Number(k.slice(1)) - 1];
  if (!s.cells.length) return "cells";
  return SLOTS[s.method].find((k) => !filled(k)) ?? null;
}

/** Where the normal is picked from: a straight edge (its direction, the default) or a face. */
export type NormalFrom = "edge" | "face";

/** The pick mode a step switches the panes to while it waits (vertex hover and ids for a point,
 *  edge hover for a normal or the edge, face hover for a face normal, cells for the cells). */
export function slotKind(slot: PlaneCutSlot, normalFrom: NormalFrom = "edge"): TopoKind {
  return slot === "cells" ? "solid" : slot === "normal" ? normalFrom : slot === "edge" ? "edge" : "vertex";
}

const MODE_NAMES: Readonly<Record<TopoKind, string>> = { solid: "cell", face: "face", edge: "edge", vertex: "vertex" };

/** The step prompt for a slot, with the pick mode it uses. */
export function promptFor(slot: PlaneCutSlot, normalFrom: NormalFrom = "edge"): string {
  const text: Record<PlaneCutSlot, string> = {
    cells: "Pick the cells to partition, or use the selection",
    point: "Pick a vertex on the plane (an edge or face point if no vertex is near), or type it",
    normal: normalFrom === "face" ? "Pick a face: the normal is the face's, or type it" : "Pick a straight edge: the normal is its direction, or type it",
    p1: "Pick the first point (a vertex), or type it",
    p2: "Pick the second point (a vertex), or type it",
    p3: "Pick the third point (a vertex, not in line with the first two), or type it",
    edge: "Pick an edge where the plane crosses it: the plane is normal to the edge there",
  };
  return `${text[slot]} (${MODE_NAMES[slotKind(slot, normalFrom)]} mode)`;
}

interface PlaneCutState extends PlaneCutInputs {
  readonly open: boolean;
  /** What the next click in a pane gives (null: clicks select as usual). */
  readonly picking: PlaneCutSlot | null;
  readonly normalFrom: NormalFrom;
  start: (cells: readonly number[]) => void;
  close: () => void;
  /** Set inputs; the pick moves on to the next missing input. */
  put: (p: Partial<PlaneCutInputs>) => void;
  setPicking: (slot: PlaneCutSlot | null) => void;
  setNormalFrom: (from: NormalFrom) => void;
}

const empty: PlaneCutInputs = { method: "point_normal", cells: [], point: null, normal: null, points: [null, null, null], edge: null };

export const usePlaneCutStore = create<PlaneCutState>((set, get) => ({
  ...empty,
  open: false,
  picking: null,
  normalFrom: "edge",
  start: (cells) => {
    // The method stays what it was last time (Abaqus keeps it too); the inputs start empty.
    const next = { ...empty, method: get().method, cells: [...cells] };
    set({ ...next, open: true, picking: nextSlot(next) });
  },
  close: () => set({ open: false, picking: null }),
  put: (p) => {
    const cur = get();
    const next = { ...cur, ...p };
    // Picking cells goes on until another input is asked for; changing the method asks for its
    // first input; filling the one asked for moves to the next.
    const picking = cur.picking === "cells" && p.cells ? "cells" : p.method || cur.picking ? nextSlot(next) : cur.picking;
    set({ ...p, picking });
  },
  setPicking: (picking) => set({ picking }),
  setNormalFrom: (normalFrom) => set({ normalFrom, picking: "normal" }),
}));

// While a step waits for a pick, the panes pick what it needs (with that mode's hover and ids);
// when the step ends (picked, Esc, panel closed) the user's own pick mode and selection come back.
let saved: { filter: TopoKind; items: readonly TopoRef[] } | null = null;
usePlaneCutStore.subscribe((s) => {
  const want = s.open && s.picking ? slotKind(s.picking, s.normalFrom) : null;
  const sel = useTopoSelection.getState();
  if (want) {
    saved ??= { filter: sel.filter, items: sel.items };
    if (sel.filter !== want) sel.setFilter(want);
  } else if (saved) {
    const back = saved;
    saved = null;
    if (sel.filter !== back.filter) sel.setFilter(back.filter);
    sel.select(back.items, "replace");
  }
});
