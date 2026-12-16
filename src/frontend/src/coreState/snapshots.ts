// The core state as read-only SNAPSHOTS: what an element, a plugin or a UI shell reads instead of
// core's raw stores (`@/viewer-core/state`).
//
// Each topic has a getter (`getSelection()`, ...) for code outside React and a subscribe for the
// hooks (`./hooks`). A getter returns the SAME object until something the snapshot holds changes,
// so a hook built on it (`useSyncExternalStore`) re-renders only on a real change, and a snapshot
// can be compared by identity. Snapshots are frozen plain data: nothing in one is a store, a store
// action or a three.js object, and writing to one throws in strict mode.
//
// Which stores back a topic is this module's business, not the reader's: a store split, renamed
// or merged changes this file and no element. The shapes are the contract (`CORE_STATE_VERSION`).

import type { SelectionSnapshot } from "@/layout/windowMirrorCore";
import type { FeaManifest, FeaManifestField } from "@/services/api/fea";
import { useColorStore } from "@/state/colorLegendStore";
import { useFeaAnimationStore } from "@/state/feaAnimationStore";
import { activeToolIdOf, useMeasureStore, type MeasureTool } from "@/state/measureStore";
import { useModelState } from "@/state/modelState";
import { useObjectInfoStore } from "@/state/objectInfoStore";
import { usePluginColorScaleStore } from "@/state/pluginColorScaleStore";
import { useSceneMirrorStore } from "@/state/sceneMirrorStore";
import { scopeUrlPart, useScopeStore, type ScopeOption } from "@/state/scopeStore";
import { useSectionStore, type SectionPlane } from "@/state/sectionStore";
import { useTreeViewStore } from "@/state/treeViewStore";
import { useVisibilityStore } from "@/state/visibilityStore";
import type { ColorScale } from "@/utils/colorScale";
import type { ContourSettings } from "@/utils/scene/fea/contourScale";
import { parentLevelName } from "@/utils/tree_view/treeSelection";
import { activeViewport, onActiveViewportChange, subscribeSelection } from "@/viewport/api/viewportApi";

// ---------------------------------------------------------------------------
// The snapshot shapes
// ---------------------------------------------------------------------------

/** The selection: the window mirror's `SelectionSnapshot` (what the object info panel shows: the
 *  picked object's name, tree node, face, point and attributes) plus `count`. */
export interface CoreSelection extends Readonly<SelectionSnapshot> {
  /** How many objects are selected (the same number as `rangeCount`). */
  readonly count: number;
}

/** The models in the scene. */
export interface CoreModels {
  /** Their source names (storage keys), in load order. */
  readonly sourceNames: readonly string[];
  readonly count: number;
  /** The one last loaded (or the one the viewer treats as current), or null with none. */
  readonly current: string | null;
}

/** Hidden and shown. */
export interface CoreVisibility {
  /** Moves on every hide / show; equal versions mean nothing changed in between. */
  readonly version: number;
  /** Whether anything is hidden now; null when the viewport on screen cannot say (or there is none). */
  readonly anyHidden: boolean | null;
}

/** The tool taking the scene's clicks. */
export interface CoreActiveTool {
  /** "select" (the default: clicks select), or "measure.<tool>". More kinds are additive. */
  readonly id: string;
  readonly kind: "select" | "measure";
  /** The measure tool in hand, when `kind` is "measure". */
  readonly measureTool: MeasureTool | null;
}

/** The section planes. */
export interface CoreSection {
  readonly planes: readonly Readonly<SectionPlane>[];
  /** How many cut the model now. */
  readonly enabledCount: number;
  /** The plane the gizmo is on, or null. */
  readonly activeId: string | null;
  readonly gizmoVisible: boolean;
  readonly capsVisible: boolean;
}

/** The shown result (an FEA result session) and the colour legend that goes with it. */
export interface CoreResult {
  /** Whether a result is shown at all. The other result fields mean nothing while false. */
  readonly active: boolean;
  readonly sourceName: string | null;
  /** The result's manifest (plain JSON from the server), or null. */
  readonly manifest: Readonly<FeaManifest> | null;
  /** The shown field's manifest entry, or null. */
  readonly field: Readonly<FeaManifestField> | null;
  readonly fieldName: string | null;
  /** "magnitude" or a component name. */
  readonly reduction: string;
  readonly stepIndex: number;
  readonly stepCount: number;
  readonly colormap: string;
  readonly contour: Readonly<ContourSettings>;
  /** The surface / layer shown, for a field that has several. */
  readonly layer: string;
  readonly ipReduction: string;
  readonly colorsVisible: boolean;
  readonly pointMarkersVisible: boolean;
  /** What the colour range covers ("this case", "every combination", ...), when combinations are in play. */
  readonly scopeLabel: string | null;
  /** The colour legend: shown or not, its range, its fallback palette (no result), and a plugin's
   *  own banded scale, which replaces the result's while set. */
  readonly legend: {
    readonly visible: boolean;
    readonly min: number;
    readonly max: number;
    readonly tickCount: number;
    readonly palette: readonly (readonly number[])[];
    readonly pluginScale: Readonly<ColorScale> | null;
  };
}

/** The storage scope the user is browsing. */
export interface CoreScope {
  /** The scope, or null before the server said which ones there are. */
  readonly current: Readonly<ScopeOption> | null;
  /** Its URL form ("shared", "user:me", "project:<id>", ...). */
  readonly urlPart: string;
  /** Every scope the user can open. */
  readonly available: readonly Readonly<ScopeOption>[];
}

// ---------------------------------------------------------------------------
// A cached getter: the same object until one of its inputs is a different one.
// ---------------------------------------------------------------------------

function cached<T>(inputs: () => readonly unknown[], build: () => T): () => T {
  let last: readonly unknown[] | null = null;
  let value: T;
  return () => {
    const now = inputs();
    if (last && now.length === last.length && now.every((x, i) => Object.is(x, last![i]))) return value;
    last = now;
    value = Object.freeze(build());
    return value;
  };
}

/** Subscribe to several sources at once; one unsubscribe. */
function all(...subs: Array<(cb: () => void) => () => void>): (cb: () => void) => () => void {
  return (cb) => {
    const offs = subs.map((s) => s(cb));
    return () => offs.forEach((off) => off());
  };
}

const store =
  (s: { subscribe: (cb: () => void) => () => void }) =>
  (cb: () => void): (() => void) =>
    s.subscribe(() => cb());

// ---------------------------------------------------------------------------
// Selection
// ---------------------------------------------------------------------------

export const getSelection = cached(
  () => {
    const viewport = activeViewport();
    const mirror = useSceneMirrorStore.getState();
    return [
      useObjectInfoStore.getState(),
      viewport,
      viewport?.selectionToken?.() ?? null,
      // A pop-out window has no viewport: its count and parent level are mirrored.
      viewport ? null : mirror.rangeCount,
      viewport ? null : mirror.parentName,
      useTreeViewStore.getState().treeData,
    ];
  },
  (): CoreSelection => {
    const s = useObjectInfoStore.getState();
    const viewport = activeViewport();
    const mirror = useSceneMirrorStore.getState();
    const count = viewport ? (viewport.selectionCount?.() ?? 0) : mirror.rangeCount;
    return {
      name: s.name,
      selectedNodeId: s.selectedNodeId,
      faceIndex: s.faceIndex,
      clickCoordinate: s.clickCoordinate,
      clickedFace: s.clickedFace,
      jsonData: s.jsonData,
      fileName: s.fileName,
      rangeCount: count,
      parentName: viewport ? parentLevelName() : mirror.parentName,
      count,
    };
  },
);

export const subscribeSelectionState = all(
  store(useObjectInfoStore),
  subscribeSelection,
  store(useSceneMirrorStore),
  store(useTreeViewStore),
);

// ---------------------------------------------------------------------------
// Models
// ---------------------------------------------------------------------------

export const getModels = cached(
  () => {
    const s = useModelState.getState();
    return [s.loadedSourceNames, s.loadedSourceName];
  },
  (): CoreModels => {
    const s = useModelState.getState();
    const sourceNames = Object.freeze([...s.loadedSourceNames]);
    return { sourceNames, count: sourceNames.length, current: s.loadedSourceName };
  },
);

export const subscribeModels = store(useModelState);

// ---------------------------------------------------------------------------
// Visibility
// ---------------------------------------------------------------------------

export const getVisibility = cached(
  () => [useVisibilityStore.getState().version, useSceneMirrorStore.getState().visVersion, activeViewport()],
  (): CoreVisibility => {
    const viewport = activeViewport();
    return {
      version: useVisibilityStore.getState().version,
      anyHidden: viewport?.hasHidden ? viewport.hasHidden() : null,
    };
  },
);

export const subscribeVisibility = all(store(useVisibilityStore), store(useSceneMirrorStore), onActiveViewportChange);

// ---------------------------------------------------------------------------
// Active tool
// ---------------------------------------------------------------------------

export const getActiveTool = cached(
  () => [useMeasureStore.getState().tool],
  (): CoreActiveTool => {
    const tool = useMeasureStore.getState().tool;
    return { id: activeToolIdOf(tool), kind: tool ? "measure" : "select", measureTool: tool };
  },
);

export const subscribeActiveTool = store(useMeasureStore);

// ---------------------------------------------------------------------------
// Section
// ---------------------------------------------------------------------------

export const getSection = cached(
  () => {
    const s = useSectionStore.getState();
    return [s.planes, s.activeId, s.gizmoVisible, s.capsVisible];
  },
  (): CoreSection => {
    const s = useSectionStore.getState();
    return {
      planes: s.planes,
      enabledCount: s.planes.filter((p) => p.enabled).length,
      activeId: s.activeId,
      gizmoVisible: s.gizmoVisible,
      capsVisible: s.capsVisible,
    };
  },
);

export const subscribeSection = store(useSectionStore);

// ---------------------------------------------------------------------------
// Result
// ---------------------------------------------------------------------------

export const getResult = cached(
  () => {
    // Not `factor`: the deformation sweep moves it every frame while playing, and nothing here shows it.
    const f = useFeaAnimationStore.getState();
    const c = useColorStore.getState();
    return [
      f.sessionActive, f.sourceName, f.manifest, f.fieldName, f.reduction, f.stepIndex, f.nSteps,
      f.colormap, f.contour, f.layer, f.ipReduction, f.resultColorsVisible, f.resultPointMarkersVisible,
      f.legendScopeLabel,
      c.showLegend, c.min, c.max, c.step, c.colorPalette,
      usePluginColorScaleStore.getState().scale,
    ];
  },
  (): CoreResult => {
    const f = useFeaAnimationStore.getState();
    const c = useColorStore.getState();
    const field = f.manifest?.fields.find((candidate) => candidate.name_canonical === f.fieldName) ?? null;
    return {
      active: f.sessionActive,
      sourceName: f.sourceName,
      manifest: f.manifest,
      field,
      fieldName: f.fieldName,
      reduction: f.reduction,
      stepIndex: f.stepIndex,
      stepCount: f.nSteps,
      colormap: f.colormap,
      contour: f.contour,
      layer: f.layer,
      ipReduction: f.ipReduction,
      colorsVisible: f.resultColorsVisible,
      pointMarkersVisible: f.resultPointMarkersVisible,
      scopeLabel: f.legendScopeLabel,
      legend: Object.freeze({
        visible: c.showLegend,
        min: c.min,
        max: c.max,
        tickCount: c.step,
        palette: c.colorPalette,
        pluginScale: usePluginColorScaleStore.getState().scale,
      }),
    };
  },
);

export const subscribeResult = all(store(useFeaAnimationStore), store(useColorStore), store(usePluginColorScaleStore));

// ---------------------------------------------------------------------------
// Scope
// ---------------------------------------------------------------------------

export const getScope = cached(
  () => {
    const s = useScopeStore.getState();
    return [s.current, s.available];
  },
  (): CoreScope => {
    const s = useScopeStore.getState();
    return { current: s.current, urlPart: scopeUrlPart(s.current), available: s.available };
  },
);

export const subscribeScope = store(useScopeStore);
