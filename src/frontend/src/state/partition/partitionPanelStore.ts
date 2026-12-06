// Whether the Partition panel is open (its layout binding). Kept apart from the partition store
// so the panel catalogue does not load the topology code.
import { create } from "zustand";

export const usePartitionPanelStore = create<{ panelOpen: boolean; setPanelOpen: (open: boolean) => void }>((set) => ({
  panelOpen: false,
  setPanelOpen: (panelOpen) => set({ panelOpen }),
}));
