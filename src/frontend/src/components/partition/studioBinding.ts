// The partition panes IN THE STUDIO VIEWPORT: the input solids, the partitioned solid and the hex
// mesh are three ordinary models (`utils/partition/studioPanes.ts`, `topo/studioGlb.ts`) loaded
// through the regular model loader, side by side in the one scene -- so they share the Studio
// renderer, materials, lighting, camera controls, section planes, selection and the selected-object
// panel with every other model. Nothing here draws by itself: everything goes through `ViewportApi`
// (both the three.js and the three.js-free viewport).
//
//   pane order    input | partition | mesh, each moved along X past the one before
//   colours       cells (and mesh blocks) by technique / plate / layers / sliver / diff
//                 (`setObjectColors`, outside the undo history: a view of the data, not an edit)
//   visibility    hidden cells hidden, ghosted cells faded (`setObjectFade`)
//   selection     the Studio selection is the source of truth for clicks; picked cells become the
//                 topology selection, and the linked objects of the other panes are marked
//                 (a plate <-> its cells, a cell <-> its mesh block). Face filter: Studio face
//                 picking off; faces, edges, vertices and Alt+click pick-through are resolved on the
//                 topology from a CLICK (`topoClick`), in the partition pane on the cells' topology and in
//                 the input pane on the input bodies' (`input_topo.glb`, stable ids). Drags are the camera's.
//   overlays      B-rep edges, seed ticks, sweep arrows, selected faces / edges / vertices
//                 (`overlays("partition")`); pane titles and id labels as plain HTML over the view, in CSS px (`labelLayout.ts`).

import { loadModel } from "@/components/viewer/sceneHelpers/loadModel";
import { useOptionsStore } from "@/state/optionsStore";
import { hexLinear, useAppearanceStore } from "@/state/appearanceStore";
import { usePartitionStore } from "@/state/partition/partitionStore";
import { useSectionStore } from "@/state/sectionStore";
import { useTreeViewStore } from "@/state/treeViewStore";
import { useViewerHistoryStore } from "@/state/viewerHistoryStore";
import { keptByClips } from "@/topo/clipTool";
import type { TopoCell, TopoIndex } from "@/topo/model";
import type { MeshVol } from "@/utils/partition/meshVol";
import { outcomeContextOf } from "@/state/partition/cellOutcomeContext";
import { cachedMeshPaneCells, elementSurfaceTriangles, elementWireframeEdges, meshedCells, meshPaneBodies, mergedEdges, pickMeshElements, type MeshElementHit, type MeshPaneCell } from "@/utils/partition/meshPane";
import { cycleLabel, pickCandidates, pixelRay, rayHits, screenNearestEdge, screenNearestVertex, verticesOfEdges } from "@/topo/pick";
import type { TopoKind, TopoRef, Vec3 } from "@/topo/ref";
import { selectedIds, topoSelectionSlices, useTopoSelection } from "@/topo/selectionStore";
import { encodeStudioGlb } from "@/topo/studioGlb";
import { cellsByColour, cellTechnique } from "@/utils/partition/cellColours";
import { arrowCells } from "@/utils/partition/showLayers";
import { entityId } from "@/utils/partition/reference";
import { bodyOf, inputEntityId } from "@/utils/partition/inputTopo";
import { clickGoesToTopology, emptyClickClears } from "@/utils/partition/pickGesture";
import { usePlaneCutStore } from "@/state/partition/planeCutStore";
import { microFaces, ownFaces, type MicroFeature } from "@/utils/partition/microFeatures";
import { useCameraControlsStore } from "@/state/cameraControlsStore";
import { drawMarquee, marqueeElement } from "@/utils/bboxSelection/marquee";
import { mouseButtonOf, selectsByDrag } from "@/utils/camera/cameraMapping";
import { boxModeOf, boxSelectTopo, pxRect, type BoxMode, type PxRect } from "@/utils/partition/paneBoxSelect";
import { facePlane } from "@/utils/partition/faceOps";
import { nearestOnScreen, planeCutPreview, pointOnPolyline } from "@/utils/partition/planeSplit";
import { locate } from "@/topo/ref";
import { clearPaneSelection } from "./partitionEditActions";
import { takeSceneClicks } from "@/viewport/api/sceneClicks";
import { cellBodies, cellIdOfName, cellNodeName, cellsOfPlates, inputBodies, meshBodies, platesOfCells } from "@/utils/partition/studioPanes";
import { pointsAlong } from "@/utils/partition/geometry";
import { createSelectionLink } from "@/utils/partition/selectionLink";
import { boxOf, creviceBox, creviceFrame, creviceOverride, markerSize, parseCrevices, WELD_FILL_COLOR, type Box } from "@/utils/partition/crevices";
import { useCreviceStore } from "@/state/partition/creviceStore";
import { useTraceStore } from "@/state/partition/traceStore";
import { useVerifyStore } from "@/state/partition/verifyStore";
import { buildVerifyLayers, type VerifyOverlayLayer } from "@/utils/partition/verifyDiff";
import { ensureTraceRun, traceContext } from "./traceContext";
import { cellsToHide } from "@/utils/partition/hideSelection";
import { EMPTY_VIEW, hideCells as hideCellsView, isolateCells, showCells } from "@/topo/displayGroups";
import { partitionViewSlices } from "@/state/partition/partitionStore";
import { recordViewerAction } from "@/utils/scene/viewerHistory";
import { setVisibilityHost, type VisibilityHost } from "@/utils/scene/visibilityActions";
import { isIgnored } from "@/utils/partition/excludes";
import { pickableCells, pickableEdges } from "@/utils/partition/pickable";
import { offsetMatrix, paneOffset } from "@/utils/partition/paneCamera";
import { sceneOffset } from "@/state/sceneFrameStore";
import { shiftSourceX } from "@/utils/scene/handlers/side_by_side";
import { describeObject, findObjectsByName } from "@/utils/tree_view/modelSource";
import { layoutLabels, renderLabels, type LabelItem } from "@/utils/partition/labelLayout";
import { matrixProjector } from "@/utils/scene/fea/labelPlacement";
import { glbBufferViews } from "@/utils/glb/glbBufferView";
import { useMeasureStore } from "@/state/measureStore";
import { measureClick, registerMeasureViewports } from "@/utils/measure/measureController";
import { activeViewport, notifyModelLoaded, notifyViewportPick, type ObjectRef, type ViewportApi } from "@/viewport/api/viewportApi";
import type { NativeScene } from "@/viewport/native/nativeScene";

export type StudioPane = "input" | "adjusted" | "partition" | "mesh" | "verify";
const ORDER: StudioPane[] = ["input", "adjusted", "partition", "mesh", "verify"];
const TITLES: Record<StudioPane, string> = { input: "Input solids", adjusted: "Adjusted solids", partition: "Partitioned solid", mesh: "Hex mesh", verify: "Verify" };
/** What is linked to the selection in the other panes is marked in the selection colour setting. */
const linkColour = (): string => useAppearanceStore.getState().selectionColor;
/** The topology selection's highlight: the selection colour setting, linear as overlays take it. */
const selColour = (): readonly [number, number, number] => hexLinear(useAppearanceStore.getState().selectionColor);
const HOVER: readonly [number, number, number] = [0.99, 0.88, 0.28];
const MAX_LABELS = 400;
const MICRO: readonly [number, number, number] = [1, 0.15, 0.85];
/** The trace modes' rows (TRACE_COLORS.touched, as RGB). */
const TRACE_RGB: readonly [number, number, number] = [0.96, 0.62, 0.04];

interface Shown {
  readonly key: string;
  readonly index: TopoIndex;
  /** Source name per pane loaded. */
  readonly sources: Partial<Record<StudioPane, string>>;
  /** World = model + offset, per pane. */
  readonly offsets: Partial<Record<StudioPane, Vec3>>;
  readonly cellRefs: Map<number, ObjectRef>;
  readonly meshRefs: Map<number, ObjectRef>;
  readonly inputRefs: Map<string, ObjectRef>;
  readonly adjustedRefs: Map<string, ObjectRef>;
}

/**
 * WHERE THE PANES ARE DRAWN. Two arrangements of the same Studio renderer:
 *  - "panes": three windows, each an instance of Studio's WebGPU viewport (`NativeScene` with its
 *    `ViewportApi`), made by `PartitionPanes.tsx` when the viewer draws with WebGPU;
 *  - "main": the one Studio viewport on screen (whichever backend it runs -- the three.js / WebGL
 *    viewport, the fallback), the three models side by side in its scene.
 */
export interface PaneTarget {
  readonly api: ViewportApi;
  /** The pane's own scene (pane mode): what its model is loaded into. */
  readonly scene?: NativeScene;
}
let paneTargets: Partial<Record<StudioPane, PaneTarget>> | null = null;
let loadSeq = 0;
let rebind: (() => void) | null = null;

/** The viewport a pane is drawn by. */
function apiOf(p: StudioPane): ViewportApi | null {
  return paneTargets ? (paneTargets[p]?.api ?? null) : activeViewport();
}

/** The view a pane is drawn by (its window's, or the one Studio view). */
export function paneViewport(p: StudioPane): ViewportApi | null {
  return apiOf(p);
}

/** The viewports in use, each once. */
function apis(): ViewportApi[] {
  return [...new Set(ORDER.map(apiOf).filter((a): a is ViewportApi => !!a))];
}

/** Draw the panes in windows of their own (`targets`), or back in the Studio viewport (null). */
export function setPaneTargets(targets: Partial<Record<StudioPane, PaneTarget>> | null, opts: { reload?: boolean } = {}): void {
  if (targets === paneTargets) return;
  if (shown) hideFromStudio();
  paneTargets = targets;
  rebind?.();
  if (opts.reload !== false && usePartitionStore.getState().index) void showInStudio();
}

/**
 * Shift+H in the partition mode: hide the selection in every pane that holds part of it. Cells
 * (picked, or the cells of picked faces, or a picked plate's cells) through the partition view
 * state, so the partition and mesh panes hide them together and "All" brings them back; input
 * bodies through the input pane's own hide. Returns whether anything was hidden.
 */
export function hideSelectionInPanes(): boolean {
  const s = usePartitionStore.getState();
  if (!s.index) return false;
  const cells = cellsToHide(s.index, useTopoSelection.getState().items);
  let any = false;
  if (cells.length) {
    s.setView(hideCellsView(s.view, cells));
    any = true;
  }
  for (const [pane, refsMap] of [["input", shown?.inputRefs], ["adjusted", shown?.adjustedRefs]] as const) {
    const vp = apiOf(pane);
    if (vp && shown?.sources[pane] && refsMap && s.inputSelection.length) {
      const refs = s.inputSelection.map((n) => refsMap.get(n)).filter((r): r is ObjectRef => !!r);
      if (refs.length) {
        vp.hide(refs);
        any = true;
      }
    }
  }
  return any;
}

/** Show what was hidden: in one pane, or in all of them (and every cell). */
export function showAllInPanes(pane?: StudioPane): void {
  const s = usePartitionStore.getState();
  if (!pane || (pane !== "input" && pane !== "adjusted")) s.setView(EMPTY_VIEW);
  for (const p of pane ? [pane] : ORDER) {
    const vp = apiOf(p);
    const refs = p === "input" ? [...(shown?.inputRefs.values() ?? [])] : p === "adjusted" ? [...(shown?.adjustedRefs.values() ?? [])] : [];
    if (vp && refs.length) vp.show(refs);
  }
}

/** The input bodies shown in the input pane, by name. */
export function inputBodyNames(): string[] {
  return shown ? [...shown.inputRefs.keys()] : [];
}

export function studioArrangement(): "panes" | "main" {
  return paneTargets ? "panes" : "main";
}

/** Take a pane's model rows off the Scene tree (a pane scene holds its model itself). */
function dropTreeRoots(sourceName: string): void {
  const ts = useTreeViewStore.getState();
  const td = ts.treeData;
  if (!td) return;
  if (td.source_name === sourceName) return ts.clearTreeData({ keepPending: true });
  if (!Array.isArray(td.children)) return;
  const remaining = td.children.filter((c) => c.source_name !== sourceName);
  if (remaining.length === td.children.length) return;
  if (remaining.length) ts.setTreeData({ ...td, children: remaining });
  else ts.clearTreeData({ keepPending: true });
}

function unloadPane(p: StudioPane, sourceName: string): void {
  const t = paneTargets?.[p];
  if (t?.scene) {
    t.api.unloadSource(sourceName);
    dropTreeRoots(sourceName);
  } else activeViewport()?.unloadSource(sourceName);
}

let shown: Shown | null = null;
/** The selection sync's rules: no echo of our own writes, reads after a change is whole. */
const link = createSelectionLink();
let cycle: { candidates: TopoRef[]; index: number } | null = null;

/** Run `fn` without recording viewer undo steps: a derived view, not a user action. */
function quietly<T>(fn: () => T): T {
  const h = useViewerHistoryStore;
  const was = h.getState().applying;
  h.setState({ applying: true });
  try {
    return fn();
  } finally {
    h.setState({ applying: was });
  }
}

const slug = (key: string) => key.replace(/[^A-Za-z0-9._-]+/g, "_").slice(-80);

/** The source names the panes of `key` load under. */
export function paneSources(key: string): Record<StudioPane, string> {
  const s = slug(key);
  return {
    input: `partition/${s}/input.glb`,
    adjusted: `partition/${s}/adjusted.glb`,
    partition: `partition/${s}/cells.glb`,
    mesh: `partition/${s}/mesh.glb`,
    verify: `partition/${s}/verify.glb`,
  };
}

/** A 12-triangle axis-aligned box for the verify pane's hidden bounds anchor (camera fit & sync). */
function boundsBoxSoup(b: readonly [number, number, number, number, number, number]): Float32Array {
  const [x0, y0, z0, x1, y1, z1] = b;
  const v: [number, number, number][] = [
    [x0, y0, z0], [x1, y0, z0], [x1, y1, z0], [x0, y1, z0],
    [x0, y0, z1], [x1, y0, z1], [x1, y1, z1], [x0, y1, z1],
  ];
  const tris = [
    [0, 2, 1], [0, 3, 2], [4, 5, 6], [4, 6, 7],
    [0, 1, 5], [0, 5, 4], [1, 2, 6], [1, 6, 5],
    [2, 3, 7], [2, 7, 6], [3, 0, 4], [3, 4, 7],
  ];
  const out = new Float32Array(tris.length * 9);
  for (let i = 0; i < tris.length; i++) {
    const [a, c, d] = tris[i];
    out.set(v[a], i * 9);
    out.set(v[c], i * 9 + 3);
    out.set(v[d], i * 9 + 6);
  }
  return out;
}

async function waitForRows(sourceName: string, names: string[], tries = 40): Promise<ObjectRef[]> {
  for (let i = 0; i < tries; i++) {
    const found = findObjectsByName(names, { sourceName });
    if (found.length) return found.map((f) => ({ model: f.model, id: f.id }));
    await new Promise((r) => setTimeout(r, 100));
  }
  return [];
}

/** Load (or reload) the open partition's panes into the Studio viewport. */
export async function showInStudio(): Promise<void> {
  const s = usePartitionStore.getState();
  if (!s.index || !s.key || !apis().length) return;
  const index = s.index;
  const sources = paneSources(s.key);
  // Drop panes of another partition, and panes switched off.
  for (const [p, old] of Object.entries(shown?.sources ?? {}) as [StudioPane, string][]) if (old && !Object.values(sources).includes(old)) unloadPane(p, old);
  for (const p of ORDER) if (!s.panes[p] || (p === "mesh" && !s.meshGlb && !s.meshVol) || (p === "adjusted" && !s.adjustedGlb)) unloadPane(p, sources[p]);

  const name = s.doc?.name ?? "partition";
  const overrides = s.replay?.cells ?? new Map();
  const glbs: Partial<Record<StudioPane, Uint8Array>> = {};
  const bodies = inputBodies(s.inputGlb, index, s.result, s.feed?.report?.bodies);
  const colorByName = new Map(bodies.map((b) => [b.name, b.color]));
  const adjBodies = s.adjustedGlb
    ? inputBodies(s.adjustedGlb, index, s.result, s.feed?.report?.bodies).map((b) => ({ ...b, color: colorByName.get(b.name) ?? b.color }))
    : [];
  if (s.panes.input) glbs.input = encodeStudioGlb(bodies, { rootName: `${TITLES.input} - ${name}`, assemblyGuid: `partition-${slug(s.key)}-input` });
  if (s.panes.adjusted && adjBodies.length) glbs.adjusted = encodeStudioGlb(adjBodies, { rootName: `${TITLES.adjusted} - ${name}`, assemblyGuid: `partition-${slug(s.key)}-adjusted` });
  // The elements of the volume mesh (mesh.vol.bin), else the surface triangles of mesh.glb.
  const paneCells = s.meshVol ? meshCellsOf(s.meshVol) : null;
  const meshList = paneCells ? meshPaneBodies(paneCells) : s.meshGlb ? meshBodies(s.meshGlb) : [];
  if (s.panes.mesh && meshList.length) glbs.mesh = encodeStudioGlb(meshList, { rootName: `${TITLES.mesh} - ${name}`, assemblyGuid: `partition-${slug(s.key)}-mesh` });
  if (s.panes.partition) glbs.partition = encodeStudioGlb(cellBodies(index, overrides), { rootName: `${TITLES.partition} - ${name}`, assemblyGuid: `partition-${slug(s.key)}-cells` });

  // The cells last: the face-picking switch follows the last model loaded, and the cells carry
  // the face ranges.
  const loadOrder: StudioPane[] = ["input", "adjusted", "mesh", "partition"];
  for (const p of loadOrder) {
    const bytes = glbs[p];
    if (!bytes) continue;
    const displayName = `${TITLES[p]} - ${name}`;
    const t = paneTargets?.[p];
    if (t?.scene) {
      // A pane of its own: the model replaces what its scene shows, and the panels (Scene tree,
      // Properties) are told as the Studio WebGPU viewport tells them.
      const key = `partition-${p}-${++loadSeq}`;
      dropTreeRoots(sources[p]);
      // Panes that draw their own B-rep or mesh edges skip the renderer's redundant feature-edge extraction.
      const ownEdges = p === "partition" || p === "mesh" || (p === "input" && !!s.inputTopo) || (p === "adjusted" && !!s.adjustedTopo);
      t.scene.load(bytes, key, { sourceName: sources[p], translate: true, ...(ownEdges ? { featureEdgeAngleDeg: 0 } : {}) });
      const extras = t.scene.parsedExtras;
      notifyModelLoaded({
        added: true,
        model: key,
        sourceName: sources[p],
        displayName,
        sceneExtras: extras ? "" : t.scene.sceneExtras,
        ...(extras ? { extras } : {}),
        adaExtData: t.scene.adaExtData,
        bufferView: glbBufferViews(bytes),
      });
    } else if (!paneTargets) {
      await loadModel({ sourceName: sources[p], displayName, bytes: { from: "bytes", bytes }, placement: "replaceSource", autoFitOverride: false });
    }
  }

  // The Verify pane in WebGPU pane mode: load a tiny hidden bounding-box anchor so `fitAll`,
  // `resetCamera`, orbit speed, and `linkCameras` align seamlessly with sibling panes without
  // cluttering the Scene tree or drawing over the verify diff layers.
  const verifyTarget = paneTargets?.verify;
  if (s.panes.verify && verifyTarget?.scene) {
    const anchorKey = `partition-verify-${++loadSeq}`;
    const anchorGlb = encodeStudioGlb(
      [{ name: "verify:bounds", positions: boundsBoxSoup(index.bounds), color: [0.5, 0.5, 0.5] }],
      { rootName: `${TITLES.verify} - ${name}`, assemblyGuid: `partition-${slug(s.key)}-verify` },
    );
    dropTreeRoots(sources.verify);
    verifyTarget.scene.load(anchorGlb, anchorKey, { sourceName: sources.verify, translate: true, featureEdgeAngleDeg: 0 });
    quietly(() => verifyTarget.api.hide([{ model: anchorKey, id: "1" }]));
  }

  // In the one Studio viewport: side by side along X, in pane order.
  const b = index.bounds;
  const step = (b[3] - b[0]) * 1.25 || 1;
  const placed = ORDER.filter((p) => glbs[p] && apiOf(p));
  if (!paneTargets) placed.forEach((p, i) => shiftSourceX(sources[p], i * step, activeViewport()));

  const cellNames = index.model.cells.map((c) => cellNodeName(c.id));
  const cellRefs = new Map<number, ObjectRef>();
  const meshRefs = new Map<number, ObjectRef>();
  const inputRefs = new Map<string, ObjectRef>();
  const adjustedRefs = new Map<string, ObjectRef>();
  const offsets: Partial<Record<StudioPane, Vec3>> = {};
  for (const p of placed) {
    if (p === "input" || p === "adjusted") {
      const list = p === "input" ? bodies : adjBodies;
      const target = p === "input" ? inputRefs : adjustedRefs;
      await waitForRows(sources[p], list.slice(0, 1).map((x) => x.name));
      for (const f of findObjectsByName(list.map((x) => x.name), { sourceName: sources[p] })) target.set(f.name, { model: f.model, id: f.id });
    } else if (p === "mesh" || p === "partition") {
      const names = p === "mesh" ? meshList.map((m) => m.name) : cellNames;
      await waitForRows(sources[p], names.slice(0, 1));
      for (const f of findObjectsByName(names, { sourceName: sources[p] })) {
        const id = cellIdOfName(f.name);
        if (id !== null) (p === "mesh" ? meshRefs : cellRefs).set(id, { model: f.model, id: f.id });
      }
    }
  }
  // Where each pane's model coordinates are in the world: a cell's (or body's) drawn centre
  // against its own box centre.
  const centreOf = (pos: Float32Array): Vec3 => {
    const lo = [Infinity, Infinity, Infinity];
    const hi = [-Infinity, -Infinity, -Infinity];
    for (let i = 0; i < pos.length; i++) {
      lo[i % 3] = Math.min(lo[i % 3], pos[i]);
      hi[i % 3] = Math.max(hi[i % 3], pos[i]);
    }
    return [(lo[0] + hi[0]) / 2, (lo[1] + hi[1]) / 2, (lo[2] + hi[2]) / 2];
  };
  const firstCell = index.model.cells[0];
  for (const p of placed) {
    let ref: ObjectRef | undefined;
    let model: Vec3 | null = null;
    if (p === "input" || p === "adjusted") {
      const body = p === "input" ? bodies[0] : adjBodies[0];
      ref = body ? (p === "input" ? inputRefs : adjustedRefs).get(body.name) : undefined;
      model = body ? centreOf(body.positions) : null;
    } else if (p === "mesh" && meshList[0]) {
      ref = meshRefs.get(cellIdOfName(meshList[0].name) ?? -1);
      model = centreOf(meshList[0].positions);
    } else if (firstCell) {
      ref = cellRefs.get(firstCell.id);
      model = centreOf(firstCell.positions);
    }
    // World = model + offset: the pane scene's own offset in a window of its own; the scene
    // frame's offset plus the pane's shift in the one Studio view. Read from where the viewport
    // placed the model, never estimated from a drawn box (an object's box centre is not its own).
    const own = paneTargets?.[p]?.scene;
    offsets[p] = own ? paneOffset(own.sceneOffset) : paneOffset(sceneOffset(), placed.indexOf(p) * step);
    void ref;
    void model;
  }
  if (s.panes.verify && apiOf("verify")) {
    const own = paneTargets?.verify?.scene;
    offsets.verify = own ? paneOffset(own.sceneOffset) : paneOffset(sceneOffset(), placed.length * step);
  }

  shown = { key: s.key, index, sources, offsets, cellRefs, meshRefs, inputRefs, adjustedRefs };
  meshPaneDrawn = null;
  applyStyle();
  applyOverlays();
  applyVerifyOverlays();
  for (const api of apis()) api.fitAll();
}

/** Remove the panes from the viewport (leaving the partition mode, closing the partition). */
export function hideFromStudio(): void {
  if (shown) {
    for (const [p, src] of Object.entries(shown.sources) as [StudioPane, string][]) if (src) unloadPane(p, src);
    for (const vp of apis()) {
      vp.overlays("partition").clear();
      vp.overlays("partition-selection").clear();
      vp.overlays("partition-hover").clear();
      vp.overlays("input-topo").clear();
      vp.overlays("input-selection").clear();
      vp.overlays("input-hover").clear();
      vp.overlays("adjusted-topo").clear();
      vp.overlays("adjusted-selection").clear();
      vp.overlays("adjusted-hover").clear();
      vp.overlays("face-ops").clear();
      vp.overlays("quality").clear();
      vp.overlays("quality-pick").clear();
      vp.overlays("element-pick").clear();
      vp.overlays("element-hover").clear();
      vp.overlays("mesh-pane").clear();
      vp.overlays("verify").clear();
      labelLayers.get(vp)?.remove();
      labelLayers.delete(vp);
      baseLabelSets.delete(vp);
      labelSets.delete(vp);
      vp.setObjectMarks?.(new Map());
      vp.setObjectFade?.(null);
      vp.setTransparentView?.(null);
    }
  }
  shown = null;
  meshPaneDrawn = null;
}

/** Colours, hidden and ghosted cells, from the partition store. */
/** Ignored input bodies while "Select ignored" is on: solid, pickable, in this grey. */
export const IGNORED_COLOUR = "#8a8f98";

export function applyStyle(): void {
  const s = usePartitionStore.getState();
  if (!shown || !s.index || s.index !== shown.index) return;
  const input = { index: s.index, choice: s.colourBy, overrides: s.replay?.cells ?? new Map(), fallback: s.doc?.options.mesh?.fallback, diff: s.feed?.diff ?? null, classes: s.cellClasses, outcome: outcomeContextOf(s), highlight: traceContext(s)?.highlight ?? null };
  const all = s.index.model.cells.map((c) => c.id);
  // The partition pane's cells and the mesh pane's blocks, each on the viewport drawing it.
  const fades = new Map<ViewportApi, Map<string, Set<string>>>();
  for (const [pane, refs] of [["partition", shown.cellRefs], ["mesh", shown.meshRefs]] as const) {
    const vp = apiOf(pane);
    const src = shown.sources[pane];
    if (!vp || !src || !refs.size) continue;
    const refsOf = (ids: number[]) => ids.map((id) => refs.get(id)).filter((r): r is ObjectRef => !!r);
    quietly(() => {
      vp.setObjectColors(refsOf(all), null);
      for (const [colour, ids] of cellsByColour(input, all)) vp.setObjectColors(refsOf(ids), colour);
      vp.show(refsOf(all));
      const hidden = all.filter((id) => s.view.hidden.has(id));
      if (hidden.length) vp.hide(refsOf(hidden));
    });
    if (s.view.ghost.size) {
      const keep = fades.get(vp) ?? fades.set(vp, new Map()).get(vp)!;
      keep.set(src, new Set(all.filter((id) => !s.view.ghost.has(id)).map((id) => refs.get(id)?.id).filter((x): x is string => !!x)));
    }
  }
  // Ignored input bodies (the feed's excludes.json). Faded in the input pane: the renderer's fade
  // draws them see-through with no feature edges, and out of the pick, on both backends. With
  // "Select ignored" on they are drawn solid in IGNORED_COLOUR instead, edges and all, and pickable.
  const inputApi = apiOf("input");
  const ignored = s.excludes ?? [];
  if (inputApi && shown.sources.input && shown.inputRefs.size) {
    const ignoredRefs = [...shown.inputRefs].filter(([name]) => ignored.length && isIgnored(ignored, name)).map(([, r]) => r);
    quietly(() => {
      inputApi.setObjectColors([...shown!.inputRefs.values()], null);
      if (s.selectIgnored && ignoredRefs.length) inputApi.setObjectColors(ignoredRefs, IGNORED_COLOUR);
    });
    if (!s.selectIgnored && ignoredRefs.length) {
      const out = new Set(ignoredRefs.map((r) => r.id));
      const keepIds = new Set([...shown.inputRefs.values()].map((r) => r.id).filter((id) => !out.has(id)));
      (fades.get(inputApi) ?? fades.set(inputApi, new Map()).get(inputApi)!).set(shown.sources.input, keepIds);
    }
  }
  // The mesh-quality inspector colours the elements itself: the pane's own objects fade away.
  const qt = qualityFade ? qualityTarget() : null;
  if (qt?.covers) (fades.get(qt.vp) ?? fades.set(qt.vp, new Map()).get(qt.vp)!).set(qt.covers, new Set());
  for (const vp of apis()) vp.setObjectFade?.(fades.has(vp) ? { keep: fades.get(vp)!, opacity: qt?.covers && vp === qt.vp ? 0.08 : 0.15 } : null);
  applyTransparentView();
}

/** Fast-path translucency/opacity update without re-colouring cells or rebuilding B-rep overlays. */
function applyTransparentView(): void {
  const s = usePartitionStore.getState();
  if (!shown || !s.index || s.index !== shown.index) return;
  const qt = qualityFade ? qualityTarget() : null;
  if (s.translucent && s.opacity < 0.995) {
    const tViews = new Map<ViewportApi, Map<string, Set<string>>>();
    for (const pane of ORDER) {
      if (pane === "verify") continue;
      const vp = apiOf(pane);
      const src = shown.sources[pane];
      if (!vp || !src) continue;
      if (qt?.covers === src && qt.vp === vp) continue;
      const keep = tViews.get(vp) ?? tViews.set(vp, new Map()).get(vp)!;
      keep.set(src, new Set());
    }
    for (const vp of apis()) {
      const keep = tViews.get(vp);
      vp.setTransparentView?.(keep?.size ? { keep, opacity: s.opacity } : null);
    }
  } else {
    for (const vp of apis()) vp.setTransparentView?.(null);
  }
}

const translate = (o: Vec3 | undefined): number[] | null => (o ? offsetMatrix(o) : null);

// --- the mesh pane: element edges and the unmeshed cells -----------------------------------------

/** The mesh pane's cells of a volume mesh (shared WeakMap cache per MeshVol). */
function meshCellsOf(vol: MeshVol): MeshPaneCell[] {
  return cachedMeshPaneCells(vol);
}

/** What the mesh pane's overlay was last drawn from: redrawn only when one of these changes (not on
 *  every hover). */
let meshPaneDrawn: { vp: ViewportApi; vol: MeshVol | null; index: TopoIndex; hidden: ReadonlySet<number>; edges: boolean; ghost: boolean; off: Vec3 | undefined } | null = null;

const MESH_EDGE_COLOUR = [0.08, 0.09, 0.11] as const;
const GHOST_COLOUR = [0.55, 0.62, 0.75] as const;

/** The element edges (one merged buffer) over the mesh pane's shaded elements, and the cells the
 *  mesh has no elements for as a faint ghost (Show: "Mesh edges", "Unmeshed"). */
function applyMeshPaneOverlays(): void {
  const vp = apiOf("mesh");
  const s = usePartitionStore.getState();
  if (!vp || !shown || !s.index || s.index !== shown.index || !shown.offsets.mesh) {
    if (meshPaneDrawn) meshPaneDrawn.vp.overlays("mesh-pane").clear();
    meshPaneDrawn = null;
    return;
  }
  const next = { vp, vol: s.meshVol, index: s.index, hidden: s.view.hidden, edges: s.show.meshEdges, ghost: s.show.unmeshed, off: shown.offsets.mesh };
  const d = meshPaneDrawn;
  if (d && d.vp === next.vp && d.vol === next.vol && d.index === next.index && d.hidden === next.hidden && d.edges === next.edges && d.ghost === next.ghost && d.off === next.off) return;
  meshPaneDrawn = next;
  const layer = vp.overlays("mesh-pane");
  layer.clear();
  if (!s.meshVol) return;
  const matrix = translate(shown.offsets.mesh);
  const cells = meshCellsOf(s.meshVol);
  if (next.edges) {
    const segments = mergedEdges(cells, (c) => !s.view.hidden.has(c));
    // `depthWrite: false` keeps edges in the blended render-order pass (renderOrder 60) after the
    // quality colour overlay (renderOrder 20..25), on both WebGPU and three.js.
    if (segments.length) layer.addLines({ segments, color: MESH_EDGE_COLOUR, widthPx: 1, depthWrite: false, matrix, fitted: false, clipped: true, renderOrder: 60 });
  }
  if (next.ghost) {
    const meshed = meshedCells(s.meshVol);
    const ghost = s.index.model.cells.filter((c) => !meshed.has(c.id) && !s.view.hidden.has(c.id));
    let n = 0;
    for (const c of ghost) n += c.positions.length;
    if (n) {
      const positions = new Float32Array(n);
      let at = 0;
      for (const c of ghost) {
        positions.set(c.positions, at);
        at += c.positions.length;
      }
      layer.addMesh({ positions, indices: Uint32Array.from({ length: n / 3 }, (_, k) => k), color: GHOST_COLOUR, opacity: 0.12, depthWrite: false, matrix, fitted: false, clipped: true, renderOrder: 5 });
    }
  }
}

/** Highlight the selected and hovered finite element(s) in the Mesh pane (faces + bold edges). */
function applyElementOverlays(): void {
  for (const vp of apis()) {
    vp.overlays("element-pick").clear();
    vp.overlays("element-hover").clear();
  }
  const vp = apiOf("mesh");
  const s = usePartitionStore.getState();
  const off = shown?.offsets.mesh;
  if (!vp || !shown || !s.meshVol || !off) return;
  const matrix = translate(off);
  const drawElem = (layerName: "element-pick" | "element-hover", el: number, color: readonly [number, number, number], edgeColor: readonly [number, number, number], opacity: number, widthPx: number, baseOrder: number) => {
    const layer = vp.overlays(layerName);
    const tris = elementSurfaceTriangles(s.meshVol!, el);
    if (tris.length) {
      layer.addMesh({ positions: tris, indices: Uint32Array.from({ length: tris.length / 3 }, (_, k) => k), color, opacity, onTop: true, matrix, fitted: false, renderOrder: baseOrder });
    }
    const edges = elementWireframeEdges(s.meshVol!, el);
    if (edges.length) {
      layer.addLines({ segments: edges, color: edgeColor, widthPx, onTop: true, matrix, fitted: false, renderOrder: baseOrder + 1 });
    }
  };
  if (s.selectedElement) {
    drawElem("element-pick", s.selectedElement.element, [0.08, 0.78, 1], [0.1, 0.95, 1], 0.5, 3, 70);
  }
  if (s.hoveredElement !== null && s.hoveredElement !== s.selectedElement?.element) {
    drawElem("element-hover", s.hoveredElement, HOVER, HOVER, 0.25, 2.5, 68);
  }
}

/** Edges, seeds, sweep arrows and the topology selection drawn over the partition pane; pane
 *  titles and id labels. */
export function applyOverlays(): void {
  const vp = apiOf("partition");
  const s = usePartitionStore.getState();
  applyMeshPaneOverlays();
  applyElementOverlays();
  const inputLabels = applyBodyTopoOverlays("input");
  const adjustedLabels = applyBodyTopoOverlays("adjusted");
  if (!vp || !shown || !s.index || s.index !== shown.index) {
    for (const [pane, labels] of [["input", inputLabels], ["adjusted", adjustedLabels]] as const) {
      const pvp = apiOf(pane);
      if (pvp) {
        labelSets.set(pvp, labels);
        drawLabels(pvp);
      }
    }
    return;
  }
  const index = s.index;
  const layer = vp.overlays("partition");
  layer.clear();
  const off = shown.offsets.partition;
  const matrix = translate(off);
  const shownCells = new Set(index.model.cells.filter((c) => !s.view.hidden.has(c.id) && !s.view.ghost.has(c.id)).map((c) => c.id));
  const edgeIds = index.model.edges.filter((e) => e.faces.some((f) => (index.face(f)?.cells ?? []).some((c) => shownCells.has(c)))).map((e) => e.id);
  const edgeIdSet = new Set(edgeIds);

  if (shown.sources.partition) {
    // B-rep edges of the shown cells. In translucent mode, always show edges and separate internal
    // partition edges (shared by >= 2 cells) from exterior edges so internal alignments stand out.
    if (s.show.edges || s.translucent) {
      const extSeg: number[] = [];
      const intSeg: number[] = [];
      for (const id of edgeIds) {
        const edge = index.edge(id)!;
        const p = edge.polyline;
        const internal = s.translucent && edge.faces.some((f) => (index.face(f)?.cells.length ?? 0) >= 2);
        const dst = internal ? intSeg : extSeg;
        for (let i = 0; i + 5 < p.length; i += 3) dst.push(p[i], p[i + 1], p[i + 2], p[i + 3], p[i + 4], p[i + 5]);
      }
      if (extSeg.length) layer.addLines({ segments: new Float32Array(extSeg), color: [0.08, 0.09, 0.1], widthPx: 1, clipped: true, matrix, fitted: false });
      if (intSeg.length) layer.addLines({ segments: new Float32Array(intSeg), color: [0.02, 0.3, 0.46], widthPx: 1.5, clipped: true, matrix, fitted: false });
    }
    // Seed ticks: free seeds blue, constrained red.
    const free: number[] = [];
    const pinned: number[] = [];
    for (const [id, seed] of s.show.seeds ? (s.replay?.seeds ?? []) : []) {
      if (!edgeIdSet.has(id)) continue;
      for (const pt of pointsAlong(index.edge(id)!.polyline, seed.n)) (seed.constraint === "free" ? free : pinned).push(...pt);
    }
    if (free.length) layer.addPoints({ positions: new Float32Array(free), color: [0.08, 0.4, 0.75], sizePx: 5, clipped: true, matrix, fitted: false });
    if (pinned.length) layer.addPoints({ positions: new Float32Array(pinned), color: [0.72, 0.11, 0.11], sizePx: 8, clipped: true, matrix, fitted: false });
    // Sweep arrows (a shaft and two barbs): on swept cells when the Show group asks for them; while
    // the cell check colours the cells, on the selected cells (the check's own direction).
    const arrows: number[] = [];
    const scale = Math.hypot(index.bounds[3] - index.bounds[0], index.bounds[4] - index.bounds[1], index.bounds[5] - index.bounds[2]);
    const checking = s.colourBy === "check";
    const dirOf = (c: TopoCell): Vec3 | null | undefined => (checking ? (s.cellClasses?.get(c.id)?.sweep_dir ?? null) : (c.attrs.sweep_dir as Vec3 | null | undefined));
    const selCells = new Set(selectedIds(useTopoSelection.getState().items, index.model.owner, "solid"));
    const withArrow = new Set(
      arrowCells(
        index.model.cells.filter((c) => shownCells.has(c.id)).map((c) => ({ id: c.id, swept: checking ? !!dirOf(c) : cellTechnique(index, s.replay?.cells ?? new Map(), c.id) === "sweep" })),
        { arrows: s.show.arrows, checking, selected: selCells },
      ),
    );
    for (const c of index.model.cells) {
      if (!withArrow.has(c.id)) continue;
      const d = dirOf(c);
      if (!d) continue;
      const len = Math.max(Number(c.attrs.thickness ?? 0), scale * 0.03);
      const a: Vec3 = [c.point[0] - (d[0] * len) / 2, c.point[1] - (d[1] * len) / 2, c.point[2] - (d[2] * len) / 2];
      const tip: Vec3 = [a[0] + d[0] * len, a[1] + d[1] * len, a[2] + d[2] * len];
      arrows.push(...a, ...tip);
      // Barbs in a plane containing the arrow.
      const side: Vec3 = Math.abs(d[2]) < 0.9 ? [0, 0, 1] : [1, 0, 0];
      for (const sgn of [1, -1]) arrows.push(...tip, tip[0] - d[0] * len * 0.3 + side[0] * sgn * len * 0.15, tip[1] - d[1] * len * 0.3 + side[1] * sgn * len * 0.15, tip[2] - d[2] * len * 0.3 + side[2] * sgn * len * 0.15);
    }
    if (arrows.length) layer.addLines({ segments: new Float32Array(arrows), color: [0.36, 0.25, 0.22], widthPx: 2, clipped: true, matrix, fitted: false });

    // Micro-features (the Show group's "Micro-features"): faces bright, edges thick, vertex pairs
    // joined by a short line -- on top, so a face microns wide is still seen.
    if (s.show.micro && s.micro?.length) {
      const tri: number[] = [];
      for (const f of microFaces(s.micro, index)) {
        const first = index.faceRanges(f)[0];
        if (!first) continue;
        const p = index.cell(first.cell)!.positions;
        for (let k = first.range.start * 9; k < (first.range.start + first.range.count) * 9; k++) tri.push(p[k]);
      }
      if (tri.length) layer.addMesh({ positions: new Float32Array(tri), indices: Uint32Array.from({ length: tri.length / 3 }, (_, i) => i), color: MICRO, opacity: 0.85, onTop: true, matrix, fitted: false, renderOrder: 8 });
      const mseg: number[] = [];
      const mpts: number[] = [];
      for (const m of s.micro) {
        for (const e of m.edges) {
          const p = index.edge(e)?.polyline ?? new Float32Array(0);
          for (let i = 0; i + 5 < p.length; i += 3) mseg.push(p[i], p[i + 1], p[i + 2], p[i + 3], p[i + 4], p[i + 5]);
        }
        const vs = m.vertices.map((id) => index.model.vertices.find((v) => v.id === id)?.p).filter((p): p is Vec3 => !!p);
        if (vs.length >= 2) mseg.push(...vs[0], ...vs[1]);
        if (!ownFaces(m).length && !m.edges.length && m.locator) mpts.push(...m.locator);
      }
      if (mseg.length) layer.addLines({ segments: new Float32Array(mseg), color: MICRO, widthPx: 4, onTop: true, matrix, fitted: false, renderOrder: 9 });
      if (mpts.length) layer.addPoints({ positions: new Float32Array(mpts), color: MICRO, sizePx: 9, onTop: true, matrix, fitted: false, renderOrder: 9 });
    }

    // Cuts queued for the engine (the draft could not split them): their section stays drawn on the
    // cells -- translucent, with its outline -- so a pending cut is seen, not only listed.
    const outcomes = new Map((s.replay?.outcomes ?? []).map((o) => [o.id, o.status]));
    const qcap: number[] = [];
    const qlines: number[] = [];
    for (const f of s.doc?.journal ?? []) {
      if (!f.enabled || f.op !== "partition_cells_by_plane" || outcomes.get(f.id) !== "pending") continue;
      const p = f.params as { point?: unknown; normal?: unknown; cells?: { locator?: unknown }[] };
      if (!Array.isArray(p.point) || !Array.isArray(p.normal)) continue;
      const ids = (p.cells ?? []).flatMap((c) => {
        const r = Array.isArray(c?.locator) ? locate(index, { kind: "solid", point: c.locator as unknown as Vec3 }, index.tol) : null;
        return r?.status === "ok" ? [r.id] : [];
      });
      const pv = planeCutPreview(index, ids, { point: p.point as unknown as Vec3, normal: p.normal as unknown as Vec3 });
      for (const x of pv.cap) qcap.push(x);
      for (const x of pv.lines) qlines.push(x);
    }
    if (qcap.length) layer.addMesh({ positions: new Float32Array(qcap), indices: Uint32Array.from({ length: qcap.length / 3 }, (_, i) => i), color: [0.98, 0.55, 0.15], opacity: 0.35, depthWrite: false, onTop: true, matrix, fitted: false, renderOrder: 13 });
    if (qlines.length) layer.addLines({ segments: new Float32Array(qlines), color: [1, 0.35, 0.05], widthPx: 3, onTop: true, matrix, fitted: false, renderOrder: 14 });

    // Selection highlights live on dedicated `*-selection` layers (updated via `applySelectionOverlays`)
    // so selection clicks never rebuild static B-rep edges, seeds, crevices, or micro-features.
    const selLayer = vp.overlays("partition-selection");
    selLayer.clear();
    const sel = useTopoSelection.getState();
    drawTopoRefs(selLayer, index, sel.items, index.model.owner, selColour(), matrix);

    // Crevices (report.json `crevices`): filled ones as solid weld-fill blocks, skipped candidates as
    // outlines; the user's fill / skip journal op wins over the run's status; the picked one thicker.
    const crevices = parseCrevices(s.feed?.report) ?? [];
    const picked = useCreviceStore.getState().selected;
    for (const cr of crevices) {
      const status = creviceOverride(cr, s.doc?.journal ?? [], index.tol * 10 + scale * 1e-4) ?? cr.status;
      const box = creviceBox(cr, markerSize(cr, scale * 0.01));
      const hot = cr.index === picked;
      if (status === "filled") layer.addMesh({ positions: box.positions, indices: box.indices, color: WELD_FILL_COLOR, opacity: hot ? 1 : 0.85, onTop: hot, matrix, fitted: false, renderOrder: 8 });
      layer.addLines({ segments: box.segments, color: hot ? selColour() : WELD_FILL_COLOR, widthPx: hot ? 3 : status === "filled" ? 1 : 2, onTop: hot, clipped: true, matrix, fitted: false, renderOrder: 9 });
    }

    // The trace modes (contacts, crevices, an algorithm's changes): a point per row, a crevice's
    // overlap and touching line, a contact's patch outline -- on top; the picked row's in selColour().
    const tr = traceContext(s)?.overlay;
    if (tr) {
      const tris = (pos: number[], color: readonly [number, number, number], renderOrder: number) =>
        pos.length && layer.addMesh({ positions: new Float32Array(pos), indices: Uint32Array.from({ length: pos.length / 3 }, (_, i) => i), color, opacity: 0.55, depthWrite: false, onTop: true, matrix, fitted: false, renderOrder });
      tris(tr.triangles, TRACE_RGB, 15);
      tris(tr.pickedTriangles, selColour(), 16);
      if (tr.segments.length) layer.addLines({ segments: new Float32Array(tr.segments), color: TRACE_RGB, widthPx: 3, onTop: true, matrix, fitted: false, renderOrder: 15 });
      if (tr.pickedSegments.length) layer.addLines({ segments: new Float32Array(tr.pickedSegments), color: selColour(), widthPx: 5, onTop: true, matrix, fitted: false, renderOrder: 16 });
      if (tr.points.length) layer.addPoints({ positions: new Float32Array(tr.points), color: TRACE_RGB, sizePx: 7, onTop: true, matrix, fitted: false, renderOrder: 15 });
      if (tr.pickedPoints.length) layer.addPoints({ positions: new Float32Array(tr.pickedPoints), color: selColour(), sizePx: 12, onTop: true, matrix, fitted: false, renderOrder: 16 });
    }
  }

  // Pane titles over each pane (in the one Studio viewport; windows of their own have a header).
  const labelItems: LabelItem[] = [];
  for (const p of paneTargets ? [] : ORDER) {
    const o = shown.offsets[p];
    if (!o || !shown.sources[p]) continue;
    const b = index.bounds;
    labelItems.push({ text: TITLES[p], kind: "title", world: [(b[0] + b[3]) / 2 + o[0], b[4] + o[1], b[5] + o[2] + (b[5] - b[2]) * 0.1] });
  }
  // Id labels: the selection, and with "all" every edge and vertex of the shown cells.
  if (s.labels && off) {
    const items: { text: string; p: Vec3; kind: LabelItem["kind"] }[] = [];
    const posOf = (r: Pick<TopoRef, "kind" | "id">): Vec3 | null => {
      const id = Number(r.id);
      if (r.kind === "solid") return index.cell(id)?.point ?? null;
      if (r.kind === "face") return index.face(id)?.point ?? null;
      if (r.kind === "edge") return index.edge(id)?.mid ?? null;
      return index.model.vertices.find((v) => v.id === id)?.p ?? null;
    };
    for (const r of useTopoSelection.getState().items) {
      if (r.owner !== index.model.owner) continue;
      const p = posOf(r);
      if (p) items.push({ text: entityId(r), p, kind: r.kind });
    }
    if (s.labelsAll) {
      for (const id of edgeIds) {
        const m = index.edge(id)?.mid;
        if (m) items.push({ text: entityId({ kind: "edge", id }), p: m, kind: "edge" });
      }
      for (const v of verticesOfEdges(index, edgeIds)) {
        const p = posOf({ kind: "vertex", id: v });
        if (p) items.push({ text: entityId({ kind: "vertex", id: v }), p, kind: "vertex" });
      }
    }
    for (const it of items.slice(0, MAX_LABELS)) labelItems.push({ text: it.text, kind: it.kind, world: [it.p[0] + off[0], it.p[1] + off[1], it.p[2] + off[2]] });
  }
  for (const api of apis()) {
    baseLabelSets.set(api, []);
    labelSets.set(api, []);
  }
  baseLabelSets.set(vp, labelItems);
  const iv = apiOf("input");
  if (iv) baseLabelSets.set(iv, [...(baseLabelSets.get(iv) ?? []), ...inputLabels]);
  const av = apiOf("adjusted");
  if (av) baseLabelSets.set(av, [...(baseLabelSets.get(av) ?? []), ...adjustedLabels]);
  for (const api of apis()) labelSets.set(api, baseLabelSets.get(api) ?? []);
  applyHoverOverlays();
  for (const api of apis()) drawLabels(api);
}

/** Draw topology refs (faces, edges, vertices) onto `layer` for `owner`. Shared by selection and
 *  the dedicated hover layers so hover updates touch only a single tiny overlay. */
function drawTopoRefs(
  layer: ReturnType<ViewportApi["overlays"]>,
  index: TopoIndex,
  refs: readonly TopoRef[],
  owner: string,
  color: readonly [number, number, number],
  matrix: number[] | null,
  orderBias = 0,
): void {
  const tri: number[] = [];
  const seg: number[] = [];
  const pts: number[] = [];
  for (const r of refs) {
    if (r.owner !== owner) continue;
    const id = Number(r.id);
    if (r.kind === "face") {
      for (const { cell, range } of index.faceRanges(id)) {
        const p = index.cell(cell)!.positions;
        for (let k = range.start * 9; k < (range.start + range.count) * 9; k++) tri.push(p[k]);
      }
    } else if (r.kind === "edge") {
      const p = index.edge(id)?.polyline ?? new Float32Array(0);
      for (let i = 0; i + 5 < p.length; i += 3) seg.push(p[i], p[i + 1], p[i + 2], p[i + 3], p[i + 4], p[i + 5]);
    } else if (r.kind === "vertex") {
      const v = index.model.vertices.find((x) => x.id === id);
      if (v) pts.push(...v.p);
    }
  }
  if (tri.length) layer.addMesh({ positions: new Float32Array(tri), indices: Uint32Array.from({ length: tri.length / 3 }, (_, i) => i), color, opacity: 0.6, onTop: true, matrix, fitted: false, renderOrder: 10 + orderBias });
  if (seg.length) layer.addLines({ segments: new Float32Array(seg), color, widthPx: 4, onTop: true, matrix, fitted: false, renderOrder: 11 + orderBias });
  if (pts.length) layer.addPoints({ positions: new Float32Array(pts), color, sizePx: 10, onTop: true, matrix, fitted: false, renderOrder: 12 + orderBias });
}

/** Update ONLY the dedicated hover overlay layers (`partition-hover`, `input-hover`, `adjusted-hover`),
 *  leaving B-rep edges, seeds, sweep arrows, crevices, micro-features and selection untouched. */
export function applyHoverOverlays(redrawLabels = false): void {
  const s = usePartitionStore.getState();
  const hover = useTopoSelection.getState().hover;
  const pVp = apiOf("partition");
  if (pVp) {
    const layer = pVp.overlays("partition-hover");
    layer.clear();
    if (hover && shown && s.index && s.index === shown.index && shown.sources.partition && hover.owner === s.index.model.owner) {
      drawTopoRefs(layer, s.index, [hover], s.index.model.owner, HOVER, translate(shown.offsets.partition), 1);
    }
  }
  const touchedLabelVps = new Set<ViewportApi>();
  for (const [pane, layerName] of [["input", "input-hover"], ["adjusted", "adjusted-hover"]] as const) {
    const vp = apiOf(pane);
    if (!vp) continue;
    const layer = vp.overlays(layerName);
    layer.clear();
    const it = pane === "input" ? s.inputTopo : s.adjustedTopo;
    const off = shown?.offsets[pane];
    const base = baseLabelSets.get(vp) ?? [];
    let hoverLabel: LabelItem | null = null;
    if (hover && shown && it && off && shown.sources[pane] && hover.owner === it.owner) {
      drawTopoRefs(layer, it.index, [hover], it.owner, HOVER, translate(off), 1);
      if (s.labels) {
        const id = Number(hover.id);
        const p = hover.kind === "face" ? it.index.face(id)?.point : hover.kind === "edge" ? it.index.edge(id)?.mid : it.index.model.vertices.find((v) => v.id === id)?.p;
        if (p) hoverLabel = { text: inputEntityId(it, hover), kind: hover.kind, world: [p[0] + off[0], p[1] + off[1], p[2] + off[2]] };
      }
    }
    const prev = labelSets.get(vp) ?? base;
    const next = hoverLabel ? [...base, hoverLabel] : base;
    if (prev !== next) {
      labelSets.set(vp, next);
      touchedLabelVps.add(vp);
    }
  }
  if (redrawLabels) {
    for (const vp of touchedLabelVps) drawLabels(vp);
  }
}

/** Update ONLY the dedicated selection overlay layers (`partition-selection`, `input-selection`,
 *  `adjusted-selection`) and selection ID labels, leaving static B-rep edges, seeds, micro-features,
 *  and crevices untouched. */
function applySelectionOverlays(): void {
  const s = usePartitionStore.getState();
  // In cell-check mode, sweep arrows are drawn on selected cells inside the static `partition` layer.
  if (s.colourBy === "check") {
    applyOverlays();
    return;
  }
  const sel = useTopoSelection.getState();
  const pVp = apiOf("partition");
  if (pVp) {
    const selLayer = pVp.overlays("partition-selection");
    selLayer.clear();
    if (shown && s.index && s.index === shown.index && shown.sources.partition) {
      drawTopoRefs(selLayer, s.index, sel.items, s.index.model.owner, selColour(), translate(shown.offsets.partition));
    }
  }
  const bodyLabels: Partial<Record<"input" | "adjusted", LabelItem[]>> = {};
  for (const [pane, selLayerName] of [["input", "input-selection"], ["adjusted", "adjusted-selection"]] as const) {
    const vp = apiOf(pane);
    if (!vp) continue;
    const selLayer = vp.overlays(selLayerName);
    selLayer.clear();
    const it = pane === "input" ? s.inputTopo : s.adjustedTopo;
    const off = shown?.offsets[pane];
    if (!shown || !it || !off || !shown.sources[pane]) {
      bodyLabels[pane] = [];
      continue;
    }
    drawTopoRefs(selLayer, it.index, sel.items, it.owner, selColour(), translate(off));
    bodyLabels[pane] = buildBodyTopoLabels(pane, it, off, s.labels, sel.items);
  }
  if (s.labels && pVp && shown && s.index && s.index === shown.index) {
    const index = s.index;
    const off = shown.offsets.partition;
    const labelItems: LabelItem[] = [];
    for (const p of paneTargets ? [] : ORDER) {
      const o = shown.offsets[p];
      if (!o || !shown.sources[p]) continue;
      const b = index.bounds;
      labelItems.push({ text: TITLES[p], kind: "title", world: [(b[0] + b[3]) / 2 + o[0], b[4] + o[1], b[5] + o[2] + (b[5] - b[2]) * 0.1] });
    }
    if (off) {
      const items: { text: string; p: Vec3; kind: LabelItem["kind"] }[] = [];
      const posOf = (r: Pick<TopoRef, "kind" | "id">): Vec3 | null => {
        const id = Number(r.id);
        if (r.kind === "solid") return index.cell(id)?.point ?? null;
        if (r.kind === "face") return index.face(id)?.point ?? null;
        if (r.kind === "edge") return index.edge(id)?.mid ?? null;
        return index.model.vertices.find((v) => v.id === id)?.p ?? null;
      };
      for (const r of sel.items) {
        if (r.owner !== index.model.owner) continue;
        const p = posOf(r);
        if (p) items.push({ text: entityId(r), p, kind: r.kind });
      }
      if (s.labelsAll) {
        const shownCells = new Set(index.model.cells.filter((c) => !s.view.hidden.has(c.id) && !s.view.ghost.has(c.id)).map((c) => c.id));
        const edgeIds = index.model.edges.filter((e) => e.faces.some((f) => (index.face(f)?.cells ?? []).some((c) => shownCells.has(c)))).map((e) => e.id);
        for (const id of edgeIds) {
          const m = index.edge(id)?.mid;
          if (m) items.push({ text: entityId({ kind: "edge", id }), p: m, kind: "edge" });
        }
        for (const v of verticesOfEdges(index, edgeIds)) {
          const p = posOf({ kind: "vertex", id: v });
          if (p) items.push({ text: entityId({ kind: "vertex", id: v }), p, kind: "vertex" });
        }
      }
      for (const it of items.slice(0, MAX_LABELS)) labelItems.push({ text: it.text, kind: it.kind, world: [it.p[0] + off[0], it.p[1] + off[1], it.p[2] + off[2]] });
    }
    for (const api of apis()) {
      baseLabelSets.set(api, []);
      labelSets.set(api, []);
    }
    baseLabelSets.set(pVp, labelItems);
    const iv = apiOf("input");
    if (iv) baseLabelSets.set(iv, [...(baseLabelSets.get(iv) ?? []), ...(bodyLabels.input ?? [])]);
    const av = apiOf("adjusted");
    if (av) baseLabelSets.set(av, [...(baseLabelSets.get(av) ?? []), ...(bodyLabels.adjusted ?? [])]);
    for (const api of apis()) labelSets.set(api, baseLabelSets.get(api) ?? []);
    applyHoverOverlays();
    for (const api of apis()) drawLabels(api);
  }
}

function buildBodyTopoLabels(
  _pane: "input" | "adjusted",
  it: NonNullable<ReturnType<typeof usePartitionStore.getState>["inputTopo"]>,
  off: Vec3,
  labels: boolean,
  selItems: readonly TopoRef[],
): LabelItem[] {
  if (!labels) return [];
  const index = it.index;
  const out: LabelItem[] = [];
  const shownRefs = selItems.filter((r) => r.owner === it.owner && r.kind !== "solid");
  for (const r of shownRefs.slice(0, MAX_LABELS)) {
    const id = Number(r.id);
    const p = r.kind === "face" ? index.face(id)?.point : r.kind === "edge" ? index.edge(id)?.mid : index.model.vertices.find((v) => v.id === id)?.p;
    if (p) out.push({ text: inputEntityId(it, r), kind: r.kind, world: [p[0] + off[0], p[1] + off[1], p[2] + off[2]] });
  }
  return out;
}

/** The input or adjusted pane's B-rep edges, topology selection and hover (faces see-through, edges
 *  thick, vertices as points), over the bodies; returns its id labels (stable ids, `base_plate:F3`). */
function applyBodyTopoOverlays(pane: "input" | "adjusted"): LabelItem[] {
  const vp = apiOf(pane);
  const s = usePartitionStore.getState();
  if (!vp) return [];
  const layer = vp.overlays(pane === "input" ? "input-topo" : "adjusted-topo");
  const selLayer = vp.overlays(pane === "input" ? "input-selection" : "adjusted-selection");
  layer.clear();
  selLayer.clear();
  const it = pane === "input" ? s.inputTopo : s.adjustedTopo;
  const off = shown?.offsets[pane];
  if (!shown || !it || !off || !shown.sources[pane]) return [];
  const matrix = translate(off);
  const index = it.index;
  // B-rep edges of visible bodies when Show > Edges or translucent mode is enabled, so edges are visible to pick.
  if (s.show.edges || s.translucent) {
    const refsMap = pane === "input" ? shown.inputRefs : shown.adjustedRefs;
    const visibility = vp.hasHidden?.() !== false ? vp.objectVisibility() : null;
    const ignored = s.excludes ?? [];
    const visibleCells = pickableCells(
      index.model.cells.map((c) => c.id),
      {
        refOf: (c) => refsMap.get(it.bodyOfCell.get(c) ?? ""),
        visibility,
        ignored: (c) => !s.selectIgnored && ignored.length > 0 && isIgnored(ignored, it.bodyOfCell.get(c) ?? ""),
      },
    );
    const seg: number[] = [];
    for (const id of pickableEdges(index, visibleCells)) {
      const p = index.edge(id)?.polyline;
      if (!p) continue;
      for (let i = 0; i + 5 < p.length; i += 3) seg.push(p[i], p[i + 1], p[i + 2], p[i + 3], p[i + 4], p[i + 5]);
    }
    if (seg.length) layer.addLines({ segments: new Float32Array(seg), color: [0.08, 0.09, 0.1], widthPx: 1, clipped: true, matrix, fitted: false });
  }
  const sel = useTopoSelection.getState();
  drawTopoRefs(selLayer, index, sel.items, it.owner, selColour(), matrix);
  return buildBodyTopoLabels(pane, it, off, s.labels, sel.items);
}

/** HTML label layers, one per viewport, and what each shows (world anchors). `baseLabelSets` holds
 *  non-hover labels so hover label updates never rebuild the base label list. */
const labelLayers = new Map<ViewportApi, HTMLElement>();
const baseLabelSets = new Map<ViewportApi, LabelItem[]>();
const labelSets = new Map<ViewportApi, LabelItem[]>();

/** The element a viewport draws in: its own answer, else the Studio WebGL view's host. */
function viewElement(vp: ViewportApi): HTMLElement | null {
  return vp.elements?.().view ?? document.getElementById("canvasParent");
}

/** Place the labels of `vp` again (after a camera move or a change of what they show). */
function drawLabels(vp: ViewportApi): void {
  const items = labelSets.get(vp) ?? [];
  let layer = labelLayers.get(vp);
  const host = viewElement(vp);
  if (!host) return;
  if (!layer || layer.parentElement !== host) {
    layer?.remove();
    layer = document.createElement("div");
    layer.dataset.partitionLabels = "true";
    Object.assign(layer.style, { position: "absolute", inset: "0", pointerEvents: "none", overflow: "hidden", zIndex: "5" });
    host.appendChild(layer);
    labelLayers.set(vp, layer);
  }
  renderLabels(layer, layoutLabels(items, (w, n, out) => vp.projectToScreen(w, n, out), MAX_LABELS));
}

/** A viewport's selection changed: read once the change is whole (`utils/partition/selectionLink`). */
export function scheduleStudioSelection(vp: ViewportApi): void {
  link.changed(vp, () => onStudioSelection(vp));
}

/** Studio selection -> topology selection, and the linked objects of the other panes marked. */
function onStudioSelection(vp: ViewportApi): void {
  if (link.writing || !shown) return;
  const s = usePartitionStore.getState();
  if (!s.index || s.index !== shown.index) return;
  const cells: number[] = [];
  const plates: string[] = [];
  for (const ref of vp.selection()) {
    const { name, sourceName } = describeObject(ref.model, ref.id);
    if (!name || !sourceName) continue;
    if (sourceName === shown.sources.partition || sourceName === shown.sources.mesh) {
      const id = cellIdOfName(name);
      if (id !== null) cells.push(id);
    } else if (sourceName === shown.sources.input || sourceName === shown.sources.adjusted) plates.push(name);
  }
  const owner = s.index.model.owner;
  const filter = useTopoSelection.getState().filter;
  // In Cell mode a click selects cells (a plate's cells for an input body); the other filters
  // are picked on the topology (`topoClick`).
  if (filter === "solid") {
    const fromPlates = cellsOfPlates(s.index, plates);
    // The Studio selection is the source here: it is not written back (`onTopoSelection`). In one
    // shared view (the WebGL fallback) writing the cells back replaced the input body just picked.
    link.fromViewport(() =>
      useTopoSelection.setState({
        // Shift / Ctrl + click keeps the faces, edges and vertices picked before (a face, then the
        // cells to extend it into); a plain click replaces everything.
        items: [
          ...(lastPressAdditive ? useTopoSelection.getState().items.filter((r) => r.kind !== "solid") : []),
          ...[...cells, ...(cells.length ? [] : fromPlates)].map((id) => ({ owner, kind: "solid" as const, id })),
        ],
        primary: cells.length ? { owner, kind: "solid", id: cells[cells.length - 1] } : null,
      }),
    );
  }
  // A click never reaches an ignored body (the fade keeps it out of the pick, see `applyStyle`);
  // a selection from elsewhere (a tree branch, select all) drops them too unless "Select ignored" is on.
  const ignored = s.excludes ?? [];
  if (!s.selectIgnored && plates.some((n) => isIgnored(ignored, n))) {
    const keep = vp.selection().filter((ref) => {
      const { name, sourceName } = describeObject(ref.model, ref.id);
      return !((sourceName === shown!.sources.input || sourceName === shown!.sources.adjusted) && name && isIgnored(ignored, name));
    });
    link.write(() => quietly(() => (keep.length ? vp.setSelection(keep) : vp.clearSelection())));
    for (let i = plates.length - 1; i >= 0; i--) if (isIgnored(ignored, plates[i])) plates.splice(i, 1);
  }
  usePartitionStore.setState({ inputSelection: [...plates] });
  markLinked(cells, plates);
}

/** Mark what is linked to the selection in the other panes: a plate's cells (partition, mesh), a
 *  cell's plate (input) and its mesh block. */
let lastLinked: {cells: readonly number[]; plates: readonly string[]} = {cells: [], plates: []};

function markLinked(cells: readonly number[], plates: readonly string[]): void {
  lastLinked = {cells, plates};
  if (!shown) return;
  const marks = new Map<string, Map<string, string>>();
  const mark = (r: ObjectRef | undefined) => {
    if (!r) return;
    (marks.get(r.model) ?? marks.set(r.model, new Map()).get(r.model)!).set(r.id, linkColour());
  };
  for (const id of cellsOfPlates(shown.index, plates)) {
    mark(shown.cellRefs.get(id));
    mark(shown.meshRefs.get(id));
  }
  for (const p of plates) {
    mark(shown.inputRefs.get(p));
    mark(shown.adjustedRefs.get(p));
  }
  for (const p of platesOfCells(shown.index, cells)) {
    mark(shown.inputRefs.get(p));
    mark(shown.adjustedRefs.get(p));
  }
  for (const id of cells) mark(shown.meshRefs.get(id));
  for (const vp of apis()) vp.setObjectMarks?.(marks);
}

/** Topology selection (tables, chips, queries) -> the Studio selection of the cells. */
function onTopoSelection(): void {
  if (link.fromViewportNow) {
    applySelectionOverlays();
    return;
  }
  const vp = apiOf("partition");
  const s = usePartitionStore.getState();
  if (!vp || !shown || !s.index || s.index !== shown.index) return;
  const items = useTopoSelection.getState().items.filter((r) => r.owner === s.index!.model.owner);
  const cells = items.filter((r) => r.kind === "solid").map((r) => Number(r.id));
  const refs = cells.map((id) => shown!.cellRefs.get(id)).filter((r): r is ObjectRef => !!r);
  link.write(() => quietly(() => (refs.length ? vp.setSelection(refs) : items.length ? undefined : vp.clearSelection())));
  markLinked(cells, []);
  // One cell picked from a list: the selected-object panel describes it, as a click in the view does.
  if (refs.length === 1) notifyViewportPick({ ref: refs[0], point: null });
  applySelectionOverlays();
}

/** Faces are picked on the topology (`topoClick`), the same on every backend: the viewport's own
 *  face picking stays off while the partition panes are up. */
function applyFilter(): void {
  const o = useOptionsStore.getState();
  if (o.faceLevelPicking) o.setFaceLevelPicking(false);
}

/** The topology a pane picks on: the cells' (partition pane) or the input bodies' (input pane,
 *  `input_topo.glb`), with where it is drawn and which of its cells can be picked. */
interface PaneTopo {
  readonly pane: "partition" | "input" | "adjusted";
  readonly index: TopoIndex;
  readonly offset: Vec3;
  readonly cells: ReadonlySet<number>;
}

function paneTopo(p: "partition" | "input" | "adjusted"): PaneTopo | null {
  const s = usePartitionStore.getState();
  const offset = shown?.offsets[p];
  if (!shown || !offset || !shown.sources[p] || !s.index || s.index !== shown.index) return null;
  const sh = shown;
  // What the pane's viewport hides itself (its Shift+H, the Scene tree's eye, Hide others...):
  // asked only when something there is hidden, as hover asks this every frame.
  const vp = apiOf(p);
  const visibility = vp && vp.hasHidden?.() !== false ? vp.objectVisibility() : null;
  if (p === "partition") {
    const cells = pickableCells(s.index.model.cells.map((c) => c.id), { hidden: s.view.hidden, ghost: s.view.ghost, refOf: (c) => sh.cellRefs.get(c), visibility });
    return { pane: p, index: s.index, offset, cells };
  }
  const it = p === "input" ? s.inputTopo : s.adjustedTopo;
  if (!it) return null;
  const refsMap = p === "input" ? sh.inputRefs : sh.adjustedRefs;
  // Ignored bodies are out of the pick (as they are of the viewport's), unless "Select ignored" is on.
  const ignored = s.excludes ?? [];
  const cells = pickableCells(
    it.index.model.cells.map((c) => c.id),
    {
      refOf: (c) => refsMap.get(it.bodyOfCell.get(c) ?? ""),
      visibility,
      ignored: (c) => !s.selectIgnored && ignored.length > 0 && isIgnored(ignored, it.bodyOfCell.get(c) ?? ""),
    },
  );
  return { pane: p, index: it.index, offset, cells };
}

/** The pane topologies a viewport draws (all in the one Studio view, one in a pane window). */
function topologiesOf(vp: ViewportApi): PaneTopo[] {
  return (["partition", "input", "adjusted"] as const).filter((p) => apiOf(p) === vp).map(paneTopo).filter((t): t is PaneTopo => !!t);
}

/** Build a single-point projector that fetches camera matrices ONCE per hover/click instead of
 *  crossing the WASM/DOM boundary on every polyline vertex. Reuses scratch Float32Arrays. */
function makePointProjector(
  vp: ViewportApi,
  off: Vec3,
  planes: readonly { normal: readonly [number, number, number]; constant: number }[],
): { project: (p: Vec3) => { x: number; y: number; visible: boolean }; size: { width: number; height: number } } {
  const mats = vp.cameraMatrices?.();
  const inBuf = new Float32Array(3);
  const outBuf = new Float32Array(3);
  const clipZ: -1 | 0 = vp.kind === "native" ? 0 : -1;
  const batch = mats ? matrixProjector(mats.view, mats.proj, mats.width, mats.height, clipZ) : null;
  const size = mats ? { width: mats.width, height: mats.height } : vp.projectToScreen(inBuf, 0, outBuf);
  const ox = off[0], oy = off[1], oz = off[2];
  const world: [number, number, number] = [0, 0, 0];
  const project = (p: Vec3) => {
    const wx = p[0] + ox, wy = p[1] + oy, wz = p[2] + oz;
    inBuf[0] = wx;
    inBuf[1] = wy;
    inBuf[2] = wz;
    if (batch) batch(inBuf, 1, outBuf);
    else vp.projectToScreen(inBuf, 1, outBuf);
    let visible = Number.isFinite(outBuf[0]) && outBuf[2] >= 0 && outBuf[2] <= 1;
    if (visible && planes.length) {
      world[0] = wx;
      world[1] = wy;
      world[2] = wz;
      visible = keptByClips(world, planes);
    }
    return { x: outBuf[0], y: outBuf[1], visible };
  };
  return { project, size };
}

/** What is under (x, y) (CSS px in `vp`'s view) for `kind`: the candidates nearest first (faces
 *  and cells by a CPU ray, edges and vertices on screen), over every topology `vp` draws. */
function candidatesAt(vp: ViewportApi, x: number, y: number, kind: TopoKind): { topo: PaneTopo; list: TopoRef[] } | null {
  const planes = useSectionStore.getState().planes.filter((p) => p.enabled).map((p) => ({ normal: p.normal, constant: p.constant }));
  let best: { topo: PaneTopo; list: TopoRef[]; d: number } | null = null;
  const topos = topologiesOf(vp);
  if (!topos.length) return null;
  const pose = kind === "face" || kind === "solid" ? vp.cameraPose() : null;
  if ((kind === "face" || kind === "solid") && !pose) return null;
  const mats = vp.cameraMatrices?.();
  const viewSize = mats ? { width: mats.width, height: mats.height } : vp.projectToScreen(new Float32Array(3), 0, new Float32Array(3));
  const ray = pose ? pixelRay(pose, x, y, viewSize.width, viewSize.height) : null;
  for (const topo of topos) {
    const off = topo.offset;
    const toWorld = (p: Vec3): Vec3 => [p[0] + off[0], p[1] + off[1], p[2] + off[2]];
    if (ray) {
      const origin: Vec3 = [ray.origin[0] - off[0], ray.origin[1] - off[1], ray.origin[2] - off[2]];
      const hits = rayHits(topo.index, origin, ray.dir, topo.cells, planes.length ? (p) => keptByClips(toWorld(p), planes) : undefined);
      const list = pickCandidates(topo.index, hits, kind);
      if (list.length && (!best || hits[0].distance < best.d)) best = { topo, list, d: hits[0].distance };
      continue;
    }
    const { project } = makePointProjector(vp, off, planes);
    const ix = topo.index;
    const edges = pickableEdges(ix, topo.cells);
    const id = kind === "edge" ? screenNearestEdge(ix, project, x, y, 8, edges) : screenNearestVertex(ix, project, x, y, 8, verticesOfEdges(ix, edges));
    if (id !== null && !best) best = { topo, list: [{ owner: ix.model.owner, kind, id }], d: 0 };
  }
  return best ? { topo: best.topo, list: best.list } : null;
}

/** Elements under (x, y) (CSS px in `vp`'s view) in the Mesh pane, nearest first, respecting hidden cells and clip planes. */
function meshElementsAt(vp: ViewportApi, x: number, y: number): MeshElementHit[] {
  const s = usePartitionStore.getState();
  const off = shown?.offsets.mesh;
  if (!shown || !s.meshVol || !off || apiOf("mesh") !== vp) return [];
  const pose = vp.cameraPose();
  if (!pose) return [];
  const size = vp.projectToScreen(new Float32Array(3), 0, new Float32Array(3));
  const ray = pixelRay(pose, x, y, size.width, size.height);
  const origin: Vec3 = [ray.origin[0] - off[0], ray.origin[1] - off[1], ray.origin[2] - off[2]];
  const planes = useSectionStore.getState().planes.filter((p) => p.enabled).map((p) => ({ normal: p.normal, constant: p.constant }));
  const cells = meshCellsOf(s.meshVol);
  const visibility = vp.hasHidden?.() !== false ? vp.objectVisibility() : null;
  const visible = pickableCells(cells.map((c) => c.cell), { hidden: s.view.hidden, ghost: s.view.ghost, refOf: (c) => shown!.meshRefs.get(c), visibility });
  return pickMeshElements(
    cells,
    origin,
    ray.dir,
    (c) => visible.has(c),
    (p) => keptByClips([p[0] + off[0], p[1] + off[1], p[2] + off[2]], planes),
  );
}

/** Pick-through cycle for mesh elements (Alt+click in Element mode). */
let elemCycle: { hits: MeshElementHit[]; index: number } | null = null;

/** The Alt key of the last press: a click (`topoClick`) does not carry it. */
let lastPressAlt = false;
/** Whether the last press added to the selection (Shift / Ctrl / Cmd). */
let lastPressAdditive = false;

/**
 * THE CLICK RULE, the same in every pick mode, pane and backend: the camera has every press (a drag
 * orbits / pans / zooms as the viewport's mapping says, and never picks); a press released within
 * the viewport's tap slop is a click, offered here BEFORE the viewport's own selection. Faces,
 * edges and vertices (and Alt+click pick-through: the same spot again steps to the next one behind)
 * are resolved on the topology; a click it takes selects nothing else. A cell click (Cell mode, no
 * Alt), or a face / edge / vertex click on nothing, is left to the viewport. True when taken.
 */
export function topoClick(vp: ViewportApi, x: number, y: number, additive: boolean, alt = lastPressAlt): boolean {
  // While a Measure tool is armed, clicks go to Measure first (nothing is selected or cleared).
  if (useMeasureStore.getState().tool && measureClick(vp, x, y)) return true;
  const s = usePartitionStore.getState();
  if (!shown || !s.index || s.index !== shown.index) return false;
  // "Partition cell: plane" waiting for a pick: the click is its input, not a selection.
  if (usePlaneCutStore.getState().picking && planeCutClick(vp, x, y)) return true;
  // Element pick mode: raycast individual elements in the Mesh pane.
  if (s.pickElement && s.meshVol && apiOf("mesh") === vp) {
    const hits = meshElementsAt(vp, x, y);
    if (hits.length) {
      let hit = hits[0];
      if (alt) {
        const same = elemCycle && elemCycle.hits.length === hits.length && elemCycle.hits.every((h, i) => h.element === hits[i].element);
        elemCycle = same ? { hits, index: (elemCycle!.index + 1) % hits.length } : { hits, index: 0 };
        hit = elemCycle.hits[elemCycle.index];
        usePartitionStore.setState({ pickNote: `${elemCycle.index + 1} of ${hits.length}: element E${hit.element} (C${hit.cell})` });
      } else {
        elemCycle = null;
        usePartitionStore.setState({ pickNote: null });
      }
      s.selectElement(hit.element);
      setQualityHighlight(null);
      const off = shown.offsets.mesh!;
      notifyViewportPick({
        ref: shown.meshRefs.get(hit.cell) ?? null,
        point: [hit.point[0] + off[0], hit.point[1] + off[1], hit.point[2] + off[2]],
      });
      return true;
    }
    elemCycle = null;
    if (paneTargets) {
      if (!additive && !alt) {
        s.selectElement(null);
        usePartitionStore.setState({ pickNote: null });
      }
      return true;
    }
  }
  // Empty space (nothing of this pane under the pointer): the selection is cleared, every kind.
  if (emptyClickClears(additive, alt, !!candidatesAt(vp, x, y, "solid"))) {
    cycle = null;
    clearPaneSelection();
    return false;
  }
  const filter = useTopoSelection.getState().filter;
  if (!clickGoesToTopology(filter, alt)) {
    cycle = null;
    return false;
  }
  const kind: TopoKind = alt && filter === "solid" ? "solid" : filter;
  const hit = candidatesAt(vp, x, y, kind);
  const op = additive ? "toggle" : "replace";
  if (!hit) {
    if (alt) return true;
    cycle = null;
    return false;
  }
  let pick = hit.list[0];
  if (alt) {
    const same = cycle && cycle.candidates.length === hit.list.length && cycle.candidates.every((c, i) => c.id === hit.list[i].id && c.owner === hit.list[i].owner);
    cycle = same ? { candidates: hit.list, index: (cycle!.index + 1) % hit.list.length } : { candidates: hit.list, index: 0 };
    pick = cycle.candidates[cycle.index];
    usePartitionStore.setState({ pickNote: hit.topo.pane === "partition" ? cycleLabel(hit.topo.index, cycle.candidates, cycle.index) : `${cycle.index + 1} of ${cycle.candidates.length}: ${labelOf(pick)}` });
  } else cycle = null;
  useTopoSelection.getState().select([pick], op);
  // An input or adjusted entity: Object info describes it (its body, and the entity's own rows).
  if (hit.topo.pane === "input" || hit.topo.pane === "adjusted") {
    const it = hit.topo.pane === "input" ? s.inputTopo : s.adjustedTopo;
    const refsMap = hit.topo.pane === "input" ? shown.inputRefs : shown.adjustedRefs;
    const body = it ? bodyOf(it, pick) : null;
    const ref = body ? refsMap.get(body) : undefined;
    if (ref) notifyViewportPick({ ref, point: null });
  }
  return true;
}

/** What is under (x, y) in the partition pane, for the plane tool: the vertex and the edge near it
 *  on screen (8 px), and the face and cell the ray hits first. */
function partitionGeometryAt(vp: ViewportApi, x: number, y: number) {
  const topo = topologiesOf(vp).find((t) => t.pane === "partition");
  if (!topo) return null;
  const ix = topo.index;
  const off = topo.offset;
  const planes = useSectionStore.getState().planes.filter((p) => p.enabled).map((p) => ({ normal: p.normal, constant: p.constant }));
  const toWorld = (p: Vec3): Vec3 => [p[0] + off[0], p[1] + off[1], p[2] + off[2]];
  const { project, size } = makePointProjector(vp, off, planes);
  const edges = pickableEdges(ix, topo.cells);
  const vid = screenNearestVertex(ix, project, x, y, 8, verticesOfEdges(ix, edges));
  const eid = screenNearestEdge(ix, project, x, y, 8, edges);
  const e = eid === null ? undefined : ix.edge(eid);
  const onEdge = e ? nearestOnScreen(e.polyline, project, x, y) : null;
  const along = e && onEdge ? pointOnPolyline(e.polyline, onEdge) : null;
  let face: { id: number; point: Vec3; normal: Vec3 | null } | null = null;
  let cell: number | null = null;
  const pose = vp.cameraPose();
  if (pose) {
    const ray = pixelRay(pose, x, y, size.width, size.height);
    const hit = rayHits(ix, [ray.origin[0] - off[0], ray.origin[1] - off[1], ray.origin[2] - off[2]], ray.dir, topo.cells, planes.length ? (p) => keptByClips(toWorld(p), planes) : undefined)[0];
    if (hit?.point) {
      cell = hit.cell;
      const fid = ix.faceAtTriangle(hit.cell, hit.tri);
      if (fid !== null) face = { id: fid, point: hit.point, normal: facePlane(ix, fid)?.n ?? null };
    }
  }
  return {
    vertex: vid === null ? null : (ix.model.vertices.find((v) => v.id === vid)?.p ?? null),
    edge: e && along ? { id: e.id, point: along.point, tangent: along.tangent, param: along.param } : null,
    face,
    cell,
  };
}

/** A click while "Partition cell: plane" waits for an input: fills it (and moves on). True when taken. */
function planeCutClick(vp: ViewportApi, x: number, y: number): boolean {
  const pc = usePlaneCutStore.getState();
  const g = partitionGeometryAt(vp, x, y);
  if (!pc.picking || !g) return false;
  const label = (p: Vec3) => `(${p.map((v) => +v.toPrecision(5)).join(", ")})`;
  const note = (t: string) => usePartitionStore.setState({ pickNote: t });
  switch (pc.picking) {
    case "cells": {
      if (g.cell === null) return false;
      const cells = pc.cells.includes(g.cell) ? pc.cells.filter((c) => c !== g.cell) : [...pc.cells, g.cell];
      pc.put({ cells });
      return true;
    }
    case "edge":
      if (!g.edge) return note("No edge there: click on an edge"), true;
      pc.put({ edge: { id: g.edge.id, param: g.edge.param } });
      return note(`E${g.edge.id} at ${(g.edge.param * 100).toFixed(0)}%`), true;
    case "normal": {
      // Edge mode: a straight edge's direction (a face's when no edge is near); face mode: the face's.
      const fromFace = pc.normalFrom === "face";
      const n = fromFace ? g.face?.normal : g.edge ? g.edge.tangent : g.face?.normal;
      if (!n) return note("No straight edge or planar face there"), true;
      pc.put({ normal: [...n] as Vec3 });
      return note(`Normal ${label(n)} from ${!fromFace && g.edge ? `E${g.edge.id}` : `F${g.face!.id}`}`), true;
    }
    default: {
      const p = g.vertex ?? g.edge?.point ?? g.face?.point ?? null;
      if (!p) return note("Nothing there: click a vertex, an edge or a face"), true;
      if (pc.picking === "point") pc.put({ point: [...p] as Vec3 });
      else {
        const points = [...pc.points] as [Vec3 | null, Vec3 | null, Vec3 | null];
        points[Number(pc.picking.slice(1)) - 1] = [...p] as Vec3;
        pc.put({ points });
      }
      return note(`Point ${label(p)}${g.vertex ? " (vertex)" : g.edge ? ` (on E${g.edge.id})` : ""}`), true;
    }
  }
}

/** The plane tool's preview over the partition pane: the section (translucent) and the cut lines;
 *  null clears. Model coordinates of the partition pane. */
export function setPlaneCutPreview(p: { cap: Float32Array; lines: Float32Array } | null): void {
  for (const vp of apis()) vp.overlays("plane-cut").clear();
  const vp = apiOf("partition");
  const off = shown?.offsets.partition;
  if (!vp || !off || !p) return;
  const layer = vp.overlays("plane-cut");
  if (p.cap.length) layer.addMesh({ positions: p.cap, indices: Uint32Array.from({ length: p.cap.length / 3 }, (_, i) => i), color: [0.98, 0.55, 0.15], opacity: 0.4, depthWrite: false, onTop: true, matrix: translate(off), fitted: false, renderOrder: 15 });
  if (p.lines.length) layer.addLines({ segments: p.lines, color: [1, 0.35, 0.05], widthPx: 3, onTop: true, matrix: translate(off), fitted: false, renderOrder: 16 });
}

/** A label for a ref of any pane: `F12` (partition) or `base_plate:F3` (input / adjusted). */
function labelOf(r: Pick<TopoRef, "owner" | "kind" | "id">): string {
  const s = usePartitionStore.getState();
  if (s.inputTopo && r.owner === s.inputTopo.owner) return inputEntityId(s.inputTopo, r);
  if (s.adjustedTopo && r.owner === s.adjustedTopo.owner) return inputEntityId(s.adjustedTopo, r);
  return entityId(r);
}

/** Hover: what a click would pick, pre-highlighted under the pointer (face / edge / vertex modes),
 *  at most once a frame; never while a button is held (a drag). */
function hookHover(vp: ViewportApi): () => void {
  const el = viewElement(vp);
  if (!el) return () => {};
  let raf = 0;
  let last: PointerEvent | null = null;
  let mine = false;
  let mineElem = false;
  const run = () => {
    raf = 0;
    const e = last;
    if (!e) return;
    const ps = usePartitionStore.getState();
    const sel = useTopoSelection.getState();
    if (ps.pickElement) {
      if (mine) {
        sel.setHover(null);
        mine = false;
      }
      if (e.buttons !== 0 || !shown || !ps.meshVol || apiOf("mesh") !== vp) {
        if (mineElem) ps.setHoveredElement(null);
        mineElem = false;
        return;
      }
      const rect = el.getBoundingClientRect();
      const hit = meshElementsAt(vp, e.clientX - rect.left, e.clientY - rect.top)[0] ?? null;
      ps.setHoveredElement(hit ? hit.element : null);
      mineElem = !!hit;
      return;
    }
    if (mineElem) {
      ps.setHoveredElement(null);
      mineElem = false;
    }
    if (paneTargets && (apiOf("mesh") === vp || apiOf("verify") === vp)) return;
    if (e.buttons !== 0 || sel.filter === "solid" || !shown) {
      if (mine) sel.setHover(null);
      mine = false;
      return;
    }
    const rect = el.getBoundingClientRect();
    const hit = candidatesAt(vp, e.clientX - rect.left, e.clientY - rect.top, sel.filter);
    sel.setHover(hit?.list[0] ?? null);
    mine = !!hit;
  };
  const move = (e: PointerEvent) => {
    last = e;
    if (!raf) raf = requestAnimationFrame(run);
  };
  const leave = () => {
    last = null;
    if (mine) useTopoSelection.getState().setHover(null);
    mine = false;
    if (mineElem) usePartitionStore.getState().setHoveredElement(null);
    mineElem = false;
  };
  el.addEventListener("pointermove", move);
  el.addEventListener("pointerleave", leave);
  return () => {
    if (raf) cancelAnimationFrame(raf);
    el.removeEventListener("pointermove", move);
    el.removeEventListener("pointerleave", leave);
  };
}

/** Offer `vp`'s clicks to `topoClick`: a pane window's scene asks it first (`clickFirst`); the one
 *  Studio view through the scene clicks every viewport offers (`takeSceneClicks`). Drags never
 *  reach it: the camera keeps them. */
function hookClicks(vp: ViewportApi, scene: NativeScene | undefined): () => void {
  if (scene) {
    const before = scene.clickFirst;
    const mine = async (clientX: number, clientY: number, additive: boolean) => {
      const el = viewElement(vp);
      const rect = el?.getBoundingClientRect();
      if (rect && topoClick(vp, clientX - rect.left, clientY - rect.top, additive)) return true;
      return before ? before(clientX, clientY, additive) : false;
    };
    scene.clickFirst = mine;
    return () => {
      if (scene.clickFirst === mine) scene.clickFirst = before;
    };
  }
  const session = takeSceneClicks("partition-topology", (c) => {
    const v = activeViewport();
    return v ? topoClick(v, c.x, c.y, c.additive) : false;
  });
  return () => session.end();
}

/** BOX SELECTION in a pane (the regular viewer's marquee and rule): the camera mapping's "select"
 *  drag (Shift + left by default) draws the rectangle; rightwards a window, leftwards a crossing;
 *  it selects by the pick mode on the pane's topology (`paneBoxSelect.ts`), only what is shown and
 *  kept by the section planes. Shift / Ctrl add to the selection, else it is replaced. A press
 *  that does not move stays a click. One step of the viewer's undo history. */
function hookBoxSelect(vp: ViewportApi): () => void {
  const view = viewElement(vp);
  if (!view) return () => {};
  return hookPresses(vp, (e) => {
    const button = e.pointerType === "mouse" ? mouseButtonOf(e.button) : null;
    if (!button || !selectsByDrag(useCameraControlsStore.getState().mapping, button, e)) return null;
    const start = { x: e.clientX, y: e.clientY };
    const add = e.shiftKey || e.ctrlKey || e.metaKey;
    // Shift + drag would also select the page's text.
    e.preventDefault();
    window.getSelection()?.removeAllRanges();
    let el: HTMLDivElement | null = null;
    const end = (up: PointerEvent) => {
      if (up.pointerId !== e.pointerId) return;
      window.removeEventListener("pointerup", end, true);
      window.removeEventListener("pointercancel", end, true);
      if (!el) {
        // Never moved: a click, as any other -- the press was taken, so the view's own click does
        // not follow: the topology's pick first, else the object under it (a cell), added.
        if (up.type === "pointerup") void shiftClick(vp, view, up, add);
        return;
      }
      el.remove();
      if (up.type !== "pointerup") return;
      const r = view.getBoundingClientRect();
      boxSelectIn(vp, pxRect({ x: start.x - r.left, y: start.y - r.top }, { x: up.clientX - r.left, y: up.clientY - r.top }), boxModeOf(start.x, up.clientX), add);
    };
    window.addEventListener("pointerup", end, true);
    window.addEventListener("pointercancel", end, true);
    return (move) => {
      if (!el && Math.hypot(move.clientX - start.x, move.clientY - start.y) <= 5) return;
      el ??= marqueeElement(view);
      drawMarquee(el, view, start, { x: move.clientX, y: move.clientY });
    };
  });
}

/** A click whose press the box selection took (Shift held, never moved): what the view's own click
 *  would do -- the topology's pick first (`topoClick`), else the object under the pointer, toggled
 *  into the selection when additive. Modifiers come from the event itself. */
async function shiftClick(vp: ViewportApi, view: HTMLElement, up: PointerEvent, add: boolean): Promise<void> {
  const r = view.getBoundingClientRect();
  const x = up.clientX - r.left;
  const y = up.clientY - r.top;
  lastPressAdditive = add;
  if (topoClick(vp, x, y, add, up.altKey)) return;
  const ref = (await vp.surfaceAt?.(x, y))?.ref ?? null;
  if (ref) {
    if (add) {
      const cur = vp.selection();
      const exists = cur.some((c) => c.model === ref.model && c.id === ref.id);
      if (exists) {
        const rest = cur.filter((c) => !(c.model === ref.model && c.id === ref.id));
        if (rest.length) vp.setSelection(rest);
        else vp.clearSelection();
      } else {
        vp.setSelection([ref], { add: true });
      }
    } else {
      vp.setSelection([ref]);
    }
  } else if (!add) vp.clearSelection();
  notifyViewportPick({ ref, point: null });
}

/** Select what a box (CSS px of `vp`'s view) takes, over every topology `vp` draws. */
export function boxSelectIn(vp: ViewportApi, rect: PxRect, mode: BoxMode, add: boolean): number {
  const kind = useTopoSelection.getState().filter;
  const planes = useSectionStore.getState().planes.filter((p) => p.enabled).map((p) => ({ normal: p.normal, constant: p.constant }));
  const refs: TopoRef[] = [];
  for (const topo of topologiesOf(vp)) {
    const off = topo.offset;
    const project = (pts: Float32Array): Float32Array => {
      const n = pts.length / 3;
      const w = new Float32Array(pts.length);
      for (let i = 0; i < pts.length; i += 3) {
        w[i] = pts[i] + off[0];
        w[i + 1] = pts[i + 1] + off[1];
        w[i + 2] = pts[i + 2] + off[2];
      }
      const out = new Float32Array(n * 3);
      vp.projectToScreen(w, n, out);
      // The third number: in front of the camera (1) or not (0).
      for (let i = 0; i < n; i++) out[i * 3 + 2] = Number.isFinite(out[i * 3]) && out[i * 3 + 2] >= 0 && out[i * 3 + 2] <= 1 ? 1 : 0;
      return out;
    };
    const keep = (p: Vec3) => keptByClips([p[0] + off[0], p[1] + off[1], p[2] + off[2]], planes);
    for (const id of boxSelectTopo(topo.index, kind, project, rect, mode, topo.cells, keep)) refs.push({ owner: topo.index.model.owner, kind, id });
  }
  recordViewerAction("topo-select", () => useTopoSelection.getState().select(refs, add ? "add" : "replace"), { slices: topoSelectionSlices });
  usePartitionStore.setState({ pickNote: `Box (${mode}): ${refs.length} ${kind === "solid" ? "cell" : kind === "vertex" ? "vertice" : kind}${refs.length === 1 ? "" : "s"}`.replace("1 vertice", "1 vertex") });
  return refs.length;
}

/** Presses the topology takes: the viewport's own `takePresses` where it has one (WebGPU), else a
 *  capture listener on its view that keeps a taken press (and the click it ends in) from the
 *  viewport's own selection (the WebGL view). */
function hookPresses(vp: ViewportApi, taker: (e: PointerEvent) => ((move: PointerEvent) => void) | null): () => void {
  if (vp.takePresses) return vp.takePresses(taker);
  const el = viewElement(vp);
  if (!el) return () => {};
  let swallow = false;
  const down = (e: PointerEvent) => {
    if (taker(e) === null) return;
    swallow = true;
    e.stopImmediatePropagation();
    e.preventDefault();
  };
  const after = (e: Event) => {
    if (!swallow) return;
    e.stopImmediatePropagation();
    e.preventDefault();
    if (e.type === "click") swallow = false;
  };
  el.addEventListener("pointerdown", down, { capture: true });
  el.addEventListener("pointerup", after, { capture: true });
  el.addEventListener("click", after, { capture: true });
  return () => {
    el.removeEventListener("pointerdown", down, { capture: true });
    el.removeEventListener("pointerup", after, { capture: true });
    el.removeEventListener("click", after, { capture: true });
  };
}

/** Keep the Studio viewport in step with the partition mode while `active`. Returns the stop. */export function bindStudio(): () => void {
  const offs: (() => void)[] = [];
  // Each viewport drawing a pane: its selection (cells, plates) and its presses (the partition pane).
  let attached: (() => void)[] = [];
  const attach = () => {
    attached.forEach((f) => f());
    attached = [];
    for (const vp of apis()) {
      attached.push(vp.onSelectionChange(() => scheduleStudioSelection(vp)));
      // Labels are HTML in CSS px: placed again whenever the camera moves.
      attached.push(vp.onCameraChange(() => drawLabels(vp)));
    }
    // Clicks of every pane go to Measure (when armed) and topology first (`topoClick`); the hover
    // pre-highlights what a click would pick. Each viewport once.
    for (const vp of new Set(ORDER.map(apiOf).filter((a): a is ViewportApi => !!a))) {
      const pane = ORDER.find((p) => apiOf(p) === vp)!;
      attached.push(hookClicks(vp, paneTargets?.[pane]?.scene));
      attached.push(hookHover(vp));
      if ((pane !== "mesh" && pane !== "verify") || !paneTargets) {
        attached.push(hookBoxSelect(vp));
      }
    }
    registerMeasureViewports(
      paneTargets
        ? {
            all: () => apis(),
            forElement: (el) => {
              if (!el) return null;
              for (const vp of apis()) {
                const view = viewElement(vp);
                if (view && (view === el || view.contains(el))) return vp;
              }
              return null;
            },
          }
        : null,
    );
  };
  attach();
  rebind = attach;
  // A click does not say whether Alt was down: the press before it does.
  const altOf = (e: PointerEvent) => {
    lastPressAlt = e.altKey;
    lastPressAdditive = e.shiftKey || e.ctrlKey || e.metaKey;
  };
  window.addEventListener("pointerdown", altOf, { capture: true });
  offs.push(() => window.removeEventListener("pointerdown", altOf, { capture: true }));
  // Hide / show commands and keys act on the panes while the mode is up.
  offs.push(setVisibilityHost(paneVisibility));
  offs.push(() => {
    registerMeasureViewports(null);
    attached.forEach((f) => f());
    rebind = null;
  });
  offs.push(
    usePartitionStore.subscribe((s, prev) => {
      if (s.index !== prev.index || s.panes !== prev.panes || s.inputGlb !== prev.inputGlb || s.adjustedGlb !== prev.adjustedGlb || s.meshGlb !== prev.meshGlb || s.meshVol !== prev.meshVol) {
        if (s.index) void showInStudio();
        else hideFromStudio();
        ensureTraceRun();
        return;
      }
      if (s.view !== prev.view || s.colourBy !== prev.colourBy || s.replay !== prev.replay || s.feed !== prev.feed || s.excludes !== prev.excludes || s.selectIgnored !== prev.selectIgnored || s.doc !== prev.doc || s.inputTopo !== prev.inputTopo || s.adjustedTopo !== prev.adjustedTopo || s.cellClasses !== prev.cellClasses) {
        // (first: the check runs off this thread while the panes are restyled)
        if (s.colourBy !== prev.colourBy || s.feed !== prev.feed || s.excludes !== prev.excludes) ensureTraceRun();
        applyStyle();
        applyOverlays();
      } else if (s.translucent !== prev.translucent) {
        // Translucency toggle: fast-path transparency + edge overlay refresh (internal partition edges).
        applyTransparentView();
        applyOverlays();
      } else if (s.opacity !== prev.opacity) {
        // Opacity slider drag: fast-path `setTransparentView` only (zero recolouring, zero overlay rebuild).
        applyTransparentView();
      } else if (s.labels !== prev.labels || s.labelsAll !== prev.labelsAll || s.show !== prev.show) applyOverlays();
      else if (s.selectedElement !== prev.selectedElement || s.hoveredElement !== prev.hoveredElement) applyElementOverlays();
      if (s.frame && s.frame !== prev.frame) frame(s.frame.refs);
    }),
    useCreviceStore.subscribe(() => applyOverlays()),
    // A new selection colour: the selection highlights and the linked marks are drawn again in it.
    useAppearanceStore.subscribe((a, prev) => {
      if (a.selectionColor === prev.selectionColor) return;
      applyOverlays();
      markLinked(lastLinked.cells, lastLinked.plates);
    }),
    useTraceStore.subscribe((t, prev) => {
      if (t.contacts !== prev.contacts || t.crevices !== prev.crevices || t.selected !== prev.selected) {
        applyStyle();
        applyOverlays();
      }
    }),
    useVerifyStore.subscribe((v, prev) => {
      if (
        v.data !== prev.data ||
        v.mode !== prev.mode ||
        v.tolMm !== prev.tolMm ||
        v.maxScaleMm !== prev.maxScaleMm ||
        v.showFilled !== prev.showFilled ||
        v.showMissing !== prev.showMissing ||
        v.showGhost !== prev.showGhost
      ) {
        applyVerifyOverlays();
      }
    }),
    useTopoSelection.subscribe((s, prev) => {
      if (s.items !== prev.items) onTopoSelection();
      else if (s.hover !== prev.hover) applyHoverOverlays(true);
      if (s.filter !== prev.filter) {
        usePartitionStore.getState().setPickElement(false);
        applyFilter();
      }
    }),
  );
  applyFilter();
  if (usePartitionStore.getState().index) void showInStudio();
  return () => {
    offs.forEach((f) => f());
    if (useOptionsStore.getState().faceLevelPicking) useOptionsStore.getState().setFaceLevelPicking(false);
  };
}

/** Frame the partition pane's camera on crevice `index` of the open run's report. */
/** Frame the partition pane on a micro-feature (a box round its faces / edges / vertices and
 *  locator, never smaller than 1 % of the model) and select it (faces, else edges, else vertices,
 *  else its cells), as one step of the viewer's undo history. */
export function frameMicro(m: MicroFeature): void {
  const vp = apiOf("partition");
  const s = usePartitionStore.getState();
  if (!vp || !shown || !s.index || !shown.offsets.partition) return;
  const index = s.index;
  const pts: number[] = [];
  const faces = ownFaces(m);
  for (const f of faces) {
    const first = index.faceRanges(f)[0];
    if (!first) continue;
    const p = index.cell(first.cell)!.positions;
    for (let k = first.range.start * 9; k < (first.range.start + first.range.count) * 9; k++) pts.push(p[k]);
  }
  for (const e of m.edges) pts.push(...(index.edge(e)?.polyline ?? []));
  for (const v of m.vertices) pts.push(...(index.model.vertices.find((x) => x.id === v)?.p ?? []));
  if (m.locator) pts.push(...m.locator);
  if (!pts.length) for (const c of m.cells) pts.push(...(index.cell(c)?.positions ?? []));
  if (!pts.length) return;
  const lo = [Infinity, Infinity, Infinity];
  const hi = [-Infinity, -Infinity, -Infinity];
  for (let i = 0; i + 2 < pts.length; i += 3)
    for (let k = 0; k < 3; k++) {
      lo[k] = Math.min(lo[k], pts[i + k]);
      hi[k] = Math.max(hi[k], pts[i + k]);
    }
  const b = index.bounds;
  const half = Math.max(Math.hypot(b[3] - b[0], b[4] - b[1], b[5] - b[2]) * 0.01, Math.max(hi[0] - lo[0], hi[1] - lo[1], hi[2] - lo[2]) * 0.75);
  const o = shown.offsets.partition;
  const c = [0, 1, 2].map((k) => (lo[k] + hi[k]) / 2 + o[k]);
  vp.fitBox([c[0] - half, c[1] - half, c[2] - half], [c[0] + half, c[1] + half, c[2] + half]);
  const owner = index.model.owner;
  const [kind, ids]: [TopoKind, readonly number[]] = faces.length ? ["face", faces] : m.edges.length ? ["edge", m.edges] : m.vertices.length ? ["vertex", m.vertices] : ["solid", m.cells];
  recordViewerAction(
    "topo-select",
    () => {
      useTopoSelection.getState().setFilter(kind);
      useTopoSelection.getState().select(ids.map((id) => ({ owner, kind, id })), "replace");
    },
    { slices: topoSelectionSlices },
  );
}

export function frameCrevice(at: number): void {
  const vp = apiOf("partition");
  const s = usePartitionStore.getState();
  const cr = (parseCrevices(s.feed?.report) ?? []).find((c) => c.index === at);
  if (!vp || !shown || !s.index || !shown.offsets.partition || !cr) return;
  const o = shown.offsets.partition;
  const b = s.index.bounds;
  const index = s.index;
  // The crevice with its bodies' cells near it (the bodies are input bodies: their cells by plate).
  const near = cellsOfPlates(index, cr.bodies).map((id) => boxOf(index.cell(id)?.positions ?? [])).filter((x): x is Box => !!x);
  const f = creviceFrame(cr, near, Math.hypot(b[3] - b[0], b[4] - b[1], b[5] - b[2]) * 0.02);
  const pad = Math.max(f[3] - f[0], f[4] - f[1], f[5] - f[2]) * 0.15;
  vp.fitBox([f[0] + o[0] - pad, f[1] + o[1] - pad, f[2] + o[2] - pad], [f[3] + o[0] + pad, f[4] + o[1] + pad, f[5] + o[2] + pad]);
}

/** Pick row `id` of the trace mode's list (a contact, a crevice or a change) and frame the partition
 *  pane on it: its location with its cells near it, as a crevice is framed. */
export function frameTrace(id: string): void {
  useTraceStore.getState().select(id);
  const vp = apiOf("partition");
  const s = usePartitionStore.getState();
  const row = traceContext(s)?.rows.find((r) => r.id === id);
  if (!vp || !shown || !s.index || !shown.offsets.partition || !row) return;
  const index = s.index;
  const o = shown.offsets.partition;
  const b = index.bounds;
  const boxes = row.cells.map((c) => boxOf(index.cell(c)?.positions ?? [])).filter((x): x is Box => !!x);
  let f: Box | null = null;
  if (row.location) f = creviceFrame({ index: -1, bodies: row.bodies, locator: row.location, width: row.size || null, addedVolume: null, status: "skipped", reason: "" }, boxes, Math.hypot(b[3] - b[0], b[4] - b[1], b[5] - b[2]) * 0.02);
  else if (boxes.length) f = boxes.reduce((a, x) => [0, 1, 2, 3, 4, 5].map((k) => (k < 3 ? Math.min(a[k], x[k]) : Math.max(a[k], x[k]))) as unknown as Box);
  if (!f) return;
  const pad = Math.max(f[3] - f[0], f[4] - f[1], f[5] - f[2]) * 0.15;
  vp.fitBox([f[0] + o[0] - pad, f[1] + o[1] - pad, f[2] + o[2] - pad], [f[3] + o[0] + pad, f[4] + o[1] + pad, f[5] + o[2] + pad]);
}

/** Frame the camera on refs of the partition pane. */
function frame(refs: readonly TopoRef[]): void {
  const vp = apiOf("partition");
  const s = usePartitionStore.getState();
  if (!vp || !shown || !s.index || !shown.offsets.partition) return;
  const o = shown.offsets.partition;
  const lo = [Infinity, Infinity, Infinity];
  const hi = [-Infinity, -Infinity, -Infinity];
  const add = (p: ArrayLike<number>) => {
    for (let i = 0; i + 2 < p.length; i += 3) for (let k = 0; k < 3; k++) {
      lo[k] = Math.min(lo[k], p[i + k] + o[k]);
      hi[k] = Math.max(hi[k], p[i + k] + o[k]);
    }
  };
  for (const r of refs) {
    const id = Number(r.id);
    if (r.kind === "solid") add(s.index.cell(id)?.positions ?? []);
    else if (r.kind === "face") for (const { cell, range } of s.index.faceRanges(id)) add(s.index.cell(cell)!.positions.subarray(range.start * 9, (range.start + range.count) * 9));
    else if (r.kind === "edge") add(s.index.edge(id)?.polyline ?? []);
    else add(s.index.model.vertices.find((v) => v.id === id)?.p ?? []);
  }
  if (!Number.isFinite(lo[0])) return;
  const pad = Math.max(hi[0] - lo[0], hi[1] - lo[1], hi[2] - lo[2]) * 0.5 + 1e-3;
  vp.fitBox([lo[0] - pad, lo[1] - pad, lo[2] - pad], [hi[0] + pad, hi[1] + pad, hi[2] + pad]);
}

// --- the mesh-quality inspector's view (MeshQualityInspector) -----------------------------------

/** One coloured set of triangles (model coordinates) the inspector draws. */
export interface QualityMesh {
  readonly tris: Float32Array;
  readonly color: readonly [number, number, number];
  readonly opacity?: number;
  readonly onTop?: boolean;
  /** False: drawn over the pane's own (opaque) elements without writing depth, so the element
   *  edges drawn after it still show. */
  readonly depthWrite?: boolean;
}

/** Where the inspector draws and picks: the mesh pane (over the run's mesh.glb; or, in a window of
 *  its own with no mesh.glb, empty -- drawn where the partition window draws its cells), else the
 *  partition pane over the cells. With the viewport, the model -> world offset, and the source whose
 *  objects the drawing covers (null: nothing to fade). */
function qualityTarget(): { pane: StudioPane; vp: ViewportApi; offset: Vec3; covers: string | null } | null {
  if (!shown) return null;
  const mesh = apiOf("mesh");
  if (mesh && shown.sources.mesh && shown.offsets.mesh) return { pane: "mesh", vp: mesh, offset: shown.offsets.mesh, covers: shown.sources.mesh };
  const part = apiOf("partition");
  if (mesh && paneTargets && mesh !== part && shown.offsets.partition) return { pane: "mesh", vp: mesh, offset: shown.offsets.partition, covers: null };
  if (part && shown.sources.partition && shown.offsets.partition) return { pane: "partition", vp: part, offset: shown.offsets.partition, covers: shown.sources.partition };
  return null;
}

/** The pane the inspector draws in and picks on. */
export function qualityPane(): StudioPane | null {
  return qualityTarget()?.pane ?? null;
}

/** Fade the quality pane's own objects while the inspector colours its elements. */
let qualityFade = false;

/** Draw `meshes` over the quality pane (null clears); `fadeBase` fades the pane's own objects. */
export function setQualityOverlay(meshes: readonly QualityMesh[] | null, fadeBase = false): void {
  const t = qualityTarget();
  for (const vp of apis()) vp.overlays("quality").clear();
  if (qualityFade !== (fadeBase && !!meshes)) {
    qualityFade = fadeBase && !!meshes;
    applyStyle();
  }
  if (!t || !meshes) return;
  const layer = t.vp.overlays("quality");
  const matrix = translate(t.offset);
  meshes.forEach((m, i) => {
    if (!m.tris.length) return;
    layer.addMesh({ positions: m.tris, indices: Uint32Array.from({ length: m.tris.length / 3 }, (_, k) => k), color: m.color, opacity: m.opacity ?? 1, onTop: m.onTop ?? false, clipped: true, matrix, fitted: false, renderOrder: 20 + i, ...(m.depthWrite === false ? { depthWrite: false } : {}) });
  });
  // Re-add mesh-pane element edges after the quality bins so older adacpp_render.wasm builds
  // (which draw blended overlays in creation order when setInstanceRenderOrder is absent) still
  // draw the edges on top of the quality colours.
  if (t.pane === "mesh" && meshPaneDrawn?.edges) {
    meshPaneDrawn = null;
    applyMeshPaneOverlays();
  }
}

/** One element highlighted over the quality pane (its own layer: the colouring is not redrawn). */
export function setQualityHighlight(tris: Float32Array | null): void {
  for (const vp of apis()) vp.overlays("quality-pick").clear();
  const t = qualityTarget();
  if (!t || !tris || !tris.length) return;
  t.vp.overlays("quality-pick").addMesh({ positions: tris, indices: Uint32Array.from({ length: tris.length / 3 }, (_, k) => k), color: [0.1, 0.8, 1], opacity: 0.9, onTop: true, matrix: translate(t.offset), fitted: false, renderOrder: 40 });
}

/** The ray (model coordinates of the quality pane) under a client position, or null. */
export function qualityRay(clientX: number, clientY: number): { origin: number[]; dir: number[] } | null {
  const t = qualityTarget();
  const vp = t?.vp;
  const view = vp ? viewElement(vp) : null;
  const off = t?.offset;
  const pose = vp?.cameraPose();
  if (!vp || !view || !off || !pose) return null;
  const rect = view.getBoundingClientRect();
  const size = vp.projectToScreen(new Float32Array(3), 0, new Float32Array(3));
  const ray = pixelRay(pose, clientX - rect.left, clientY - rect.top, size.width, size.height);
  return { origin: [ray.origin[0] - off[0], ray.origin[1] - off[1], ray.origin[2] - off[2]], dir: [...ray.dir] };
}

/** Take the quality pane's clicks while `on` returns true: `handler` gets each click's position. */
export function hookQualityPresses(handler: (clientX: number, clientY: number) => void): () => void {
  const vp = qualityTarget()?.vp;
  if (!vp) return () => {};
  return hookPresses(vp, (e) => {
    if (e.button !== 0) return null;
    handler(e.clientX, e.clientY);
    return () => {};
  });
}

/** Frame the quality pane's camera on a box in model coordinates. */
export function frameQualityBox(lo: readonly number[], hi: readonly number[]): void {
  const t = qualityTarget();
  if (!t) return;
  const { vp, offset: o } = t;
  const pad = Math.max(hi[0] - lo[0], hi[1] - lo[1], hi[2] - lo[2]) * 0.4 + 1e-3;
  vp.fitBox([lo[0] + o[0] - pad, lo[1] + o[1] - pad, lo[2] + o[2] - pad], [hi[0] + o[0] + pad, hi[1] + o[1] + pad, hi[2] + o[2] + pad]);
}

// --- the Verify pane's volume-diff & deviation overlay -------------------------------------------

/** Draw the binned verify diff layers onto the "verify" pane's overlay layer (null clears). */
export function setVerifyOverlay(layers: readonly VerifyOverlayLayer[] | null): void {
  for (const vp of apis()) vp.overlays("verify").clear();
  const vp = apiOf("verify");
  const off = shown?.offsets.verify;
  if (!vp || !off || !layers?.length) return;
  const layer = vp.overlays("verify");
  const matrix = translate(off);
  for (const l of layers) {
    if (!l.positions.length) continue;
    layer.addMesh({
      positions: l.positions,
      indices: Uint32Array.from({ length: l.positions.length / 3 }, (_, k) => k),
      color: l.color,
      opacity: l.opacity,
      lit: { metalness: 0.08, roughness: 0.65 },
      clipped: true,
      matrix,
      fitted: true,
      renderOrder: l.renderOrder,
      ...(l.depthWrite === false ? { depthWrite: false } : {}),
    });
  }
}

/** Rebuild and draw the Verify pane's overlay from `useVerifyStore`. */
export function applyVerifyOverlays(): void {
  const ps = usePartitionStore.getState();
  const vs = useVerifyStore.getState();
  if (!ps.panes.verify || !vs.data) {
    setVerifyOverlay(null);
    return;
  }
  const layers = buildVerifyLayers(vs.data, {
    mode: vs.mode,
    tolMm: vs.tolMm,
    maxScaleMm: vs.maxScaleMm,
    showFilled: vs.showFilled,
    showMissing: vs.showMissing,
    showGhost: vs.showGhost,
  });
  setVerifyOverlay(layers);
}

/** Frame the verify pane (and all camera-linked sibling panes) on a point in model coordinates. */
export function frameVerifyPoint(point: Vec3, radius?: number): void {
  const s = usePartitionStore.getState();
  if (!shown || !s.index) return;
  const pane: StudioPane | null =
    shown.offsets.verify && apiOf("verify")
      ? "verify"
      : shown.offsets.partition && apiOf("partition")
        ? "partition"
        : shown.offsets.input && apiOf("input")
          ? "input"
          : null;
  if (!pane) return;
  const vp = apiOf(pane);
  const o = shown.offsets[pane];
  if (!vp || !o) return;
  const b = s.index.bounds;
  const diag = Math.hypot(b[3] - b[0], b[4] - b[1], b[5] - b[2]);
  const r = radius !== undefined && radius > 0 ? radius : Math.max(diag * 0.04, 0.02);
  vp.fitBox(
    [point[0] + o[0] - r, point[1] + o[1] - r, point[2] + o[2] - r],
    [point[0] + o[0] + r, point[1] + o[1] + r, point[2] + o[2] + r],
  );
}

/** A right-click: select what is under the pointer (in the pane window it lands in, or the one
 *  shared view) unless it is selected already, as the Scene's own right-click does. True when
 *  something is there. The topology and input selections follow (`onStudioSelection`). */
export async function selectUnderPointer(target: Element | null, clientX: number, clientY: number): Promise<boolean> {
  const pane = (target?.closest?.("[data-pane]") as HTMLElement | null)?.dataset.pane as StudioPane | undefined;
  const vp = pane ? apiOf(pane) : (apiOf("input") ?? apiOf("partition"));
  const view = vp ? viewElement(vp) : null;
  if (!vp?.surfaceAt || !view) return false;
  const rect = view.getBoundingClientRect();
  const ref = (await vp.surfaceAt(clientX - rect.left, clientY - rect.top))?.ref;
  if (!ref) return false;
  if (vp.selection().some((r) => r.model === ref.model && r.id === ref.id)) return true;
  vp.setSelection([ref]);
  // The selection is read once the change is whole (a microtask): let it land.
  await new Promise((r) => setTimeout(r, 0));
  return true;
}

/** The face under a right-click (either pane, whatever the pick mode), or null. A face not in the
 *  selection replaces the selected faces, as the Scene's own right-click does with objects. */
export function faceUnderPointer(target: Element | null, clientX: number, clientY: number): TopoRef | null {
  const pane = (target?.closest?.("[data-pane]") as HTMLElement | null)?.dataset.pane as StudioPane | undefined;
  const vp = pane ? apiOf(pane) : (apiOf("partition") ?? apiOf("input"));
  const view = vp ? viewElement(vp) : null;
  if (!vp || !view) return null;
  const rect = view.getBoundingClientRect();
  const face = candidatesAt(vp, clientX - rect.left, clientY - rect.top, "face")?.list[0] ?? null;
  if (!face) return null;
  const sel = useTopoSelection.getState();
  // The selected cells stay: they are what Extend face / Remove cells at plane act on.
  if (!sel.items.some((r) => r.owner === face.owner && r.kind === "face" && r.id === face.id)) sel.select([...sel.items.filter((r) => r.kind === "solid"), face], "replace");
  return face;
}

/** The partition cell under a client position (either pane window), or null. */
export function cellUnderPointer(target: Element | null, clientX: number, clientY: number): number | null {
  const pane = (target?.closest?.("[data-pane]") as HTMLElement | null)?.dataset.pane as StudioPane | undefined;
  const vp = pane ? apiOf(pane) : apiOf("partition");
  const view = vp ? viewElement(vp) : null;
  if (!vp || !view) return null;
  const rect = view.getBoundingClientRect();
  return partitionGeometryAt(vp, clientX - rect.left, clientY - rect.top)?.cell ?? null;
}

/** A face op's preview over the partition pane (triangles in its model coordinates; null clears). */
export function setFaceOpsPreview(tris: Float32Array | null, removed: Float32Array | null = null): void {
  for (const vp of apis()) vp.overlays("face-ops").clear();
  const vp = apiOf("partition");
  const off = shown?.offsets.partition;
  if (!vp || !off) return;
  // The cells a trim removes, in red, under the plane.
  if (removed?.length) vp.overlays("face-ops").addMesh({ positions: removed, indices: Uint32Array.from({ length: removed.length / 3 }, (_, i) => i), color: [0.9, 0.12, 0.1], opacity: 0.55, depthWrite: false, onTop: true, matrix: translate(off), fitted: false, renderOrder: 14 });
  if (!tris || !tris.length) return;
  vp.overlays("face-ops").addMesh({ positions: tris, indices: Uint32Array.from({ length: tris.length / 3 }, (_, i) => i), color: [0.98, 0.55, 0.15], opacity: 0.45, onTop: true, matrix: translate(off), fitted: false, renderOrder: 15 });
}

// --- hide / show through the viewer's own commands, keys and undo history ------------------------

/** What the last hide hid, for Show selected with nothing selected (the viewer's one-shot memory). */
let lastPaneHide: { cells: number[]; inputs: ObjectRef[] } | null = null;

/** The input bodies picked in the input pane, as its objects. */
function inputSelectionRefs(): ObjectRef[] {
  const s = usePartitionStore.getState();
  return shown ? s.inputSelection.map((n) => shown!.inputRefs.get(n)).filter((r): r is ObjectRef => !!r) : [];
}

/** Run a pane visibility change as ONE step of the viewer's undo history: the cells' view (the
 *  partition and mesh panes) and every pane window's own hidden set, put back together. */
function recordPanes(kind: "hide" | "hide-others" | "show" | "show-all" | "show-complement", fn: () => boolean): boolean {
  return recordViewerAction(kind, fn, { slices: partitionViewSlices, viewports: paneTargets ? apis() : [activeViewport()] });
}

/** The partition mode's answer to Hide selected / Hide others / Show all / Show selected / Show
 *  complement (`utils/scene/visibilityActions`): the same commands, keys (Shift+H, Shift+I, Shift+U...)
 *  and undo as the viewer's, acting on every pane. */
export const paneVisibility: VisibilityHost = {
  hideSelection: () => {
    const s = usePartitionStore.getState();
    if (!s.index || !shown) return false;
    const cells = cellsToHide(s.index, useTopoSelection.getState().items);
    const inputs = inputSelectionRefs();
    if (!cells.length && !inputs.length) return false;
    lastPaneHide = { cells, inputs };
    return recordPanes("hide", () => hideSelectionInPanes());
  },
  hideOthers: () => {
    const s = usePartitionStore.getState();
    if (!s.index || !shown) return false;
    const cells = cellsToHide(s.index, useTopoSelection.getState().items);
    const inputs = inputSelectionRefs();
    if (!cells.length && !inputs.length) return false;
    lastPaneHide = null;
    return recordPanes("hide-others", () => {
      if (cells.length) s.setView(isolateCells(s.index!.model.cells.map((c) => c.id), cells));
      if (inputs.length) apiOf("input")?.isolate(inputs);
      return true;
    });
  },
  showAll: () => {
    if (!usePartitionStore.getState().index || !shown) return false;
    lastPaneHide = null;
    return recordPanes("show-all", () => {
      showAllInPanes();
      return true;
    });
  },
  showSelection: () => {
    const s = usePartitionStore.getState();
    if (!s.index || !shown) return false;
    const cells = cellsToHide(s.index, useTopoSelection.getState().items).filter((c) => s.view.hidden.has(c));
    const inputs = inputSelectionRefs();
    const restore = cells.length || inputs.length ? { cells, inputs } : lastPaneHide;
    if (!restore) return false;
    lastPaneHide = null;
    return recordPanes("show", () => {
      if (restore.cells.length) s.setView(showCells(s.view, restore.cells));
      if (restore.inputs.length) apiOf("input")?.show(restore.inputs);
      return true;
    });
  },
  showComplement: () => {
    const s = usePartitionStore.getState();
    if (!s.index || !shown) return false;
    lastPaneHide = null;
    return recordPanes("show-complement", () => {
      const all = s.index!.model.cells.map((c) => c.id);
      s.setView({ hidden: new Set(all.filter((c) => !s.view.hidden.has(c))), ghost: s.view.ghost });
      apiOf("input")?.showComplement?.();
      return true;
    });
  },
  hasSelection: () => {
    const s = usePartitionStore.getState();
    return !!s.index && !!shown && (cellsToHide(s.index, useTopoSelection.getState().items).length > 0 || inputSelectionRefs().length > 0);
  },
  hasHidden: () => {
    const s = usePartitionStore.getState();
    return !!s.index && !!shown && (s.view.hidden.size > 0 || !!apiOf("input")?.hasHidden?.());
  },
};