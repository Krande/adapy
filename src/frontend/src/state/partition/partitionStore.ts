// The FEM > Partition mode's state: the open partition document, its topology (one build), the
// journal with its own undo / redo, and the view (panes, per-cell hide / ghost, explode / shrink,
// colour, labels).
//
// TWO HISTORIES, ONE KEY. Journal edits (set technique, seed edges, ...) are undone here, on the
// lifted pure stack (`utils/history/stack.ts`); view changes (selection, hide, ghost, explode)
// are viewer actions (`recordViewerAction("topo-view")`). Ctrl+Z goes to the history the user
// touched last (`lastDomain`), the rule the cell builder already follows.

import { create } from "zustand";

import {
  canEditPartition,
  parsePartitionFile,
  serialisePartitionDoc,
  stampForSave,
  type PartitionDoc,
  type PartitionResult,
} from "@/assets/partitions";
import { EMPTY_VIEW, sameView, type CellView } from "@/topo/displayGroups";
import { clampExplode, clampShrink } from "@/topo/explode";
import { indexTopo, type TopoIndex } from "@/topo/model";
import type { TopoLocator, TopoRef } from "@/topo/ref";
import { pushSnapshot, redoStep, undoStep, type HistoryStacks } from "@/utils/history/stack";
import { nextFeatureId, replayJournal, retarget, type JournalFeature, type ReplayResult } from "@/utils/partition/journal";
import { loadPartitionTopology, type Unresolved } from "@/utils/partition/load";
import { recordViewerAction, type StateSlice } from "@/utils/scene/viewerHistory";

export type ColourBy = "technique" | "source" | "layers" | "sliver";
export type PaneId = "input" | "partition" | "mesh";

const JOURNAL_LIMIT = 200;

export interface PartitionState {
  /** The document's storage key (or file name): the owner of every TopoRef here. */
  key: string | null;
  doc: PartitionDoc | null;
  result: PartitionResult | null;
  index: TopoIndex | null;
  /** Bytes of an element mesh GLB for the mesh pane (one node per cell), when there is one. */
  meshGlb: Uint8Array | null;
  unresolved: readonly Unresolved[];
  replay: ReplayResult | null;
  journalHistory: HistoryStacks<readonly JournalFeature[]>;
  lastDomain: "journal" | "viewer";
  dirty: boolean;
  error: string | null;

  view: CellView;
  shrink: number;
  explode: number;
  colourBy: ColourBy;
  panes: Readonly<Record<PaneId, boolean>>;
  linkCamera: boolean;
  linkSelection: boolean;
  /** Id labels for the selection; `labelsAll` also labels every edge and vertex of shown cells. */
  labels: boolean;
  labelsAll: boolean;
  /** A request to frame these refs in the panes (a table row double-clicked). */
  frame: { refs: readonly TopoRef[]; at: number } | null;
  frameRefs: (refs: readonly TopoRef[]) => void;

  open: (input: { key: string; partitionJson?: string | null; glb: ArrayBuffer | Uint8Array; meshGlb?: ArrayBuffer | Uint8Array | null }) => void;
  close: () => void;
  addFeature: (f: Omit<JournalFeature, "id" | "enabled">) => void;
  setFeatureEnabled: (id: string, enabled: boolean) => void;
  removeFeature: (id: string) => void;
  /** Point a failed feature's target at one of its candidates. */
  pickCandidate: (featureId: string, target: number, loc: TopoLocator) => void;
  undoJournal: () => boolean;
  redoJournal: () => boolean;
  setView: (view: CellView) => void;
  setShrink: (s: number) => void;
  setExplode: (e: number) => void;
  setColourBy: (c: ColourBy) => void;
  togglePane: (p: PaneId) => void;
  set: (patch: Partial<Pick<PartitionState, "linkCamera" | "linkSelection" | "labels" | "labelsAll">>) => void;
  /** The stored text, stamped for `who`. */
  serialise: (who: { sub: string | null; email: string | null }) => string | null;
  markSaved: (doc: PartitionDoc) => void;
}

const initial = {
  key: null,
  doc: null,
  result: null,
  index: null,
  meshGlb: null,
  unresolved: [],
  replay: null,
  journalHistory: { past: [], future: [] },
  lastDomain: "viewer" as const,
  dirty: false,
  error: null,
  view: EMPTY_VIEW,
  shrink: 0,
  explode: 0,
  colourBy: "technique" as ColourBy,
  panes: { input: true, partition: true, mesh: true },
  linkCamera: true,
  linkSelection: true,
  labels: true,
  labelsAll: false,
  frame: null,
};

export const usePartitionStore = create<PartitionState>((set, get) => {
  const setJournal = (journal: readonly JournalFeature[], record = true) => {
    const { doc, index, journalHistory } = get();
    if (!doc) return;
    set({
      doc: { ...doc, journal },
      replay: index ? replayJournal(index, journal) : null,
      journalHistory: record ? pushSnapshot(journalHistory, doc.journal, JOURNAL_LIMIT) : journalHistory,
      lastDomain: "journal",
      dirty: true,
    });
  };
  return {
    ...initial,
    open: ({ key, partitionJson, glb, meshGlb }) => {
      try {
        const name = key.slice(key.lastIndexOf("/") + 1).replace(/\.partition\.json$/i, "");
        const doc = partitionJson ? parsePartitionFile(partitionJson, name) : parsePartitionFile({ schema: "ada.hexpipe/partition-doc@1", name, journal: [], options: {}, result: {} }, name);
        const result = doc.result.partition ?? null;
        const { model, unresolved } = loadPartitionTopology({ owner: key, result, glb });
        const index = indexTopo(model);
        set({
          ...initial,
          key,
          doc,
          result,
          index,
          meshGlb: meshGlb ? (meshGlb instanceof Uint8Array ? meshGlb : new Uint8Array(meshGlb)) : null,
          unresolved,
          replay: replayJournal(index, doc.journal),
        });
      } catch (e) {
        set({ error: e instanceof Error ? e.message : String(e) });
      }
    },
    close: () => set({ ...initial }),
    addFeature: (f) => {
      const doc = get().doc;
      if (!doc) return;
      setJournal([...doc.journal, { ...f, id: nextFeatureId(doc.journal), enabled: true }]);
    },
    setFeatureEnabled: (id, enabled) => {
      const doc = get().doc;
      if (doc) setJournal(doc.journal.map((f) => (f.id === id && f.op !== "auto_partition" ? { ...f, enabled } : f)));
    },
    removeFeature: (id) => {
      const doc = get().doc;
      if (doc) setJournal(doc.journal.filter((f) => f.id !== id || f.op === "auto_partition"));
    },
    pickCandidate: (featureId, target, loc) => {
      const doc = get().doc;
      if (doc) setJournal(retarget(doc.journal, featureId, target, loc));
    },
    undoJournal: () => {
      const { doc, journalHistory, index } = get();
      if (!doc) return false;
      const step = undoStep(journalHistory, doc.journal, JOURNAL_LIMIT);
      if (!step) return false;
      set({ doc: { ...doc, journal: step.restored }, journalHistory: step.stacks, replay: index ? replayJournal(index, step.restored) : null, dirty: true });
      return true;
    },
    redoJournal: () => {
      const { doc, journalHistory, index } = get();
      if (!doc) return false;
      const step = redoStep(journalHistory, doc.journal, JOURNAL_LIMIT);
      if (!step) return false;
      set({ doc: { ...doc, journal: step.restored }, journalHistory: step.stacks, replay: index ? replayJournal(index, step.restored) : null, dirty: true });
      return true;
    },
    setView: (view) => {
      if (sameView(view, get().view)) return;
      recordViewerAction("topo-view", () => set({ view, lastDomain: "viewer" }), { slices: partitionViewSlices });
    },
    setShrink: (s) => recordViewerAction("topo-view", () => set({ shrink: clampShrink(s), lastDomain: "viewer" }), { slices: partitionViewSlices, coalesce: "topo-shrink" }),
    setExplode: (e) => recordViewerAction("topo-view", () => set({ explode: clampExplode(e), lastDomain: "viewer" }), { slices: partitionViewSlices, coalesce: "topo-explode" }),
    setColourBy: (colourBy) => set({ colourBy }),
    togglePane: (p) => set((s) => {
      const panes = { ...s.panes, [p]: !s.panes[p] };
      return Object.values(panes).some(Boolean) ? { panes } : {};
    }),
    set: (patch) => set(patch),
    frameRefs: (refs) => set({ frame: { refs, at: Date.now() } }),
    serialise: (who) => {
      const doc = get().doc;
      return doc ? serialisePartitionDoc(stampForSave(doc, who)) : null;
    },
    markSaved: (doc) => set({ doc, dirty: false }),
  };
});

/** The view state a viewer undo step puts back. */
export const partitionViewSlices: StateSlice[] = [
  { get: () => usePartitionStore.getState().view, set: (v) => usePartitionStore.setState({ view: v as CellView }) },
  { get: () => usePartitionStore.getState().shrink, set: (v) => usePartitionStore.setState({ shrink: v as number }) },
  { get: () => usePartitionStore.getState().explode, set: (v) => usePartitionStore.setState({ explode: v as number }) },
];

/** Whether the signed-in user may edit the open document. */
export function mayEdit(doc: PartitionDoc | null, who: { sub: string | null; email: string | null }, isAdmin: boolean): boolean {
  return canEditPartition(doc, who, isAdmin);
}
