// Side-by-side FEA & geometry/mesh comparison viewports in Results mode:
// Splits `studioViewArea()` so the primary Studio viewport stays fully interactive on the left,
// while one or more independent WebGPU comparison viewports sit next to it on the right:
//   - Solver runs (`kind === "result"`): Field / Component / Colormap / Warp / Legend + element picking
//   - Model & Geometry (`input | adjusted | partition | mesh`): full per-body / per-cell WebGPU
//     rendering with linked cameras AND automatic click-to-select & Shift+H/I/U hide/isolate/show
//     of the associated FEA elements across the primary and comparison FEA viewports!
//   - Full viewport controls in EVERY viewport: section planes (+ caps), linked camera, focus-routed
//     keyboard & Tool Rail actions (Shift+H, Shift+I, Shift+U, Alt+Q, F, Escape, named views, Measure).

import React, { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { createPortal } from "react-dom";

import { studioViewArea } from "@/components/partition/PaneStage";
import { modelPoint } from "@/plugins/scenePicks";
import { capabilities } from "@/services/capabilities";
import { fetchFieldStep } from "@/services/feaFieldBlob";
import { fetchMeshEdges } from "@/services/feaMeshEdges";
import { fetchMeshElements } from "@/services/feaMeshElements";
import type { FeaManifest, FeaManifestField, ScopeUrl } from "@/services/viewerApi";
import { useFeaCompareStore, type CompareOption, type FeaSplitPaneEntry } from "@/state/feaCompareStore";
import { useFeaSetupStore } from "@/state/feaSetup/feaSetupStore";
import { usePartitionStore } from "@/state/partition/partitionStore";
import { usePerfStore } from "@/state/perfStore";
import { useSectionStore } from "@/state/sectionStore";
import { parseGlb } from "@/topo/glb";
import { encodeStudioGlb, type StudioBody } from "@/topo/studioGlb";
import { openFeaObjectInStudio } from "@/utils/feaSetup/openFeaObject";
import { readGlbMesh } from "@/utils/glb/glbMesh";
import { registerMeasureViewports } from "@/utils/measure/measureController";
import { cachedMeshPaneCells, meshPaneBodies } from "@/utils/partition/meshPane";
import { cellBodies, inputBodies, meshBodies } from "@/utils/partition/studioPanes";
import { COLORMAP_NAMES, getColormap } from "@/utils/scene/fea/colormaps";
import { FEA_EDGE_COLOR } from "@/utils/scene/fea/edgeColors";
import { feaEdgeLinear, onFeaEdgeLookChange } from "@/utils/scene/fea/edgeLook";
import {
  hideFeaElementsForGeometry,
  isolateFeaElementsForGeometry,
  pickDefaultNodalField,
  pickWarpField,
  selectFeaElementsForGeometry,
  type FeaResultTarget,
} from "@/utils/scene/fea/feaOverlayRuns";
import { fieldScalarRange, paintNodalField } from "@/utils/scene/fea/nodalFieldPaint";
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

interface RegisteredPane {
  readonly id: string;
  readonly kind: FeaSplitPaneEntry["kind"];
  readonly api: ViewportApi;
  readonly scene: NativeScene;
  readonly host: HTMLElement;
  readonly getSelectedNames: () => string[];
  readonly getResultObjects: () => { readonly model: string; readonly ids: readonly string[] } | null;
}

function posesClose(
  a: { eye: readonly [number, number, number]; target: readonly [number, number, number] },
  b: { eye: readonly [number, number, number]; target: readonly [number, number, number] },
): boolean {
  const eps = 1e-5;
  return (
    Math.abs(a.eye[0] - b.eye[0]) < eps &&
    Math.abs(a.eye[1] - b.eye[1]) < eps &&
    Math.abs(a.eye[2] - b.eye[2]) < eps &&
    Math.abs(a.target[0] - b.target[0]) < eps &&
    Math.abs(a.target[1] - b.target[1]) < eps &&
    Math.abs(a.target[2] - b.target[2]) < eps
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
  cameraSyncingRef,
  focused,
  onFocus,
  onRegister,
  getExtraResultTargets,
  onClose,
  onSelectOption,
}: {
  pane: FeaSplitPaneEntry;
  options: readonly CompareOption[];
  linkCamera: boolean;
  cameraSyncingRef: React.MutableRefObject<boolean>;
  focused: boolean;
  onFocus: () => void;
  onRegister: (id: string, entry: RegisteredPane | null) => void;
  getExtraResultTargets: () => FeaResultTarget[];
  onClose: () => void;
  onSelectOption: (opt: CompareOption) => void;
}) {
  const hostRef = useRef<HTMLDivElement | null>(null);
  const apiRef = useRef<ViewportApi | null>(null);
  const sceneRef = useRef<NativeScene | null>(null);
  const meshLayerRef = useRef<ResultMeshLayer | null>(null);
  const edgeLayerRef = useRef<ResultMeshLayer | null>(null);
  const meshPositionsRef = useRef<Float32Array | null>(null);
  const autoScaleRef = useRef<number>(1);
  const nidToNameRef = useRef<Map<string, string>>(new Map());
  const resultObjectsRef = useRef<{ readonly model: string; readonly ids: readonly string[] } | null>(null);
  const loadedSourceRef = useRef<string | null>(null);

  const [manifest, setManifest] = useState<FeaManifest | null>(null);
  const [fieldName, setFieldName] = useState<string>("");
  const [reduction, setReduction] = useState<string>("magnitude");
  const [colormap, setColormap] = useState<string>("viridis");
  const [warpOn, setWarpOn] = useState<boolean>(true);
  const [warpScale, setWarpScale] = useState<number>(1.0);
  const warpRef = useRef({ warpOn, warpScale });
  warpRef.current = { warpOn, warpScale };
  const [legendRange, setLegendRange] = useState<[number, number] | null>(null);
  const [geoOpacity, setGeoOpacity] = useState<number>(1.0);
  const [syncSelectionNote, setSyncSelectionNote] = useState<string | null>(null);
  const [hasPaneSelection, setHasPaneSelection] = useState<boolean>(false);
  const [status, setStatus] = useState<string>("Starting viewport…");
  const [error, setError] = useState<string | null>(null);
  const [readySeq, setReadySeq] = useState(0);

  const nodalFields = useMemo(
    () => (manifest?.fields ?? []).filter((f) => !!f.blob && f.support === "nodal"),
    [manifest],
  );
  const activeField: FeaManifestField | null = useMemo(
    () => nodalFields.find((f) => f.name_canonical === fieldName) ?? nodalFields[0] ?? null,
    [nodalFields, fieldName],
  );

  // 1. Mount independent WebGPU viewport with section planes + pick reporting + focus registration
  useEffect(() => {
    const el = hostRef.current;
    if (!el) return;
    let dead = false;
    let scene: NativeScene | null = null;
    let unsubSection: (() => void) | null = null;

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
        const applySection = () => {
          const { planes, capColor, capsVisible, capUseGeometryColor } = useSectionStore.getState();
          created.setSectionPlanes(
            planes.filter((x) => x.enabled),
            capUseGeometryColor ? null : linearHexText(capColor),
            capsVisible,
          );
        };
        applySection();
        const offSec = useSectionStore.subscribe(applySection);
        const unsubEdgeLook = onFeaEdgeLookChange(() => {
          edgeLayerRef.current?.setColor(feaEdgeLinear(FEA_EDGE_COLOR));
        });
        unsubSection = () => {
          offSec();
          unsubEdgeLook();
        };

        scene = created;
        sceneRef.current = created;
        apiRef.current = createNativeViewportApi(created);
        setReadySeq((n) => n + 1);
      } catch (e) {
        if (!dead) setError(e instanceof Error ? e.message : String(e));
      }
    })();

    return () => {
      dead = true;
      onRegister(pane.id, null);
      unsubSection?.();
      meshLayerRef.current?.remove();
      edgeLayerRef.current?.remove();
      meshLayerRef.current = null;
      edgeLayerRef.current = null;
      loadedSourceRef.current = null;
      scene?.dispose();
      apiRef.current = null;
      sceneRef.current = null;
    };
  }, [pane.id, onRegister]);

  // Register this pane with the stage coordinator (for focus, visibility, measure, and cross-pane sync)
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
    });
    return () => onRegister(pane.id, null);
  }, [pane.id, pane.kind, onRegister, readySeq]);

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
      setStatus(`Loading ${pane.label}…`);
      try {
        meshLayerRef.current?.remove();
        edgeLayerRef.current?.remove();
        meshLayerRef.current = null;
        edgeLayerRef.current = null;
        meshPositionsRef.current = null;
        resultObjectsRef.current = null;
        nidToNameRef.current = new Map();
        setManifest(null);
        if (loadedSourceRef.current) {
          scene.unloadSource(loadedSourceRef.current);
          loadedSourceRef.current = null;
        }

        const scope = pane.scope as ScopeUrl;

        if (pane.kind !== "result") {
          // Ensure partition topology + volume mesh are hydrated so clicking ANY plate or cell
          // immediately resolves to its exact FEA elements!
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

          // Map draw-range numeric ids (`"1"`, `"2"`, …) back to plate/cell names!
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

        // Solver Result pane: fetch manifest, mesh GLB, element table (for picking & Shift+H!), and edges
        const mf = await capabilities.fea.fetchManifest(scope, pane.resultKey);
        if (cancelled) return;
        const { fetcher } = capabilities.fea.fieldFetchers(scope, pane.resultKey);
        const [glbBuf, edgeIndices, elemEntries] = await Promise.all([
          fetcher(mf.mesh.url),
          mf.mesh.edges_url ? fetchMeshEdges(fetcher, mf.mesh.edges_url).catch(() => null) : Promise.resolve(null),
          mf.mesh.elements_url ? fetchMeshElements(fetcher, mf.mesh.elements_url).catch(() => null) : Promise.resolve(null),
        ]);
        if (cancelled) return;
        const glb = readGlbMesh(new Uint8Array(glbBuf));

        let objects: ResultMeshObjects | undefined;
        if (elemEntries && elemEntries.length > 0) {
          const ids: string[] = new Array(elemEntries.length);
          const drawing: number[] = [];
          for (let i = 0; i < elemEntries.length; i++) {
            const e = elemEntries[i];
            ids[i] = `E${e.label}`;
            if (e.triCount > 0) drawing.push(i);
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

        meshLayerRef.current = api.results.createResultMesh(
          {
            positions: glb.positions,
            indices: glb.indices,
            topology: glb.topology,
            matrix: glb.matrix,
            objects,
          },
          { replaceModel: true },
        );
        if (edgeIndices && edgeIndices.length > 0) {
          edgeLayerRef.current = api.results.createResultMesh(
            {
              positions: glb.positions,
              indices: edgeIndices,
              topology: "lines",
              matrix: glb.matrix,
              color: feaEdgeLinear(FEA_EDGE_COLOR),
              sizePx: 1,
              opacity: 0.55,
            },
            { replaceModel: false },
          );
        }
        meshPositionsRef.current = glb.positions;
        setManifest(mf);

        const defField = pickDefaultNodalField(mf);
        if (defField) {
          setFieldName(defField.name_canonical);
          const defRed = defField.default_view?.reduction;
          setReduction(
            defRed && (defRed === "magnitude" || defField.components.includes(defRed))
              ? defRed
              : defField.components.includes("ALL")
                ? "ALL"
                : defField.components.length >= 3
                  ? "magnitude"
                  : (defField.components[0] ?? "magnitude"),
          );
        }
        const primaryPose = activeViewport()?.cameraPose();
        if (primaryPose && linkCamera) {
          api.setCameraPose(primaryPose.eye, primaryPose.target, primaryPose.roll ?? 0);
          if (primaryPose.fovDeg) api.setCameraFov?.(primaryPose.fovDeg);
        } else {
          api.fitAll();
        }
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
  }, [pane.kind, pane.resultKey, pane.scope, pane.label, pane.id, readySeq]);

  // 2b. Geometry pane opacity / translucency
  useEffect(() => {
    const api = apiRef.current;
    if (!api || pane.kind === "result") return;
    api.setObjectFade?.(geoOpacity < 0.99 ? { keep: new Map(), opacity: geoOpacity } : null);
  }, [pane.kind, geoOpacity, readySeq]);

  // 2c. Cross-viewport selection sync: clicking a cell or plate in Input / Adjusted / Partition / Mesh
  // resolves draw-range nid -> plate/cell name and selects ALL associated FEA elements in primary
  // (and any secondary) FEA Results viewports!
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

  // 3. Paint field & displacement whenever field / component / colormap changes (result panes).
  //    `warpOn` / `warpScale` are split into effect 3b so dragging the warp slider never re-fetches or repaints.
  useEffect(() => {
    const meshLayer = meshLayerRef.current;
    const positions = meshPositionsRef.current;
    if (pane.kind !== "result" || !manifest || !activeField || !meshLayer || !positions) return;
    let cancelled = false;

    void (async () => {
      try {
        const scope = pane.scope as ScopeUrl;
        const { fetcher, rangeFetcher, cacheKey } = capabilities.fea.fieldFetchers(scope, pane.resultKey);
        const colorStepValues = await fetchFieldStep(rangeFetcher, fetcher, activeField, 0, cacheKey);
        if (cancelled) return;
        const warpField = pickWarpField(manifest);
        const warpStepValues = warpField
          ? warpField.name_canonical === activeField.name_canonical
            ? colorStepValues
            : await fetchFieldStep(rangeFetcher, fetcher, warpField, 0, cacheKey)
          : undefined;
        if (cancelled) return;

        const nPoints = Math.floor(positions.length / 3);
        const disp = new Float32Array(nPoints * 3);
        const colors = new Float32Array(nPoints * 3);
        const effRed =
          reduction === "magnitude" || activeField.components.includes(reduction)
            ? reduction
            : (activeField.components[0] ?? "magnitude");
        paintNodalField(
          {
            nPoints,
            colorField: activeField,
            colorStepValues,
            reduction: effRed,
            warpField: warpField ?? undefined,
            warpStepValues,
            colormap,
          },
          disp,
          colors,
        );

        const diag = positionsDiagonal(positions) || 1;
        const maxU = warpField?.scalar_range?.magnitude?.[1] ?? warpField?.scalar_range?.ALL?.[1] ?? 1;
        const autoScale = maxU > 1e-12 ? (0.08 * diag) / maxU : 1;
        autoScaleRef.current = autoScale;
        const { warpOn: curWarpOn, warpScale: curWarpScale } = warpRef.current;
        const influence = curWarpOn ? curWarpScale * autoScale : 0;

        meshLayer.setColors(colors);
        meshLayer.setColorsVisible(true);
        meshLayer.setDisplacement(disp);
        meshLayer.setInfluence(influence);
        if (edgeLayerRef.current) {
          edgeLayerRef.current.setDisplacement(disp);
          edgeLayerRef.current.setInfluence(influence);
        }
        setLegendRange(fieldScalarRange(activeField, effRed));
      } catch (e) {
        if (!cancelled) setError(e instanceof Error ? e.message : String(e));
      }
    })();

    return () => {
      cancelled = true;
    };
  }, [pane.kind, manifest, activeField, reduction, colormap, pane.resultKey, pane.scope]);

  // 3b. Lightweight morph influence update when toggling warp or dragging warp scale.
  useEffect(() => {
    if (pane.kind !== "result") return;
    const meshLayer = meshLayerRef.current;
    if (!meshLayer) return;
    const influence = warpOn ? warpScale * autoScaleRef.current : 0;
    meshLayer.setInfluence(influence);
    edgeLayerRef.current?.setInfluence(influence);
  }, [pane.kind, warpOn, warpScale]);

  // 4. Bidirectional camera link with the primary Studio viewport (shared stage-level syncing guard).
  useEffect(() => {
    const paneApi = apiRef.current;
    const primary = activeViewport();
    if (!linkCamera || !paneApi || !primary || paneApi === primary) return;

    const syncToPane = () => {
      if (cameraSyncingRef.current) return;
      const p = primary.cameraPose();
      const q = paneApi.cameraPose();
      if (!p || (q && posesClose(p, q))) return;
      cameraSyncingRef.current = true;
      try {
        paneApi.setCameraPose(p.eye, p.target, p.roll ?? 0);
        if (p.fovDeg) paneApi.setCameraFov?.(p.fovDeg);
      } finally {
        cameraSyncingRef.current = false;
      }
    };
    const syncToPrimary = () => {
      if (cameraSyncingRef.current) return;
      const p = paneApi.cameraPose();
      const q = primary.cameraPose();
      if (!p || (q && posesClose(p, q))) return;
      cameraSyncingRef.current = true;
      try {
        primary.setCameraPose(p.eye, p.target, p.roll ?? 0);
        if (p.fovDeg) primary.setCameraFov?.(p.fovDeg);
      } finally {
        cameraSyncingRef.current = false;
      }
    };

    const unsub1 = (primary.onCameraStep ?? primary.onCameraChange).call(primary, syncToPane);
    const unsub2 = (paneApi.onCameraStep ?? paneApi.onCameraChange).call(paneApi, syncToPrimary);
    return () => {
      unsub1();
      unsub2();
    };
  }, [linkCamera, readySeq, cameraSyncingRef]);

  const compOptions = useMemo(() => {
    if (!activeField) return [];
    const list = [...activeField.components];
    if (list.length >= 3 && !list.includes("magnitude")) list.unshift("magnitude");
    return list;
  }, [activeField]);

  const resultOpts = options.filter((o) => o.kind === "result");
  const modelOpts = options.filter((o) => o.kind !== "result");
  const curOptValue = `${pane.kind}::${pane.resultKey}`;

  return (
    <div
      className={`relative flex flex-col flex-1 min-w-0 min-h-0 bg-gray-950 border-l ${
        focused ? "border-cyan-400" : "border-cyan-800/70"
      }`}
      data-testid={`fea-compare-pane-${pane.id}`}
      onPointerEnter={onFocus}
      onPointerDown={onFocus}
    >
      {/* Comparison Viewport Header */}
      <div className="flex flex-wrap items-center gap-1 px-2 py-1 bg-gray-900/95 border-b border-gray-700 text-[11px] text-white shrink-0">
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
            {nodalFields.length > 0 && (
              <select
                className="bg-gray-800 border border-gray-600 rounded px-1 py-0.5 text-[11px] text-white max-w-[9rem] truncate"
                value={activeField?.name_canonical ?? ""}
                onChange={(e) => setFieldName(e.target.value)}
                aria-label="Comparison field"
              >
                {nodalFields.map((f) => (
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
                onChange={(e) => setReduction(e.target.value)}
                aria-label="Comparison component"
              >
                {compOptions.map((c) => (
                  <option key={c} value={c}>
                    {c}
                  </option>
                ))}
              </select>
            )}

            <select
              className="bg-gray-800 border border-gray-600 rounded px-1 py-0.5 text-[10px] text-gray-200"
              value={colormap}
              onChange={(e) => setColormap(e.target.value)}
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
              <input type="checkbox" checked={warpOn} onChange={(e) => setWarpOn(e.target.checked)} />
              Warp
            </label>
            {warpOn && (
              <input
                type="range"
                min={0}
                max={3}
                step={0.1}
                value={warpScale}
                onChange={(e) => setWarpScale(Number(e.target.value))}
                className="w-12 accent-cyan-400"
                title={`Deformation scale: ${warpScale.toFixed(1)}×`}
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
              onFocus();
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
              onFocus();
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
            onClick={() => apiRef.current?.fitAll()}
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
  const setSplitRatio = useFeaCompareStore((s) => s.setSplitRatio);
  const removeSplitPane = useFeaCompareStore((s) => s.removeSplitPane);
  const updateSplitPane = useFeaCompareStore((s) => s.updateSplitPane);
  const backend = usePerfStore((s) => s.renderBackend);

  const [host, setHost] = useState<HTMLDivElement | null>(null);
  const [focusedPaneId, setFocusedPaneId] = useState<string | null>(null);
  const focusedIdRef = useRef<string | null>(null);
  const panesMapRef = useRef<Map<string, RegisteredPane>>(new Map());
  const draggingRef = useRef(false);
  const pendingRatioRef = useRef<number | null>(null);
  const dragRafRef = useRef(0);
  const cameraSyncingRef = useRef(false);

  const setFocus = useCallback((id: string | null) => {
    focusedIdRef.current = id;
    setFocusedPaneId(id);
  }, []);

  const getExtraResultTargets = useCallback((): FeaResultTarget[] => {
    const out: FeaResultTarget[] = [];
    for (const p of panesMapRef.current.values()) {
      if (p.kind === "result") {
        out.push({ viewport: p.api, objects: p.getResultObjects() });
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
    },
    [refreshMeasureViewports],
  );

  // Wire focus tracking (`setInputTarget`, `setSpaceMouseTarget`) and synchronized `VisibilityHost`
  // (`Shift+H`, `Shift+I`, `Shift+U`, `Alt+Q`, Tool Rail buttons) across primary + all comparison panes!
  useEffect(() => {
    if (!splitPanes.length) return;
    const area = studioViewArea();
    const primaryEl =
      area?.querySelector<HTMLElement>('[data-native-viewport-host="true"]') ??
      document.getElementById("canvasParent");

    const focusPrimary = () => setFocus(null);
    primaryEl?.addEventListener("pointerenter", focusPrimary);
    primaryEl?.addEventListener("pointerdown", focusPrimary);

    const focusedApi = (): ViewportApi | null => {
      const id = focusedIdRef.current;
      if (id) {
        const reg = panesMapRef.current.get(id);
        if (reg) return reg.api;
      }
      return activeViewport();
    };

    const releaseInput = setInputTarget(focusedApi);
    const releaseSpaceMouse = setSpaceMouseTarget(focusedApi);

    const pickActiveGeoPane = (): RegisteredPane | null => {
      const id = focusedIdRef.current;
      if (id) {
        const reg = panesMapRef.current.get(id);
        if (reg && reg.kind !== "result" && reg.api.selectionCount() > 0) return reg;
      }
      for (const p of panesMapRef.current.values()) {
        if (p.kind !== "result" && p.api.selectionCount() > 0) return p;
      }
      return null;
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
          return true;
        }
        const target = focusedApi();
        if (target && target.selectionCount() > 0) {
          target.hideSelected();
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
          return true;
        }
        const target = focusedApi();
        if (target && target.selectionCount() > 0) {
          target.hideOthers();
          return true;
        }
        return false;
      },
      showAll: () => {
        activeViewport()?.showAll();
        for (const p of panesMapRef.current.values()) {
          p.api.showAll();
        }
        return true;
      },
      showSelection: () => {
        const target = focusedApi();
        if (!target) return false;
        const sel = target.selection();
        if (!sel.length) return false;
        target.show(sel);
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
      primaryEl?.removeEventListener("pointerenter", focusPrimary);
      primaryEl?.removeEventListener("pointerdown", focusPrimary);
      releaseVisibility();
      releaseSpaceMouse();
      releaseInput();
      registerMeasureViewports(null);
    };
  }, [splitPanes.length > 0, getExtraResultTargets, setFocus]);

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
            cameraSyncingRef={cameraSyncingRef}
            focused={focusedPaneId === pane.id}
            onFocus={() => setFocus(pane.id)}
            onRegister={registerPane}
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
