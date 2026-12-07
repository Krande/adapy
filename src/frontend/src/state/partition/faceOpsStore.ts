// The face-op dialog open over the partition panes (right-click on a face selection): "Make
// coplanar with..." and "Extend face into cell(s)...". See `components/partition/FaceOpsDialog.tsx`.

import { create } from "zustand";

import type { TopoRef } from "@/topo/ref";

export type FaceOpsDialog =
  | { readonly kind: "coplanar"; readonly faces: readonly TopoRef[]; readonly control: TopoRef }
  | { readonly kind: "extend"; readonly face: TopoRef; readonly cells: readonly number[] }
  | { readonly kind: "trim"; readonly face: TopoRef; readonly cells: readonly number[] };

export const useFaceOpsStore = create<{ dialog: FaceOpsDialog | null; open: (d: FaceOpsDialog | null) => void }>((set) => ({
  dialog: null,
  open: (dialog) => set({ dialog }),
}));
