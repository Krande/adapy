// P4 -- multi-entity highlight and hover for the three.js view: any number of cells, faces,
// edges and vertices at once, in a selection colour, plus a hover layer in its own colour.
// Generalises `utils/mesh_select/faceHighlight.ts` (one face) to N refs. An internal face is
// lit on BOTH sides: its face id is drawn in both cells, and every range with that id is copied.
//
// The overlay carries the same explode / shrink morph targets as the cells (`topo/explode.ts`),
// so it stays on the geometry while cells move apart. The WebGPU view gets its counterpart in v2.

import * as THREE from "three";

import { explodeTargets } from "../explode";
import type { TopoIndex } from "../model";
import type { TopoRef, Vec3 } from "../ref";

export interface HighlightStyle {
  readonly color: string;
  readonly opacity: number;
  /** Edge / vertex size, px. */
  readonly size: number;
}

export const SELECTION_STYLE: HighlightStyle = { color: "#22d3ee", opacity: 0.85, size: 3 };
export const HOVER_STYLE: HighlightStyle = { color: "#fde047", opacity: 0.55, size: 2 };

/** Build the overlay for `refs` of `index`'s owner. `centre` is the explode centre. */
export function buildHighlight(index: TopoIndex, refs: readonly TopoRef[], centre: Vec3, style: HighlightStyle): THREE.Group {
  const group = new THREE.Group();
  group.name = "topo-highlight";
  group.renderOrder = 10;
  const owner = index.model.owner;
  const mine = refs.filter((r) => r.owner === owner);
  if (!mine.length) return group;

  // Faces and solids: copied triangle ranges, with their cell's morph targets.
  const pos: number[] = [];
  const shrink: number[] = [];
  const explode: number[] = [];
  const addRange = (cellId: number, start: number, count: number) => {
    const c = index.cell(cellId);
    if (!c) return;
    const slice = c.positions.subarray(start * 9, (start + count) * 9);
    const t = explodeTargets(slice, c.centroid, centre);
    for (let i = 0; i < slice.length; i++) {
      pos.push(slice[i]);
      shrink.push(t.shrink[i]);
      explode.push(t.explode[i]);
    }
  };
  for (const r of mine) {
    if (r.kind === "solid") {
      const c = index.cell(Number(r.id));
      if (c) addRange(c.id, 0, c.positions.length / 9);
    } else if (r.kind === "face") {
      for (const { cell, range } of index.faceRanges(Number(r.id))) addRange(cell, range.start, range.count);
    }
  }
  if (pos.length) {
    const g = new THREE.BufferGeometry();
    g.setAttribute("position", new THREE.Float32BufferAttribute(pos, 3));
    g.morphAttributes.position = [new THREE.Float32BufferAttribute(shrink, 3), new THREE.Float32BufferAttribute(explode, 3)];
    g.morphTargetsRelative = true;
    const m = new THREE.Mesh(
      g,
      new THREE.MeshBasicMaterial({
        color: style.color,
        transparent: true,
        opacity: style.opacity,
        side: THREE.DoubleSide,
        depthTest: true,
        polygonOffset: true,
        polygonOffsetFactor: -2,
        polygonOffsetUnits: -2,
      }),
    );
    m.name = "topo-highlight-faces";
    m.morphTargetInfluences = [0, 0];
    m.renderOrder = 10;
    group.add(m);
  }

  // Edges: polylines as segments, moving with their first cell.
  const lp: number[] = [];
  const ls: number[] = [];
  const le: number[] = [];
  for (const r of mine) {
    if (r.kind !== "edge") continue;
    const e = index.edge(Number(r.id));
    if (!e || e.polyline.length < 6) continue;
    const cellId = Math.min(...e.faces.flatMap((f) => index.face(f)?.cells ?? []));
    const c = index.cell(cellId);
    const centroid = c?.centroid ?? centre;
    for (let i = 0; i + 5 < e.polyline.length; i += 3) {
      for (let k = 0; k < 6; k++) {
        const v = e.polyline[i + k];
        lp.push(v);
        ls.push(centroid[k % 3] - v);
        le.push(centroid[k % 3] - centre[k % 3]);
      }
    }
  }
  if (lp.length) {
    const g = new THREE.BufferGeometry();
    g.setAttribute("position", new THREE.Float32BufferAttribute(lp, 3));
    g.morphAttributes.position = [new THREE.Float32BufferAttribute(ls, 3), new THREE.Float32BufferAttribute(le, 3)];
    g.morphTargetsRelative = true;
    const lines = new THREE.LineSegments(g, new THREE.LineBasicMaterial({ color: style.color, depthTest: false, transparent: true }));
    lines.name = "topo-highlight-edges";
    lines.morphTargetInfluences = [0, 0];
    lines.renderOrder = 11;
    group.add(lines);
  }

  // Vertices: points.
  const vp: number[] = [];
  for (const r of mine) {
    if (r.kind !== "vertex") continue;
    const v = index.model.vertices.find((x) => x.id === Number(r.id));
    if (v) vp.push(v.p[0], v.p[1], v.p[2]);
  }
  if (vp.length) {
    const g = new THREE.BufferGeometry();
    g.setAttribute("position", new THREE.Float32BufferAttribute(vp, 3));
    const pts = new THREE.Points(g, new THREE.PointsMaterial({ color: style.color, size: style.size * 3, sizeAttenuation: false, depthTest: false }));
    pts.name = "topo-highlight-vertices";
    pts.renderOrder = 12;
    group.add(pts);
  }
  return group;
}

/** Follow the cells' explode / shrink. */
export function setHighlightMorph(group: THREE.Object3D, shrink: number, explode: number): void {
  group.traverse((o) => {
    const m = o as THREE.Mesh;
    if (m.morphTargetInfluences && m.morphTargetInfluences.length >= 2) {
      m.morphTargetInfluences[0] = shrink;
      m.morphTargetInfluences[1] = explode;
    }
  });
}

/** Free an overlay's GPU resources. */
export function disposeHighlight(group: THREE.Object3D): void {
  group.traverse((o) => {
    const m = o as THREE.Mesh;
    m.geometry?.dispose();
    const mat = m.material as THREE.Material | THREE.Material[] | undefined;
    if (Array.isArray(mat)) mat.forEach((x) => x.dispose());
    else mat?.dispose();
  });
  group.removeFromParent();
}
