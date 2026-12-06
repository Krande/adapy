// The partition mode's view: up to three panes side by side -- Input solids | partitioned solid |
// hex mesh -- drawn by ONE renderer into scissored viewports with ONE camera (the camera is
// linked by construction) and one selection (a pick in any pane selects the same cell or face, and
// every pane highlights it).
//
// Picking (the shared topology primitives, `src/topo`):
//  * Cell / Face: a ray through every pickable (shown, not ghosted, not clipped away) cell;
//    `pickCandidates` turns the hits into refs, nearest first, one per face id.
//  * Edge / Vertex: on screen, the nearest within 8 px (`screenNearestEdge` / `...Vertex`).
//  * Alt+click lists every candidate under the cursor (pick-through); Alt+wheel steps it; a click
//    commits the highlighted one; Esc leaves it.
//  * Hover pre-highlights what a click would pick.
//
// three.js first; the WebGPU view follows in v2.

import React, { useEffect, useRef, useState } from "react";
import * as THREE from "three";
import { OrbitControls } from "three/examples/jsm/controls/OrbitControls.js";

import { usePartitionStore, type PaneId } from "@/state/partition/partitionStore";
import { useSectionStore } from "@/state/sectionStore";
import { cellMeshesFromGlb } from "@/topo/adapters/cellsGlb";
import { keptByClips } from "@/topo/clipTool";
import { assemblyCentre } from "@/topo/explode";
import { parseGlb } from "@/topo/glb";
import { cycleLabel, pickCandidates, screenNearestEdge, screenNearestVertex, verticesOfEdges, type RayHit } from "@/topo/pick";
import type { TopoRef, Vec3 } from "@/topo/ref";
import { opForClick, useTopoSelection } from "@/topo/selectionStore";
import { buildHighlight, disposeHighlight, HOVER_STYLE, SELECTION_STYLE, setHighlightMorph } from "@/topo/three/highlight";
import { entityId } from "@/utils/partition/reference";

import {
  buildCellMeshes,
  buildEdgeLines,
  buildSeedTicks,
  buildSweepArrows,
  disposeObject,
  setMorph,
  styleCells,
  type CellMeshes,
} from "./partitionScene";

const PANE_LABELS: Record<PaneId, string> = { input: "Input solids", partition: "Partitioned solid", mesh: "Hex mesh" };
const PANE_ORDER: PaneId[] = ["input", "partition", "mesh"];
const PICK_PX = 8;
const MAX_LABELS = 400;

interface Pane {
  readonly id: PaneId;
  readonly scene: THREE.Scene;
  cells: CellMeshes | null;
  extras: THREE.Group;
  highlight: THREE.Group | null;
  hover: THREE.Group | null;
}

export default function PartitionViewport() {
  const host = useRef<HTMLDivElement>(null);
  const labelsRef = useRef<HTMLDivElement>(null);
  const index = usePartitionStore((s) => s.index);
  const panesOn = usePartitionStore((s) => s.panes);
  const [chip, setChip] = useState<{ x: number; y: number; text: string } | null>(null);
  const ctx = useRef<{
    renderer: THREE.WebGLRenderer;
    camera: THREE.PerspectiveCamera;
    controls: OrbitControls;
    panes: Pane[];
    centre: Vec3;
    dirty: boolean;
    raf: number;
  } | null>(null);

  // Renderer, camera and controls: once.
  useEffect(() => {
    const el = host.current;
    if (!el) return;
    const renderer = new THREE.WebGLRenderer({ antialias: true, preserveDrawingBuffer: true });
    renderer.setPixelRatio(Math.min(window.devicePixelRatio, 2));
    renderer.localClippingEnabled = true;
    renderer.setScissorTest(true);
    renderer.domElement.style.display = "block";
    renderer.domElement.dataset.testid = "partition-canvas";
    el.prepend(renderer.domElement);
    const camera = new THREE.PerspectiveCamera(40, 1, 0.001, 1e5);
    camera.up.set(0, 0, 1);
    camera.position.set(1, -1.6, 1.1);
    const controls = new OrbitControls(camera, renderer.domElement);
    controls.enableDamping = false;
    const panes: Pane[] = PANE_ORDER.map((id) => {
      const scene = new THREE.Scene();
      scene.background = new THREE.Color(id === "mesh" ? "#20242b" : "#262b33");
      scene.add(new THREE.HemisphereLight("#ffffff", "#444a55", 1.6));
      const sun = new THREE.DirectionalLight("#ffffff", 1.4);
      sun.position.set(1, -1, 2);
      scene.add(sun);
      const extras = new THREE.Group();
      scene.add(extras);
      return { id, scene, cells: null, extras, highlight: null, hover: null };
    });
    const c = { renderer, camera, controls, panes, centre: [0, 0, 0] as Vec3, dirty: true, raf: 0 };
    ctx.current = c;
    controls.addEventListener("change", () => (c.dirty = true));
    const ro = new ResizeObserver(() => (c.dirty = true));
    ro.observe(el);
    const loop = () => {
      c.raf = requestAnimationFrame(loop);
      if (!c.dirty) return;
      c.dirty = false;
      renderFrame();
    };
    loop();
    return () => {
      cancelAnimationFrame(c.raf);
      ro.disconnect();
      controls.dispose();
      for (const p of panes) disposeObject(p.scene);
      renderer.dispose();
      renderer.domElement.remove();
      ctx.current = null;
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  /** The panes shown, left to right, with their pixel rectangles. */
  const layout = (): { pane: Pane; x: number; w: number; h: number }[] => {
    const c = ctx.current!;
    const el = host.current!;
    const on = usePartitionStore.getState().panes;
    const shown = c.panes.filter((p) => on[p.id]);
    const W = el.clientWidth;
    const H = el.clientHeight;
    const w = Math.floor(W / Math.max(1, shown.length));
    return shown.map((pane, i) => ({ pane, x: i * w, w: i === shown.length - 1 ? W - i * w : w, h: H }));
  };

  function renderFrame() {
    const c = ctx.current;
    const el = host.current;
    if (!c || !el) return;
    const W = el.clientWidth;
    const H = el.clientHeight;
    if (W === 0 || H === 0) return;
    const size = c.renderer.getSize(new THREE.Vector2());
    if (size.x !== W || size.y !== H) c.renderer.setSize(W, H);
    const panes = layout();
    for (const { pane, x, w, h } of panes) {
      c.camera.aspect = w / h;
      c.camera.updateProjectionMatrix();
      c.renderer.setViewport(x, 0, w, h);
      c.renderer.setScissor(x, 0, w, h);
      c.renderer.render(pane.scene, c.camera);
    }
    drawLabels(panes);
  }

  // The model: (re)build the cells of every pane, frame the camera.
  useEffect(() => {
    const c = ctx.current;
    if (!c) return;
    for (const p of c.panes) {
      if (p.cells) disposeObject(p.cells.group);
      p.cells = null;
      for (const ch of [...p.extras.children]) disposeObject(ch);
    }
    if (!index) {
      c.dirty = true;
      return;
    }
    c.centre = assemblyCentre(index.model.cells);
    for (const p of c.panes) {
      if (p.id === "mesh" || p.id === "input") {
        // An element mesh (mesh pane) or the input solids (input pane), one node per cell / body.
        const glb = p.id === "mesh" ? usePartitionStore.getState().meshGlb : usePartitionStore.getState().inputGlb;
        if (glb) {
          // An element mesh, one node per cell: drawn as is, picked as its cell.
          const group = new THREE.Group();
          const byCell = new Map<number, THREE.Mesh>();
          for (const m of cellMeshesFromGlb(parseGlb(glb))) {
            const g = new THREE.BufferGeometry();
            g.setAttribute("position", new THREE.BufferAttribute(m.positions, 3));
            g.computeVertexNormals();
            const mesh = new THREE.Mesh(g, new THREE.MeshStandardMaterial({ color: "#9aa0a6", flatShading: true, side: THREE.DoubleSide }));
            mesh.userData.cell = m.id;
            mesh.name = m.name;
            if (p.id === "input") mesh.userData.body = true;
            group.add(mesh);
            byCell.set(m.id, mesh);
          }
          p.cells = { group, byCell };
          p.scene.add(group);
          continue;
        }
      }
      p.cells = buildCellMeshes(index, c.centre, p.id);
      p.scene.add(p.cells.group);
    }
    const b = index.bounds;
    const centre = new THREE.Vector3((b[0] + b[3]) / 2, (b[1] + b[4]) / 2, (b[2] + b[5]) / 2);
    const radius = Math.max(1e-3, Math.hypot(b[3] - b[0], b[4] - b[1], b[5] - b[2]) / 2);
    c.controls.target.copy(centre);
    c.camera.near = radius / 1000;
    c.camera.far = radius * 1000;
    c.camera.position.copy(centre).add(new THREE.Vector3(1.2, -1.9, 1.3).multiplyScalar(radius * 1.6));
    c.camera.updateProjectionMatrix();
    c.controls.update();
    restyle();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [index]);

  // Style, extras and highlights follow the stores.
  function restyle() {
    const c = ctx.current;
    const s = usePartitionStore.getState();
    if (!c || !s.index) return;
    const planes = useSectionStore.getState().planes.filter((p) => p.enabled).map((p) => new THREE.Plane(new THREE.Vector3(...p.normal), p.constant));
    const shown = new Set(s.index.model.cells.filter((x) => !s.view.hidden.has(x.id) && !s.view.ghost.has(x.id)).map((x) => x.id));
    const fallback = s.doc?.options.mesh?.fallback ?? s.result?.options.mesh?.fallback;
    const overrides = s.replay?.cells ?? new Map();
    const seeds = s.replay?.seeds ?? new Map();
    const b = s.index.bounds;
    const scale = Math.hypot(b[3] - b[0], b[4] - b[1], b[5] - b[2]);
    for (const p of c.panes) {
      if (p.cells) {
        styleCells(p.cells, { index: s.index, pane: p.id, view: s.view, fallback, overrides, colourBy: s.colourBy, clipping: planes, diff: s.feed?.diff ?? null });
        setMorph(p.cells.group, s.shrink, s.explode);
      }
      for (const ch of [...p.extras.children]) disposeObject(ch);
      if (p.id === "partition") {
        const lines = buildEdgeLines(s.index, c.centre, shown);
        (lines.material as THREE.LineBasicMaterial).clippingPlanes = planes;
        p.extras.add(lines);
        p.extras.add(buildSeedTicks(s.index, seeds, shown));
        p.extras.add(buildSweepArrows(s.index, overrides, shown, scale));
        setMorph(p.extras, s.shrink, s.explode);
      }
    }
    rehighlight();
  }

  function rehighlight() {
    const c = ctx.current;
    const s = usePartitionStore.getState();
    const sel = useTopoSelection.getState();
    if (!c || !s.index) return;
    for (const p of c.panes) {
      if (p.highlight) disposeHighlight(p.highlight);
      if (p.hover) disposeHighlight(p.hover);
      p.highlight = p.hover = null;
      // Linked selection: every pane shows it; without the link, only the partition pane.
      if (!s.linkSelection && p.id !== "partition") continue;
      // In the mesh pane with an element mesh, cells are highlighted as cells.
      p.highlight = buildHighlight(s.index, sel.items, c.centre, SELECTION_STYLE);
      p.hover = sel.hover ? buildHighlight(s.index, [sel.hover], c.centre, HOVER_STYLE) : null;
      for (const g of [p.highlight, p.hover]) {
        if (!g) continue;
        setHighlightMorph(g, s.shrink, s.explode);
        p.scene.add(g);
      }
    }
    c.dirty = true;
  }

  /** Point the camera at the refs' points, keeping its direction. */
  function frame(refs: readonly TopoRef[]) {
    const c = ctx.current;
    const s = usePartitionStore.getState();
    if (!c || !s.index || !refs.length) return;
    const box = new THREE.Box3();
    for (const r of refs) {
      const id = Number(r.id);
      if (r.kind === "solid") {
        const cell = s.index.cell(id);
        if (cell) for (let i = 0; i < cell.positions.length; i += 3) box.expandByPoint(new THREE.Vector3(cell.positions[i], cell.positions[i + 1], cell.positions[i + 2]));
      } else {
        const p = r.kind === "face" ? s.index.face(id)?.point : r.kind === "edge" ? s.index.edge(id)?.mid : s.index.model.vertices.find((v) => v.id === id)?.p;
        if (p) box.expandByPoint(new THREE.Vector3(...p));
      }
    }
    if (box.isEmpty()) return;
    const centre = box.getCenter(new THREE.Vector3());
    const b = s.index.bounds;
    const radius = Math.max(box.getSize(new THREE.Vector3()).length() / 2, Math.hypot(b[3] - b[0], b[4] - b[1], b[5] - b[2]) * 0.05);
    const dir = c.camera.position.clone().sub(c.controls.target).normalize();
    c.controls.target.copy(centre);
    c.camera.position.copy(centre).addScaledVector(dir, radius * 3);
    c.controls.update();
    c.dirty = true;
  }

  useEffect(() => {
    const unsubs = [
      usePartitionStore.subscribe((s, prev) => {
        if (s.frame && s.frame !== prev.frame) frame(s.frame.refs);
        if (s.view !== prev.view || s.feed !== prev.feed || s.colourBy !== prev.colourBy || s.replay !== prev.replay || s.shrink !== prev.shrink || s.explode !== prev.explode) restyle();
        else if (s.panes !== prev.panes || s.labels !== prev.labels || s.labelsAll !== prev.labelsAll || s.linkSelection !== prev.linkSelection) rehighlight();
      }),
      useTopoSelection.subscribe((s, prev) => {
        if (s.items !== prev.items || s.hover !== prev.hover) rehighlight();
      }),
      useSectionStore.subscribe((s, prev) => {
        if (s.planes !== prev.planes) restyle();
      }),
    ];
    return () => unsubs.forEach((u) => u());
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  useEffect(() => {
    if (ctx.current) ctx.current.dirty = true;
  }, [panesOn]);

  // --- picking ----------------------------------------------------------------------------------

  /** The pane under a client point, and the point in its NDC. */
  function paneAt(clientX: number, clientY: number) {
    const el = host.current!;
    const r = el.getBoundingClientRect();
    const x = clientX - r.left;
    const y = clientY - r.top;
    const hit = layout().find((p) => x >= p.x && x < p.x + p.w);
    if (!hit) return null;
    return { ...hit, px: x, py: y, ndc: new THREE.Vector2(((x - hit.x) / hit.w) * 2 - 1, -(y / hit.h) * 2 + 1) };
  }

  function candidatesAt(clientX: number, clientY: number): TopoRef[] {
    const c = ctx.current;
    const s = usePartitionStore.getState();
    const at = paneAt(clientX, clientY);
    if (!c || !s.index || !at) return [];
    const filter = useTopoSelection.getState().filter;
    c.camera.aspect = at.w / at.h;
    c.camera.updateProjectionMatrix();
    const planes = useSectionStore.getState().planes.filter((p) => p.enabled).map((p) => ({ normal: p.normal, constant: p.constant }));
    if (filter === "solid" || filter === "face") {
      const meshes = at.pane.cells ? [...at.pane.cells.byCell.values()].filter((m) => m.visible && m.userData.pickable !== false) : [];
      const ray = new THREE.Raycaster();
      ray.setFromCamera(at.ndc, c.camera);
      const hits: RayHit[] = ray
        .intersectObjects(meshes, false)
        .filter((h) => keptByClips([h.point.x, h.point.y, h.point.z], planes))
        .map((h) => ({ cell: h.object.userData.cell as number, tri: h.faceIndex ?? 0, distance: h.distance }));
      // The mesh pane's element mesh has no face ranges: it picks cells only.
      if (at.pane.id === "mesh" && s.meshGlb) return pickCandidates(s.index, hits, "solid");
      return pickCandidates(s.index, hits, filter);
    }
    const shown = s.index.model.cells.filter((x) => !s.view.hidden.has(x.id) && !s.view.ghost.has(x.id)).map((x) => x.id);
    const edges = s.index.model.edges.filter((e) => e.faces.some((f) => (s.index!.face(f)?.cells ?? []).some((cid) => shown.includes(cid)))).map((e) => e.id);
    const project = (p: Vec3) => {
      const v = new THREE.Vector3(p[0], p[1], p[2]).project(c.camera);
      return { x: ((v.x + 1) / 2) * at.w + at.x, y: ((1 - v.y) / 2) * at.h, visible: v.z < 1 && v.z > -1 && keptByClips(p, planes) };
    };
    if (filter === "edge") {
      const id = screenNearestEdge(s.index, project, at.px, at.py, PICK_PX, edges);
      return id === null ? [] : [{ owner: s.index.model.owner, kind: "edge", id }];
    }
    const id = screenNearestVertex(s.index, project, at.px, at.py, PICK_PX, verticesOfEdges(s.index, edges));
    return id === null ? [] : [{ owner: s.index.model.owner, kind: "vertex", id }];
  }

  const hoverFrame = useRef(0);
  const onPointerMove = (e: React.PointerEvent) => {
    if (e.buttons) return;
    const { clientX, clientY } = e;
    cancelAnimationFrame(hoverFrame.current);
    hoverFrame.current = requestAnimationFrame(() => {
      if (useTopoSelection.getState().cycle) return;
      useTopoSelection.getState().setHover(candidatesAt(clientX, clientY)[0] ?? null);
    });
  };

  const down = useRef<{ x: number; y: number } | null>(null);
  const onPointerDown = (e: React.PointerEvent) => {
    down.current = { x: e.clientX, y: e.clientY };
  };
  const onPointerUp = (e: React.PointerEvent) => {
    const d = down.current;
    down.current = null;
    if (!d || e.button !== 0 || Math.hypot(e.clientX - d.x, e.clientY - d.y) > 4) return; // a drag orbits
    const sel = useTopoSelection.getState();
    const s = usePartitionStore.getState();
    if (e.altKey) {
      const list = candidatesAt(e.clientX, e.clientY);
      sel.startCycle(e.clientX, e.clientY, list);
      const r = host.current!.getBoundingClientRect();
      setChip(list.length && s.index ? { x: e.clientX - r.left, y: e.clientY - r.top, text: cycleLabel(s.index, list, 0) } : null);
      return;
    }
    if (sel.cycle) {
      const pick = sel.cycle.candidates[sel.cycle.index];
      sel.endCycle();
      setChip(null);
      if (pick) sel.select([pick], opForClick(e));
      return;
    }
    const pick = candidatesAt(e.clientX, e.clientY)[0];
    if (pick) sel.select([pick], opForClick(e));
    else if (!e.shiftKey && !e.ctrlKey && !e.metaKey) sel.clear(s.index?.model.owner);
  };
  useEffect(() => {
    // Alt+wheel steps the pick-through candidates and must not zoom: the controls listen on the
    // canvas, so the wheel is taken here, in the capture phase, before they see it.
    const el = host.current;
    if (!el) return;
    const stop = (e: WheelEvent) => {
      const sel = useTopoSelection.getState();
      const s = usePartitionStore.getState();
      if (!e.altKey || !sel.cycle || !s.index) return;
      e.stopImmediatePropagation();
      e.preventDefault();
      sel.stepCycle(e.deltaY > 0 ? 1 : -1);
      const c = useTopoSelection.getState().cycle!;
      setChip((old) => (old ? { ...old, text: cycleLabel(s.index!, c.candidates, c.index) } : old));
    };
    el.addEventListener("wheel", stop, { capture: true, passive: false });
    const esc = (e: KeyboardEvent) => {
      if (e.key === "Escape" && useTopoSelection.getState().cycle) {
        useTopoSelection.getState().endCycle();
        setChip(null);
      }
    };
    window.addEventListener("keydown", esc);
    return () => {
      el.removeEventListener("wheel", stop, { capture: true });
      window.removeEventListener("keydown", esc);
    };
  }, []);

  // --- id labels --------------------------------------------------------------------------------

  function drawLabels(panes: { pane: Pane; x: number; w: number; h: number }[]) {
    const box = labelsRef.current;
    const c = ctx.current;
    const s = usePartitionStore.getState();
    if (!box || !c) return;
    box.replaceChildren();
    if (!s.index || !s.labels) return;
    const part = panes.find((p) => p.pane.id === "partition") ?? panes[0];
    if (!part) return;
    const items: { text: string; p: Vec3; kind: TopoRef["kind"] }[] = [];
    const posOf = (r: Pick<TopoRef, "kind" | "id">): Vec3 | null => {
      const id = Number(r.id);
      if (r.kind === "solid") return s.index!.cell(id)?.point ?? null;
      if (r.kind === "face") return s.index!.face(id)?.point ?? null;
      if (r.kind === "edge") return s.index!.edge(id)?.mid ?? null;
      return s.index!.model.vertices.find((v) => v.id === id)?.p ?? null;
    };
    for (const r of useTopoSelection.getState().items) {
      if (r.owner !== s.index.model.owner) continue;
      const p = posOf(r);
      if (p) items.push({ text: entityId(r), p, kind: r.kind });
    }
    if (s.labelsAll) {
      const shown = new Set(s.index.model.cells.filter((x) => !s.view.hidden.has(x.id) && !s.view.ghost.has(x.id)).map((x) => x.id));
      const edges = s.index.model.edges.filter((e) => e.faces.some((f) => (s.index!.face(f)?.cells ?? []).some((cid) => shown.has(cid))));
      for (const e of edges) if (e.mid) items.push({ text: entityId({ kind: "edge", id: e.id }), p: e.mid, kind: "edge" });
      for (const v of verticesOfEdges(s.index, edges.map((e) => e.id))) {
        const p = posOf({ kind: "vertex", id: v });
        if (p) items.push({ text: entityId({ kind: "vertex", id: v }), p, kind: "vertex" });
      }
    }
    c.camera.aspect = part.w / part.h;
    c.camera.updateProjectionMatrix();
    for (const it of items.slice(0, MAX_LABELS)) {
      const v = new THREE.Vector3(...it.p).project(c.camera);
      if (v.z > 1 || v.z < -1 || Math.abs(v.x) > 1 || Math.abs(v.y) > 1) continue; // off this pane
      const d = document.createElement("div");
      d.textContent = it.text;
      d.className = `absolute px-1 rounded text-[10px] leading-4 pointer-events-none whitespace-nowrap ${it.kind === "solid" ? "bg-cyan-700/90" : it.kind === "face" ? "bg-indigo-700/90" : it.kind === "edge" ? "bg-gray-900/80" : "bg-amber-700/90"} text-white`;
      d.style.left = `${part.x + ((v.x + 1) / 2) * part.w}px`;
      d.style.top = `${((1 - v.y) / 2) * part.h}px`;
      d.style.transform = "translate(-50%, -50%)";
      box.appendChild(d);
    }
  }

  const shownPanes = PANE_ORDER.filter((p) => panesOn[p]);
  const meshGlb = usePartitionStore((s) => s.meshGlb);
  return (
    <div
      ref={host}
      className="relative w-full h-full min-h-0 overflow-hidden select-none"
      onPointerMove={onPointerMove}
      onPointerDown={onPointerDown}
      onPointerUp={onPointerUp}
      onPointerLeave={() => useTopoSelection.getState().setHover(null)}
      data-testid="partition-viewport"
    >
      <div ref={labelsRef} className="absolute inset-0 pointer-events-none" />
      <div className="absolute inset-x-0 top-0 flex pointer-events-none">
        {shownPanes.map((p) => (
          <div key={p} className="flex-1 px-2 py-1 text-[11px] text-gray-300 border-r border-gray-700/70 last:border-r-0">
            {PANE_LABELS[p]}
            {p === "mesh" && !meshGlb ? <span className="ml-2 text-amber-300">not meshed — cell outlines only</span> : null}
          </div>
        ))}
      </div>
      {chip ? (
        <div className="absolute z-10 px-2 py-1 rounded bg-gray-900/95 border border-cyan-500 text-xs text-white pointer-events-none" style={{ left: chip.x + 12, top: chip.y + 12 }} data-testid="pick-through-chip">
          {chip.text} <span className="text-gray-400">Alt+wheel · click</span>
        </div>
      ) : null}
      {!index ? <div className="absolute inset-0 flex items-center justify-center text-sm text-gray-400">Open a partition to see its cells.</div> : null}
    </div>
  );
}
