// The crevice picked in the partition mode's Crevices tab (its report index), drawn highlighted.
import { create } from "zustand";

export interface CreviceState {
  selected: number | null;
  select: (index: number | null) => void;
}

export const useCreviceStore = create<CreviceState>((set) => ({
  selected: null,
  select: (selected) => set({ selected }),
}));