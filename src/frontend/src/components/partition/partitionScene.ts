// The three.js content of the partition panes, built from a `TopoIndex`: one mesh per cell (with
// the explode / shrink morph targets), the B-rep edges, seed ticks and sweep arrows. Pure
// construction and update functions; `PartitionViewport.tsx` owns the renderer and the loop.

import * as THREE from "three";

import { explodeTargets } from "@/topo/explode";
import type { CellView } from "@/topo/displayGroups";
import type { TopoIndex } from "@/topo/model";
import { sourcesOf } from "@/topo/queries";
import type { Vec3 } from "@/topo/ref";
import type { EdgeSeed } from "@/topo/model";
import { displayTechnique, TECHNIQUE_COLORS } from "@/utils/partition/technique";
import { DIFF_COLORS, type CellChange } from "@/utils/partition/runDiff";
import type { CellOverride } from "@/utils/partition/journal";

export type PaneKind = "input" | "partition" | "mesh";

/** A palette for sources (plates) in the Input pane: stable per name. */
const SOURCE_PALETTE = ["#5b8def", "#e07b39", "#4fb286", "#c05ec9", "#d6b43a", "#47b5c9", "#e05a6b", "#8c8c3e", "#7a6be0", "#5fa04e"];

export function sourceColour(name: string | undefined): string {
  if (!name) return "#9aa0a6";
  let h = 0;
  for (let i = 0; i < name.length; i++) h = (h * 31 + name.charCodeAt(i)) >>> 0;
  return SOURCE_PALETTE[h % SOURCE_PALETTE.length];
}

export interface CellMeshes {
  readonly group: THREE.Group;
  /** Cell id -> its mesh. */
  readonly byCell: Map<number, THREE.Mesh>;
}

/** One mesh per cell, flat-shaded, with the shrink / explode morph targets. */
export function buildCellMeshes(index: TopoIndex, centre: Vec3, pane: PaneKind): CellMeshes {
  const group = new THREE.Group();
  group.name = `cells-${pane}`;
  const byCell = new Map<number, THREE.Mesh>();
  for (const c of index.model.cells) {
    const g = new THREE.BufferGeometry();
    g.setAttribute("position", new THREE.BufferAttribute(c.positions, 3));
    const t = explodeTargets(c.positions, c.centroid, centre);
    g.morphAttributes.position = [new THREE.BufferAttribute(t.shrink, 3), new THREE.BufferAttribute(t.explode, 3)];
    g.morphTargetsRelative = true;
    g.computeVertexNormals();
    g.computeBoundingSphere();
    const mat = new THREE.MeshStandardMaterial({
      color: "#9aa0a6",
      roughness: 0.75,
      metalness: 0.05,
      side: THREE.DoubleSide,
      flatShading: true,
      polygonOffset: true,
      polygonOffsetFactor: 1,
      polygonOffsetUnits: 1,
      wireframe: false,
    });
    const mesh = new THREE.Mesh(g, mat);
    mesh.name = `cell:${c.id}`;
    mesh.userData.cell = c.id;
    mesh.morphTargetInfluences = [0, 0];
    group.add(mesh);
    byCell.set(c.id, mesh);
  }
  return { group, byCell };
}

export interface CellStyleInput {
  readonly index: TopoIndex;
  readonly pane: PaneKind;
  readonly view: CellView;
  readonly fallback: string | undefined;
  readonly overrides: ReadonlyMap<number, CellOverride>;
  readonly colourBy: "technique" | "source" | "layers" | "sliver" | "diff";
  /** A feed run's changes against the run before it (colour "diff"). */
  readonly diff?: ReadonlyMap<number, CellChange> | null;
  readonly clipping: THREE.Plane[];
}

/** The effective technique of a cell after the journal. */
export function cellTechnique(index: TopoIndex, overrides: ReadonlyMap<number, CellOverride>, id: number): string | undefined {
  return overrides.get(id)?.technique ?? (index.cell(id)?.attrs.technique as string | undefined);
}

/** Colour, visibility and ghosting of every cell mesh. */
export function styleCells(meshes: CellMeshes, s: CellStyleInput): void {
  for (const [id, mesh] of meshes.byCell) {
    const cell = s.index.cell(id);
    const mat = mesh.material as THREE.MeshStandardMaterial;
    if (!cell || mesh.userData.body) {
      // A body of the input solids (not a cell): a colour per body, never picked.
      mat.color.set(SOURCE_PALETTE[Math.abs(id) % SOURCE_PALETTE.length]);
      mat.clippingPlanes = s.clipping;
      mesh.userData.pickable = false;
      mat.needsUpdate = true;
      continue;
    }
    let colour: string;
    if (s.pane === "input") colour = sourceColour(sourcesOf(cell.attrs)[0]);
    else if (s.colourBy === "source") colour = sourceColour(sourcesOf(cell.attrs)[0]);
    else if (s.colourBy === "diff") colour = DIFF_COLORS[s.diff?.get(id) ?? "same"];
    else if (s.colourBy === "sliver") colour = cell.attrs.sliver === true ? "#e05a6b" : "#9aa0a6";
    else if (s.colourBy === "layers") {
      const n = s.overrides.get(id)?.nLayers ?? (cell.attrs.n_layers as number | null | undefined) ?? 0;
      colour = n > 0 ? `hsl(${Math.min(n, 8) * 30}, 55%, 55%)` : "#9aa0a6";
    } else colour = TECHNIQUE_COLORS[displayTechnique(cellTechnique(s.index, s.overrides, id), s.fallback)];
    mat.color.set(colour);
    const ghost = s.view.ghost.has(id);
    mesh.visible = !s.view.hidden.has(id);
    mat.transparent = ghost;
    mat.opacity = ghost ? 0.12 : 1;
    mat.depthWrite = !ghost;
    mat.wireframe = s.pane === "mesh";
    mat.clippingPlanes = s.clipping;
    mesh.userData.pickable = mesh.visible && !ghost;
    mat.needsUpdate = true;
  }
}

export function setMorph(group: THREE.Object3D, shrink: number, explode: number): void {
  group.traverse((o) => {
    const m = o as THREE.Mesh;
    if (m.morphTargetInfluences && m.morphTargetInfluences.length >= 2) {
      m.morphTargetInfluences[0] = shrink;
      m.morphTargetInfluences[1] = explode;
    }
  });
}

/** The B-rep edges of the shown cells as line segments, each moving with its first cell. */
export function buildEdgeLines(index: TopoIndex, centre: Vec3, shownCells: ReadonlySet<number>, colour = "#1f2328"): THREE.LineSegments {
  const p: number[] = [];
  const sh: number[] = [];
  const ex: number[] = [];
  for (const e of index.model.edges) {
    const cells = e.faces.flatMap((f) => index.face(f)?.cells ?? []).filter((c) => shownCells.has(c));
    if (!cells.length || e.polyline.length < 6) continue;
    const c = index.cell(Math.min(...cells))!;
    for (let i = 0; i + 5 < e.polyline.length; i += 3) {
      for (let k = 0; k < 6; k++) {
        const v = e.polyline[i + k];
        p.push(v);
        sh.push(c.centroid[k % 3] - v);
        ex.push(c.centroid[k % 3] - centre[k % 3]);
      }
    }
  }
  const g = new THREE.BufferGeometry();
  g.setAttribute("position", new THREE.Float32BufferAttribute(p, 3));
  g.morphAttributes.position = [new THREE.Float32BufferAttribute(sh, 3), new THREE.Float32BufferAttribute(ex, 3)];
  g.morphTargetsRelative = true;
  const lines = new THREE.LineSegments(g, new THREE.LineBasicMaterial({ color: colour, transparent: true, opacity: 0.8 }));
  lines.name = "topo-edges";
  lines.morphTargetInfluences = [0, 0];
  return lines;
}

/** Seed ticks: a point at every division of every seeded edge (constrained seeds bigger). */
export function buildSeedTicks(index: TopoIndex, seeds: ReadonlyMap<number, EdgeSeed>, shownCells: ReadonlySet<number>): THREE.Group {
  const group = new THREE.Group();
  group.name = "topo-seeds";
  const free: number[] = [];
  const pinned: number[] = [];
  for (const [id, seed] of seeds) {
    const e = index.edge(id);
    if (!e || e.polyline.length < 6) continue;
    if (!e.faces.some((f) => (index.face(f)?.cells ?? []).some((c) => shownCells.has(c)))) continue;
    const out = seed.constraint === "free" ? free : pinned;
    for (const pt of pointsAlong(e.polyline, seed.n)) out.push(...pt);
  }
  const add = (pts: number[], colour: string, size: number) => {
    if (!pts.length) return;
    const g = new THREE.BufferGeometry();
    g.setAttribute("position", new THREE.Float32BufferAttribute(pts, 3));
    group.add(new THREE.Points(g, new THREE.PointsMaterial({ color: colour, size, sizeAttenuation: false })));
  };
  add(free, "#1565c0", 5);
  add(pinned, "#b71c1c", 8);
  return group;
}

/** The `n - 1` interior division points of a polyline, by length. */
export function pointsAlong(poly: Float32Array, n: number): Vec3[] {
  const segs: number[] = [];
  let total = 0;
  for (let i = 0; i + 5 < poly.length; i += 3) {
    const d = Math.hypot(poly[i + 3] - poly[i], poly[i + 4] - poly[i + 1], poly[i + 5] - poly[i + 2]);
    segs.push(d);
    total += d;
  }
  const out: Vec3[] = [];
  for (let k = 1; k < n; k++) {
    let target = (total * k) / n;
    for (let s = 0; s < segs.length; s++) {
      if (target <= segs[s] || s === segs.length - 1) {
        const t = segs[s] > 0 ? Math.min(1, target / segs[s]) : 0;
        const i = s * 3;
        out.push([poly[i] + (poly[i + 3] - poly[i]) * t, poly[i + 1] + (poly[i + 4] - poly[i + 1]) * t, poly[i + 2] + (poly[i + 5] - poly[i + 2]) * t]);
        break;
      }
      target -= segs[s];
    }
  }
  return out;
}

/** An arrow along each swept cell's sweep direction. */
export function buildSweepArrows(index: TopoIndex, overrides: ReadonlyMap<number, CellOverride>, shownCells: ReadonlySet<number>, scale: number): THREE.Group {
  const group = new THREE.Group();
  group.name = "topo-sweep-arrows";
  for (const c of index.model.cells) {
    if (!shownCells.has(c.id)) continue;
    if (cellTechnique(index, overrides, c.id) !== "sweep") continue;
    const d = c.attrs.sweep_dir as Vec3 | null | undefined;
    if (!d) continue;
    const len = Math.max(Number(c.attrs.thickness ?? 0), scale * 0.04);
    const dir = new THREE.Vector3(d[0], d[1], d[2]).normalize();
    const origin = new THREE.Vector3(c.point[0], c.point[1], c.point[2]).addScaledVector(dir, -len / 2);
    group.add(new THREE.ArrowHelper(dir, origin, len, 0x5d4037, len * 0.35, len * 0.2));
  }
  return group;
}

export function disposeObject(o: THREE.Object3D): void {
  o.traverse((x) => {
    const m = x as THREE.Mesh;
    m.geometry?.dispose();
    const mat = m.material as THREE.Material | THREE.Material[] | undefined;
    if (Array.isArray(mat)) mat.forEach((q) => q.dispose());
    else mat?.dispose();
  });
  o.removeFromParent();
}
