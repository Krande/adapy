// Whether core's Compile log panel (`core:compile-log`, components/compile/CompileLogPanel) is open.
// What it shows lives in the builder's store (`compileJob`, `compileLog`), filled by the compile
// job runner; this is only the panel's flag.

import { create } from "zustand";

interface CompileLogPanelState {
  panelOpen: boolean;
  setPanelOpen: (open: boolean) => void;
}

export const useCompileLogPanelStore = create<CompileLogPanelState>((set) => ({
  panelOpen: false,
  setPanelOpen: (panelOpen) => set({ panelOpen }),
}));
