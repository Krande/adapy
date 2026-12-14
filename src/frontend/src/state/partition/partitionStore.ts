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
import { unifiedCellIds, type FeedReport } from "@/services/partitionFeed";
import { parseMicroFeatures, type MicroFeature } from "@/utils/partition/microFeatures";
import type { CellChange } from "@/utils/partition/runDiff";
import type { ExcludeEntry } from "@/utils/partition/excludes";
import { pushSnapshot, redoStep, undoStep, type HistoryStacks } from "@/utils/history/stack";
import { nextFeatureId, replayJournal, retarget, type JournalFeature, type ReplayResult } from "@/utils/partition/journal";
import { loadPartitionTopology, type Unresolved } from "@/utils/partition/load";
import { adjustedOwner, loadInputTopo, type InputTopo } from "@/utils/partition/inputTopo";
import { decodeMeshVol, remapMeshCells, type MeshVol } from "@/utils/partition/meshVol";
import { inspectElement, type MeshElementInfo } from "@/utils/partition/meshQuality";
import { partitionIdMap } from "@/utils/partition/meshPane";
import { recordViewerAction, type StateSlice } from "@/utils/scene/viewerHistory";
import { classifyCells, withClassifyHints, type CellClass } from "@/utils/partition/cellClassify";
import { loadShow, saveShow, type ShowLayers } from "@/utils/partition/showLayers";
import type { ColourChoice } from "@/utils/partition/cellColours";
import { applyTopologyEdits, removeFaceFeature, removeFaceRefusal, topologyKey, type DraftResult } from "@/utils/partition/partitionEdits";

/** How the cells are coloured -- or a trace mode (contacts, crevices, `algo:<id>`, `traceView.ts`). */
export type ColourBy = ColourChoice;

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
export type PaneId = "input" | "adjusted" | "partition" | "mesh" | "verify";

const JOURNAL_LIMIT = 200;
const COMPACT_REFS_KEY = "ada.partition.compactRefs";

function loadCompactRefs(): boolean {
  try {
    const v = globalThis.localStorage?.getItem(COMPACT_REFS_KEY);
    return v === null ? true : v === "1";
  } catch {
    return true;
  }
}

function saveCompactRefs(compact: boolean): void {
  try {
    globalThis.localStorage?.setItem(COMPACT_REFS_KEY, compact ? "1" : "0");
  } catch {
    // ignore storage failures in headless/private contexts
  }
}

export interface PartitionState {
  /** The document's storage key (or file name): the owner of every TopoRef here. */
  key: string | null;
  doc: PartitionDoc | null;
  result: PartitionResult | null;
  /** The model the panes show: the published run's (`baseIndex`) with the journal's topology edits
   *  (`remove_partition_face`) applied, as a draft. */
  index: TopoIndex | null;
  baseIndex: TopoIndex | null;
  /** The journal as opened (published): what is newer is pending. */
  publishedJournal: readonly JournalFeature[];
  /** Each cell's mesh-technique check (`cellClassify.ts`), redone after every topology edit. */
  cellClasses: ReadonlyMap<number, CellClass> | null;
  /** The last edit's or check's message (a refused removal says why). */
  editNote: string | null;
  /** The run's micro-features (report.json), on the published topology; null when not reported. */
  micro: readonly MicroFeature[] | null;
  /** What the partition pane's overlay draws (the toolbar's Show group), remembered per viewer. */
  show: ShowLayers;
  setShow: (patch: Partial<ShowLayers>) => void;
  /** Remove internal face `faceId` (merging its cells): null, or why it cannot. */
  removePartitionFace: (faceId: number) => string | null;
  /** Check every cell again, and colour by the check. */
  checkCells: () => void;
  /** Drop every pending edit (undoable). */
  revertEdits: () => void;
  /** Bytes of an element mesh GLB for the mesh pane (one node per cell), when there is one. */
  meshGlb: Uint8Array | null;
  /** The run's volume mesh (`mesh.vol.bin`), what the mesh pane draws its elements from; null when
   *  the run has none (the pane then falls back to `meshGlb`) or it does not read (`meshVolError`). */
  meshVol: MeshVol | null;
  meshVolError: string | null;
  /** Whether the toolbar's Element pick mode is active (single finite-element picking in the Mesh pane). */
  pickElement: boolean;
  setPickElement: (on: boolean) => void;
  /** The currently picked single mesh element (with geometry + quality properties), or null. */
  selectedElement: MeshElementInfo | null;
  selectElement: (element: number | null) => void;
  /** Transient global element index hovered under the cursor in Element pick mode. */
  hoveredElement: number | null;
  setHoveredElement: (element: number | null) => void;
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
  /** Translucent 3D geometry mode (0.05..1) so internal cell-partition edges stay readable. */
  translucent: boolean;
  opacity: number;
  /** Global toggle for shortened "Copy reference" output (persisted in localStorage). */
  compactRefs: boolean;
  setCompactRefs: (compact: boolean) => void;
  /** A request to frame these refs in the panes (a table row double-clicked). */
  frame: { refs: readonly TopoRef[]; at: number } | null;
  frameRefs: (refs: readonly TopoRef[]) => void;
  /** The input solids for the first pane (one node per body), when given. */
  inputGlb: Uint8Array | null;
  /** The adjusted/healed input solids before partitioning (`input_adjusted.glb`), when given. */
  adjustedGlb: Uint8Array | null;
  /** The input bodies' topology with stable ids (`input_topo.glb`), when the run has one. */
  inputTopo: InputTopo | null;
  /** The adjusted bodies' topology with stable ids (`input_adjusted_topo.glb`), when the run has one. */
  adjustedTopo: InputTopo | null;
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
    meshVol?: ArrayBuffer | Uint8Array | null;
    inputGlb?: ArrayBuffer | Uint8Array | null;
    adjustedGlb?: ArrayBuffer | Uint8Array | null;
    inputTopoGlb?: ArrayBuffer | Uint8Array | null;
    adjustedTopoGlb?: ArrayBuffer | Uint8Array | null;
    feed?: { runId: string; report: FeedReport | null } | null;
  }) => void;
  /** Open a standalone volume mesh (e.g. from an `.adafea` FEA object without a partition GLB). */
  openMeshOnly: (input: { key: string; name?: string; meshVol: ArrayBuffer | Uint8Array }) => void;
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
  set: (patch: Partial<Pick<PartitionState, "linkCamera" | "linkSelection" | "labels" | "labelsAll" | "translucent" | "opacity" | "excludes" | "selectIgnored" | "inputSelection">>) => void;
  /** The stored text, stamped for `who`. */
  serialise: (who: { sub: string | null; email: string | null }) => string | null;
  markSaved: (doc: PartitionDoc) => void;
}

const initial = {
  key: null,
  doc: null,
  result: null,
  index: null,
  baseIndex: null,
  publishedJournal: [] as readonly JournalFeature[],
  cellClasses: null as ReadonlyMap<number, CellClass> | null,
  editNote: null as string | null,
  micro: null as readonly MicroFeature[] | null,
  meshGlb: null,
  meshVol: null as MeshVol | null,
  meshVolError: null as string | null,
  pickElement: false,
  selectedElement: null as MeshElementInfo | null,
  hoveredElement: null as number | null,
  unresolved: [],
  replay: null,
  journalHistory: { past: [], future: [] },
  lastDomain: "viewer" as const,
  dirty: false,
  error: null,
  view: EMPTY_VIEW,
  colourBy: "technique" as ColourBy,
  panes: { input: true, adjusted: true, partition: true, mesh: true, verify: false },
  linkCamera: true,
  linkSelection: true,
  labels: true,
  labelsAll: false,
  translucent: false,
  opacity: 0.3,
  compactRefs: loadCompactRefs(),
  frame: null,
  inputGlb: null,
  adjustedGlb: null,
  inputTopo: null as InputTopo | null,
  adjustedTopo: null as InputTopo | null,
  pickNote: null as string | null,
  excludes: null as readonly ExcludeEntry[] | null,
  selectIgnored: false,
  inputSelection: [] as readonly string[],
  feed: null,
  notes: new Map<string, EntityNote>(),
};

/** The input/adjusted topology, or null when the file does not read (the pane then picks bodies only). */
function safeInputTopo(glb: ArrayBuffer | Uint8Array, key: string, owner?: string): InputTopo | null {
  try {
    return loadInputTopo(glb, key, owner);
  } catch {
    return null;
  }
}

/** The decoded volume mesh, its blocks numbered as the topology numbers its cells, or why it does
 *  not read. */
function safeMeshVol(b: ArrayBuffer | Uint8Array | null | undefined, index: TopoIndex): { meshVol: MeshVol | null; meshVolError: string | null } {
  if (!b) return { meshVol: null, meshVolError: null };
  try {
    return { meshVol: remapMeshCells(decodeMeshVol(b), partitionIdMap(index)), meshVolError: null };
  } catch (e) {
    return { meshVol: null, meshVolError: e instanceof Error ? e.message : String(e) };
  }
}

const bytes = (b: ArrayBuffer | Uint8Array | null | undefined): Uint8Array | null => (b ? (b instanceof Uint8Array ? b : new Uint8Array(b)) : null);

/** A run report's per-cell status and reason, put on the cells (`report_status`, `report_reason`;
 *  the reason also fills an empty `reason`). Matched by the partition@1 cell id. */
export function withReport(model: TopoModel, report: FeedReport | null): TopoModel {
  // One id space (`cell_ids: "unified"`): every cell's partition id IS its topology id, so nothing
  // keyed by cell (report cells, mesh blocks, micro-features, crevices) is remapped.
  if (unifiedCellIds(report)) model = { ...model, cells: model.cells.map((c) => (c.attrs.partition_id === c.id ? c : { ...c, attrs: { ...c.attrs, partition_id: c.id } })) };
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

/** What "Check cells" did: "Checked 152 cells: 2 changed from the run, 3 neither structured nor
 *  sweep; 1 cut pending (C143)". Changed: a cell the published run does not have, or of another
 *  technique there. */
export function checkNote(
  now: ReadonlyMap<number, CellClass>,
  bad: number,
  before: ReadonlyMap<number, CellClass> | null,
  journal: readonly JournalFeature[],
  replay: ReplayResult | null,
): string {
  let changed = 0;
  for (const [id, c] of now) if (!before || before.get(id)?.technique !== c.technique) changed++;
  const parts = [`${changed} changed from the run`, bad ? `${bad} neither structured nor sweep` : "all structured or sweep"];
  const outcome = new Map((replay?.outcomes ?? []).map((o) => [o.id, o]));
  const pending = journal.filter((f) => f.enabled && (f.op === "partition_cells_by_plane" || f.op === "trim_by_plane") && outcome.get(f.id)?.status === "pending");
  const cells = pending.flatMap((f) => {
    const list = (f.op === "trim_by_plane" ? (f.params.remove_side as { cells?: unknown[] } | undefined)?.cells : f.params.cells) ?? [];
    return (list as { cell?: unknown }[]).map((c) => String(c?.cell ?? "?"));
  });
  const tail = pending.length ? `; ${pending.length} cut${pending.length === 1 ? "" : "s"} pending (${cells.join(", ")})` : "";
  return `Checked ${now.size} cells: ${parts.join(", ")}${tail}`;
}

/** The journal replayed over the draft, the topology edits' outcomes from the draft. */
function replayOver(draft: DraftResult, journal: readonly JournalFeature[]): ReplayResult {
  const r = replayJournal(draft.index, journal);
  return { ...r, outcomes: r.outcomes.map((o) => draft.outcomes.get(o.id) ?? o) };
}

export const usePartitionStore = create<PartitionState>((set, get) => {
  // The draft is rebuilt (and the cells checked) only when the journal's topology edits change.
  let draft: { key: string; base: TopoIndex; result: DraftResult } | null = null;
  const derive = (journal: readonly JournalFeature[]): Partial<Pick<PartitionState, "index" | "replay" | "cellClasses">> => {
    const base = get().baseIndex;
    if (!base) return {};
    const key = topologyKey(journal);
    if (draft && draft.key === key && draft.base === base) return { index: draft.result.index, replay: replayOver(draft.result, journal) };
    const result = applyTopologyEdits(base, journal);
    draft = { key, base, result };
    return { index: result.index, replay: replayOver(result, journal), cellClasses: classifyCells(result.index.model) };
  };
  const setJournal = (journal: readonly JournalFeature[], record = true) => {
    const { doc, journalHistory } = get();
    if (!doc) return;
    set({
      doc: { ...doc, journal },
      ...derive(journal),
      journalHistory: record ? pushSnapshot(journalHistory, doc.journal, JOURNAL_LIMIT) : journalHistory,
      lastDomain: "journal",
      dirty: true,
    });
  };
  return {
    ...initial,
    show: loadShow(),
    open:({ key, partitionJson, glb, meshGlb, meshVol, inputGlb, adjustedGlb, inputTopoGlb, adjustedTopoGlb, feed }) => {
      try {
        const name = feed ? feed.runId : key.slice(key.lastIndexOf("/") + 1).replace(/\.partition\.json$/i, "");
        const raw: unknown = partitionJson ? JSON.parse(partitionJson) : null;
        const doc = raw ? parsePartitionFile(raw, name) : parsePartitionFile({ schema: "ada.hexpipe/partition-doc@1", name, journal: [], options: {}, result: {} }, name);
        const result = doc.result.partition ?? null;
        const { model, unresolved } = loadPartitionTopology({ owner: key, result, glb });
        // The mesher's sizes, when the run published them: the cell check runs its repair rounds.
        const baseIndex = indexTopo(withReport(withClassifyHints(model, raw, feed?.report ?? null), feed?.report ?? null));
        const opened = applyTopologyEdits(baseIndex, doc.journal);
        draft = { key: topologyKey(doc.journal), base: baseIndex, result: opened };
        const index = opened.index;
        const keep = get();
        const meshVolResult = safeMeshVol(meshVol, baseIndex);
        set({
          ...initial,
          // A new run of the same feed keeps how it is looked at.
          ...(feed && keep.feed ? { panes: keep.panes, colourBy: keep.colourBy, labels: keep.labels, linkSelection: keep.linkSelection } : {}),
          panes: usePartitionPanelStore.getState().panes,
          // The Show group's choices and opacity view are the viewer's own, kept across runs.
          show: keep.show,
          labels: keep.show.labels,
          translucent: keep.translucent,
          opacity: keep.opacity,
          pickElement: keep.pickElement && !!meshVolResult.meshVol,
          ...(keep.show.checkColours ? { colourBy: "check" as ColourBy } : {}),
          excludes: keep.excludes,
          selectIgnored: keep.selectIgnored,
          key,
          doc,
          result,
          index,
          baseIndex,
          publishedJournal: doc.journal,
          cellClasses: classifyCells(index.model),
          micro: feed ? parseMicroFeatures(feed.report, baseIndex) : null,
          meshGlb: bytes(meshGlb),
          ...meshVolResult,
          inputGlb: bytes(inputGlb),
          adjustedGlb: bytes(adjustedGlb),
          inputTopo: inputTopoGlb ? safeInputTopo(inputTopoGlb, key) : null,
          adjustedTopo: adjustedTopoGlb ? safeInputTopo(adjustedTopoGlb, key, adjustedOwner(key)) : null,
          feed: feed ? { runId: feed.runId, report: feed.report, diff: null, against: null } : null,
          unresolved,
          replay: replayOver(opened, doc.journal),
        });
      } catch (e) {
        set({ error: e instanceof Error ? e.message : String(e) });
      }
    },
    openMeshOnly: ({ key, name, meshVol }) => {
      try {
        const decoded = decodeMeshVol(meshVol);
        const label = name || key.slice(key.lastIndexOf("/") + 1).replace(/\.adafea$/i, "");
        const doc = parsePartitionFile({ schema: "ada.hexpipe/partition-doc@1", name: label, journal: [], options: {}, result: {} }, label);
        const keep = get();
        set({
          ...initial,
          show: keep.show,
          labels: keep.show.labels,
          translucent: keep.translucent,
          opacity: keep.opacity,
          key,
          doc,
          meshVol: decoded,
          meshVolError: null,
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
      const { doc, journalHistory } = get();
      if (!doc) return false;
      const step = undoStep(journalHistory, doc.journal, JOURNAL_LIMIT);
      if (!step) return false;
      set({ doc: { ...doc, journal: step.restored }, journalHistory: step.stacks, ...derive(step.restored), dirty: true });
      return true;
    },
    redoJournal: () => {
      const { doc, journalHistory } = get();
      if (!doc) return false;
      const step = redoStep(journalHistory, doc.journal, JOURNAL_LIMIT);
      if (!step) return false;
      set({ doc: { ...doc, journal: step.restored }, journalHistory: step.stacks, ...derive(step.restored), dirty: true });
      return true;
    },
    setView: (view) => {
      if (sameView(view, get().view)) return;
      recordViewerAction("topo-view", () => set({ view, lastDomain: "viewer" }), { slices: partitionViewSlices });
    },
    removePartitionFace: (faceId) => {
      const { doc, index, feed } = get();
      if (!doc || !index) return "nothing is open";
      const why = removeFaceRefusal(index.model, faceId);
      if (why) {
        set({ editNote: why });
        return why;
      }
      const f = removeFaceFeature(feed?.runId ?? doc.name, index, faceId);
      setJournal([...doc.journal, { ...f, id: nextFeatureId(doc.journal), enabled: true }]);
      const out = get().replay?.outcomes.at(-1);
      const ok = out?.status === "ok";
      set({ editNote: ok ? `Removed F${faceId}: ${out!.message ?? "cells merged"}` : (out?.message ?? "not applied") });
      return ok ? null : (out?.message ?? "not applied");
    },
    checkCells: () => {
      const index = get().index;
      if (!index) return;
      // Against the published run: what the draft's edits changed.
      const base = get().baseIndex;
      const before = base && base !== index ? classifyCells(base.model) : get().cellClasses;
      const cellClasses = classifyCells(index.model);
      let bad = 0;
      for (const c of cellClasses.values()) if (c.technique !== "structured" && c.technique !== "sweep") bad++;
      get().setColourBy("check");
      set({ cellClasses, editNote: checkNote(cellClasses, bad, before, get().doc?.journal ?? [], get().replay) });
    },
    revertEdits: () => {
      const { doc, publishedJournal } = get();
      if (!doc || doc.journal === publishedJournal) return;
      setJournal(publishedJournal);
      set({ editNote: "Reverted to the published run" });
    },
    setColourBy: (colourBy) => {
      const show = { ...get().show, checkColours: colourBy === "check" };
      if (show.checkColours !== get().show.checkColours) saveShow(show);
      set({ colourBy, show });
    },
    setShow: (patch) => {
      const show = { ...get().show, ...patch };
      saveShow(show);
      const cur = get().colourBy;
      const colourBy: ColourBy = patch.checkColours === undefined ? cur : patch.checkColours ? "check" : cur === "check" ? "technique" : cur;
      set({ show, labels: show.labels, colourBy });
    },
    setCompactRefs: (compact) => {
      saveCompactRefs(compact);
      set({ compactRefs: compact });
    },
    setPickElement: (on) => {
      const want = on && !!get().meshVol;
      if (want === get().pickElement && (want || get().hoveredElement === null)) return;
      set({ pickElement: want, ...(want ? {} : { hoveredElement: null }) });
    },
    selectElement: (element) => {
      const vol = get().meshVol;
      const next = element !== null && vol ? inspectElement(vol, element) : null;
      if (next?.element === get().selectedElement?.element && next === null === (get().selectedElement === null)) return;
      set({ selectedElement: next });
    },
    setHoveredElement: (element) => {
      if (element !== get().hoveredElement) set({ hoveredElement: element });
    },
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