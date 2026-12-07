// P3 -- turning what is under the cursor into topology refs, renderer-agnostic.
//
// A renderer reports its ray hits as (cell, triangle, distance) -- the three.js view with its
// Raycaster (all hits, morph-aware, clipped geometry left out), the WebGPU view later from its
// picker -- and these functions resolve them through the topology:
//
//  * `pickCandidates`: EVERY entity under the cursor, nearest first, deduplicated by id. Both
//    sides of an internal face are one candidate. This is pick-through: Alt+click shows the list,
//    Alt+wheel steps it, a click commits the highlighted one ("3 of 7: face 214 (cells 12 | 40)").
//  * edges and vertices are picked on screen: the nearest one within `px` pixels of the cursor,
//    over the entities a projection says are in front (`screenNearestEdge` / `...Vertex`).
//
// No three.js: node-testable.

import { rolledUpAxis } from "@/utils/camera/roll";
import type { TopoIndex } from "./model";
import { refLabel, type TopoKind, type TopoRef, type Vec3 } from "./ref";

export interface RayHit {
  readonly cell: number;
  /** The triangle's index within the cell's soup. */
  readonly tri: number;
  readonly distance: number;
  readonly point?: Vec3;
}

/**
 * Every triangle of the shown cells a ray crosses (in the model's own coordinates), nearest first:
 * the CPU ray the Studio viewport's single-hit picking cannot give -- what pick-through lists.
 * `keep` filters hit points (e.g. by the section planes).
 */
export function rayHits(index: TopoIndex, origin: Vec3, dir: Vec3, cells?: ReadonlySet<number>, keep?: (p: Vec3) => boolean): RayHit[] {
  const out: RayHit[] = [];
  const [ox, oy, oz] = origin;
  const [dx, dy, dz] = dir;
  for (const c of index.model.cells) {
    if (cells && !cells.has(c.id)) continue;
    const s = c.positions;
    for (let t = 0, i = 0; i + 8 < s.length; t++, i += 9) {
      const e1x = s[i + 3] - s[i], e1y = s[i + 4] - s[i + 1], e1z = s[i + 5] - s[i + 2];
      const e2x = s[i + 6] - s[i], e2y = s[i + 7] - s[i + 1], e2z = s[i + 8] - s[i + 2];
      const hx = dy * e2z - dz * e2y, hy = dz * e2x - dx * e2z, hz = dx * e2y - dy * e2x;
      const a = e1x * hx + e1y * hy + e1z * hz;
      if (Math.abs(a) < 1e-18) continue;
      const f = 1 / a;
      const sx = ox - s[i], sy = oy - s[i + 1], sz = oz - s[i + 2];
      const u = f * (sx * hx + sy * hy + sz * hz);
      if (u < 0 || u > 1) continue;
      const qx = sy * e1z - sz * e1y, qy = sz * e1x - sx * e1z, qz = sx * e1y - sy * e1x;
      const v = f * (dx * qx + dy * qy + dz * qz);
      if (v < 0 || u + v > 1) continue;
      const dist = f * (e2x * qx + e2y * qy + e2z * qz);
      if (dist <= 0) continue;
      const p: Vec3 = [ox + dx * dist, oy + dy * dist, oz + dz * dist];
      if (keep && !keep(p)) continue;
      out.push({ cell: c.id, tri: t, distance: dist, point: p });
    }
  }
  return out.sort((x, y) => x.distance - y.distance);
}

/** The ray through a pixel of a perspective view (`x`, `y` CSS px from the top-left of a view
 *  `width` x `height`), in world space. */
export function pixelRay(
  pose: { eye: Vec3; target: Vec3; up: Vec3; roll?: number; fovDeg: number },
  x: number,
  y: number,
  width: number,
  height: number,
): { origin: Vec3; dir: Vec3 } {
  const norm = (v: Vec3): Vec3 => {
    const n = Math.hypot(v[0], v[1], v[2]) || 1;
    return [v[0] / n, v[1] / n, v[2] / n];
  };
  const cr = (a: Vec3, b: Vec3): Vec3 => [a[1] * b[2] - a[2] * b[1], a[2] * b[0] - a[0] * b[2], a[0] * b[1] - a[1] * b[0]];
  const fwd = norm([pose.target[0] - pose.eye[0], pose.target[1] - pose.eye[1], pose.target[2] - pose.eye[2]]);
  // The camera's own up: the world's up turned by the view's roll.
  const right = norm(cr(fwd, rolledUpAxis(pose.eye, pose.target, pose.up, pose.roll ?? 0) as Vec3));
  const up = cr(right, fwd);
  const t = Math.tan((pose.fovDeg * Math.PI) / 360);
  const nx = ((x / width) * 2 - 1) * t * (width / height);
  const ny = (1 - (y / height) * 2) * t;
  return { origin: pose.eye, dir: norm([fwd[0] + right[0] * nx + up[0] * ny, fwd[1] + right[1] * nx + up[1] * ny, fwd[2] + right[2] * nx + up[2] * ny]) };
}

/** The refs under the cursor for `filter`, nearest first, each once. */
export function pickCandidates(index: TopoIndex, hits: readonly RayHit[], filter: TopoKind): TopoRef[] {
  const owner = index.model.owner;
  const sorted = [...hits].sort((a, b) => a.distance - b.distance);
  const seen = new Set<string>();
  const out: TopoRef[] = [];
  for (const h of sorted) {
    // Edges and vertices are picked on screen (`screenNearestEdge` / `screenNearestVertex`).
    if (filter === "edge" || filter === "vertex") return [];
    let ref: TopoRef;
    if (filter === "solid") ref = { owner, kind: "solid", id: h.cell };
    else {
      const face = index.faceAtTriangle(h.cell, h.tri);
      if (face === null) continue;
      ref = { owner, kind: "face", id: face };
    }
    const k = `${ref.kind}|${ref.id}`;
    if (seen.has(k)) continue;
    seen.add(k);
    out.push(ref);
  }
  return out;
}

/** The chip shown while cycling: `2 of 5: face 214 (cells 12 | 40)`. */
export function cycleLabel(index: TopoIndex, candidates: readonly TopoRef[], at: number): string {
  const r = candidates[at];
  if (!r) return "";
  let detail = "";
  if (r.kind === "face") {
    const f = index.face(Number(r.id));
    if (f) detail = f.cells.length > 1 ? ` (cells ${f.cells.join(" | ")})` : ` (cell ${f.cells[0]}, boundary)`;
  }
  return `${at + 1} of ${candidates.length}: ${refLabel(r)}${detail}`;
}

/** A point projected to the screen, px, and whether it is in front of the camera. */
export type Project = (p: Vec3) => { x: number; y: number; visible: boolean };

/** The edge whose polyline passes nearest the cursor on screen, within `px`, among `edges`. */
export function screenNearestEdge(index: TopoIndex, project: Project, x: number, y: number, px: number, edges?: Iterable<number>): number | null {
  let best: number | null = null;
  let bestD = px;
  const ids = edges ? [...edges] : index.model.edges.map((e) => e.id);
  for (const id of ids) {
    const e = index.edge(id);
    if (!e || e.polyline.length < 6) continue;
    let prev = project([e.polyline[0], e.polyline[1], e.polyline[2]]);
    for (let i = 3; i + 2 < e.polyline.length; i += 3) {
      const cur = project([e.polyline[i], e.polyline[i + 1], e.polyline[i + 2]]);
      if (prev.visible && cur.visible) {
        const d = segDist2d(prev.x, prev.y, cur.x, cur.y, x, y);
        if (d < bestD) {
          bestD = d;
          best = id;
        }
      }
      prev = cur;
    }
  }
  return best;
}

/** The vertex nearest the cursor on screen, within `px`, among `vertices`. */
export function screenNearestVertex(index: TopoIndex, project: Project, x: number, y: number, px: number, vertices?: Iterable<number>): number | null {
  let best: number | null = null;
  let bestD = px;
  const allowed = vertices ? new Set(vertices) : null;
  for (const v of index.model.vertices) {
    if (allowed && !allowed.has(v.id)) continue;
    const s = project(v.p);
    if (!s.visible) continue;
    const d = Math.hypot(s.x - x, s.y - y);
    if (d < bestD) {
      bestD = d;
      best = v.id;
    }
  }
  return best;
}

function segDist2d(ax: number, ay: number, bx: number, by: number, px: number, py: number): number {
  const dx = bx - ax;
  const dy = by - ay;
  const den = dx * dx + dy * dy;
  const t = den > 0 ? Math.max(0, Math.min(1, ((px - ax) * dx + (py - ay) * dy) / den)) : 0;
  return Math.hypot(ax + dx * t - px, ay + dy * t - py);
}

/** The vertices of `edges` (for picking vertices only where edges are visible). */
export function verticesOfEdges(index: TopoIndex, edges: Iterable<number>): number[] {
  const out = new Set<number>();
  for (const id of edges) for (const v of index.edge(id)?.verts ?? []) out.add(v);
  return [...out];
}
