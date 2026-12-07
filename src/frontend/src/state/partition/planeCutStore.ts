// "Partition cell: plane" (Abaqus' Partition Cell: Define Cutting Plane), open over the partition
// panes: the cells to cut, the method and its inputs, and which input the next click in a pane gives
// (`picking`). See `components/partition/PlaneCutPanel.tsx`; the split is `utils/partition/planeSplit.ts`.

import { create } from "zustand";

import type { Vec3 } from "@/topo/ref";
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

/** The step prompt for a slot. */
export const PROMPTS: Readonly<Record<PlaneCutSlot, string>> = {
  cells: "Select the cells to partition (click cells), or use the selection",
  point: "Select a point on the plane (a vertex, a point on an edge or a face), or type it",
  normal: "Select a straight edge (or a face) for the plane's normal, or type it",
  p1: "Select the first point on the plane, or type it",
  p2: "Select the second point, or type it",
  p3: "Select the third point (not in line with the first two), or type it",
  edge: "Select an edge: the plane is normal to it, through the point you click on it",
};

interface PlaneCutState extends PlaneCutInputs {
  readonly open: boolean;
  /** What the next click in a pane gives (null: clicks select as usual). */
  readonly picking: PlaneCutSlot | null;
  start: (cells: readonly number[]) => void;
  close: () => void;
  /** Set inputs; the pick moves on to the next missing input. */
  put: (p: Partial<PlaneCutInputs>) => void;
  setPicking: (slot: PlaneCutSlot | null) => void;
}

const empty: PlaneCutInputs = { method: "point_normal", cells: [], point: null, normal: null, points: [null, null, null], edge: null };

export const usePlaneCutStore = create<PlaneCutState>((set, get) => ({
  ...empty,
  open: false,
  picking: null,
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
}));
