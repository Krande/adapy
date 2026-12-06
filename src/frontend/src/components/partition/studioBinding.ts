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
//                 picking (the cells' face ranges carry the topology face ids). Edge / vertex
//                 filter and Alt+click pick-through: a press the viewport hands over (`takePresses`),
//                 resolved on the topology (screen-space nearest edge / vertex, CPU ray).
//   overlays      B-rep edges, seed ticks, sweep arrows, selected faces / edges / vertices
//                 (`overlays("partition")`); pane titles and id labels as plain HTML over the view, in CSS px (`labelLayout.ts`).

import { loadModel } from "@/components/viewer/sceneHelpers/loadModel";
import { useOptionsStore } from "@/state/optionsStore";
import { usePartitionStore } from "@/state/partition/partitionStore";
import { useSectionStore } from "@/state/sectionStore";
import { useTreeViewStore } from "@/state/treeViewStore";
import { useViewerHistoryStore } from "@/state/viewerHistoryStore";
import { keptByClips } from "@/topo/clipTool";
import type { TopoIndex } from "@/topo/model";
import { cycleLabel, pickCandidates, pixelRay, rayHits, screenNearestEdge, screenNearestVertex, verticesOfEdges } from "@/topo/pick";
import type { TopoRef, Vec3 } from "@/topo/ref";
import { useTopoSelection } from "@/topo/selectionStore";
import { encodeStudioGlb } from "@/topo/studioGlb";
import { cellsByColour, cellTechnique } from "@/utils/partition/cellColours";
import { entityId } from "@/utils/partition/reference";
import { cellBodies, cellIdOfName, cellNodeName, cellsOfPlates, inputBodies, meshBodies, platesOfCells } from "@/utils/partition/studioPanes";
import { pointsAlong } from "@/utils/partition/geometry";
import { createSelectionLink } from "@/utils/partition/selectionLink";
import { boxOf, creviceBox, creviceFrame, creviceOverride, markerSize, parseCrevices, WELD_FILL_COLOR, type Box } from "@/utils/partition/crevices";
import { useCreviceStore } from "@/state/partition/creviceStore";
import { cellsToHide } from "@/utils/partition/hideSelection";
import { EMPTY_VIEW, hideCells as hideCellsView } from "@/topo/displayGroups";
import { isIgnored } from "@/utils/partition/excludes";
import { offsetMatrix, paneOffset } from "@/utils/partition/paneCamera";
import { sceneOffset } from "@/state/sceneFrameStore";
import { shiftSourceX } from "@/utils/scene/handlers/side_by_side";
import { describeObject, findObjectsByName } from "@/utils/tree_view/modelSource";
import { layoutLabels, renderLabels, type LabelItem } from "@/utils/partition/labelLayout";
import { glbBufferViews } from "@/utils/glb/glbBufferView";
import { activeViewport, notifyModelLoaded, notifyViewportPick, type ObjectRef, type ViewportApi } from "@/viewport/api/viewportApi";
import type { NativeScene } from "@/viewport/native/nativeScene";

export type StudioPane = "input" | "partition" | "mesh";
const ORDER: StudioPane[] = ["input", "partition", "mesh"];
const TITLES: Record<StudioPane, string> = { input: "Input solids", partition: "Partitioned solid", mesh: "Hex mesh" };
const LINK = "#22d3ee";
const SEL: readonly [number, number, number] = [0.13, 0.83, 0.93];
const HOVER: readonly [number, number, number] = [0.99, 0.88, 0.28];
const MAX_LABELS = 400;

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
  const input = apiOf("input");
  if (input && shown?.sources.input && s.inputSelection.length) {
    const refs = s.inputSelection.map((n) => shown!.inputRefs.get(n)).filter((r): r is ObjectRef => !!r);
    if (refs.length) {
      input.hide(refs);
      any = true;
    }
  }
  return any;
}

/** Show what was hidden: in one pane, or in all of them (and every cell). */
export function showAllInPanes(pane?: StudioPane): void {
  const s = usePartitionStore.getState();
  if (!pane || pane !== "input") s.setView(EMPTY_VIEW);
  for (const p of pane ? [pane] : ORDER) {
    const vp = apiOf(p);
    const refs = p === "input" ? [...(shown?.inputRefs.values() ?? [])] : [];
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
  if (td.source_name === sourceName) return ts.clearTreeData();
  if (!Array.isArray(td.children)) return;
  const remaining = td.children.filter((c) => c.source_name !== sourceName);
  if (remaining.length === td.children.length) return;
  if (remaining.length) ts.setTreeData({ ...td, children: remaining });
  else ts.clearTreeData();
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
  return { input: `partition/${s}/input.glb`, partition: `partition/${s}/cells.glb`, mesh: `partition/${s}/mesh.glb` };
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
  for (const p of ORDER) if (!s.panes[p] || (p === "mesh" && !s.meshGlb)) unloadPane(p, sources[p]);

  const name = s.doc?.name ?? "partition";
  const overrides = s.replay?.cells ?? new Map();
  const glbs: Partial<Record<StudioPane, Uint8Array>> = {};
  const bodies = inputBodies(s.inputGlb, index, s.result, s.feed?.report?.bodies);
  if (s.panes.input) glbs.input = encodeStudioGlb(bodies, { rootName: `${TITLES.input} - ${name}`, assemblyGuid: `partition-${slug(s.key)}-input` });
  const meshList = s.meshGlb ? meshBodies(s.meshGlb) : [];
  if (s.panes.mesh && meshList.length) glbs.mesh = encodeStudioGlb(meshList, { rootName: `${TITLES.mesh} - ${name}`, assemblyGuid: `partition-${slug(s.key)}-mesh` });
  if (s.panes.partition) glbs.partition = encodeStudioGlb(cellBodies(index, overrides), { rootName: `${TITLES.partition} - ${name}`, assemblyGuid: `partition-${slug(s.key)}-cells` });

  // The cells last: the face-picking switch follows the last model loaded, and the cells carry
  // the face ranges.
  const loadOrder: StudioPane[] = ["input", "mesh", "partition"];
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
      t.scene.load(bytes, key, { sourceName: sources[p], translate: true });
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

  // In the one Studio viewport: side by side along X, in pane order.
  const b = index.bounds;
  const step = (b[3] - b[0]) * 1.25 || 1;
  const placed = ORDER.filter((p) => glbs[p] && apiOf(p));
  if (!paneTargets) placed.forEach((p, i) => shiftSourceX(sources[p], i * step, activeViewport()));

  const cellNames = index.model.cells.map((c) => cellNodeName(c.id));
  const cellRefs = new Map<number, ObjectRef>();
  const meshRefs = new Map<number, ObjectRef>();
  const inputRefs = new Map<string, ObjectRef>();
  const offsets: Partial<Record<StudioPane, Vec3>> = {};
  for (const p of placed) {
    if (p === "input") {
      await waitForRows(sources.input, bodies.slice(0, 1).map((x) => x.name));
      for (const f of findObjectsByName(bodies.map((x) => x.name), { sourceName: sources.input })) inputRefs.set(f.name, { model: f.model, id: f.id });
    } else {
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
    if (p === "input") {
      const body = bodies[0];
      ref = body ? inputRefs.get(body.name) : undefined;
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

  shown = { key: s.key, index, sources, offsets, cellRefs, meshRefs, inputRefs };
  applyStyle();
  applyOverlays();
  for (const api of apis()) api.fitAll();
}

/** Remove the panes from the viewport (leaving the partition mode, closing the partition). */
export function hideFromStudio(): void {
  if (shown) {
    for (const [p, src] of Object.entries(shown.sources) as [StudioPane, string][]) if (src) unloadPane(p, src);
    for (const vp of apis()) {
      vp.overlays("partition").clear();
      vp.overlays("quality").clear();
      vp.overlays("quality-pick").clear();
      labelLayers.get(vp)?.remove();
      labelLayers.delete(vp);
      vp.setObjectMarks?.(new Map());
      vp.setObjectFade?.(null);
    }
  }
  shown = null;
}

/** Colours, hidden and ghosted cells, from the partition store. */
/** Ignored input bodies while "Select ignored" is on: solid, pickable, in this grey. */
export const IGNORED_COLOUR = "#8a8f98";

export function applyStyle(): void {
  const s = usePartitionStore.getState();
  if (!shown || !s.index || s.index !== shown.index) return;
  const input = { index: s.index, choice: s.colourBy, overrides: s.replay?.cells ?? new Map(), fallback: s.doc?.options.mesh?.fallback, diff: s.feed?.diff ?? null };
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
}

const translate = (o: Vec3 | undefined): number[] | null => (o ? offsetMatrix(o) : null);

/** Edges, seeds, sweep arrows and the topology selection drawn over the partition pane; pane
 *  titles and id labels. */
export function applyOverlays(): void {
  const vp = apiOf("partition");
  const s = usePartitionStore.getState();
  if (!vp || !shown || !s.index || s.index !== shown.index) return;
  const index = s.index;
  const layer = vp.overlays("partition");
  layer.clear();
  const off = shown.offsets.partition;
  const matrix = translate(off);
  const shownCells = new Set(index.model.cells.filter((c) => !s.view.hidden.has(c.id) && !s.view.ghost.has(c.id)).map((c) => c.id));
  const edgeIds = index.model.edges.filter((e) => e.faces.some((f) => (index.face(f)?.cells ?? []).some((c) => shownCells.has(c)))).map((e) => e.id);

  if (shown.sources.partition) {
    // B-rep edges of the shown cells.
    const seg: number[] = [];
    for (const id of edgeIds) {
      const p = index.edge(id)!.polyline;
      for (let i = 0; i + 5 < p.length; i += 3) seg.push(p[i], p[i + 1], p[i + 2], p[i + 3], p[i + 4], p[i + 5]);
    }
    if (seg.length) layer.addLines({ segments: new Float32Array(seg), color: [0.08, 0.09, 0.1], widthPx: 1, clipped: true, matrix, fitted: false });
    // Seed ticks: free seeds blue, constrained red.
    const free: number[] = [];
    const pinned: number[] = [];
    for (const [id, seed] of s.replay?.seeds ?? []) {
      if (!edgeIds.includes(id)) continue;
      for (const pt of pointsAlong(index.edge(id)!.polyline, seed.n)) (seed.constraint === "free" ? free : pinned).push(...pt);
    }
    if (free.length) layer.addPoints({ positions: new Float32Array(free), color: [0.08, 0.4, 0.75], sizePx: 5, clipped: true, matrix, fitted: false });
    if (pinned.length) layer.addPoints({ positions: new Float32Array(pinned), color: [0.72, 0.11, 0.11], sizePx: 8, clipped: true, matrix, fitted: false });
    // Sweep arrows (a shaft and two barbs) on swept cells.
    const arrows: number[] = [];
    const scale = Math.hypot(index.bounds[3] - index.bounds[0], index.bounds[4] - index.bounds[1], index.bounds[5] - index.bounds[2]);
    for (const c of index.model.cells) {
      if (!shownCells.has(c.id) || cellTechnique(index, s.replay?.cells ?? new Map(), c.id) !== "sweep") continue;
      const d = c.attrs.sweep_dir as Vec3 | null | undefined;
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

    // The topology selection and hover: faces as see-through meshes (both sides of an internal
    // face), edges as thick lines, vertices as points -- drawn over the model.
    const sel = useTopoSelection.getState();
    const drawRefs = (refs: readonly TopoRef[], color: readonly [number, number, number]) => {
      const mine = refs.filter((r) => r.owner === index.model.owner);
      const tri: number[] = [];
      for (const r of mine) {
        if (r.kind !== "face") continue;
        for (const { cell, range } of index.faceRanges(Number(r.id))) {
          const p = index.cell(cell)!.positions;
          for (let k = range.start * 9; k < (range.start + range.count) * 9; k++) tri.push(p[k]);
        }
      }
      if (tri.length) {
        const pos = new Float32Array(tri);
        layer.addMesh({ positions: pos, indices: Uint32Array.from({ length: pos.length / 3 }, (_, i) => i), color, opacity: 0.6, onTop: true, matrix, fitted: false, renderOrder: 10 });
      }
      const eseg: number[] = [];
      for (const r of mine) {
        if (r.kind !== "edge") continue;
        const p = index.edge(Number(r.id))?.polyline ?? new Float32Array(0);
        for (let i = 0; i + 5 < p.length; i += 3) eseg.push(p[i], p[i + 1], p[i + 2], p[i + 3], p[i + 4], p[i + 5]);
      }
      if (eseg.length) layer.addLines({ segments: new Float32Array(eseg), color, widthPx: 4, onTop: true, matrix, fitted: false, renderOrder: 11 });
      const vpts: number[] = [];
      for (const r of mine) {
        if (r.kind !== "vertex") continue;
        const v = index.model.vertices.find((x) => x.id === Number(r.id));
        if (v) vpts.push(...v.p);
      }
      if (vpts.length) layer.addPoints({ positions: new Float32Array(vpts), color, sizePx: 10, onTop: true, matrix, fitted: false, renderOrder: 12 });
    };
    drawRefs(sel.items, SEL);
    if (sel.hover) drawRefs([sel.hover], HOVER);

    // Crevices (report.json `crevices`): filled ones as solid weld-fill blocks, skipped candidates as
    // outlines; the user's fill / skip journal op wins over the run's status; the picked one thicker.
    const crevices = parseCrevices(s.feed?.report) ?? [];
    const picked = useCreviceStore.getState().selected;
    for (const cr of crevices) {
      const status = creviceOverride(cr, s.doc?.journal ?? [], index.tol * 10 + scale * 1e-4) ?? cr.status;
      const box = creviceBox(cr, markerSize(cr, scale * 0.01));
      const hot = cr.index === picked;
      if (status === "filled") layer.addMesh({ positions: box.positions, indices: box.indices, color: WELD_FILL_COLOR, opacity: hot ? 1 : 0.85, onTop: hot, matrix, fitted: false, renderOrder: 8 });
      layer.addLines({ segments: box.segments, color: hot ? SEL : WELD_FILL_COLOR, widthPx: hot ? 3 : status === "filled" ? 1 : 2, onTop: hot, clipped: true, matrix, fitted: false, renderOrder: 9 });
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
  labelSets.set(vp, labelItems);
  for (const api of apis()) drawLabels(api);
}

/** HTML label layers, one per viewport, and what each shows (world anchors). */
const labelLayers = new Map<ViewportApi, HTMLElement>();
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
    } else if (sourceName === shown.sources.input) plates.push(name);
  }
  const owner = s.index.model.owner;
  const filter = useTopoSelection.getState().filter;
  // In Cell mode a click selects cells (a plate's cells for an input body); the other filters
  // are picked on the topology (`takePress`).
  if (filter === "solid") {
    const fromPlates = cellsOfPlates(s.index, plates);
    // The Studio selection is the source here: it is not written back (`onTopoSelection`). In one
    // shared view (the WebGL fallback) writing the cells back replaced the input body just picked.
    link.fromViewport(() =>
      useTopoSelection.setState({
        items: [...cells, ...(cells.length ? [] : fromPlates)].map((id) => ({ owner, kind: "solid" as const, id })),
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
      return !(sourceName === shown!.sources.input && name && isIgnored(ignored, name));
    });
    link.write(() => quietly(() => (keep.length ? vp.setSelection(keep) : vp.clearSelection())));
    for (let i = plates.length - 1; i >= 0; i--) if (isIgnored(ignored, plates[i])) plates.splice(i, 1);
  }
  usePartitionStore.setState({ inputSelection: [...plates] });
  markLinked(cells, plates);
}

/** Mark what is linked to the selection in the other panes: a plate's cells (partition, mesh), a
 *  cell's plate (input) and its mesh block. */
function markLinked(cells: readonly number[], plates: readonly string[]): void {
  if (!shown) return;
  const marks = new Map<string, Map<string, string>>();
  const mark = (r: ObjectRef | undefined) => {
    if (!r) return;
    (marks.get(r.model) ?? marks.set(r.model, new Map()).get(r.model)!).set(r.id, LINK);
  };
  for (const id of cellsOfPlates(shown.index, plates)) {
    mark(shown.cellRefs.get(id));
    mark(shown.meshRefs.get(id));
  }
  for (const p of platesOfCells(shown.index, cells)) mark(shown.inputRefs.get(p));
  for (const id of cells) mark(shown.meshRefs.get(id));
  for (const vp of apis()) vp.setObjectMarks?.(marks);
}

/** Topology selection (tables, chips, queries) -> the Studio selection of the cells. */
function onTopoSelection(): void {
  if (link.fromViewportNow) {
    applyOverlays();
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
  applyOverlays();
}

/** Faces are picked on the topology (`takePress`), the same on every backend: the viewport's own
 *  face picking stays off while the partition panes are up. */
function applyFilter(): void {
  const o = useOptionsStore.getState();
  if (o.faceLevelPicking) o.setFaceLevelPicking(false);
}

/** A press the topology resolves itself, the same on every backend: faces by a CPU ray through the
 *  cells, edges and vertices on screen, and Alt+click pick-through (again on the same spot: the next
 *  one behind). Cells are the viewport's own click. */
function takePress(vp: ViewportApi, e: PointerEvent): ((move: PointerEvent) => void) | null {
  const s = usePartitionStore.getState();
  if (!shown || !s.index || s.index !== shown.index || e.button !== 0) return null;
  const filter = useTopoSelection.getState().filter;
  if (!e.altKey && filter === "solid") {
    cycle = null;
    return null;
  }
  const off = shown.offsets.partition;
  const view = viewElement(vp);
  if (!off || !view) return null;
  const rect = view.getBoundingClientRect();
  const x = e.clientX - rect.left;
  const y = e.clientY - rect.top;
  const index = s.index;
  const owner = index.model.owner;
  const planes = useSectionStore.getState().planes.filter((p) => p.enabled).map((p) => ({ normal: p.normal, constant: p.constant }));
  const toWorld = (p: Vec3): Vec3 => [p[0] + off[0], p[1] + off[1], p[2] + off[2]];
  const op = e.shiftKey || e.ctrlKey || e.metaKey ? "toggle" : "replace";
  const shownCells = new Set(index.model.cells.filter((c) => !s.view.hidden.has(c.id) && !s.view.ghost.has(c.id)).map((c) => c.id));

  if (e.altKey || filter === "face") {
    // Pick-through: the same pixel again steps to the next candidate; elsewhere lists afresh.
    const pose = vp.cameraPose();
    if (!pose) return null;
    const size = vp.projectToScreen(new Float32Array(3), 0, new Float32Array(3));
    const ray = pixelRay(pose, x, y, size.width, size.height);
    const origin: Vec3 = [ray.origin[0] - off[0], ray.origin[1] - off[1], ray.origin[2] - off[2]];
    const hits = rayHits(index, origin, ray.dir, shownCells, (p) => keptByClips(toWorld(p), planes));
    const kind = filter === "solid" ? "solid" : "face";
    const list = pickCandidates(index, hits, kind);
    if (!list.length) return e.altKey ? () => {} : null;
    if (!e.altKey) {
      cycle = null;
      useTopoSelection.getState().select([list[0]], op);
      return () => {};
    }
    const same = cycle && cycle.candidates.length === list.length && cycle.candidates.every((c, i) => c.id === list[i].id);
    cycle = same ? { candidates: list, index: (cycle!.index + 1) % list.length } : { candidates: list, index: 0 };
    const pick = cycle.candidates[cycle.index];
    useTopoSelection.getState().select([pick], op);
    usePartitionStore.setState({ pickNote: cycleLabel(index, cycle.candidates, cycle.index) });
    return () => {};
  }
  const project = (p: Vec3) => {
    const w = toWorld(p);
    const out = new Float32Array(3);
    vp.projectToScreen(new Float32Array(w), 1, out);
    return { x: out[0], y: out[1], visible: Number.isFinite(out[0]) && out[2] >= 0 && out[2] <= 1 && keptByClips(w, planes) };
  };
  const edges = index.model.edges.filter((ed) => ed.faces.some((f) => (index.face(f)?.cells ?? []).some((c) => shownCells.has(c)))).map((ed) => ed.id);
  const id = filter === "edge" ? screenNearestEdge(index, project, x, y, 8, edges) : screenNearestVertex(index, project, x, y, 8, verticesOfEdges(index, edges));
  if (id === null) return null; // nothing near: the viewport's own click (selects a cell, or clears)
  useTopoSelection.getState().select([{ owner, kind: filter, id }], op);
  return () => {};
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
    const part = apiOf("partition");
    if (part) attached.push(hookPresses(part, (e) => takePress(part, e)));
  };
  attach();
  rebind = attach;
  offs.push(() => {
    attached.forEach((f) => f());
    rebind = null;
  });
  offs.push(
    usePartitionStore.subscribe((s, prev) => {
      if (s.index !== prev.index || s.panes !== prev.panes || s.inputGlb !== prev.inputGlb || s.meshGlb !== prev.meshGlb) {
        if (s.index) void showInStudio();
        else hideFromStudio();
        return;
      }
      if (s.view !== prev.view || s.colourBy !== prev.colourBy || s.replay !== prev.replay || s.feed !== prev.feed || s.excludes !== prev.excludes || s.selectIgnored !== prev.selectIgnored || s.doc !== prev.doc) {
        applyStyle();
        applyOverlays();
      } else if (s.labels !== prev.labels || s.labelsAll !== prev.labelsAll) applyOverlays();
      if (s.frame && s.frame !== prev.frame) frame(s.frame.refs);
    }),
    useCreviceStore.subscribe(() => applyOverlays()),
    useTopoSelection.subscribe((s, prev) => {
      if (s.items !== prev.items) onTopoSelection();
      else if (s.hover !== prev.hover) applyOverlays();
      if (s.filter !== prev.filter) applyFilter();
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
    layer.addMesh({ positions: m.tris, indices: Uint32Array.from({ length: m.tris.length / 3 }, (_, k) => k), color: m.color, opacity: m.opacity ?? 1, onTop: m.onTop ?? false, matrix, fitted: false, renderOrder: 20 + i });
  });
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