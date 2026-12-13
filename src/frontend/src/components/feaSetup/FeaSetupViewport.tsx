// Unified single-viewport WebGPU stage for FEM > FEA Setup mode.
//
// Displays one switchable target layer at a time (`Mesh` | `Partitioned` | `Adjusted`) while
// preserving camera pose across layer switches, syncs section planes + geometry-colored caps,
// renders B-rep / element edges and live 3D glyphs for BCs, loads, couplings, selection and hover,
// and supports single/multi-click picking, Alt+click pick-through, and Shift+drag box selection.

import React, { useEffect, useMemo, useRef, useState } from "react";

import { usePartitionStore } from "@/state/partition/partitionStore";
import { useFeaSetupStore } from "@/state/feaSetup/feaSetupStore";
import { useSectionStore } from "@/state/sectionStore";
import { usePerfStore } from "@/state/perfStore";
import { keptByClips } from "@/topo/clipTool";
import type { ClipPlane } from "@/utils/feaSetup/meshPick";
import type { TopoIndex } from "@/topo/model";
import { pickCandidates, pixelRay, rayHits, screenNearestEdge, screenNearestVertex } from "@/topo/pick";
import type { TopoKind, Vec3 } from "@/topo/ref";
import { encodeStudioGlb } from "@/topo/studioGlb";
import { drawMarquee, marqueeElement } from "@/utils/bboxSelection/marquee";
import { boxModeOf, boxSelectTopo, pxRect } from "@/utils/partition/paneBoxSelect";
import { cachedMeshPaneCells, mergedEdges, meshPaneBodies } from "@/utils/partition/meshPane";
import { offsetMatrix, paneOffset } from "@/utils/partition/paneCamera";
import { cellBodies, inputBodies, meshBodies } from "@/utils/partition/studioPanes";
import { linearHexText } from "@/utils/scene/sceneColor";
import { matrixProjector } from "@/utils/scene/fea/labelPlacement";
import { registerMeasureViewports } from "@/utils/measure/measureController";
import { setSpaceMouseTarget } from "@/utils/spacemouse/spaceMouseTarget";
import { ensureViewportInput } from "@/viewport/input";
import { createNativeViewportApi } from "@/viewport/native/nativeViewportApi";
import { NativeScene } from "@/viewport/native/nativeScene";
import type { ViewportApi } from "@/viewport/api/viewportApi";
import { buildFeaSetupGlyphs, buildFeaSetupHoverGlyphs } from "@/utils/feaSetup/glyphs";
import { boxSelectMesh, pickMeshElementFaces, pickMeshNode } from "@/utils/feaSetup/meshPick";
import { buildMeshSurfaceIndex } from "@/utils/feaSetup/resolveTargets";
import { isMeshPickKind } from "@/utils/feaSetup/types";
import { viewerDrawsWebGpu } from "@/components/partition/PartitionPanes";

let feaLoadSeq = 0;

function activeClips(offset: Vec3): ClipPlane[] {
  return useSectionStore
    .getState()
    .planes.filter((p) => p.enabled)
    .map((p) => {
      // Section plane constant is in world coordinates; shift back to model coordinates (`world = model + offset`).
      const n: Vec3 = [p.normal[0], p.normal[1], p.normal[2]];
      const c = p.constant + n[0] * offset[0] + n[1] * offset[1] + n[2] * offset[2];
      return { normal: n, constant: c };
    });
}

function buildTopoEdgeSegments(topo: TopoIndex): Float32Array {
  let floats = 0;
  for (const e of topo.model.edges) {
    const nPts = Math.floor(e.polyline.length / 3);
    if (nPts >= 2) floats += (nPts - 1) * 6;
  }
  const out = new Float32Array(floats);
  let at = 0;
  for (const e of topo.model.edges) {
    const p = e.polyline;
    for (let i = 0; i + 5 < p.length; i += 3) {
      out[at++] = p[i];
      out[at++] = p[i + 1];
      out[at++] = p[i + 2];
      out[at++] = p[i + 3];
      out[at++] = p[i + 4];
      out[at++] = p[i + 5];
    }
  }
  return out;
}

export default function FeaSetupViewport() {
  const backend = usePerfStore((s) => s.renderBackend);
  const gpu = viewerDrawsWebGpu(backend);
  const hostRef = useRef<HTMLDivElement | null>(null);
  const sceneRef = useRef<NativeScene | null>(null);
  const apiRef = useRef<ViewportApi | null>(null);
  const fittedRunRef = useRef<string | null>(null);
  const [status, setStatus] = useState<"starting" | "active" | "failed">("starting");
  const [error, setError] = useState<string | null>(null);
  const [sceneLoadRev, setSceneLoadRev] = useState(0);

  // Partition run data
  const runKey = usePartitionStore((s) => s.key);
  const index = usePartitionStore((s) => s.index);
  const meshVol = usePartitionStore((s) => s.meshVol);
  const meshGlb = usePartitionStore((s) => s.meshGlb);
  const adjustedGlb = usePartitionStore((s) => s.adjustedGlb);
  const adjustedTopo = usePartitionStore((s) => s.adjustedTopo);
  const inputGlb = usePartitionStore((s) => s.inputGlb);
  const result = usePartitionStore((s) => s.result);
  const feedBodies = usePartitionStore((s) => s.feed?.report?.bodies);
  const replay = usePartitionStore((s) => s.replay);

  // FEA setup view state
  const layer = useFeaSetupStore((s) => s.layer);
  const doc = useFeaSetupStore((s) => s.doc);
  const showBcs = useFeaSetupStore((s) => s.showBcs);
  const showLoads = useFeaSetupStore((s) => s.showLoads);
  const showCouplings = useFeaSetupStore((s) => s.showCouplings);
  const showElementEdges = useFeaSetupStore((s) => s.showElementEdges);
  const translucent = useFeaSetupStore((s) => s.translucent);
  const opacity = useFeaSetupStore((s) => s.opacity);
  const selectedItemId = useFeaSetupStore((s) => s.selectedItemId);
  const pickedNodes = useFeaSetupStore((s) => s.pickedNodes);
  const pickedElements = useFeaSetupStore((s) => s.pickedElements);
  const pickedFaces = useFeaSetupStore((s) => s.pickedFaces);
  const pickedGeoRefs = useFeaSetupStore((s) => s.pickedGeoRefs);

  // 1. Create / dispose the dedicated WebGPU NativeScene.
  useEffect(() => {
    if (!gpu || !hostRef.current) return;
    let alive = true;
    setStatus("starting");
    let localScene: NativeScene | null = null;
    const cleanups: (() => void)[] = [];

    void (async () => {
      try {
        const host = hostRef.current!;
        const scene = await NativeScene.create(host, ensureViewportInput(host));
        if (!alive) {
          scene.dispose();
          return;
        }
        if (scene.failure) {
          scene.dispose();
          throw new Error(scene.failure);
        }
        localScene = scene;
        sceneRef.current = scene;
        const api = createNativeViewportApi(scene);
        apiRef.current = api;

        const syncSection = () => {
          const { planes, capColor, capsVisible, capUseGeometryColor } = useSectionStore.getState();
          scene.setSectionPlanes(
            planes.filter((x) => x.enabled),
            capUseGeometryColor ? null : linearHexText(capColor),
            capsVisible,
          );
        };
        syncSection();
        cleanups.push(useSectionStore.subscribe(syncSection));
        cleanups.push(setSpaceMouseTarget(() => apiRef.current));
        registerMeasureViewports({
          all: () => (apiRef.current ? [apiRef.current] : []),
          forElement: (el) => (el && host.contains(el) ? apiRef.current : null),
        });
        cleanups.push(() => registerMeasureViewports(null));

        setStatus("active");
      } catch (err) {
        if (!alive) return;
        setError(err instanceof Error ? err.message : String(err));
        setStatus("failed");
      }
    })();

    return () => {
      alive = false;
      cleanups.forEach((f) => f());
      apiRef.current = null;
      sceneRef.current = null;
      localScene?.dispose();
    };
  }, [gpu]);

  // 2. Load the active target layer GLB into the scene (preserving camera pose on layer switch!).
  useEffect(() => {
    const scene = sceneRef.current;
    const api = apiRef.current;
    if (status !== "active" || !scene || !api || !runKey) return;

    const prevPose = fittedRunRef.current === runKey ? api.cameraPose() : null;
    let bytes: Uint8Array | null = null;
    let ownEdges = false;

    if (layer === "mesh") {
      const cells = meshVol ? cachedMeshPaneCells(meshVol) : null;
      const bodies = cells ? meshPaneBodies(cells) : meshGlb ? meshBodies(meshGlb) : [];
      if (bodies.length) {
        bytes = encodeStudioGlb(bodies, { rootName: "FEA Mesh", assemblyGuid: `fea-mesh-${runKey}` });
        ownEdges = true;
      }
    } else if (layer === "partition" && index) {
      const bodies = cellBodies(index, replay?.cells ?? new Map());
      if (bodies.length) {
        bytes = encodeStudioGlb(bodies, { rootName: "FEA Partition", assemblyGuid: `fea-part-${runKey}` });
        ownEdges = true;
      }
    } else if (layer === "adjusted" && index) {
      const srcGlb = adjustedGlb ?? inputGlb;
      if (srcGlb) {
        const bodies = inputBodies(srcGlb, index, result, feedBodies);
        if (bodies.length) {
          bytes = encodeStudioGlb(bodies, { rootName: "FEA Adjusted", assemblyGuid: `fea-adj-${runKey}` });
          ownEdges = !!adjustedTopo;
        }
      }
    }

    if (!bytes) return;
    const modelKey = `fea-setup-${layer}-${++feaLoadSeq}`;
    scene.load(bytes, modelKey, {
      sourceName: `fea-setup/${layer}`,
      translate: true,
      ...(ownEdges ? { featureEdgeAngleDeg: 0 } : {}),
    });

    if (prevPose) {
      api.setCameraPose(prevPose.eye, prevPose.target, prevPose.roll ?? 0);
      api.setCameraFov?.(prevPose.fovDeg);
    } else {
      api.fitAll();
      fittedRunRef.current = runKey;
    }
    setSceneLoadRev((r) => r + 1);
  }, [status, runKey, layer, index, meshVol, meshGlb, adjustedGlb, adjustedTopo, inputGlb, result, feedBodies, replay]);

  // 2b. Draw layer structural/element wireframe edges (decoupled from GLB build/load so toggling edges is instant).
  useEffect(() => {
    const scene = sceneRef.current;
    const api = apiRef.current;
    if (status !== "active" || !scene || !api || !runKey) return;
    const edgeLayer = api.overlays("fea-setup-edges");
    edgeLayer.clear();
    const off = paneOffset(scene.sceneOffset);
    const matrix = offsetMatrix(off);
    if (layer === "mesh" && meshVol && showElementEdges) {
      const segs = mergedEdges(cachedMeshPaneCells(meshVol), () => true);
      if (segs.length) edgeLayer.addLines({ segments: segs, color: [0.12, 0.14, 0.18], widthPx: 1, clipped: true, matrix, fitted: false });
    } else if (layer === "partition" && index) {
      const segs = buildTopoEdgeSegments(index);
      if (segs.length) edgeLayer.addLines({ segments: segs, color: [0.1, 0.12, 0.16], widthPx: 1.5, clipped: true, matrix, fitted: false });
    } else if (layer === "adjusted" && adjustedTopo) {
      const segs = buildTopoEdgeSegments(adjustedTopo.index);
      if (segs.length) edgeLayer.addLines({ segments: segs, color: [0.1, 0.12, 0.16], widthPx: 1.5, clipped: true, matrix, fitted: false });
    }
  }, [status, runKey, layer, index, meshVol, adjustedTopo, showElementEdges, sceneLoadRev]);

  const resolveCtx = useMemo(
    () => ({
      mesh: meshVol ? buildMeshSurfaceIndex(meshVol) : null,
      partitionTopo: index,
      adjustedTopo,
    }),
    [meshVol, index, adjustedTopo],
  );

  // 3. Apply translucency / opacity so internal faces/nodes stay visible on demand.
  useEffect(() => {
    const api = apiRef.current;
    if (status !== "active" || !api) return;
    api.setObjectFade?.(translucent ? { keep: new Map(), opacity } : null);
  }, [status, layer, runKey, translucent, opacity]);

  // 4. Rebuild 3D FEA glyphs (BCs, loads, couplings, selection — decoupled from pointer hover).
  useEffect(() => {
    const scene = sceneRef.current;
    const api = apiRef.current;
    if (status !== "active" || !scene || !api) return;
    const glyphLayer = api.overlays("fea-setup-glyphs");
    glyphLayer.clear();

    const geoTopoForPicks = layer === "adjusted" ? adjustedTopo?.index ?? null : index;
    const geom = buildFeaSetupGlyphs({
      doc,
      ctx: resolveCtx,
      showBcs,
      showLoads,
      showCouplings,
      selectedItemId,
      pickedNodes,
      pickedElements,
      pickedFaces,
      pickedGeoRefs,
      geoTopoForPicks,
    });

    const off = paneOffset(scene.sceneOffset);
    const matrix = offsetMatrix(off);

    if (geom.triPositions.length) {
      const vCount = geom.triPositions.length / 3;
      const indices = new Uint32Array(vCount);
      for (let i = 0; i < vCount; i++) indices[i] = i;
      glyphLayer.addMesh({
        positions: geom.triPositions,
        indices,
        colors: geom.triColors,
        opacity: 0.92,
        clipped: true,
        matrix,
        fitted: false,
      });
    }
    if (geom.linePositions.length) {
      glyphLayer.addLines({
        segments: geom.linePositions,
        colors: geom.lineColors,
        widthPx: 2.2,
        clipped: true,
        matrix,
        fitted: false,
      });
    }
  }, [
    status,
    layer,
    runKey,
    resolveCtx,
    index,
    adjustedTopo,
    doc,
    showBcs,
    showLoads,
    showCouplings,
    selectedItemId,
    pickedNodes,
    pickedElements,
    pickedFaces,
    pickedGeoRefs,
    sceneLoadRev,
  ]);

  // 4b. Lightweight hover highlight on its own `"fea-setup-hover"` overlay layer (no React re-render
  //     and no full `buildFeaSetupGlyphs` rebuild on pointer move).
  useEffect(() => {
    const scene = sceneRef.current;
    const api = apiRef.current;
    if (status !== "active" || !scene || !api) return;
    const drawHover = () => {
      const hoverLayer = api.overlays("fea-setup-hover");
      hoverLayer.clear();
      const { hoveredNode, hoveredElement, hoveredFace } = useFeaSetupStore.getState();
      if (hoveredNode === null && hoveredElement === null && hoveredFace === null) return;
      const geom = buildFeaSetupHoverGlyphs({
        mesh: resolveCtx.mesh,
        fallbackBounds: index?.bounds,
        hoveredNode,
        hoveredElement,
        hoveredFace,
      });
      const off = paneOffset(scene.sceneOffset);
      const matrix = offsetMatrix(off);
      if (geom.triPositions.length) {
        const vCount = geom.triPositions.length / 3;
        const indices = new Uint32Array(vCount);
        for (let i = 0; i < vCount; i++) indices[i] = i;
        hoverLayer.addMesh({
          positions: geom.triPositions,
          indices,
          colors: geom.triColors,
          opacity: 0.92,
          clipped: true,
          matrix,
          fitted: false,
        });
      }
      if (geom.linePositions.length) {
        hoverLayer.addLines({
          segments: geom.linePositions,
          colors: geom.lineColors,
          widthPx: 2.2,
          clipped: true,
          matrix,
          fitted: false,
        });
      }
    };
    drawHover();
    let prev = useFeaSetupStore.getState();
    return useFeaSetupStore.subscribe((st) => {
      if (st.hoveredNode !== prev.hoveredNode || st.hoveredElement !== prev.hoveredElement || st.hoveredFace !== prev.hoveredFace) {
        prev = st;
        drawHover();
      } else {
        prev = st;
      }
    });
  }, [status, resolveCtx, index, sceneLoadRev]);

  // 5. Pointer picking, Shift+drag box selection, and hover feedback.
  useEffect(() => {
    const host = hostRef.current;
    if (status !== "active" || !host) return;

    let down: { x: number; y: number; cx: number; cy: number; shift: boolean; ctrl: boolean; alt: boolean } | null = null;
    let marqueeEl: HTMLDivElement | null = null;
    let draggingBox = false;
    let hoverRaf = 0;
    let altCycle = { key: "", idx: 0 };

    const makeProjector = (api: ViewportApi, offset: Vec3) => {
      const mats = api.cameraMatrices?.();
      if (!mats) return null;
      const proj = matrixProjector(mats.view, mats.proj, mats.width, mats.height, 0);
      const tmpIn = new Float32Array(3);
      const tmpOut = new Float32Array(3);
      return {
        width: mats.width,
        height: mats.height,
        point: (p: Vec3) => {
          tmpIn[0] = p[0] + offset[0];
          tmpIn[1] = p[1] + offset[1];
          tmpIn[2] = p[2] + offset[2];
          proj(tmpIn, 1, tmpOut);
          if (!Number.isFinite(tmpOut[0]) || !Number.isFinite(tmpOut[1])) return null;
          return { x: tmpOut[0], y: tmpOut[1], z: tmpOut[2] };
        },
        topoPoint: (p: Vec3) => {
          tmpIn[0] = p[0] + offset[0];
          tmpIn[1] = p[1] + offset[1];
          tmpIn[2] = p[2] + offset[2];
          proj(tmpIn, 1, tmpOut);
          return { x: tmpOut[0], y: tmpOut[1], visible: Number.isFinite(tmpOut[0]) && tmpOut[2] >= 0 && tmpOut[2] <= 1 };
        },
        batch: (pts: Float32Array) => {
          const n = Math.floor(pts.length / 3);
          const world = new Float32Array(n * 3);
          for (let i = 0; i < n; i++) {
            world[i * 3] = pts[i * 3] + offset[0];
            world[i * 3 + 1] = pts[i * 3 + 1] + offset[1];
            world[i * 3 + 2] = pts[i * 3 + 2] + offset[2];
          }
          const out = new Float32Array(n * 3);
          proj(world, n, out);
          for (let i = 0; i < n; i++) {
            const vis = Number.isFinite(out[i * 3]) && out[i * 3 + 2] >= 0 && out[i * 3 + 2] <= 1;
            out[i * 3 + 2] = vis ? 1 : 0;
          }
          return out;
        },
      };
    };

    const rayAt = (api: ViewportApi, offset: Vec3, px: number, py: number) => {
      const pose = api.cameraPose();
      const rect = host.getBoundingClientRect();
      if (!pose || rect.width <= 0 || rect.height <= 0) return null;
      const r = pixelRay(pose, px, py, rect.width, rect.height);
      return {
        origin: [r.origin[0] - offset[0], r.origin[1] - offset[1], r.origin[2] - offset[2]] as Vec3,
        dir: r.dir,
      };
    };

    const onDown = (e: PointerEvent) => {
      if (e.button !== 0) return;
      const rect = host.getBoundingClientRect();
      down = { x: e.clientX - rect.left, y: e.clientY - rect.top, cx: e.clientX, cy: e.clientY, shift: e.shiftKey, ctrl: e.ctrlKey || e.metaKey, alt: e.altKey };
      draggingBox = false;
      if (e.shiftKey) {
        // Reserve Shift+drag for FEA marquee multi-selection (prevent orbit camera from consuming it).
        e.stopPropagation();
      }
    };

    let latestHoverClient: { x: number; y: number } | null = null;

    const onDragMove = (e: PointerEvent) => {
      if (!down || !down.shift) return;
      const rect = host.getBoundingClientRect();
      const px = e.clientX - rect.left;
      const py = e.clientY - rect.top;
      if (!draggingBox && Math.hypot(px - down.x, py - down.y) > 6) {
        draggingBox = true;
        marqueeEl = marqueeElement(host);
      }
      if (draggingBox && marqueeEl) {
        e.stopPropagation();
        drawMarquee(marqueeEl, host, { x: down.cx, y: down.cy }, { x: e.clientX, y: e.clientY });
      }
    };

    const onHoverMove = (e: PointerEvent) => {
      if (down) return; // camera orbiting or marquee dragging
      latestHoverClient = { x: e.clientX, y: e.clientY };
      if (hoverRaf) return;
      hoverRaf = window.requestAnimationFrame(() => {
        hoverRaf = 0;
        const pt = latestHoverClient;
        if (!pt || down) return;
        const scene = sceneRef.current;
        const api = apiRef.current;
        const st = useFeaSetupStore.getState();
        const vol = usePartitionStore.getState().meshVol;
        if (!scene || !api || st.layer !== "mesh" || !vol) return;
        const rect = host.getBoundingClientRect();
        const px = pt.x - rect.left;
        const py = pt.y - rect.top;
        if (px < 0 || py < 0 || px > rect.width || py > rect.height) return;
        const off = paneOffset(scene.sceneOffset);
        const ray = rayAt(api, off, px, py);
        if (!ray) return;
        const idx = buildMeshSurfaceIndex(vol);
        const clips = activeClips(off);
        if (st.pickKind === "node") {
          const proj = makeProjector(api, off);
          const hit = proj ? pickMeshNode(idx, ray.origin, ray.dir, proj.point, px, py, 14, clips) : null;
          st.setHover({ node: hit?.nodeId ?? null, element: null, face: null });
        } else if (st.pickKind === "element-face") {
          const hit = pickMeshElementFaces(idx, ray.origin, ray.dir, clips, 1)[0] ?? null;
          st.setHover({ node: null, element: null, face: hit ? { element: hit.element, localFace: hit.localFace } : null });
        } else if (st.pickKind === "element") {
          const hit = pickMeshElementFaces(idx, ray.origin, ray.dir, clips, 1)[0] ?? null;
          st.setHover({ node: null, element: hit?.element ?? null, face: null });
        }
      });
    };

    const onUp = (e: PointerEvent) => {
      if (!down || e.button !== 0) return;
      const rect = host.getBoundingClientRect();
      const px = e.clientX - rect.left;
      const py = e.clientY - rect.top;
      const start = down;
      down = null;

      const scene = sceneRef.current;
      const api = apiRef.current;
      if (!scene || !api) return;
      const off = paneOffset(scene.sceneOffset);
      const clips = activeClips(off);
      const st = useFeaSetupStore.getState();
      const ps = usePartitionStore.getState();

      if (draggingBox) {
        draggingBox = false;
        marqueeEl?.remove();
        marqueeEl = null;
        const proj = makeProjector(api, off);
        if (!proj) return;
        const box = pxRect({ x: start.x, y: start.y }, { x: px, y: py });
        if (st.layer === "mesh" && ps.meshVol && isMeshPickKind(st.pickKind)) {
          const idx = buildMeshSurfaceIndex(ps.meshVol);
          const res = boxSelectMesh(idx, st.pickKind, proj.point, box, clips);
          if (st.pickKind === "node") st.pickNodes(res.nodeIds, start.ctrl);
          else if (st.pickKind === "element-face") st.pickMeshFaces(res.faces, start.ctrl);
          else st.pickElements(res.elementIds, start.ctrl);
        } else {
          const topo = st.layer === "adjusted" ? ps.adjustedTopo?.index ?? null : ps.index;
          if (topo && !isMeshPickKind(st.pickKind)) {
            const keep = clips.length ? (p: Vec3) => keptByClips(p, clips) : undefined;
            const allCells = new Set(topo.model.cells.map((c) => c.id));
            const ids = boxSelectTopo(topo, st.pickKind as TopoKind, proj.batch, box, boxModeOf(start.x, px), allCells, keep);
            st.pickGeoRefs(
              ids.map((id) => ({ owner: topo.model.owner, kind: st.pickKind as TopoKind, id })),
              start.ctrl,
            );
          }
        }
        return;
      }

      // Click (not a camera drag).
      if (Math.hypot(px - start.x, py - start.y) > 5) return;
      const additive = start.shift || start.ctrl;
      const ray = rayAt(api, off, px, py);
      if (!ray) return;

      if (st.layer === "mesh" && ps.meshVol && isMeshPickKind(st.pickKind)) {
        const idx = buildMeshSurfaceIndex(ps.meshVol);
        if (st.pickKind === "node") {
          const proj = makeProjector(api, off);
          const hit = proj ? pickMeshNode(idx, ray.origin, ray.dir, proj.point, px, py, 16, clips) : null;
          if (hit) st.pickNode(hit.nodeId, additive);
          else if (!additive) st.clearSelection();
        } else {
          const hits = pickMeshElementFaces(idx, ray.origin, ray.dir, clips, 12);
          if (!hits.length) {
            if (!additive) st.clearSelection();
            return;
          }
          let pick = hits[0];
          if (start.alt && hits.length > 1) {
            const ck = `${Math.round(px / 6)},${Math.round(py / 6)}`;
            altCycle = altCycle.key === ck ? { key: ck, idx: (altCycle.idx + 1) % hits.length } : { key: ck, idx: 1 };
            pick = hits[altCycle.idx];
          }
          if (st.pickKind === "element-face") st.pickMeshFace({ element: pick.element, localFace: pick.localFace }, additive);
          else st.pickElement(pick.element, additive);
        }
        return;
      }

      // Geometry layer picking (Partitioned or Adjusted B-rep).
      const topo = st.layer === "adjusted" ? ps.adjustedTopo?.index ?? null : ps.index;
      if (!topo || isMeshPickKind(st.pickKind)) return;
      const kind = st.pickKind as TopoKind;
      if (kind === "edge" || kind === "vertex") {
        const proj = makeProjector(api, off);
        if (!proj) return;
        const id =
          kind === "edge"
            ? screenNearestEdge(topo, proj.topoPoint, px, py, 14)
            : screenNearestVertex(topo, proj.topoPoint, px, py, 16);
        if (id !== null) st.pickGeoRef({ owner: topo.model.owner, kind, id }, additive);
        else if (!additive) st.clearSelection();
      } else {
        const keep = clips.length ? (p: Vec3) => keptByClips(p, clips) : undefined;
        const hits = rayHits(topo, ray.origin, ray.dir, undefined, keep);
        const cands = pickCandidates(topo, hits, kind);
        if (!cands.length) {
          if (!additive) st.clearSelection();
          return;
        }
        let chosen = cands[0];
        if (start.alt && cands.length > 1) {
          const ck = `${Math.round(px / 6)},${Math.round(py / 6)}`;
          altCycle = altCycle.key === ck ? { key: ck, idx: (altCycle.idx + 1) % cands.length } : { key: ck, idx: 1 };
          chosen = cands[altCycle.idx];
        }
        st.pickGeoRef(chosen, additive);
      }
    };

    const onLeave = () => {
      latestHoverClient = null;
      if (hoverRaf) {
        window.cancelAnimationFrame(hoverRaf);
        hoverRaf = 0;
      }
      useFeaSetupStore.getState().setHover({ node: null, element: null, face: null });
    };

    host.addEventListener("pointerdown", onDown, { capture: true });
    host.addEventListener("pointermove", onHoverMove);
    window.addEventListener("pointermove", onDragMove, { capture: true });
    window.addEventListener("pointerup", onUp, { capture: true });
    host.addEventListener("pointerleave", onLeave);

    return () => {
      if (hoverRaf) window.cancelAnimationFrame(hoverRaf);
      marqueeEl?.remove();
      host.removeEventListener("pointerdown", onDown, { capture: true });
      host.removeEventListener("pointermove", onHoverMove);
      window.removeEventListener("pointermove", onDragMove, { capture: true });
      window.removeEventListener("pointerup", onUp, { capture: true });
      host.removeEventListener("pointerleave", onLeave);
    };
  }, [status]);

  if (!gpu || status === "failed") {
    return (
      <div className="flex h-full items-center justify-center bg-gray-900 p-4 text-xs text-gray-300" data-testid="fea-setup-fallback">
        {status === "failed" ? `WebGPU unavailable (${error})` : "Switch renderer to WebGPU in Performance settings to use the unified FEA Setup viewport."}
      </div>
    );
  }

  return (
    <div className="relative h-full w-full bg-gray-900 pointer-events-auto" data-testid="fea-setup-viewport">
      <div ref={hostRef} className="absolute inset-0" />
      {status === "starting" ? <div className="absolute left-2 top-2 text-xs text-gray-400">Starting WebGPU…</div> : null}
      {!runKey ? (
        <div className="pointer-events-none absolute inset-0 flex items-center justify-center">
          <div className="rounded border border-gray-700 bg-gray-900/90 px-4 py-3 text-xs text-gray-300 shadow-lg">
            Select a run from the FEA Setup panel (or switch from Partition mode) to assign boundary conditions and loads.
          </div>
        </div>
      ) : null}
    </div>
  );
}
