// State store for FEM > FEA Setup mode:
//   - Active FEA setup document (`FeaSetupDoc`: BCs, loads, couplings, load cases, material) with
//     undo/redo stacks (`utils/history/stack.ts`)
//   - Unified viewport layer (`"mesh" | "partition" | "adjusted"`), pick mode (`node | element |
//     element-face` on Mesh; `solid | face | edge | vertex` on Partitioned/Adjusted)
//   - Active selection (mesh nodes / elements / element faces OR B-rep TopoRefs) + hover state
//   - 3D overlay visibility toggles (BCs, Loads, Couplings, Element edges, translucency/opacity)
//   - Helpers to build a `FeaTarget` from the current viewport selection!

import { create } from "zustand";

import type { TopoIndex } from "@/topo/model";
import { refKey, type TopoRef, type Vec3 } from "@/topo/ref";
import type { FeaObject } from "@/services/simulations/feaObject";
import { inputEntityId, type InputTopo } from "@/utils/partition/inputTopo";
import { pushSnapshot, redoStep, undoStep, type HistoryStacks } from "@/utils/history/stack";
import { uniqueMeshFaces } from "@/utils/feaSetup/resolveTargets";
import {
  createEmptyFeaSetupDoc,
  isMeshPickKind,
  nextFeaItemId,
  parseFeaSetupDoc,
  type CouplingMaster,
  type FeaBc,
  type FeaCoupling,
  type FeaLoad,
  type FeaLoadCase,
  type FeaMaterial,
  type FeaPickKind,
  type FeaSetupDoc,
  type FeaTarget,
  type FeaViewLayer,
  type GeoEntityLocator,
  type MeshFaceRef,
} from "@/utils/feaSetup/types";

const HISTORY_LIMIT = 100;

export type FeaSetupTab = "bcs" | "loads" | "couplings" | "model";

type DistributiveOmit<T, K extends PropertyKey> = T extends unknown ? Omit<T, K> : never;
export type FeaLoadInput = DistributiveOmit<FeaLoad, "id"> & { readonly id?: string };

export interface FeaSetupState {
  /** Which partition run / document key this setup belongs to (mirrors `usePartitionStore.key`). */
  sourceKey: string | null;
  /** Currently open or saved ADA FEA object (`.adafea`) key & metadata, if any. */
  activeFeaObjectKey: string | null;
  activeFeaObject: FeaObject | null;
  doc: FeaSetupDoc;
  history: HistoryStacks<FeaSetupDoc>;
  dirty: boolean;
  note: string | null;

  /** Unified viewport target layer and active pick filter. */
  layer: FeaViewLayer;
  pickKind: FeaPickKind;
  activeTab: FeaSetupTab;

  /** Active picked targets awaiting assignment. */
  pickedNodes: readonly number[];
  pickedElements: readonly number[];
  pickedFaces: readonly MeshFaceRef[];
  pickedGeoRefs: readonly TopoRef[];

  /** Transient hover cues. */
  hoveredNode: number | null;
  hoveredElement: number | null;
  hoveredFace: MeshFaceRef | null;

  /** Currently focused BC / Load / Coupling ID in the inspector & 3D highlight. */
  selectedItemId: string | null;

  /** Display controls. */
  showBcs: boolean;
  showLoads: boolean;
  showCouplings: boolean;
  showElementEdges: boolean;
  translucent: boolean;
  opacity: number;

  // --- Lifecycle & persistence ---
  syncSource: (key: string | null, opts?: { name?: string; runId?: string | null; build?: string | null }) => void;
  loadDoc: (doc: FeaSetupDoc, opts?: { sourceKey?: string | null; dirty?: boolean; note?: string | null }) => void;
  loadJsonText: (text: string) => void;
  markSaved: (note?: string | null) => void;
  setNote: (note: string | null) => void;
  setActiveFeaObject: (key: string | null, obj: FeaObject | null) => void;

  // --- View & picking ---
  setLayer: (layer: FeaViewLayer) => void;
  setPickKind: (kind: FeaPickKind) => void;
  cyclePickKind: (reverse?: boolean) => void;
  setActiveTab: (tab: FeaSetupTab) => void;
  setDisplay: (patch: Partial<Pick<FeaSetupState, "showBcs" | "showLoads" | "showCouplings" | "showElementEdges" | "translucent" | "opacity">>) => void;
  setSelectedItemId: (id: string | null) => void;

  pickNode: (nodeId: number, additive?: boolean) => void;
  pickNodes: (nodeIds: readonly number[], additive?: boolean) => void;
  pickElement: (elementId: number, additive?: boolean) => void;
  pickElements: (elementIds: readonly number[], additive?: boolean) => void;
  pickMeshFace: (face: MeshFaceRef, additive?: boolean) => void;
  pickMeshFaces: (faces: readonly MeshFaceRef[], additive?: boolean) => void;
  pickGeoRef: (ref: TopoRef, additive?: boolean) => void;
  pickGeoRefs: (refs: readonly TopoRef[], additive?: boolean) => void;
  clearSelection: () => void;
  setHover: (patch: { node?: number | null; element?: number | null; face?: MeshFaceRef | null }) => void;

  // --- Document mutations (undoable) ---
  addBc: (bc: Omit<FeaBc, "id"> & { id?: string }) => FeaBc;
  updateBc: (id: string, patch: Partial<Omit<FeaBc, "id">>) => void;
  removeBc: (id: string) => void;

  addLoad: (load: FeaLoadInput) => FeaLoad;
  updateLoad: (id: string, patch: Partial<FeaLoad>) => void;
  removeLoad: (id: string) => void;

  addCoupling: (cpl: Omit<FeaCoupling, "id"> & { id?: string }) => FeaCoupling;
  updateCoupling: (id: string, patch: Partial<Omit<FeaCoupling, "id">>) => void;
  removeCoupling: (id: string) => void;

  addLoadCase: (name: string, description?: string) => FeaLoadCase;
  renameLoadCase: (id: string, name: string) => void;
  removeLoadCase: (id: string) => void;
  setActiveLoadCase: (id: string) => void;

  setMaterial: (material: FeaMaterial) => void;

  undo: () => boolean;
  redo: () => boolean;
}

const EMPTY_HISTORY: HistoryStacks<FeaSetupDoc> = { past: [], future: [] };

function commitDoc(s: FeaSetupState, next: FeaSetupDoc, extra: Partial<FeaSetupState> = {}): Partial<FeaSetupState> {
  return {
    doc: next,
    history: pushSnapshot(s.history, s.doc, HISTORY_LIMIT),
    dirty: true,
    ...extra,
  };
}

/** Build a `FeaTarget` from the current viewport selection (mesh OR geometry). Returns null when empty. */
export function buildTargetFromSelection(
  state: Pick<FeaSetupState, "layer" | "pickedNodes" | "pickedElements" | "pickedFaces" | "pickedGeoRefs">,
  partitionTopo: TopoIndex | null,
  adjustedTopo: InputTopo | null,
): FeaTarget | null {
  if (state.pickedNodes.length) return { kind: "mesh-node", nodeIds: [...state.pickedNodes] };
  if (state.pickedFaces.length) return { kind: "mesh-face", faces: uniqueMeshFaces(state.pickedFaces) };
  if (state.pickedElements.length) return { kind: "mesh-element", elementIds: [...state.pickedElements] };
  if (!state.pickedGeoRefs.length) return null;

  const source: "partition" | "adjusted" = state.layer === "adjusted" ? "adjusted" : "partition";
  const topo = source === "partition" ? partitionTopo : adjustedTopo?.index ?? null;
  const firstKind = state.pickedGeoRefs[0].kind;
  const refs = state.pickedGeoRefs.filter((r) => r.kind === firstKind);
  const ids = [...new Set(refs.map((r) => Number(r.id)).filter((n) => Number.isFinite(n)))];
  const locators: GeoEntityLocator[] = ids.map((id) => {
    const sid = source === "adjusted" && adjustedTopo ? inputEntityId(adjustedTopo, { kind: firstKind, id }) ?? undefined : undefined;
    if (firstKind === "face") {
      const f = topo?.face(id);
      return {
        id,
        point: f?.point ?? ([0, 0, 0] as Vec3),
        ...(f?.normal ? { normal: f.normal } : f?.normalAtPoint ? { normal: f.normalAtPoint } : {}),
        ...(sid ? { sid } : {}),
      };
    }
    if (firstKind === "edge") {
      const e = topo?.edge(id);
      return {
        id,
        point: e?.mid ?? ([0, 0, 0] as Vec3),
        ...(sid ? { sid } : {}),
      };
    }
    if (firstKind === "vertex") {
      const v = topo?.model.vertices.find((x) => x.id === id);
      return {
        id,
        point: v?.p ?? ([0, 0, 0] as Vec3),
        ...(sid ? { sid } : {}),
      };
    }
    const c = topo?.cell(id);
    const body = Array.isArray(c?.attrs.sources) && typeof c?.attrs.sources[0] === "string" ? (c.attrs.sources[0] as string) : c?.name;
    return {
      id,
      point: c?.point ?? ([0, 0, 0] as Vec3),
      ...(body ? { body } : {}),
    };
  });

  if (firstKind === "face") return { kind: "geo-face", source, ids, locators };
  if (firstKind === "edge") return { kind: "geo-edge", source, ids, locators };
  if (firstKind === "vertex") return { kind: "geo-vertex", source, ids, locators };
  return { kind: "geo-cell", source, ids, locators };
}

/** Build a `CouplingMaster` from a single picked mesh node or B-rep vertex, if any. */
export function buildMasterFromSelection(
  state: Pick<FeaSetupState, "layer" | "pickedNodes" | "pickedGeoRefs">,
  partitionTopo: TopoIndex | null,
  adjustedTopo: InputTopo | null,
): CouplingMaster | null {
  if (state.pickedNodes.length === 1) return { kind: "mesh-node", nodeId: state.pickedNodes[0] };
  const vRef = state.pickedGeoRefs.find((r) => r.kind === "vertex");
  if (vRef) {
    const source: "partition" | "adjusted" = state.layer === "adjusted" ? "adjusted" : "partition";
    const topo = source === "partition" ? partitionTopo : adjustedTopo?.index ?? null;
    const vid = Number(vRef.id);
    const v = topo?.model.vertices.find((x) => x.id === vid);
    const sid = source === "adjusted" && adjustedTopo ? inputEntityId(adjustedTopo, { kind: vRef.kind, id: vid }) ?? undefined : undefined;
    return {
      kind: "geo-vertex",
      source,
      id: vid,
      point: v?.p ?? [0, 0, 0],
      ...(sid ? { sid } : {}),
    };
  }
  return null;
}

export const useFeaSetupStore = create<FeaSetupState>((set, get) => ({
  sourceKey: null,
  activeFeaObjectKey: null,
  activeFeaObject: null,
  doc: createEmptyFeaSetupDoc(),
  history: EMPTY_HISTORY,
  dirty: false,
  note: null,

  layer: "mesh",
  pickKind: "element-face",
  activeTab: "bcs",

  pickedNodes: [],
  pickedElements: [],
  pickedFaces: [],
  pickedGeoRefs: [],

  hoveredNode: null,
  hoveredElement: null,
  hoveredFace: null,

  selectedItemId: null,

  showBcs: true,
  showLoads: true,
  showCouplings: true,
  showElementEdges: true,
  translucent: false,
  opacity: 0.45,

  syncSource: (key, opts) =>
    set((s) => {
      if (s.sourceKey === key) return {};
      return {
        sourceKey: key,
        doc: createEmptyFeaSetupDoc({ name: opts?.name ?? key ?? "fea-setup", runId: opts?.runId ?? null, build: opts?.build ?? null }),
        history: EMPTY_HISTORY,
        dirty: false,
        note: null,
        pickedNodes: [],
        pickedElements: [],
        pickedFaces: [],
        pickedGeoRefs: [],
        selectedItemId: null,
      };
    }),

  loadDoc: (doc, opts) =>
    set((s) => ({
      sourceKey: opts?.sourceKey !== undefined ? opts.sourceKey : s.sourceKey,
      doc,
      history: EMPTY_HISTORY,
      dirty: opts?.dirty ?? false,
      note: opts?.note !== undefined ? opts.note : null,
      selectedItemId: null,
    })),

  loadJsonText: (text) => {
    const parsed = parseFeaSetupDoc(text);
    set({
      doc: parsed,
      history: EMPTY_HISTORY,
      dirty: true,
      note: `Loaded "${parsed.name}" (${parsed.bcs.length} BCs, ${parsed.loads.length} loads, ${parsed.couplings.length} couplings)`,
      selectedItemId: null,
    });
  },

  markSaved: (note = "Saved") => set({ dirty: false, note }),
  setNote: (note) => set({ note }),
  setActiveFeaObject: (key, obj) => set({ activeFeaObjectKey: key, activeFeaObject: obj }),

  setLayer: (layer) =>
    set((s) => {
      if (s.layer === layer) return {};
      const pickKind: FeaPickKind = layer === "mesh" ? (isMeshPickKind(s.pickKind) ? s.pickKind : "element-face") : isMeshPickKind(s.pickKind) ? "face" : s.pickKind;
      return {
        layer,
        pickKind,
        pickedNodes: [],
        pickedElements: [],
        pickedFaces: [],
        pickedGeoRefs: [],
        hoveredNode: null,
        hoveredElement: null,
        hoveredFace: null,
      };
    }),

  setPickKind: (pickKind) =>
    set((s) => {
      const layer: FeaViewLayer = isMeshPickKind(pickKind) ? "mesh" : s.layer === "mesh" ? "partition" : s.layer;
      return {
        layer,
        pickKind,
        pickedNodes: [],
        pickedElements: [],
        pickedFaces: [],
        pickedGeoRefs: [],
        hoveredNode: null,
        hoveredElement: null,
        hoveredFace: null,
      };
    }),

  cyclePickKind: (reverse = false) => {
    const s = get();
    const list: readonly FeaPickKind[] = s.layer === "mesh" ? ["node", "element", "element-face"] : ["solid", "face", "edge", "vertex"];
    const i = list.indexOf(s.pickKind);
    const next = list[(i + (reverse ? list.length - 1 : 1)) % list.length];
    s.setPickKind(next);
  },

  setActiveTab: (activeTab) => set({ activeTab }),
  setDisplay: (patch) => set(patch),
  setSelectedItemId: (selectedItemId) => set({ selectedItemId }),

  pickNode: (nodeId, additive = false) =>
    set((s) => {
      const prev = additive ? [...s.pickedNodes] : [];
      const at = prev.indexOf(nodeId);
      const next = additive ? (at >= 0 ? prev.filter((x) => x !== nodeId) : [...prev, nodeId]) : [nodeId];
      return { pickedNodes: next, pickedElements: [], pickedFaces: [], pickedGeoRefs: [] };
    }),

  pickNodes: (nodeIds, additive = false) =>
    set((s) => {
      const next = additive ? [...new Set([...s.pickedNodes, ...nodeIds])] : [...new Set(nodeIds)];
      return { pickedNodes: next, pickedElements: [], pickedFaces: [], pickedGeoRefs: [] };
    }),

  pickElement: (elementId, additive = false) =>
    set((s) => {
      const prev = additive ? [...s.pickedElements] : [];
      const at = prev.indexOf(elementId);
      const next = additive ? (at >= 0 ? prev.filter((x) => x !== elementId) : [...prev, elementId]) : [elementId];
      return { pickedNodes: [], pickedElements: next, pickedFaces: [], pickedGeoRefs: [] };
    }),

  pickElements: (elementIds, additive = false) =>
    set((s) => {
      const next = additive ? [...new Set([...s.pickedElements, ...elementIds])] : [...new Set(elementIds)];
      return { pickedNodes: [], pickedElements: next, pickedFaces: [], pickedGeoRefs: [] };
    }),

  pickMeshFace: (face, additive = false) =>
    set((s) => {
      const k = `${face.element}:${face.localFace}`;
      const exists = s.pickedFaces.some((f) => `${f.element}:${f.localFace}` === k);
      const next = additive
        ? exists
          ? s.pickedFaces.filter((f) => `${f.element}:${f.localFace}` !== k)
          : [...s.pickedFaces, face]
        : [face];
      return { pickedNodes: [], pickedElements: [], pickedFaces: next, pickedGeoRefs: [] };
    }),

  pickMeshFaces: (faces, additive = false) =>
    set((s) => ({
      pickedNodes: [],
      pickedElements: [],
      pickedFaces: uniqueMeshFaces(additive ? [...s.pickedFaces, ...faces] : faces),
      pickedGeoRefs: [],
    })),

  pickGeoRef: (ref, additive = false) =>
    set((s) => {
      const k = refKey(ref);
      const sameKind = additive ? s.pickedGeoRefs.filter((r) => r.kind === ref.kind) : [];
      const exists = sameKind.some((r) => refKey(r) === k);
      const next = additive ? (exists ? sameKind.filter((r) => refKey(r) !== k) : [...sameKind, ref]) : [ref];
      return { pickedNodes: [], pickedElements: [], pickedFaces: [], pickedGeoRefs: next };
    }),

  pickGeoRefs: (refs, additive = false) =>
    set((s) => {
      const combined = additive ? [...s.pickedGeoRefs, ...refs] : [...refs];
      const seen = new Set<string>();
      const out: TopoRef[] = [];
      for (const r of combined) {
        const k = refKey(r);
        if (seen.has(k)) continue;
        seen.add(k);
        out.push(r);
      }
      return { pickedNodes: [], pickedElements: [], pickedFaces: [], pickedGeoRefs: out };
    }),

  clearSelection: () => set({ pickedNodes: [], pickedElements: [], pickedFaces: [], pickedGeoRefs: [] }),

  setHover: (patch) =>
    set((s) => ({
      hoveredNode: patch.node !== undefined ? patch.node : s.hoveredNode,
      hoveredElement: patch.element !== undefined ? patch.element : s.hoveredElement,
      hoveredFace: patch.face !== undefined ? patch.face : s.hoveredFace,
    })),

  addBc: (bc) => {
    const s = get();
    const item: FeaBc = { ...bc, id: bc.id ?? nextFeaItemId("bc", s.doc.bcs) };
    set(commitDoc(s, { ...s.doc, bcs: [...s.doc.bcs, item] }, { selectedItemId: item.id, activeTab: "bcs", note: `Added BC "${item.name}"` }));
    return item;
  },

  updateBc: (id, patch) =>
    set((s) => commitDoc(s, { ...s.doc, bcs: s.doc.bcs.map((b) => (b.id === id ? { ...b, ...patch } : b)) })),

  removeBc: (id) =>
    set((s) =>
      commitDoc(s, { ...s.doc, bcs: s.doc.bcs.filter((b) => b.id !== id) }, { selectedItemId: s.selectedItemId === id ? null : s.selectedItemId }),
    ),

  addLoad: (load) => {
    const s = get();
    const item = { ...load, id: load.id ?? nextFeaItemId("ld", s.doc.loads) } as FeaLoad;
    set(commitDoc(s, { ...s.doc, loads: [...s.doc.loads, item] }, { selectedItemId: item.id, activeTab: "loads", note: `Added load "${item.name}"` }));
    return item;
  },

  updateLoad: (id, patch) =>
    set((s) => commitDoc(s, { ...s.doc, loads: s.doc.loads.map((l) => (l.id === id ? ({ ...l, ...patch } as FeaLoad) : l)) })),

  removeLoad: (id) =>
    set((s) =>
      commitDoc(s, { ...s.doc, loads: s.doc.loads.filter((l) => l.id !== id) }, { selectedItemId: s.selectedItemId === id ? null : s.selectedItemId }),
    ),

  addCoupling: (cpl) => {
    const s = get();
    const item: FeaCoupling = { ...cpl, id: cpl.id ?? nextFeaItemId("cpl", s.doc.couplings) };
    set(
      commitDoc(s, { ...s.doc, couplings: [...s.doc.couplings, item] }, { selectedItemId: item.id, activeTab: "couplings", note: `Added coupling "${item.name}"` }),
    );
    return item;
  },

  updateCoupling: (id, patch) =>
    set((s) => commitDoc(s, { ...s.doc, couplings: s.doc.couplings.map((c) => (c.id === id ? { ...c, ...patch } : c)) })),

  removeCoupling: (id) =>
    set((s) =>
      commitDoc(s, { ...s.doc, couplings: s.doc.couplings.filter((c) => c.id !== id) }, { selectedItemId: s.selectedItemId === id ? null : s.selectedItemId }),
    ),

  addLoadCase: (name, description) => {
    const s = get();
    const lc: FeaLoadCase = { id: nextFeaItemId("lc", s.doc.loadCases), name, ...(description ? { description } : {}) };
    set(commitDoc(s, { ...s.doc, loadCases: [...s.doc.loadCases, lc], activeLoadCaseId: lc.id }));
    return lc;
  },

  renameLoadCase: (id, name) =>
    set((s) => commitDoc(s, { ...s.doc, loadCases: s.doc.loadCases.map((c) => (c.id === id ? { ...c, name } : c)) })),

  removeLoadCase: (id) =>
    set((s) => {
      if (s.doc.loadCases.length <= 1) return {};
      const loadCases = s.doc.loadCases.filter((c) => c.id !== id);
      const loads = s.doc.loads.filter((l) => l.loadCaseId !== id);
      const activeLoadCaseId = s.doc.activeLoadCaseId === id ? loadCases[0].id : s.doc.activeLoadCaseId;
      return commitDoc(s, { ...s.doc, loadCases, loads, activeLoadCaseId });
    }),

  setActiveLoadCase: (id) =>
    set((s) => (s.doc.loadCases.some((c) => c.id === id) ? { doc: { ...s.doc, activeLoadCaseId: id } } : {})),

  setMaterial: (material) => set((s) => commitDoc(s, { ...s.doc, material })),

  undo: () => {
    const s = get();
    const res = undoStep(s.history, s.doc, HISTORY_LIMIT);
    if (!res) return false;
    set({ doc: res.restored, history: res.stacks, dirty: true, note: "Undid FEA setup edit" });
    return true;
  },

  redo: () => {
    const s = get();
    const res = redoStep(s.history, s.doc, HISTORY_LIMIT);
    if (!res) return false;
    set({ doc: res.restored, history: res.stacks, dirty: true, note: "Redid FEA setup edit" });
    return true;
  },
}));
