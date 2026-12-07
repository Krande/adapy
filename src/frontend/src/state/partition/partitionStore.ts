// The FEM > Partition mode's state: the open partition document, its topology (one build), the
// journal with its own undo / redo, and the view (panes, per-cell hide / ghost,
// colour, labels).
//
// TWO HISTORIES, ONE KEY. Journal edits (set technique, seed edges, ...) are undone here, on the
// lifted pure stack (`utils/history/stack.ts`); view changes (selection, hide, ghost)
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
import { indexTopo, type TopoIndex } from "@/topo/model";
import { refKey, type TopoLocator, type TopoRef } from "@/topo/ref";
import { usePartitionPanelStore } from "./partitionPanelStore";
import type { TopoModel } from "@/topo/model";
import type { FeedReport } from "@/services/partitionFeed";
import type { CellChange } from "@/utils/partition/runDiff";
import type { ExcludeEntry } from "@/utils/partition/excludes";
import { pushSnapshot, redoStep, undoStep, type HistoryStacks } from "@/utils/history/stack";
import { nextFeatureId, replayJournal, retarget, type JournalFeature, type ReplayResult } from "@/utils/partition/journal";
import { loadPartitionTopology, type Unresolved } from "@/utils/partition/load";
import { loadInputTopo, type InputTopo } from "@/utils/partition/inputTopo";
import { recordViewerAction, type StateSlice } from "@/utils/scene/viewerHistory";

export type ColourBy = "technique" | "source" | "layers" | "sliver" | "diff";

/** A free-text note on one entity, sent back with the feedback of a feed run. */
export interface EntityNote {
  readonly ref: TopoRef;
  readonly text: string;
}

/** The feed run open now (`services/partitionFeed.ts`), its report and its diff to the run before. */
export interface FeedRunState {
  readonly runId: string;
  readonly report: FeedReport | null;
  /** Cell id -> what changed against `against`, or null before a diff is made. */
  readonly diff: ReadonlyMap<number, CellChange> | null;
  readonly against: string | null;
}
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
  /** The input solids for the first pane (one node per body), when given. */
  inputGlb: Uint8Array | null;
  /** The input bodies' topology with stable ids (`input_topo.glb`), when the run has one. */
  inputTopo: InputTopo | null;
  /** What the last pick-through click picked ("2 of 5: face 214 (cells 12 | 40)"). */
  pickNote: string | null;
  /** The feed's ignored bodies (`excludes.json`), and whether ignored bodies can be picked. */
  excludes: readonly ExcludeEntry[] | null;
  selectIgnored: boolean;
  /** The input bodies selected in the input pane, by name. */
  inputSelection: readonly string[];
  feed: FeedRunState | null;
  /** Notes by `refKey`. */
  notes: ReadonlyMap<string, EntityNote>;
  setNote: (ref: TopoRef, text: string) => void;
  setFeedDiff: (diff: ReadonlyMap<number, CellChange> | null, against: string | null) => void;

  open: (input: {
    key: string;
    partitionJson?: string | null;
    glb: ArrayBuffer | Uint8Array;
    meshGlb?: ArrayBuffer | Uint8Array | null;
    inputGlb?: ArrayBuffer | Uint8Array | null;
    inputTopoGlb?: ArrayBuffer | Uint8Array | null;
    feed?: { runId: string; report: FeedReport | null } | null;
  }) => void;
  close: () => void;
  addFeature: (f: Omit<JournalFeature, "id" | "enabled">) => void;
  setFeatureEnabled: (id: string, enabled: boolean) => void;
  removeFeature: (id: string) => void;
  /** Point a failed feature's target at one of its candidates. */
  pickCandidate: (featureId: string, target: number, loc: TopoLocator) => void;
  undoJournal: () => boolean;
  redoJournal: () => boolean;
  setView: (view: CellView) => void;
  setColourBy: (c: ColourBy) => void;
  togglePane: (p: PaneId) => void;
  set: (patch: Partial<Pick<PartitionState, "linkCamera" | "linkSelection" | "labels" | "labelsAll" | "excludes" | "selectIgnored" | "inputSelection">>) => void;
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
  colourBy: "technique" as ColourBy,
  panes: { input: true, partition: true, mesh: true },
  linkCamera: true,
  linkSelection: true,
  labels: true,
  labelsAll: false,
  frame: null,
  inputGlb: null,
  inputTopo: null as InputTopo | null,
  pickNote: null as string | null,
  excludes: null as readonly ExcludeEntry[] | null,
  selectIgnored: false,
  inputSelection: [] as readonly string[],
  feed: null,
  notes: new Map<string, EntityNote>(),
};

/** The input topology, or null when the file does not read (the pane then picks bodies only). */
function safeInputTopo(glb: ArrayBuffer | Uint8Array, key: string): InputTopo | null {
  try {
    return loadInputTopo(glb, key);
  } catch {
    return null;
  }
}

const bytes = (b: ArrayBuffer | Uint8Array | null | undefined): Uint8Array | null => (b ? (b instanceof Uint8Array ? b : new Uint8Array(b)) : null);

/** A run report's per-cell status and reason, put on the cells (`report_status`, `report_reason`;
 *  the reason also fills an empty `reason`). Matched by the partition@1 cell id. */
function withReport(model: TopoModel, report: FeedReport | null): TopoModel {
  if (!report?.cells?.length) return model;
  const byId = new Map(report.cells.map((c) => [c.id, c]));
  return {
    ...model,
    cells: model.cells.map((c) => {
      const pid = (c.attrs.partition_id as number | undefined) ?? c.id;
      const r = byId.get(pid);
      if (!r) return c;
      return { ...c, attrs: { ...c.attrs, report_status: r.status ?? "", report_reason: r.reason ?? "", reason: c.attrs.reason || r.reason || "" } };
    }),
  };
}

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
    open: ({ key, partitionJson, glb, meshGlb, inputGlb, inputTopoGlb, feed }) => {
      try {
        const name = feed ? feed.runId : key.slice(key.lastIndexOf("/") + 1).replace(/\.partition\.json$/i, "");
        const doc = partitionJson ? parsePartitionFile(partitionJson, name) : parsePartitionFile({ schema: "ada.hexpipe/partition-doc@1", name, journal: [], options: {}, result: {} }, name);
        const result = doc.result.partition ?? null;
        const { model, unresolved } = loadPartitionTopology({ owner: key, result, glb });
        const index = indexTopo(withReport(model, feed?.report ?? null));
        const keep = get();
        set({
          ...initial,
          // A new run of the same feed keeps how it is looked at.
          ...(feed && keep.feed ? { panes: keep.panes, colourBy: keep.colourBy, labels: keep.labels, linkSelection: keep.linkSelection } : {}),
          panes: usePartitionPanelStore.getState().panes,
          excludes: keep.excludes,
          selectIgnored: keep.selectIgnored,
          key,
          doc,
          result,
          index,
          meshGlb: bytes(meshGlb),
          inputGlb: bytes(inputGlb),
          inputTopo: inputTopoGlb ? safeInputTopo(inputTopoGlb, key) : null,
          feed: feed ? { runId: feed.runId, report: feed.report, diff: null, against: null } : null,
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
    setColourBy: (colourBy) => set({ colourBy }),
    togglePane: (p) => usePartitionPanelStore.getState().togglePane(p),
    set: (patch) => set(patch),
    frameRefs: (refs) => set({ frame: { refs, at: Date.now() } }),
    setNote: (ref, text) => {
      const k = refKey(ref);
      if ((get().notes.get(k)?.text ?? "") === text.trim()) return;
      const notes = new Map(get().notes);
      if (text.trim()) notes.set(k, { ref, text: text.trim() });
      else notes.delete(k);
      set({ notes, dirty: true });
    },
    setFeedDiff: (diff, against) => {
      const feed = get().feed;
      if (feed) set({ feed: { ...feed, diff, against } });
    },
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
];

/** Whether the signed-in user may edit the open document. */
export function mayEdit(doc: PartitionDoc | null, who: { sub: string | null; email: string | null }, isAdmin: boolean): boolean {
  return canEditPartition(doc, who, isAdmin);
}

// The pane windows shown are the panel store's (the Window menu drives them): kept in step here.
usePartitionStore.setState({ panes: usePartitionPanelStore.getState().panes });
usePartitionPanelStore.subscribe((s, prev) => {
  if (s.panes !== prev.panes) usePartitionStore.setState({ panes: s.panes });
});