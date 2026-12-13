// Side-by-side FEA & geometry/mesh comparison viewports in Results mode:
// Splits `studioViewArea()` so the primary Studio viewport stays fully interactive on the left,
// while one or more independent WebGPU comparison viewports sit next to it on the right:
//   - Solver runs (`kind === "result"`): full nodal & element fields, analysis step selector,
//     component / colormap / contour / warp / undeformed / edge-fade / element-edge masking,
//     plus cross-solver step & field synchronization and active-viewport control routing!
//   - Model & Geometry (`input | adjusted | partition | mesh`): full per-body / per-cell WebGPU
//     rendering with linked cameras AND automatic click-to-select & Shift+H/I/U hide/isolate/show
//     of the associated FEA elements (faces AND edges!) across primary and all result viewports.
//   - Active viewport (last clicked inside) governs the surrounding FEA Results UI panels.

import React, { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { createPortal } from "react-dom";

import { studioViewArea } from "@/components/partition/PaneStage";
import { modelPoint } from "@/plugins/scenePicks";
import { capabilities } from "@/services/capabilities";
import { withFieldDetail } from "@/services/fea/feaFieldDetail";
import { fetchElemFieldStep } from "@/services/feaElemFieldBlob";
import { fetchFieldStep } from "@/services/feaFieldBlob";
import { fetchMeshEdges } from "@/services/feaMeshEdges";
import { fetchMeshElements } from "@/services/feaMeshElements";
import type { FeaManifest, FeaManifestField, ScopeUrl } from "@/services/viewerApi";
import { useFeaAnimationStore } from "@/state/feaAnimationStore";
import { useFeaCompareStore, type CompareOption, type FeaSplitPaneEntry } from "@/state/feaCompareStore";
import { useFeaSetupStore } from "@/state/feaSetup/feaSetupStore";
import { usePartitionStore } from "@/state/partition/partitionStore";
import { usePerfStore } from "@/state/perfStore";
import { useSectionStore } from "@/state/sectionStore";
import { parseGlb } from "@/topo/glb";
import { encodeStudioGlb, type StudioBody } from "@/topo/studioGlb";
import { openFeaObjectInStudio } from "@/utils/feaSetup/openFeaObject";
import { readGlbMesh, type GlbMesh } from "@/utils/glb/glbMesh";
import { registerMeasureViewports } from "@/utils/measure/measureController";
import { cachedMeshPaneCells, meshPaneBodies } from "@/utils/partition/meshPane";
import { cellBodies, inputBodies, meshBodies } from "@/utils/partition/studioPanes";
import { mergeCaseSteps } from "@/utils/scene/fea/caseSteps";
import { COLORMAP_NAMES, getColormap } from "@/utils/scene/fea/colormaps";
import { DEFAULT_CONTOUR, normaliseLevels, resolveContourRange, type ContourSettings } from "@/utils/scene/fea/contourScale";
import { FEA_EDGE_COLOR, FEA_UNDEFORMED_COLOR } from "@/utils/scene/fea/edgeColors";
import { edgeFadeOpacity, pixelsPerUnitAtFocus, typicalEdgeLength } from "@/utils/scene/fea/edgeFade";
import { feaEdgeLinear, onFeaEdgeLookChange } from "@/utils/scene/fea/edgeLook";
import { elementLocalVertices, expandTriplesInto, paintElemField } from "@/utils/scene/fea/elemFieldPaint";
import {
  defaultReductionForField,
  matchFieldForManifest,
  matchReductionForField,
  matchStepForField,
  renderableFeaFields,
  stepHintFor,
} from "@/utils/scene/fea/feaCrossSolverMatch";
import { edgeOwners, maskHiddenEdges, type EdgeOwners } from "@/utils/scene/fea/feaEdgeFilter";
import {
  hideFeaElementsForGeometry,
  isolateFeaElementsForGeometry,
  pickDefaultNodalField,
  pickWarpField,
  selectFeaElementsForGeometry,
  type FeaResultTarget,
} from "@/utils/scene/fea/feaOverlayRuns";
import {
  broadcastFeaSync,
  getFeaViewportController,
  notifyFeaViewportControllerChanged,
  registerFeaViewportController,
  type FeaSyncPayload,
  type FeaViewportController,
  type FeaViewportSnapshot,
} from "@/utils/scene/fea/feaViewportRegistry";
import { fieldScalarRange, paintNodalField } from "@/utils/scene/fea/nodalFieldPaint";
import { isPropertyField } from "@/utils/scene/fea/propertyColors";
import { layerResultObjects, placeResultMesh } from "@/utils/scene/fea/streaming/layerSession";
import { isTimeHistory } from "@/utils/scene/fea/timeHistory";
import { feaUnpaintedColor, onFeaUnpaintedColorChange } from "@/utils/scene/fea/unpaintedColor";
import { linearHex, linearHexText } from "@/utils/scene/sceneColor";
import { setVisibilityHost, hideSelection, hideOthers, showAll } from "@/utils/scene/visibilityActions";
import { setSpaceMouseTarget } from "@/utils/spacemouse/spaceMouseTarget";
import { ensureViewportInput } from "@/viewport/input";
import { setInputTarget } from "@/viewport/api/inputTarget";
import { activeViewport, notifyViewportPick, type ViewportApi } from "@/viewport/api/viewportApi";
import { positionsDiagonal, type ResultMeshLayer, type ResultMeshObjects } from "@/viewport/api/resultLayer";
import { NativeScene, splitObjectKey } from "@/viewport/native/nativeScene";
import { createNativeViewportApi } from "@/viewport/native/nativeViewportApi";

export type { CompareOption };

let compareLoadSeq = 0;
const NO_POINTS = new Float32Array(0);
const UNDEFORMED_OPACITY = 0.45;

interface RegisteredPane {
  readonly id: string;
  readonly kind: FeaSplitPaneEntry["kind"];
  readonly api: ViewportApi;
  readonly scene: NativeScene;
  readonly host: HTMLElement;
  readonly getSelectedNames: () => string[];
  readonly getResultObjects: () => { readonly model: string; readonly ids: readonly string[] } | null;
  readonly refreshHiddenEdges: () => void;
}

function posesClose(
  a: { eye: readonly [number, number, number]; target: readonly [number, number, number]; roll?: number; fovDeg?: number },
  b: { eye: readonly [number, number, number]; target: readonly [number, number, number]; roll?: number; fovDeg?: number },
): boolean {
  const eps = 1e-5;
  return (
    Math.abs(a.eye[0] - b.eye[0]) < eps &&
    Math.abs(a.eye[1] - b.eye[1]) < eps &&
    Math.abs(a.eye[2] - b.eye[2]) < eps &&
    Math.abs(a.target[0] - b.target[0]) < eps &&
    Math.abs(a.target[1] - b.target[1]) < eps &&
    Math.abs(a.target[2] - b.target[2]) < eps &&
    Math.abs((a.roll ?? 0) - (b.roll ?? 0)) < 1e-4 &&
    Math.abs((a.fovDeg ?? 45) - (b.fovDeg ?? 45)) < 1e-3
  );
}

function cssGradientFor(colormap: string): string {
  const cm = getColormap(colormap);
  const rgb = new Float32Array(3);
  const stops: string[] = [];
  for (let i = 0; i <= 10; i++) {
    const t = i / 10;
    cm(t, rgb);
    stops.push(`rgb(${Math.round(rgb[0] * 255)}, ${Math.round(rgb[1] * 255)}, ${Math.round(rgb[2] * 255)}) ${Math.round(t * 100)}%`);
  }
  return `linear-gradient(to top, ${stops.join(", ")})`;
}

function fmtVal(v: number): string {
  if (!Number.isFinite(v)) return "—";
  const a = Math.abs(v);
  if (a === 0) return "0";
  if (a >= 1e5 || a < 1e-3) return v.toExponential(2);
  return v.toPrecision(4);
}

/** Extract `nid -> displayName` from a GLB's `id_hierarchy` scene extras (so Studio draw-range ids
 *  like `"3"` always resolve back to their plate or cell name). */
function extractIdHierarchyMap(bytes: Uint8Array): Map<string, string> {
  const map = new Map<string, string>();
  try {
    const glb = parseGlb(bytes);
    const sc = glb.json.scenes?.[glb.json.scene ?? 0] as { extras?: { id_hierarchy?: Record<string, [string, string | number]> } } | undefined;
    const ih = sc?.extras?.id_hierarchy;
    if (ih) {
      for (const [nid, entry] of Object.entries(ih)) {
        if (Array.isArray(entry) && typeof entry[0] === "string") {
          map.set(nid, entry[0]);
        }
      }
    }
  } catch {
    // ignore malformed GLB extras
  }
  return map;
}

function FeaComparePane({
  pane,
  options,
  linkCamera,
  active,
  focused,
  onActivate,
  onHoverFocus,
  onRegister,
  onBroadcastCamera,
  getExtraResultTargets,
  onClose,
  onSelectOption,
}: {
  pane: FeaSplitPaneEntry;
  options: readonly CompareOption[];
  linkCamera: boolean;
  active: boolean;
  focused: boolean;
  onActivate: () => void;
  onHoverFocus: () => void;
  onRegister: (id: string, entry: RegisteredPane | null) => void;
  onBroadcastCamera: (sourceId: string) => void;
  getExtraResultTargets: () => FeaResultTarget[];
  onClose: () => void;
  onSelectOption: (opt: CompareOption) => void;
}) {
  const hostRef = useRef<HTMLDivElement | null>(null);
  const apiRef = useRef<ViewportApi | null>(null);
  const sceneRef = useRef<NativeScene | null>(null);

  // Result mesh + edge + ghost layers & geometry buffers (for element fields + hidden-edge masking)
  const meshRef = useRef<GlbMesh | null>(null);
  const meshLayerRef = useRef<ResultMeshLayer | null>(null);
  const edgeLayerRef = useRef<ResultMeshLayer | null>(null);
  const ghostLayerRef = useRef<ResultMeshLayer | null>(null);
  const objectsRef = useRef<ResultMeshObjects | null>(null);
  const drawRangesRef = useRef<Map<string, [number, number]> | null>(null);
  const rawEdgeIndicesRef = useRef<Uint32Array | null>(null);
  const edgeOwnersRef = useRef<EdgeOwners | null>(null);
  const edgeMaskedRef = useRef<boolean>(false);
  const edgeSpacingRef = useRef<number>(0);
  const edgeOpacityRef = useRef<number>(1);
  const lastDispRef = useRef<Float32Array | null>(null);
  const localFacesRef = useRef<{
    renderToSource: Uint32Array;
    indices: Uint32Array;
    colors: Float32Array;
    displacement: Float32Array;
  } | null>(null);

  const autoScaleRef = useRef<number>(1);
  const nidToNameRef = useRef<Map<string, string>>(new Map());
  const resultObjectsRef = useRef<{ readonly model: string; readonly ids: readonly string[] } | null>(null);
  const loadedSourceRef = useRef<string | null>(null);
  const playPhaseRef = useRef<number>(0);

  // Initialize solver display defaults from the primary FEA store so every viewport shares the same
  // renderer look (colormap, warp, contour bands, layer, IP reduction, smooth shading).
  const initialAnim = useRef(useFeaAnimationStore.getState());
  const [manifest, setManifest] = useState<FeaManifest | null>(null);
  const [fieldName, setFieldName] = useState<string>("");
  const [reduction, setReduction] = useState<string>("magnitude");
  const [stepIndex, setStepIndex] = useState<number>(0);
  const [colormap, setColormap] = useState<string>(initialAnim.current.colormap || "abaqus");
  const [contour, setContour] = useState<ContourSettings>({ ...initialAnim.current.contour });
  const [warpOn, setWarpOn] = useState<boolean>(initialAnim.current.warpEnabled);
  const [scaleFactor, setScaleFactor] = useState<number>(initialAnim.current.scaleFactor);
  const [factor, setFactor] = useState<number>(initialAnim.current.factor);
  const [period, setPeriod] = useState<number>(initialAnim.current.period);
  const [isPlaying, setIsPlaying] = useState<boolean>(false);
  const [layer, setLayer] = useState<string>(initialAnim.current.layer);
  const [ipReduction, setIpReduction] = useState<string>(initialAnim.current.ipReduction);
  const [nodalAverage, setNodalAverage] = useState<boolean>(initialAnim.current.nodalAverage);
  const [autoRange, setAutoRange] = useState<[number, number] | null>(null);
  const [legendRange, setLegendRange] = useState<[number, number] | null>(null);
  const [geoOpacity, setGeoOpacity] = useState<number>(1.0);
  const [syncSelectionNote, setSyncSelectionNote] = useState<string | null>(null);
  const [hasPaneSelection, setHasPaneSelection] = useState<boolean>(false);
  const [status, setStatus] = useState<string>("Starting viewport…");
  const [error, setError] = useState<string | null>(null);
  const [readySeq, setReadySeq] = useState(0);

  const fields = useMemo(() => renderableFeaFields(manifest), [manifest]);
  const activeField: FeaManifestField | null = useMemo(
    () => fields.find((f) => f.name_canonical === fieldName) ?? fields[0] ?? null,
    [fields, fieldName],
  );
  const stepSlots = useMemo(() => mergeCaseSteps(manifest, activeField), [manifest, activeField]);
  const nSteps = stepSlots.length || activeField?.n_steps || activeField?.steps?.length || 0;
  const timeHistory = useMemo(() => (activeField ? isTimeHistory(activeField) : false), [activeField]);
  const range: [number, number] = useMemo(
    () => (activeField?.analysis_kind === "eigen" ? [-1, 1] : [0, 1]),
    [activeField],
  );

  // Live ref mirror for synchronous controller snapshots, RAF animation, and edge refresh
  const stateRef = useRef({
    manifest,
    activeField,
    fieldName,
    reduction,
    stepIndex,
    nSteps,
    colormap,
    contour,
    warpOn,
    scaleFactor,
    factor,
    period,
    isPlaying,
    layer,
    ipReduction,
    nodalAverage,
    timeHistory,
    range,
    autoRange,
    legendRange,
  });
  stateRef.current = {
    manifest,
    activeField,
    fieldName,
    reduction,
    stepIndex,
    nSteps,
    colormap,
    contour,
    warpOn,
    scaleFactor,
    factor,
    period,
    isPlaying,
    layer,
    ipReduction,
    nodalAverage,
    timeHistory,
    range,
    autoRange,
    legendRange,
  };

  const currentInfluence = useCallback((): number => {
    const { warpOn: w, scaleFactor: sf, factor: f } = stateRef.current;
    return w ? f * sf * autoScaleRef.current : 0;
  }, []);

  /** Recompute zoom-dependent edge opacity (identical formula to `layerSession.ts:fadeEdges`). */
  const refreshEdgeFade = useCallback(() => {
    const api = apiRef.current;
    const edgeLayer = edgeLayerRef.current;
    if (!api || !edgeLayer) return;
    const { edgeFade, edgeFadeFullPx } = usePerfStore.getState();
    let opacity = 1;
    if (edgeFade && edgeSpacingRef.current > 0) {
      const pose = api.cameraPose();
      const box = api.modelBounds();
      if (pose && box) {
        const { height } = api.projectToScreen(NO_POINTS, 0, NO_POINTS);
        opacity = edgeFadeOpacity(
          edgeSpacingRef.current * pixelsPerUnitAtFocus(pose.eye, pose.target, box, pose.fovDeg, height),
          edgeFadeFullPx,
        );
      }
    }
    edgeOpacityRef.current = opacity;
    edgeLayer.setOpacity(opacity);
  }, []);

  /** Apply shared renderer view toggles (`elementEdgesVisible`, `resultColorsVisible`, `showUndeformed`). */
  const applySharedViewSettings = useCallback(() => {
    if (pane.kind !== "result") return;
    const api = apiRef.current;
    const mesh = meshRef.current;
    const view = useFeaAnimationStore.getState();
    meshLayerRef.current?.setColorsVisible(view.resultColorsVisible);
    edgeLayerRef.current?.setVisible(view.elementEdgesVisible && !usePerfStore.getState().hideElementEdges);
    if (view.showUndeformed && !ghostLayerRef.current && api && mesh && rawEdgeIndicesRef.current) {
      ghostLayerRef.current = api.results.createResultMesh(
        {
          positions: mesh.positions,
          indices: rawEdgeIndicesRef.current,
          topology: "lines",
          matrix: mesh.matrix,
          color: linearHex(FEA_UNDEFORMED_COLOR),
          opacity: UNDEFORMED_OPACITY,
        },
        { replaceModel: false },
      );
    } else if (!view.showUndeformed && ghostLayerRef.current) {
      ghostLayerRef.current.remove();
      ghostLayerRef.current = null;
    }
  }, [pane.kind]);

  /** Mask element edges whenever elements are hidden/isolated/shown in this result viewport
   *  (mirrors `layerSession.ts:redrawShellEdges` so hiding a plate never leaves ghost edges). */
  const refreshHiddenEdges = useCallback(() => {
    if (pane.kind !== "result") return;
    const api = apiRef.current;
    const mesh = meshRef.current;
    const rawEdges = rawEdgeIndicesRef.current;
    const objs = objectsRef.current;
    const drawRanges = drawRangesRef.current;
    if (!api || !mesh || !rawEdges || !objs || !drawRanges || !mesh.indices) return;

    let hidden: Set<string>;
    if (api.hiddenIdsForModel) {
      hidden = new Set(api.hiddenIdsForModel(objs.model));
    } else {
      hidden = new Set<string>();
      const vis = api.objectVisibility();
      if (vis) {
        for (const id of objs.ids) {
          if (vis(objs.model, id) === "hidden") hidden.add(id);
        }
      }
    }

    const masked = hidden.size > 0;
    if (!masked && !edgeMaskedRef.current) return;

    let indices = rawEdges;
    if (masked) {
      edgeOwnersRef.current ??= edgeOwners(drawRanges, mesh.indices, mesh.positions.length / 3, rawEdges);
      indices = new Uint32Array(rawEdges.length);
      maskHiddenEdges(rawEdges, edgeOwnersRef.current, (id) => hidden.has(id), indices);
    }

    edgeMaskedRef.current = masked;
    edgeLayerRef.current?.remove();
    const nextEdge = api.results.createResultMesh(
      {
        positions: mesh.positions,
        indices,
        topology: "lines",
        matrix: mesh.matrix,
        color: feaEdgeLinear(FEA_EDGE_COLOR),
        sizePx: 1,
        opacity: edgeOpacityRef.current,
      },
      { replaceModel: false },
    );
    if (lastDispRef.current) nextEdge.setDisplacement(lastDispRef.current);
    nextEdge.setInfluence(currentInfluence());
    nextEdge.setVisible(useFeaAnimationStore.getState().elementEdgesVisible && !usePerfStore.getState().hideElementEdges);
    edgeLayerRef.current = nextEdge;
  }, [pane.kind, currentInfluence]);

  // 1. Mount independent WebGPU viewport with section planes, shared renderer settings, and pick reporting
  useEffect(() => {
    const el = hostRef.current;
    if (!el) return;
    let dead = false;
    let scene: NativeScene | null = null;
    let cleanups: (() => void)[] = [];

    void (async () => {
      try {
        const created = await NativeScene.create(el, ensureViewportInput(el));
        if (dead) {
          created.dispose();
          return;
        }
        if (created.failure) {
          created.dispose();
          throw new Error(created.failure);
        }
        created.onPick = (key, world) =>
          notifyViewportPick({
            ref: key ? splitObjectKey(key) : null,
            point: world ? modelPoint(world, created.sceneOffset) : null,
          });

        // Drive local deformation oscillation when this secondary viewport is playing
        created.beforeFrame = (dt) => {
          const st = stateRef.current;
          if (!st.isPlaying || pane.kind !== "result") return false;
          const periodSec = Math.max(0.1, st.period);
          playPhaseRef.current = (playPhaseRef.current + dt / periodSec) % 1;
          const [lo, hi] = st.range;
          const t = 0.5 - 0.5 * Math.cos(playPhaseRef.current * Math.PI * 2);
          const nextFactor = lo + (hi - lo) * t;
          const inf = st.warpOn ? nextFactor * st.scaleFactor * autoScaleRef.current : 0;
          meshLayerRef.current?.setInfluence(inf);
          edgeLayerRef.current?.setInfluence(inf);
          return true;
        };

        const applySection = () => {
          const { planes, capColor, capsVisible, capUseGeometryColor } = useSectionStore.getState();
          created.setSectionPlanes(
            planes.filter((x) => x.enabled),
            capUseGeometryColor ? null : linearHexText(capColor),
            capsVisible,
          );
        };
        applySection();
        const api = createNativeViewportApi(created);

        cleanups = [
          useSectionStore.subscribe(applySection),
          onFeaEdgeLookChange(() => {
            edgeLayerRef.current?.setColor(feaEdgeLinear(FEA_EDGE_COLOR));
          }),
          onFeaUnpaintedColorChange(() => {
            meshLayerRef.current?.setColor(feaUnpaintedColor());
          }),
          useFeaAnimationStore.subscribe((now, before) => {
            if (
              now.elementEdgesVisible !== before.elementEdgesVisible ||
              now.resultColorsVisible !== before.resultColorsVisible ||
              now.showUndeformed !== before.showUndeformed
            ) {
              applySharedViewSettings();
            }
          }),
          usePerfStore.subscribe((now, before) => {
            if (now.edgeFade !== before.edgeFade || now.edgeFadeFullPx !== before.edgeFadeFullPx) {
              refreshEdgeFade();
            }
            if (now.hideElementEdges !== before.hideElementEdges) {
              applySharedViewSettings();
            }
          }),
          api.onCameraChange(refreshEdgeFade),
        ];

        scene = created;
        sceneRef.current = created;
        apiRef.current = api;
        setReadySeq((n) => n + 1);
      } catch (e) {
        if (!dead) setError(e instanceof Error ? e.message : String(e));
      }
    })();

    return () => {
      dead = true;
      onRegister(pane.id, null);
      for (const fn of cleanups) fn();
      cleanups = [];
      meshLayerRef.current?.remove();
      edgeLayerRef.current?.remove();
      ghostLayerRef.current?.remove();
      meshLayerRef.current = null;
      edgeLayerRef.current = null;
      ghostLayerRef.current = null;
      meshRef.current = null;
      objectsRef.current = null;
      drawRangesRef.current = null;
      rawEdgeIndicesRef.current = null;
      edgeOwnersRef.current = null;
      localFacesRef.current = null;
      loadedSourceRef.current = null;
      scene?.dispose();
      apiRef.current = null;
      sceneRef.current = null;
    };
  }, [pane.id, pane.kind, onRegister, applySharedViewSettings, refreshEdgeFade]);

  // Register this pane with the stage coordinator (for focus, camera hub, visibility, measure, and edge masking)
  useEffect(() => {
    const api = apiRef.current;
    const scene = sceneRef.current;
    const host = hostRef.current;
    if (!api || !scene || !host) return;
    onRegister(pane.id, {
      id: pane.id,
      kind: pane.kind,
      api,
      scene,
      host,
      getSelectedNames: () => api.selection().map((r) => nidToNameRef.current.get(r.id) ?? r.id),
      getResultObjects: () => resultObjectsRef.current,
      refreshHiddenEdges,
    });
    return () => onRegister(pane.id, null);
  }, [pane.id, pane.kind, onRegister, refreshHiddenEdges, readySeq]);

  // 2. Load either an FEA result OR a Geometry / Mesh model into the comparison viewport
  useEffect(() => {
    const api = apiRef.current;
    const scene = sceneRef.current;
    if (!api || !scene || !pane.resultKey) return;
    let cancelled = false;

    void (async () => {
      setError(null);
      setSyncSelectionNote(null);
      setHasPaneSelection(false);
      setLegendRange(null);
      setAutoRange(null);
      setIsPlaying(false);
      setStatus(`Loading ${pane.label}…`);
      try {
        meshLayerRef.current?.remove();
        edgeLayerRef.current?.remove();
        ghostLayerRef.current?.remove();
        meshLayerRef.current = null;
        edgeLayerRef.current = null;
        ghostLayerRef.current = null;
        meshRef.current = null;
        objectsRef.current = null;
        drawRangesRef.current = null;
        rawEdgeIndicesRef.current = null;
        edgeOwnersRef.current = null;
        edgeMaskedRef.current = false;
        lastDispRef.current = null;
        localFacesRef.current = null;
        resultObjectsRef.current = null;
        nidToNameRef.current = new Map();
        setManifest(null);
        if (loadedSourceRef.current) {
          scene.unloadSource(loadedSourceRef.current);
          loadedSourceRef.current = null;
        }

        const scope = pane.scope as ScopeUrl;

        if (pane.kind !== "result") {
          let pState = usePartitionStore.getState();
          const activeObjKey = useFeaSetupStore.getState().activeFeaObjectKey;
          if ((!pState.index || !pState.meshVol) && activeObjKey) {
            try {
              await openFeaObjectInStudio(scope, activeObjKey);
              pState = usePartitionStore.getState();
            } catch {
              // best-effort hydration
            }
          }
          if (cancelled) return;

          let bytes: Uint8Array | null = null;
          let bodies: StudioBody[] = [];

          if (pane.kind === "partition" && pState.index) {
            bodies = cellBodies(pState.index, pState.replay?.cells ?? new Map());
            if (bodies.length) {
              bytes = encodeStudioGlb(bodies, { rootName: "Partition", assemblyGuid: `cmp-part-${pane.id}` });
            }
          } else if (pane.kind === "input") {
            const srcGlb = pState.inputGlb ?? new Uint8Array(await capabilities.files.fetchBlob(scope, pane.resultKey));
            bodies = pState.index ? inputBodies(srcGlb, pState.index, pState.result, undefined) : [];
            bytes = bodies.length
              ? encodeStudioGlb(bodies, { rootName: "Input", assemblyGuid: `cmp-in-${pane.id}` })
              : srcGlb;
          } else if (pane.kind === "adjusted") {
            const srcGlb = pState.adjustedGlb ?? new Uint8Array(await capabilities.files.fetchBlob(scope, pane.resultKey));
            bodies = pState.index ? inputBodies(srcGlb, pState.index, pState.result, undefined) : [];
            bytes = bodies.length
              ? encodeStudioGlb(bodies, { rootName: "Adjusted", assemblyGuid: `cmp-adj-${pane.id}` })
              : srcGlb;
          } else if (pane.kind === "mesh") {
            if (pState.meshVol) {
              bodies = meshPaneBodies(cachedMeshPaneCells(pState.meshVol));
              bytes = bodies.length
                ? encodeStudioGlb(bodies, { rootName: "Mesh", assemblyGuid: `cmp-mesh-${pane.id}` })
                : null;
            }
            if (!bytes) {
              const srcGlb = pState.meshGlb ?? new Uint8Array(await capabilities.files.fetchBlob(scope, pane.resultKey));
              bodies = meshBodies(srcGlb);
              bytes = bodies.length
                ? encodeStudioGlb(bodies, { rootName: "Mesh", assemblyGuid: `cmp-mesh-${pane.id}` })
                : srcGlb;
            }
          }

          if (!bytes) {
            bytes = new Uint8Array(await capabilities.files.fetchBlob(scope, pane.resultKey));
          }
          if (cancelled) return;

          if (bodies.length) {
            const m = new Map<string, string>();
            for (let i = 0; i < bodies.length; i++) m.set(String(i + 1), bodies[i].name);
            nidToNameRef.current = m;
          } else {
            nidToNameRef.current = extractIdHierarchyMap(bytes);
          }

          const sourceName = `fea-compare/${pane.kind}`;
          const modelKey = `fea-compare-${pane.kind}-${++compareLoadSeq}`;
          scene.load(bytes, modelKey, {
            sourceName,
            translate: true,
          });
          loadedSourceRef.current = sourceName;

          const primaryPose = activeViewport()?.cameraPose();
          if (primaryPose && linkCamera) {
            api.setCameraPose(primaryPose.eye, primaryPose.target, primaryPose.roll ?? 0);
            if (primaryPose.fovDeg) api.setCameraFov?.(primaryPose.fovDeg);
          } else {
            api.fitAll();
          }
          setStatus("");
          return;
        }

        // Solver Result pane: fetch manifest, mesh GLB (placed in the SAME scene frame as primary!),
        // element table (for picking, element fields & hidden-edge masking), and mesh edges.
        const mf = await capabilities.fea.fetchManifest(scope, pane.resultKey);
        if (cancelled) return;
        const { fetcher } = capabilities.fea.fieldFetchers(scope, pane.resultKey);
        const [glbBuf, edgeIndices, elemEntries] = await Promise.all([
          fetcher(mf.mesh.url),
          mf.mesh.edges_url ? fetchMeshEdges(fetcher, mf.mesh.edges_url).catch(() => null) : Promise.resolve(null),
          mf.mesh.elements_url ? fetchMeshElements(fetcher, mf.mesh.elements_url).catch(() => null) : Promise.resolve(null),
        ]);
        if (cancelled) return;
        // CRITICAL: place in the shared sceneFrameStore coordinate frame so linked cameras align
        // 1:1 with the primary FEA viewport and any geometry/mesh comparison viewports!
        const glb = placeResultMesh(readGlbMesh(new Uint8Array(glbBuf)));

        let objects: ResultMeshObjects | undefined;
        let drawRanges: Map<string, [number, number]> | null = null;
        if (elemEntries && elemEntries.length > 0) {
          drawRanges = new Map<string, [number, number]>();
          const ids: string[] = new Array(elemEntries.length);
          const drawing: number[] = [];
          for (let i = 0; i < elemEntries.length; i++) {
            const e = elemEntries[i];
            const id = `E${e.label}`;
            ids[i] = id;
            if (e.triCount > 0) {
              drawRanges.set(id, [e.triStart * 3, e.triCount * 3]);
              drawing.push(i);
            }
          }
          drawing.sort((a, b) => elemEntries[a].triStart - elemEntries[b].triStart);
          const segments = new Uint32Array(drawing.length * 2);
          drawing.forEach((entryIdx, s) => {
            segments[s * 2] = elemEntries[entryIdx].triStart * 3;
            segments[s * 2 + 1] = elemEntries[entryIdx].triCount * 3;
          });
          objects = {
            model: `fea-compare-res:${pane.id}`,
            sourceName: pane.resultKey,
            ids,
            segments,
            objectOf: Int32Array.from(drawing),
          };
          resultObjectsRef.current = { model: objects.model, ids };
        }

        meshRef.current = glb;
        objectsRef.current = objects ?? null;
        drawRangesRef.current = drawRanges;
        rawEdgeIndicesRef.current = edgeIndices && edgeIndices.length > 0 ? edgeIndices : null;
        edgeSpacingRef.current = rawEdgeIndicesRef.current
          ? typicalEdgeLength(glb.positions, rawEdgeIndicesRef.current)
          : 0;

        const faces = api.results.createResultMesh(
          {
            positions: glb.positions,
            indices: glb.indices,
            topology: glb.topology,
            matrix: glb.matrix,
            objects,
          },
          { replaceModel: true },
        );
        faces.setColor(feaUnpaintedColor());
        meshLayerRef.current = faces;

        if (rawEdgeIndicesRef.current) {
          edgeLayerRef.current = api.results.createResultMesh(
            {
              positions: glb.positions,
              indices: rawEdgeIndicesRef.current,
              topology: "lines",
              matrix: glb.matrix,
              color: feaEdgeLinear(FEA_EDGE_COLOR),
              sizePx: 1,
              opacity: 1,
            },
            { replaceModel: false },
          );
        }

        // Mirror any elements ALREADY hidden on the primary FEA viewport so a newly added
        // solver pane immediately matches the current cut/visibility state!
        const primaryVp = activeViewport();
        const primaryResObjs = layerResultObjects();
        if (objects && primaryVp?.hiddenIdsForModel && primaryResObjs) {
          const hiddenOnPrimary = primaryVp.hiddenIdsForModel(primaryResObjs.model);
          if (hiddenOnPrimary.size > 0) {
            const validIds = new Set(objects.ids);
            const toHide: { model: string; id: string }[] = [];
            for (const id of hiddenOnPrimary) {
              if (validIds.has(id)) toHide.push({ model: objects.model, id });
            }
            if (toHide.length > 0) {
              api.hide(toHide);
              refreshHiddenEdges();
            }
          }
        }

        // Match initial field, component, step, and display settings to the active / primary viewport
        const primaryAnim = useFeaAnimationStore.getState();
        const activeCtrl = getFeaViewportController(useFeaCompareStore.getState().activeViewportId);
        const refSnap = activeCtrl && activeCtrl.id !== pane.id ? activeCtrl.getSnapshot() : null;
        const refManifest = refSnap ? refSnap.manifest : primaryAnim.manifest;
        const refFieldName = refSnap ? refSnap.fieldName : primaryAnim.fieldName;
        const refField = refManifest?.fields.find((f) => f.name_canonical === refFieldName) ?? null;
        const refReduction = refSnap ? refSnap.reduction : primaryAnim.reduction;
        const refStepIdx = refSnap ? refSnap.stepIndex : primaryAnim.stepIndex;

        const syncOn = useFeaCompareStore.getState().syncResults;
        const pickedField =
          (syncOn ? matchFieldForManifest(mf, refField, refFieldName) : null) ??
          pickDefaultNodalField(mf) ??
          renderableFeaFields(mf)[0] ??
          null;

        setManifest(mf);
        setColormap(refSnap?.colormap ?? primaryAnim.colormap ?? "abaqus");
        setContour({ ...(refSnap?.contour ?? primaryAnim.contour ?? DEFAULT_CONTOUR) });
        setWarpOn(refSnap?.warpEnabled ?? primaryAnim.warpEnabled);
        setScaleFactor(refSnap?.scaleFactor ?? primaryAnim.scaleFactor);
        setFactor(refSnap?.factor ?? primaryAnim.factor);
        setLayer(refSnap?.layer ?? primaryAnim.layer);
        setIpReduction(refSnap?.ipReduction ?? primaryAnim.ipReduction);
        setNodalAverage(refSnap?.nodalAverage ?? primaryAnim.nodalAverage);

        if (pickedField) {
          setFieldName(pickedField.name_canonical);
          setReduction(
            syncOn ? matchReductionForField(pickedField, refReduction) : defaultReductionForField(pickedField),
          );
          const matchedStep = syncOn
            ? matchStepForField(mf, pickedField, stepHintFor(refManifest, refField, refStepIdx))
            : 0;
          setStepIndex(matchedStep ?? 0);
        }

        applySharedViewSettings();
        const primaryPose = primaryVp?.cameraPose();
        if (primaryPose && linkCamera) {
          api.setCameraPose(primaryPose.eye, primaryPose.target, primaryPose.roll ?? 0);
          if (primaryPose.fovDeg) api.setCameraFov?.(primaryPose.fovDeg);
        } else {
          api.fitAll();
        }
        refreshEdgeFade();
        setStatus("");
      } catch (e) {
        if (!cancelled) {
          setError(e instanceof Error ? e.message : String(e));
          setStatus("");
        }
      }
    })();

    return () => {
      cancelled = true;
    };
  }, [pane.kind, pane.resultKey, pane.scope, pane.label, pane.id, readySeq, applySharedViewSettings, refreshEdgeFade, refreshHiddenEdges]);

  // 2b. Geometry pane opacity / translucency
  useEffect(() => {
    const api = apiRef.current;
    if (!api || pane.kind === "result") return;
    api.setObjectFade?.(geoOpacity < 0.99 ? { keep: new Map(), opacity: geoOpacity } : null);
  }, [pane.kind, geoOpacity, readySeq]);

  // 2c. Cross-viewport selection sync: clicking a cell or plate in Input / Adjusted / Partition / Mesh
  // resolves draw-range nid -> plate/cell name and selects ALL associated FEA elements in primary
  // and all secondary FEA Results viewports!
  useEffect(() => {
    const api = apiRef.current;
    if (!api) return;
    return api.onSelectionChange(() => {
      const sel = api.selection();
      setHasPaneSelection(sel.length > 0);
      if (pane.kind === "result") return;
      const pickedNames = sel.map((r) => nidToNameRef.current.get(r.id) ?? r.id);
      const res = selectFeaElementsForGeometry(pickedNames, getExtraResultTargets());
      if (!res) {
        setSyncSelectionNote(null);
      } else {
        setSyncSelectionNote(
          res.elementCount > 0
            ? `${res.label} → ${res.elementCount.toLocaleString("en-US")} FEA elems`
            : `${res.label} (no matching mesh elements)`,
        );
      }
    });
  }, [pane.kind, readySeq, getExtraResultTargets]);

  // 3. Paint nodal OR element field & displacement whenever field / step / component / colormap / contour / layer changes.
  useEffect(() => {
    const api = apiRef.current;
    const mesh = meshRef.current;
    const meshLayer = meshLayerRef.current;
    if (pane.kind !== "result" || !api || !manifest || !activeField || !meshLayer || !mesh) return;
    let cancelled = false;

    void (async () => {
      try {
        const scope = pane.scope as ScopeUrl;
        const { fetcher, rangeFetcher, cacheKey } = capabilities.fea.fieldFetchers(scope, pane.resultKey);
        const effStep = Math.max(0, Math.min(stepIndex, Math.max(0, (activeField.n_steps || activeField.steps.length || 1) - 1)));
        const effRed =
          reduction === "magnitude" || activeField.components.includes(reduction)
            ? reduction
            : defaultReductionForField(activeField);

        const warpField = pickWarpField(manifest);
        const warpStep = warpField
          ? Math.max(0, Math.min(effStep, Math.max(0, (warpField.n_steps || warpField.steps.length || 1) - 1)))
          : 0;

        const isElemField = !!(activeField.per_type && activeField.per_type.length > 0);
        const nPoints = Math.floor(mesh.positions.length / 3);
        let disp: Float32Array;
        let fieldAutoRange: [number, number] = fieldScalarRange(activeField, effRed);

        if (isElemField) {
          const detailed = await withFieldDetail(activeField, fetcher, cacheKey);
          const buckets = detailed.per_type ?? [];
          const [perTypeStepValues, warpStepValues] = await Promise.all([
            Promise.all(buckets.map((b) => fetchElemFieldStep(rangeFetcher, fetcher, b, effStep, cacheKey))),
            warpField ? fetchFieldStep(rangeFetcher, fetcher, warpField, warpStep, cacheKey) : Promise.resolve(undefined),
          ]);
          if (cancelled) return;

          const faces = mesh.topology === "triangles" && !!mesh.indices && !!drawRangesRef.current;
          const averaged = nodalAverage && !isPropertyField(detailed);

          // Switch to element-local faces the first time a non-averaged element field is painted
          if (faces && !averaged && !localFacesRef.current && mesh.indices) {
            const { renderToSource, indices } = elementLocalVertices(mesh.indices);
            const positions = new Float32Array(renderToSource.length * 3);
            expandTriplesInto(mesh.positions, renderToSource, positions);
            const nextFaces = api.results.createResultMesh(
              {
                positions,
                indices,
                topology: mesh.topology,
                matrix: mesh.matrix,
                objects: objectsRef.current ?? undefined,
              },
              { replaceModel: false },
            );
            nextFaces.setColor(feaUnpaintedColor());
            meshLayerRef.current?.remove();
            meshLayerRef.current = nextFaces;
            localFacesRef.current = {
              renderToSource,
              indices,
              colors: new Float32Array(positions.length),
              displacement: new Float32Array(positions.length),
            };
          }

          const lf = localFacesRef.current;
          const renderToSource = lf
            ? lf.renderToSource
            : Uint32Array.from({ length: nPoints }, (_, i) => i);
          const outColors = lf ? lf.colors : new Float32Array(nPoints * 3);
          const painted = paintElemField(
            {
              basePositions: mesh.positions,
              renderToSource,
              indices: lf ? lf.indices : (mesh.indices ?? []),
              drawRanges: drawRangesRef.current ?? new Map(),
              colorField: detailed,
              perTypeStepValues,
              layer,
              ipReduction,
              reduction: effRed,
              warpField: warpField ?? undefined,
              warpStepValues,
              colormap,
              contour,
              nodalAverage,
            },
            outColors,
          );
          disp = painted.sourceDisplacement;
          const targetFaces = meshLayerRef.current!;
          targetFaces.setColors(outColors);
          if (lf) {
            expandTriplesInto(disp, lf.renderToSource, lf.displacement);
            targetFaces.setDisplacement(lf.displacement);
          } else {
            targetFaces.setDisplacement(disp);
          }
          fieldAutoRange = fieldScalarRange(detailed, effRed);
        } else {
          const colorStepValues = await fetchFieldStep(rangeFetcher, fetcher, activeField, effStep, cacheKey);
          if (cancelled) return;
          const warpStepValues = warpField
            ? warpField.name_canonical === activeField.name_canonical && warpStep === effStep
              ? colorStepValues
              : await fetchFieldStep(rangeFetcher, fetcher, warpField, warpStep, cacheKey)
            : undefined;
          if (cancelled) return;

          disp = new Float32Array(nPoints * 3);
          const colors = new Float32Array(nPoints * 3);
          paintNodalField(
            {
              nPoints,
              colorField: activeField,
              colorStepValues,
              reduction: effRed,
              warpField: warpField ?? undefined,
              warpStepValues,
              colormap,
              contour,
            },
            disp,
            colors,
          );

          const lf = localFacesRef.current;
          const targetFaces = meshLayerRef.current!;
          if (lf) {
            expandTriplesInto(colors, lf.renderToSource, lf.colors);
            expandTriplesInto(disp, lf.renderToSource, lf.displacement);
            targetFaces.setColors(lf.colors);
            targetFaces.setDisplacement(lf.displacement);
          } else {
            targetFaces.setColors(colors);
            targetFaces.setDisplacement(disp);
          }
        }

        const diag = positionsDiagonal(mesh.positions) || 1;
        const maxU = warpField?.scalar_range?.magnitude?.[1] ?? warpField?.scalar_range?.ALL?.[1] ?? 1;
        autoScaleRef.current = maxU > 1e-12 ? (0.08 * diag) / maxU : 1;
        lastDispRef.current = disp;

        const influence = currentInfluence();
        const targetFaces = meshLayerRef.current!;
        targetFaces.setColorsVisible(useFeaAnimationStore.getState().resultColorsVisible);
        targetFaces.setInfluence(influence);
        if (edgeLayerRef.current) {
          edgeLayerRef.current.setDisplacement(disp);
          edgeLayerRef.current.setInfluence(influence);
        }
        setAutoRange(fieldAutoRange);
        setLegendRange(resolveContourRange(fieldAutoRange, contour));
      } catch (e) {
        if (!cancelled) setError(e instanceof Error ? e.message : String(e));
      }
    })();

    return () => {
      cancelled = true;
    };
  }, [
    pane.kind,
    pane.resultKey,
    pane.scope,
    manifest,
    activeField,
    reduction,
    stepIndex,
    colormap,
    contour,
    layer,
    ipReduction,
    nodalAverage,
    currentInfluence,
  ]);

  // 3b. Lightweight morph influence update when toggling warp, scale, or factor.
  useEffect(() => {
    if (pane.kind !== "result") return;
    const meshLayer = meshLayerRef.current;
    if (!meshLayer) return;
    const influence = warpOn ? factor * scaleFactor * autoScaleRef.current : 0;
    meshLayer.setInfluence(influence);
    edgeLayerRef.current?.setInfluence(influence);
  }, [pane.kind, warpOn, scaleFactor, factor]);

  // 3c. Wake the WebGPU frame loop while this secondary pane is playing
  useEffect(() => {
    if (isPlaying) sceneRef.current?.invalidate();
  }, [isPlaying]);

  // 3d. Register this result pane's controller so surrounding UI panels can read & govern it
  //     when active, and so cross-viewport step/field/display sync can broadcast into it.
  useEffect(() => {
    if (pane.kind !== "result") return;

    const applySyncedUpdate = (payload: FeaSyncPayload) => {
      const st = stateRef.current;
      const mf = st.manifest;

      let targetField = st.activeField;
      if (mf && (payload.field !== undefined || payload.fieldName !== undefined)) {
        const matched = matchFieldForManifest(mf, payload.field ?? null, payload.fieldName);
        if (matched) {
          targetField = matched;
          setFieldName(matched.name_canonical);
          setReduction(
            payload.reduction !== undefined
              ? matchReductionForField(matched, payload.reduction)
              : defaultReductionForField(matched),
          );
        }
      } else if (targetField && payload.reduction !== undefined) {
        setReduction(matchReductionForField(targetField, payload.reduction));
      }

      if (mf && targetField && payload.step !== undefined) {
        const matchedStep = matchStepForField(mf, targetField, payload.step);
        if (matchedStep !== null) setStepIndex(matchedStep);
      }

      if (payload.colormap !== undefined) setColormap(payload.colormap);
      if (payload.warpEnabled !== undefined) setWarpOn(payload.warpEnabled);
      if (payload.scaleFactor !== undefined && isFinite(payload.scaleFactor)) setScaleFactor(payload.scaleFactor);
      if (payload.factor !== undefined && isFinite(payload.factor)) setFactor(payload.factor);
      if (payload.period !== undefined && isFinite(payload.period)) setPeriod(Math.max(0.1, payload.period));
      if (payload.layer !== undefined) setLayer(payload.layer);
      if (payload.ipReduction !== undefined) setIpReduction(payload.ipReduction);
      if (payload.nodalAverage !== undefined) setNodalAverage(payload.nodalAverage);
      if (payload.resetContourBounds) {
        setContour((c) => ({ ...c, min: null, max: null }));
      } else if (payload.contour) {
        setContour((c) => ({
          levels: "levels" in payload.contour! ? normaliseLevels(payload.contour!.levels ?? null) : c.levels,
          min: "min" in payload.contour! ? (payload.contour!.min ?? null) : c.min,
          max: "max" in payload.contour! ? (payload.contour!.max ?? null) : c.max,
        }));
      }
    };

    const controller: FeaViewportController = {
      id: pane.id,
      getSnapshot: (): FeaViewportSnapshot => {
        const st = stateRef.current;
        return {
          id: pane.id,
          label: pane.label,
          solver: pane.solver,
          sourceName: pane.resultKey,
          manifest: st.manifest,
          fieldName: st.activeField?.name_canonical ?? (st.fieldName || null),
          reduction: st.reduction,
          stepIndex: st.stepIndex,
          nSteps: st.nSteps,
          range: st.range,
          factor: st.factor,
          period: st.period,
          isPlaying: st.isPlaying,
          colormap: st.colormap,
          contour: st.contour,
          warpEnabled: st.warpOn,
          scaleFactor: st.scaleFactor,
          layer: st.layer,
          ipReduction: st.ipReduction,
          nodalAverage: st.nodalAverage,
          timeHistory: st.timeHistory,
          autoRange: st.autoRange,
          legendRange: st.legendRange,
        };
      },
      selectField: (name) => {
        const st = stateRef.current;
        const field = st.manifest?.fields.find((f) => f.name_canonical === name) ?? null;
        const nextRed = field ? defaultReductionForField(field) : st.reduction;
        setFieldName(name);
        setReduction(nextRed);
        setContour((c) => ({ ...c, min: null, max: null }));
        broadcastFeaSync(pane.id, {
          field,
          fieldName: name,
          reduction: nextRed,
          step: stepHintFor(st.manifest, field, st.stepIndex),
          resetContourBounds: true,
        });
      },
      setReduction: (nextRed) => {
        setReduction(nextRed);
        broadcastFeaSync(pane.id, { reduction: nextRed });
      },
      setStep: (index) => {
        const st = stateRef.current;
        const clamped = Math.max(0, Math.min(index, Math.max(0, st.nSteps - 1)));
        setStepIndex(clamped);
        broadcastFeaSync(pane.id, { step: stepHintFor(st.manifest, st.activeField, clamped) });
      },
      step: (delta) => {
        const st = stateRef.current;
        if (st.nSteps <= 0) return;
        const next = ((st.stepIndex + delta) % st.nSteps + st.nSteps) % st.nSteps;
        setStepIndex(next);
        broadcastFeaSync(pane.id, { step: stepHintFor(st.manifest, st.activeField, next) });
      },
      setFactor: (f) => {
        if (!isFinite(f)) return;
        setIsPlaying(false);
        setFactor(f);
        broadcastFeaSync(pane.id, { factor: f });
      },
      setScale: (s) => {
        if (!isFinite(s)) return;
        setScaleFactor(s);
        broadcastFeaSync(pane.id, { scaleFactor: s });
      },
      setPeriod: (s) => {
        if (!isFinite(s)) return;
        const p = Math.max(0.1, s);
        setPeriod(p);
        broadcastFeaSync(pane.id, { period: p });
      },
      play: () => {
        setIsPlaying(true);
        sceneRef.current?.invalidate();
      },
      pause: () => setIsPlaying(false),
      stop: () => {
        setIsPlaying(false);
        setFactor(0);
        broadcastFeaSync(pane.id, { factor: 0 });
      },
      setColormap: (cm) => {
        setColormap(cm);
        broadcastFeaSync(pane.id, { colormap: cm });
      },
      setWarp: (on) => {
        setWarpOn(on);
        broadcastFeaSync(pane.id, { warpEnabled: on });
      },
      setLayer: (l) => {
        setLayer(l);
        broadcastFeaSync(pane.id, { layer: l });
      },
      setIpReduction: (r) => {
        setIpReduction(r);
        broadcastFeaSync(pane.id, { ipReduction: r });
      },
      setNodalAverage: (on) => {
        setNodalAverage(on);
        broadcastFeaSync(pane.id, { nodalAverage: on });
      },
      setContour: (next) => {
        setContour((c) => ({
          levels: "levels" in next ? normaliseLevels(next.levels ?? null) : c.levels,
          min: "min" in next ? (next.min ?? null) : c.min,
          max: "max" in next ? (next.max ?? null) : c.max,
        }));
        broadcastFeaSync(pane.id, { contour: next });
      },
      resetContourRange: () => {
        setContour((c) => ({ ...c, min: null, max: null }));
        broadcastFeaSync(pane.id, { resetContourBounds: true });
      },
      applySyncedUpdate,
    };

    registerFeaViewportController(pane.id, controller);
    return () => registerFeaViewportController(pane.id, null);
  }, [pane.id, pane.kind, pane.label, pane.solver, pane.resultKey]);

  // Notify surrounding UI panels whenever this pane's snapshot changes
  useEffect(() => {
    if (pane.kind === "result") notifyFeaViewportControllerChanged();
  }, [
    pane.kind,
    manifest,
    fieldName,
    reduction,
    stepIndex,
    nSteps,
    colormap,
    contour,
    warpOn,
    scaleFactor,
    factor,
    period,
    isPlaying,
    layer,
    ipReduction,
    nodalAverage,
    autoRange,
    legendRange,
  ]);

  const compOptions = useMemo(() => {
    if (!activeField) return [];
    const list: string[] = [];
    if (!activeField.group_path && activeField.kind.startsWith("vector")) list.push("magnitude");
    for (const c of activeField.components) if (!list.includes(c)) list.push(c);
    return list;
  }, [activeField]);

  const resultOpts = options.filter((o) => o.kind === "result");
  const modelOpts = options.filter((o) => o.kind !== "result");
  const curOptValue = `${pane.kind}::${pane.resultKey}`;

  const onPaneFieldChange = (name: string) => {
    const field = manifest?.fields.find((f) => f.name_canonical === name) ?? null;
    const nextRed = field ? defaultReductionForField(field) : reduction;
    setFieldName(name);
    setReduction(nextRed);
    setContour((c) => ({ ...c, min: null, max: null }));
    broadcastFeaSync(pane.id, {
      field,
      fieldName: name,
      reduction: nextRed,
      step: stepHintFor(manifest, field, stepIndex),
      resetContourBounds: true,
    });
  };

  const onPaneReductionChange = (nextRed: string) => {
    setReduction(nextRed);
    broadcastFeaSync(pane.id, { reduction: nextRed });
  };

  const onPaneStepChange = (idx: number) => {
    setStepIndex(idx);
    broadcastFeaSync(pane.id, { step: stepHintFor(manifest, activeField, idx) });
  };

  const onPaneColormapChange = (cm: string) => {
    setColormap(cm);
    broadcastFeaSync(pane.id, { colormap: cm });
  };

  const onPaneWarpChange = (on: boolean) => {
    setWarpOn(on);
    broadcastFeaSync(pane.id, { warpEnabled: on });
  };

  const onPaneScaleChange = (s: number) => {
    setScaleFactor(s);
    broadcastFeaSync(pane.id, { scaleFactor: s });
  };

  return (
    <div
      className={`relative flex flex-col flex-1 min-w-0 min-h-0 bg-gray-950 border-l ${
        active
          ? "border-cyan-400 ring-1 ring-inset ring-cyan-400/80"
          : focused
            ? "border-cyan-600/80"
            : "border-cyan-800/70"
      }`}
      data-testid={`fea-compare-pane-${pane.id}`}
      data-active-viewport={active ? "true" : "false"}
      onPointerEnter={onHoverFocus}
      onPointerDown={onActivate}
    >
      {/* Comparison Viewport Header */}
      <div
        className={`flex flex-wrap items-center gap-1 px-2 py-1 border-b text-[11px] text-white shrink-0 ${
          active ? "bg-cyan-950/70 border-cyan-500/80" : "bg-gray-900/95 border-gray-700"
        }`}
      >
        {active && (
          <span
            className="rounded bg-cyan-500/25 border border-cyan-400/80 px-1 py-0.2 text-[9px] font-semibold uppercase tracking-wide text-cyan-200"
            title="Active viewport — surrounding FEA Results panels govern this viewport"
          >
            Active
          </span>
        )}
        {options.length > 0 ? (
          <select
            className="bg-gray-800 border border-cyan-700/80 rounded px-1.5 py-0.5 text-[11px] text-cyan-200 font-medium max-w-[13rem] truncate"
            value={curOptValue}
            onChange={(e) => {
              const hit = options.find((o) => `${o.kind}::${o.resultKey}` === e.target.value);
              if (hit) onSelectOption(hit);
            }}
            aria-label="Comparison viewport source"
          >
            {resultOpts.length > 0 && (
              <optgroup label="Solver Results">
                {resultOpts.map((o) => (
                  <option key={o.id} value={`${o.kind}::${o.resultKey}`}>
                    {o.label}
                  </option>
                ))}
              </optgroup>
            )}
            {modelOpts.length > 0 && (
              <optgroup label="Model & Geometry">
                {modelOpts.map((o) => (
                  <option key={o.id} value={`${o.kind}::${o.resultKey}`}>
                    {o.label}
                  </option>
                ))}
              </optgroup>
            )}
          </select>
        ) : (
          <span className="font-semibold text-cyan-300 truncate">{pane.label}</span>
        )}

        {pane.kind === "result" ? (
          <>
            {fields.length > 0 && (
              <select
                className="bg-gray-800 border border-gray-600 rounded px-1 py-0.5 text-[11px] text-white max-w-[9rem] truncate"
                value={activeField?.name_canonical ?? ""}
                onChange={(e) => onPaneFieldChange(e.target.value)}
                aria-label="Comparison field"
              >
                {fields.map((f) => (
                  <option key={f.name_canonical} value={f.name_canonical}>
                    {f.name_native || f.name_canonical}
                  </option>
                ))}
              </select>
            )}

            {compOptions.length > 0 && (
              <select
                className="bg-gray-800 border border-gray-600 rounded px-1 py-0.5 text-[11px] text-white"
                value={reduction}
                onChange={(e) => onPaneReductionChange(e.target.value)}
                aria-label="Comparison component"
              >
                {compOptions.map((c) => (
                  <option key={c} value={c}>
                    {c}
                  </option>
                ))}
              </select>
            )}

            {nSteps > 1 && (
              <select
                className="bg-gray-800 border border-gray-600 rounded px-1 py-0.5 text-[11px] text-white max-w-[9rem] truncate"
                value={stepIndex}
                onChange={(e) => onPaneStepChange(parseInt(e.target.value, 10))}
                aria-label="Comparison step"
                title={`Step ${stepIndex + 1} of ${nSteps}`}
              >
                {stepSlots.map((s) => (
                  <option key={s.slot} value={s.slot}>
                    {s.slot + 1}/{nSteps} · {s.name ?? s.label}
                  </option>
                ))}
              </select>
            )}

            <select
              className="bg-gray-800 border border-gray-600 rounded px-1 py-0.5 text-[10px] text-gray-200"
              value={colormap}
              onChange={(e) => onPaneColormapChange(e.target.value)}
              aria-label="Comparison colormap"
              title="Colormap"
            >
              {COLORMAP_NAMES.map((cm) => (
                <option key={cm} value={cm}>
                  {cm}
                </option>
              ))}
            </select>

            <label className="flex items-center gap-1 text-[10px] text-gray-300 cursor-pointer ml-1">
              <input type="checkbox" checked={warpOn} onChange={(e) => onPaneWarpChange(e.target.checked)} />
              Warp
            </label>
            {warpOn && (
              <input
                type="range"
                min={0}
                max={3}
                step={0.1}
                value={Math.min(3, Math.max(0, scaleFactor))}
                onChange={(e) => onPaneScaleChange(Number(e.target.value))}
                className="w-12 accent-cyan-400"
                title={`Deformation scale: ${scaleFactor.toFixed(1)}×`}
              />
            )}
          </>
        ) : (
          <>
            <label className="flex items-center gap-1 text-[10px] text-gray-300 ml-1">
              Opacity
              <input
                type="range"
                min={0.15}
                max={1}
                step={0.05}
                value={geoOpacity}
                onChange={(e) => setGeoOpacity(Number(e.target.value))}
                className="w-14 accent-cyan-400"
              />
            </label>
            {syncSelectionNote ? (
              <span className="rounded bg-cyan-950/80 border border-cyan-600/70 px-1.5 py-0.5 text-[10px] text-cyan-200 truncate max-w-[14rem]">
                {syncSelectionNote}
              </span>
            ) : (
              <span className="text-[10px] text-gray-400 hidden sm:inline">
                Click cell/part to select FEA elements
              </span>
            )}
          </>
        )}

        {/* Quick per-pane / synced visibility & camera controls (same actions as Shift+H / Shift+I / Shift+U / F) */}
        <div className="ml-auto flex items-center gap-0.5">
          <button
            type="button"
            className="px-1.5 py-0.5 rounded border border-gray-600 hover:bg-gray-700 disabled:opacity-40 text-[10px]"
            disabled={!hasPaneSelection}
            onClick={() => {
              onActivate();
              hideSelection();
            }}
            title="Hide selected (Shift+H) — also hides matching FEA elements"
          >
            Hide
          </button>
          <button
            type="button"
            className="px-1.5 py-0.5 rounded border border-gray-600 hover:bg-gray-700 disabled:opacity-40 text-[10px]"
            disabled={!hasPaneSelection}
            onClick={() => {
              onActivate();
              hideOthers();
            }}
            title="Isolate selected (Shift+I) — also isolates matching FEA elements"
          >
            Iso
          </button>
          <button
            type="button"
            className="px-1.5 py-0.5 rounded border border-gray-600 hover:bg-gray-700 text-[10px]"
            onClick={() => showAll()}
            title="Show all in all viewports (Shift+U)"
          >
            All
          </button>
          <button
            type="button"
            className="px-1.5 py-0.5 rounded border border-gray-600 hover:bg-gray-700 text-[10px]"
            onClick={() => {
              apiRef.current?.fitAll();
              if (linkCamera) onBroadcastCamera(pane.id);
            }}
            title="Fit model (F)"
          >
            Fit
          </button>
          <button
            type="button"
            className="px-1.5 py-0.5 rounded border border-gray-600 hover:border-red-400 hover:text-red-300 text-[10px]"
            onClick={onClose}
            title="Close comparison viewport"
            data-testid={`fea-compare-close-${pane.id}`}
          >
            ✕
          </button>
        </div>
      </div>

      {/* 3D Canvas Host */}
      <div ref={hostRef} className="relative flex-1 min-h-0 w-full overflow-hidden">
        {status && (
          <div className="pointer-events-none absolute inset-0 flex items-center justify-center bg-gray-950/60 text-xs text-cyan-200 z-10">
            {status}
          </div>
        )}
        {error && (
          <div className="absolute inset-x-2 top-2 rounded border border-red-600/80 bg-red-950/90 px-2 py-1 text-[11px] text-red-200 z-10">
            {error}
          </div>
        )}
        {pane.kind === "result" && legendRange && activeField && (
          <div className="pointer-events-none absolute right-2 bottom-2 flex items-stretch gap-1.5 rounded border border-gray-700/80 bg-gray-950/80 px-2 py-1.5 text-[10px] text-gray-200 z-10">
            <div className="w-2.5 h-24 rounded-xs border border-gray-600" style={{ background: cssGradientFor(colormap) }} />
            <div className="flex flex-col justify-between tabular-nums">
              <span>{fmtVal(legendRange[1])}</span>
              <span className="text-[9px] text-gray-400 max-w-[5rem] truncate">{activeField.unit || reduction}</span>
              <span>{fmtVal(legendRange[0])}</span>
            </div>
          </div>
        )}
      </div>
    </div>
  );
}

export default function FeaCompareStage({ options }: { options: readonly CompareOption[] }) {
  const splitPanes = useFeaCompareStore((s) => s.splitPanes);
  const splitRatio = useFeaCompareStore((s) => s.splitRatio);
  const linkCamera = useFeaCompareStore((s) => s.linkCamera);
  const activeViewportId = useFeaCompareStore((s) => s.activeViewportId);
  const setSplitRatio = useFeaCompareStore((s) => s.setSplitRatio);
  const setActiveViewportId = useFeaCompareStore((s) => s.setActiveViewportId);
  const removeSplitPane = useFeaCompareStore((s) => s.removeSplitPane);
  const updateSplitPane = useFeaCompareStore((s) => s.updateSplitPane);
  const backend = usePerfStore((s) => s.renderBackend);

  const [host, setHost] = useState<HTMLDivElement | null>(null);
  const [focusedPaneId, setFocusedPaneId] = useState<string | null>(null);
  const [panesVersion, setPanesVersion] = useState(0);
  const focusedIdRef = useRef<string | null>(null);
  const panesMapRef = useRef<Map<string, RegisteredPane>>(new Map());
  const draggingRef = useRef(false);
  const pendingRatioRef = useRef<number | null>(null);
  const dragRafRef = useRef(0);
  const cameraSyncingRef = useRef(false);

  const setHoverFocus = useCallback((id: string | null) => {
    focusedIdRef.current = id;
    setFocusedPaneId(id);
  }, []);

  const activateViewport = useCallback(
    (id: string | null) => {
      focusedIdRef.current = id;
      setFocusedPaneId(id);
      setActiveViewportId(id);
    },
    [setActiveViewportId],
  );

  const getExtraResultTargets = useCallback((): FeaResultTarget[] => {
    const out: FeaResultTarget[] = [];
    for (const p of panesMapRef.current.values()) {
      if (p.kind === "result") {
        out.push({
          viewport: p.api,
          objects: p.getResultObjects(),
          onVisibilityChanged: p.refreshHiddenEdges,
        });
      }
    }
    return out;
  }, []);

  const refreshMeasureViewports = useCallback(() => {
    const list = [...panesMapRef.current.values()];
    if (!list.length) {
      registerMeasureViewports(null);
      return;
    }
    registerMeasureViewports({
      all: () => list.map((p) => p.api),
      forElement: (el) => {
        if (!el) return null;
        for (const p of panesMapRef.current.values()) {
          if (p.host === el || p.host.contains(el)) return p.api;
        }
        return null;
      },
    });
  }, []);

  const registerPane = useCallback(
    (id: string, entry: RegisteredPane | null) => {
      if (entry) panesMapRef.current.set(id, entry);
      else panesMapRef.current.delete(id);
      refreshMeasureViewports();
      setPanesVersion((v) => v + 1);
    },
    [refreshMeasureViewports],
  );

  /** Broadcast one viewport's camera pose (`sourceId === null` for primary, or a pane id) to EVERY
   *  other viewport (primary + all comparison panes) under one shared re-entrancy guard. */
  const broadcastCamera = useCallback((sourceId: string | null) => {
    if (cameraSyncingRef.current || !useFeaCompareStore.getState().linkCamera) return;
    const primary = activeViewport();
    const sourceApi = sourceId === null ? primary : (panesMapRef.current.get(sourceId)?.api ?? null);
    if (!sourceApi) return;
    const pose = sourceApi.cameraPose();
    if (!pose) return;

    cameraSyncingRef.current = true;
    try {
      if (sourceId !== null && primary && primary !== sourceApi) {
        const q = primary.cameraPose();
        if (!q || !posesClose(pose, q)) {
          primary.setCameraPose(pose.eye, pose.target, pose.roll ?? 0);
          if (pose.fovDeg) primary.setCameraFov?.(pose.fovDeg);
        }
      }
      for (const p of panesMapRef.current.values()) {
        if (p.id === sourceId || p.api === sourceApi) continue;
        const q = p.api.cameraPose();
        if (!q || !posesClose(pose, q)) {
          p.api.setCameraPose(pose.eye, pose.target, pose.roll ?? 0);
          if (pose.fovDeg) p.api.setCameraFov?.(pose.fovDeg);
        }
      }
    } finally {
      cameraSyncingRef.current = false;
    }
  }, []);

  // Stage-level camera link hub: handles Primary + ANY number of comparison panes (N-way sync)
  useEffect(() => {
    if (!linkCamera || !splitPanes.length) return;
    const primary = activeViewport();
    const unsubs: (() => void)[] = [];

    if (primary) {
      unsubs.push((primary.onCameraStep ?? primary.onCameraChange).call(primary, () => broadcastCamera(null)));
    }
    for (const p of panesMapRef.current.values()) {
      const id = p.id;
      unsubs.push((p.api.onCameraStep ?? p.api.onCameraChange).call(p.api, () => broadcastCamera(id)));
    }
    // Snap all viewports to the active (or primary) camera whenever linkCamera turns on or a pane mounts
    broadcastCamera(useFeaCompareStore.getState().activeViewportId);

    return () => {
      for (const u of unsubs) u();
    };
  }, [linkCamera, splitPanes.length, panesVersion, broadcastCamera]);

  // Wire focus/active tracking (`setInputTarget`, `setSpaceMouseTarget`) and synchronized `VisibilityHost`
  // (`Shift+H`, `Shift+I`, `Shift+U`, `Alt+Q`, Tool Rail buttons) across primary + all comparison panes!
  useEffect(() => {
    if (!splitPanes.length) return;
    const area = studioViewArea();
    const primaryEl =
      area?.querySelector<HTMLElement>('[data-native-viewport-host="true"]') ??
      document.getElementById("canvasParent");

    const hoverPrimary = () => setHoverFocus(null);
    const clickPrimary = () => activateViewport(null);
    primaryEl?.addEventListener("pointerenter", hoverPrimary);
    primaryEl?.addEventListener("pointerdown", clickPrimary);

    const focusedApi = (): ViewportApi | null => {
      const id = focusedIdRef.current ?? useFeaCompareStore.getState().activeViewportId;
      if (id) {
        const reg = panesMapRef.current.get(id);
        if (reg) return reg.api;
      }
      return activeViewport();
    };

    const focusedPane = (): RegisteredPane | null => {
      const id = focusedIdRef.current ?? useFeaCompareStore.getState().activeViewportId;
      return id ? (panesMapRef.current.get(id) ?? null) : null;
    };

    const releaseInput = setInputTarget(focusedApi);
    const releaseSpaceMouse = setSpaceMouseTarget(focusedApi);

    const pickActiveGeoPane = (): RegisteredPane | null => {
      const id = focusedIdRef.current ?? useFeaCompareStore.getState().activeViewportId;
      if (id) {
        const reg = panesMapRef.current.get(id);
        if (reg && reg.kind !== "result" && reg.api.selectionCount() > 0) return reg;
      }
      for (const p of panesMapRef.current.values()) {
        if (p.kind !== "result" && p.api.selectionCount() > 0) return p;
      }
      return null;
    };

    const refreshAllResultEdges = () => {
      for (const p of panesMapRef.current.values()) {
        if (p.kind === "result") p.refreshHiddenEdges();
      }
    };

    const releaseVisibility = setVisibilityHost({
      hideSelection: () => {
        const geo = pickActiveGeoPane();
        const primary = activeViewport();
        if (geo) {
          const names = geo.getSelectedNames();
          geo.api.hideSelected();
          const hiddenFea = hideFeaElementsForGeometry(names, getExtraResultTargets());
          if (hiddenFea === 0 && primary && primary.selectionCount() > 0) {
            primary.hideSelected();
          }
          refreshAllResultEdges();
          return true;
        }
        const target = focusedApi();
        if (target && target.selectionCount() > 0) {
          target.hideSelected();
          focusedPane()?.refreshHiddenEdges();
          return true;
        }
        return false;
      },
      hideOthers: () => {
        const geo = pickActiveGeoPane();
        const primary = activeViewport();
        if (geo) {
          const names = geo.getSelectedNames();
          geo.api.hideOthers();
          const isoFea = isolateFeaElementsForGeometry(names, getExtraResultTargets());
          if (isoFea === 0 && primary && primary.selectionCount() > 0) {
            primary.hideOthers();
          }
          refreshAllResultEdges();
          return true;
        }
        const target = focusedApi();
        if (target && target.selectionCount() > 0) {
          target.hideOthers();
          focusedPane()?.refreshHiddenEdges();
          return true;
        }
        return false;
      },
      showAll: () => {
        activeViewport()?.showAll();
        for (const p of panesMapRef.current.values()) {
          p.api.showAll();
        }
        refreshAllResultEdges();
        return true;
      },
      showSelection: () => {
        const target = focusedApi();
        if (!target) return false;
        const sel = target.selection();
        if (!sel.length) return false;
        target.show(sel);
        focusedPane()?.refreshHiddenEdges();
        return true;
      },
      showComplement: () => {
        let did = false;
        const primary = activeViewport();
        if (primary?.hasHidden?.() && primary.showComplement) {
          primary.showComplement();
          did = true;
        }
        for (const p of panesMapRef.current.values()) {
          if (p.api.hasHidden?.() && p.api.showComplement) {
            p.api.showComplement();
            did = true;
          }
        }
        if (did) refreshAllResultEdges();
        return did;
      },
      hasSelection: () => {
        if ((activeViewport()?.selectionCount() ?? 0) > 0) return true;
        for (const p of panesMapRef.current.values()) {
          if (p.api.selectionCount() > 0) return true;
        }
        return false;
      },
      hasHidden: () => {
        if (activeViewport()?.hasHidden?.()) return true;
        for (const p of panesMapRef.current.values()) {
          if (p.api.hasHidden?.()) return true;
        }
        return false;
      },
    });

    return () => {
      primaryEl?.removeEventListener("pointerenter", hoverPrimary);
      primaryEl?.removeEventListener("pointerdown", clickPrimary);
      releaseVisibility();
      releaseSpaceMouse();
      releaseInput();
      registerMeasureViewports(null);
    };
  }, [splitPanes.length > 0, getExtraResultTargets, setHoverFocus, activateViewport]);

  // Subtle active border indicator on the primary Studio viewport when it is the active viewport
  useEffect(() => {
    if (!splitPanes.length) return;
    const area = studioViewArea();
    const primaryEl =
      area?.querySelector<HTMLElement>('[data-native-viewport-host="true"]') ??
      document.getElementById("canvasParent");
    if (!primaryEl) return;
    const prevOutline = primaryEl.style.outline;
    const prevOutlineOffset = primaryEl.style.outlineOffset;
    if (activeViewportId === null) {
      primaryEl.style.outline = "2px solid rgba(34, 211, 238, 0.75)";
      primaryEl.style.outlineOffset = "-2px";
    } else {
      primaryEl.style.outline = "";
      primaryEl.style.outlineOffset = "";
    }
    return () => {
      primaryEl.style.outline = prevOutline;
      primaryEl.style.outlineOffset = prevOutlineOffset;
    };
  }, [splitPanes.length, activeViewportId, backend]);

  useEffect(() => {
    if (!splitPanes.length) {
      setHost(null);
      return;
    }
    const area = studioViewArea();
    if (!area) return;

    const primaryEl =
      area.querySelector<HTMLElement>('[data-native-viewport-host="true"]') ??
      document.getElementById("canvasParent");
    const prevWidth = primaryEl?.style.width ?? "";
    const prevPos = area.style.position;
    if (getComputedStyle(area).position === "static") area.style.position = "relative";

    const stage = document.createElement("div");
    stage.dataset.feaCompareStage = "true";
    Object.assign(stage.style, {
      position: "absolute",
      top: "0",
      right: "0",
      bottom: "0",
      zIndex: "14",
      display: "flex",
      pointerEvents: "auto",
    });
    area.appendChild(stage);
    setHost(stage);

    return () => {
      if (primaryEl) primaryEl.style.width = prevWidth;
      area.style.position = prevPos;
      stage.remove();
      setHost(null);
      window.dispatchEvent(new Event("resize"));
    };
  }, [splitPanes.length > 0, backend]);

  useEffect(() => {
    if (!host || !splitPanes.length) return;
    const area = host.parentElement;
    if (!area) return;
    const primaryEl =
      area.querySelector<HTMLElement>('[data-native-viewport-host="true"]') ??
      document.getElementById("canvasParent");
    const leftPct = `${Math.round(splitRatio * 1000) / 10}%`;
    const rightPct = `${Math.round((1 - splitRatio) * 1000) / 10}%`;
    if (primaryEl) primaryEl.style.width = leftPct;
    host.style.width = rightPct;
    window.dispatchEvent(new Event("resize"));
  }, [host, splitRatio, splitPanes.length]);

  useEffect(() => {
    const applyWidthOnly = (ratio: number) => {
      if (!host?.parentElement) return;
      const area = host.parentElement;
      const primaryEl =
        area.querySelector<HTMLElement>('[data-native-viewport-host="true"]') ??
        document.getElementById("canvasParent");
      const leftPct = `${Math.round(ratio * 1000) / 10}%`;
      const rightPct = `${Math.round((1 - ratio) * 1000) / 10}%`;
      if (primaryEl) primaryEl.style.width = leftPct;
      host.style.width = rightPct;
    };
    const onMove = (e: PointerEvent) => {
      if (!draggingRef.current || !host?.parentElement) return;
      const r = host.parentElement.getBoundingClientRect();
      if (r.width <= 100) return;
      pendingRatioRef.current = Math.max(0.2, Math.min(0.8, (e.clientX - r.left) / r.width));
      if (!dragRafRef.current) {
        dragRafRef.current = window.requestAnimationFrame(() => {
          dragRafRef.current = 0;
          if (pendingRatioRef.current !== null) applyWidthOnly(pendingRatioRef.current);
        });
      }
    };
    const commitDrag = () => {
      if (!draggingRef.current) return;
      draggingRef.current = false;
      if (dragRafRef.current) {
        window.cancelAnimationFrame(dragRafRef.current);
        dragRafRef.current = 0;
      }
      const finalRatio = pendingRatioRef.current;
      pendingRatioRef.current = null;
      if (finalRatio !== null) {
        applyWidthOnly(finalRatio);
        setSplitRatio(finalRatio);
      }
    };
    window.addEventListener("pointermove", onMove);
    window.addEventListener("pointerup", commitDrag);
    window.addEventListener("pointercancel", commitDrag);
    return () => {
      if (dragRafRef.current) {
        window.cancelAnimationFrame(dragRafRef.current);
        dragRafRef.current = 0;
      }
      window.removeEventListener("pointermove", onMove);
      window.removeEventListener("pointerup", commitDrag);
      window.removeEventListener("pointercancel", commitDrag);
    };
  }, [host, setSplitRatio]);

  if (!host || !splitPanes.length) return null;

  return createPortal(
    <div className="flex flex-row h-full w-full min-w-0 min-h-0">
      <div
        className="w-1.5 shrink-0 cursor-col-resize bg-cyan-800/60 hover:bg-cyan-500 transition-colors"
        title="Drag to resize comparison viewport"
        onPointerDown={(e) => {
          e.preventDefault();
          draggingRef.current = true;
        }}
      />
      <div className="flex flex-row flex-1 min-w-0 min-h-0">
        {splitPanes.map((pane) => (
          <FeaComparePane
            key={pane.id}
            pane={pane}
            options={options}
            linkCamera={linkCamera}
            active={activeViewportId === pane.id}
            focused={focusedPaneId === pane.id}
            onActivate={() => activateViewport(pane.id)}
            onHoverFocus={() => setHoverFocus(pane.id)}
            onRegister={registerPane}
            onBroadcastCamera={broadcastCamera}
            getExtraResultTargets={getExtraResultTargets}
            onClose={() => removeSplitPane(pane.id)}
            onSelectOption={(opt) => {
              updateSplitPane(pane.id, {
                kind: opt.kind,
                label: opt.label,
                solver: opt.solver,
                resultKey: opt.resultKey,
                scope: opt.scope,
              });
            }}
          />
        ))}
      </div>
    </div>,
    host,
  );
}
