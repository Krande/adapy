// Lightweight panel visibility store for the FEM > FEA Setup mode (`core:fea-setup`), kept apart
// from `feaSetupStore.ts` so `layout/corePanels.ts` never pulls in mesh/topology code.

import { create } from "zustand";

interface FeaSetupPanelState {
  panelOpen: boolean;
  setPanelOpen: (open: boolean) => void;
}

export const useFeaSetupPanelStore = create<FeaSetupPanelState>((set) => ({
  panelOpen: false,
  setPanelOpen: (panelOpen) => set({ panelOpen }),
}));
