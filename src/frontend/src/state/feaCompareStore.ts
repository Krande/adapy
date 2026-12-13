// State for multi-run & geometry/mesh comparison in FEA > Results:
//   - `overlayRuns`: secondary solver runs OR geometry layers (`input | adjusted | partition | mesh`)
//     loaded into the SAME 3D scene alongside the primary FEA result.
//   - `splitPanes`: secondary solver runs OR geometry layers opened in side-by-side comparison
//     viewports next to the primary Studio viewport (with linked camera & cell/part -> element sync).

import { create } from "zustand";

export type CompareItemKind = "result" | "input" | "adjusted" | "partition" | "mesh";

export interface CompareOption {
  readonly id: string;
  readonly kind: CompareItemKind;
  readonly label: string;
  readonly solver: string;
  readonly resultKey: string;
  readonly scope: string;
}

export interface FeaOverlayRunEntry {
  readonly id: string;
  readonly kind: CompareItemKind;
  readonly label: string;
  readonly solver: string;
  readonly resultKey: string;
  readonly scope: string;
  readonly fieldName: string | null;
  readonly reduction: string | null;
  readonly opacity: number;
  readonly visible: boolean;
  readonly offset: readonly [number, number, number];
  readonly scaleFactor: number;
  readonly colormap: string;
  readonly loading: boolean;
  readonly error: string | null;
}

export interface FeaSplitPaneEntry {
  readonly id: string;
  readonly kind: CompareItemKind;
  readonly label: string;
  readonly solver: string;
  readonly resultKey: string;
  readonly scope: string;
}

export interface FeaCompareState {
  overlayRuns: readonly FeaOverlayRunEntry[];
  splitPanes: readonly FeaSplitPaneEntry[];
  splitRatio: number;
  linkCamera: boolean;
  /** Sync analysis step, field variable, component, and display settings across result viewports. */
  syncResults: boolean;
  /** Last clicked viewport (`null` = primary Studio viewport, or a `FeaSplitPaneEntry.id`). */
  activeViewportId: string | null;

  addOverlayRun: (run: Omit<FeaOverlayRunEntry, "loading" | "error">) => void;
  updateOverlayRun: (id: string, patch: Partial<FeaOverlayRunEntry>) => void;
  removeOverlayRun: (id: string) => void;
  clearOverlayRuns: () => void;

  addSplitPane: (pane: FeaSplitPaneEntry) => void;
  updateSplitPane: (id: string, patch: Partial<FeaSplitPaneEntry>) => void;
  removeSplitPane: (id: string) => void;
  clearSplitPanes: () => void;

  setSplitRatio: (ratio: number) => void;
  setLinkCamera: (linked: boolean) => void;
  setSyncResults: (synced: boolean) => void;
  setActiveViewportId: (id: string | null) => void;
}

export const useFeaCompareStore = create<FeaCompareState>((set) => ({
  overlayRuns: [],
  splitPanes: [],
  splitRatio: 0.5,
  linkCamera: true,
  syncResults: true,
  activeViewportId: null,

  addOverlayRun: (run) =>
    set((s) => {
      if (s.overlayRuns.some((r) => r.id === run.id)) return s;
      return {
        overlayRuns: [...s.overlayRuns, { ...run, loading: true, error: null }],
      };
    }),

  updateOverlayRun: (id, patch) =>
    set((s) => ({
      overlayRuns: s.overlayRuns.map((r) => (r.id === id ? { ...r, ...patch } : r)),
    })),

  removeOverlayRun: (id) =>
    set((s) => ({
      overlayRuns: s.overlayRuns.filter((r) => r.id !== id),
    })),

  clearOverlayRuns: () => set({ overlayRuns: [] }),

  addSplitPane: (pane) =>
    set((s) => {
      if (s.splitPanes.some((p) => p.id === pane.id)) return s;
      return { splitPanes: [...s.splitPanes, pane] };
    }),

  updateSplitPane: (id, patch) =>
    set((s) => ({
      splitPanes: s.splitPanes.map((p) => (p.id === id ? { ...p, ...patch } : p)),
    })),

  removeSplitPane: (id) =>
    set((s) => ({
      splitPanes: s.splitPanes.filter((p) => p.id !== id),
      activeViewportId: s.activeViewportId === id ? null : s.activeViewportId,
    })),

  clearSplitPanes: () => set({ splitPanes: [], activeViewportId: null }),

  setSplitRatio: (ratio) => set({ splitRatio: Math.max(0.2, Math.min(0.8, ratio)) }),
  setLinkCamera: (linked) => set({ linkCamera: linked }),
  setSyncResults: (synced) => set({ syncResults: synced }),
  setActiveViewportId: (id) => set({ activeViewportId: id }),
}));
