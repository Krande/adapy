// The Partition panel's open flag (its layout binding), and which of its three pane windows are
// shown -- here, light, so the Window menu's toggles read and drive them without loading the
// partition code. The partition store keeps its own copy in step (`partitionStore.ts`).
import { create } from "zustand";

export type PartitionPaneId = "input" | "adjusted" | "partition" | "mesh" | "verify";

export interface PartitionPanelState {
  panelOpen: boolean;
  setPanelOpen: (open: boolean) => void;
  /** The Partition query panel (a panel of its own, docked under Object info by default). */
  queryOpen: boolean;
  setQueryOpen: (open: boolean) => void;
  /** The pane windows shown. */
  panes: Readonly<Record<PartitionPaneId, boolean>>;
  /** Show or hide one window (at least one stays shown). */
  togglePane: (p: PartitionPaneId) => void;
  /** Explicitly show or hide one window (at least one stays shown). */
  setPane: (p: PartitionPaneId, open: boolean) => void;
}

export const usePartitionPanelStore = create<PartitionPanelState>((set) => ({
  panelOpen: false,
  setPanelOpen: (panelOpen) => set({ panelOpen }),
  queryOpen: false,
  setQueryOpen: (queryOpen) => set({ queryOpen }),
  panes: { input: true, adjusted: true, partition: true, mesh: true, verify: false },
  togglePane: (p) =>
    set((s) => {
      const panes = { ...s.panes, [p]: !s.panes[p] };
      return Object.values(panes).some(Boolean) ? { panes } : {};
    }),
  setPane: (p, open) =>
    set((s) => {
      if (s.panes[p] === open) return {};
      const panes = { ...s.panes, [p]: open };
      return Object.values(panes).some(Boolean) ? { panes } : {};
    }),
}));