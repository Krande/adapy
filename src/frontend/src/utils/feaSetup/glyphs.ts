// 3D glyph & selection overlay builder for FEA Setup mode.
//
// Produces plain triangle and line-segment buffers (model coordinates, linear RGB) ready for
// `ViewportApi`'s `OverlayHandle` -- identical on WebGPU (`NativeScene`) and Three.js:
//   - Boundary conditions: crimson 3D support cones/octahedra at restrained nodes (+ small ring
//     bars when rotational DOFs UR1..UR3 are fixed)
//   - Nodal forces & moments: green 3D arrows (shaft + cone) and cyan moment double-arrows
//   - Surface pressure / traction: distributed arrows over resolved faces + tinted face shading
//   - Gravity: amber downward acceleration vector arrow cluster at model corner
//   - Couplings / MPCs: blue master diamond (#00b0ff) + magenta spider-web spokes (#d500f9) to
//     resolved slave nodes (matching `conceptGlyphs.ts`)
//   - Active selection & hover highlights (nodes as bright markers, element faces as shaded quads,
//     elements as highlighted skins, B-rep entities as tinted faces/edges/vertices).
//
// Pure TypeScript: no DOM, no three.js.

import type { TopoIndex } from "@/topo/model";
import type { TopoRef, Vec3 } from "@/topo/ref";
import { elementSurfaceTriangles, elementWireframeEdges } from "@/utils/partition/meshPane";
import { linearHex } from "@/utils/scene/sceneColor";
import { resolveCouplingMaster, resolveFeaTarget, type IndexedSkinFace, type MeshSurfaceIndex, type ResolveContext } from "./resolveTargets";
import type { FeaSetupDoc, MeshFaceRef } from "./types";

type Rgb = readonly [number, number, number];

const C_BC = linearHex(0xff3b30); // red
const C_BC_ROT = linearHex(0xff9500); // amber rotational cue
const C_LOAD = linearHex(0x2ecc71); // green
const C_PRESSURE = linearHex(0x34d399); // emerald
const C_MOMENT = linearHex(0x22d3ee); // cyan
const C_GRAVITY = linearHex(0xf59e0b); // amber
const C_MASTER = linearHex(0x00b0ff); // blue
const C_SLAVE = linearHex(0xd500f9); // magenta
const C_SELECTED_ITEM = linearHex(0xfff176); // yellow for highlighted BC/load/coupling
const C_SEL_PICK = linearHex(0x38bdf8); // sky blue for active pick selection
const C_HOVER = linearHex(0xfef08a); // pale yellow for hover

export interface FeaOverlayGeometry {
  readonly triPositions: Float32Array;
  readonly triColors: Float32Array;
  readonly linePositions: Float32Array;
  readonly lineColors: Float32Array;
}

class GeomBuilder {
  private tp: number[] = [];
  private tc: number[] = [];
  private lp: number[] = [];
  private lc: number[] = [];

  tri(a: Vec3, b: Vec3, c: Vec3, col: Rgb): void {
    this.tp.push(a[0], a[1], a[2], b[0], b[1], b[2], c[0], c[1], c[2]);
    this.tc.push(col[0], col[1], col[2], col[0], col[1], col[2], col[0], col[1], col[2]);
  }

  line(a: Vec3, b: Vec3, col: Rgb): void {
    this.lp.push(a[0], a[1], a[2], b[0], b[1], b[2]);
    // OverlayLines.colors expects one linear RGB triplet per segment.
    this.lc.push(col[0], col[1], col[2]);
  }

  /** Octahedron diamond centred at `c` with radius `r`. */
  diamond(c: Vec3, r: number, col: Rgb): void {
    const px: Vec3 = [c[0] + r, c[1], c[2]];
    const nx: Vec3 = [c[0] - r, c[1], c[2]];
    const py: Vec3 = [c[0], c[1] + r, c[2]];
    const ny: Vec3 = [c[0], c[1] - r, c[2]];
    const pz: Vec3 = [c[0], c[1], c[2] + r];
    const nz: Vec3 = [c[0], c[1], c[2] - r];
    this.tri(px, py, pz, col);
    this.tri(py, nx, pz, col);
    this.tri(nx, ny, pz, col);
    this.tri(ny, px, pz, col);
    this.tri(py, px, nz, col);
    this.tri(nx, py, nz, col);
    this.tri(ny, nx, nz, col);
    this.tri(px, ny, nz, col);
  }

  /** 5-sided cone with tip at `tip`, base centred at `base` (length along `base -> tip`), radius `r`. */
  cone(base: Vec3, tip: Vec3, r: number, col: Rgb): void {
    const dx = tip[0] - base[0], dy = tip[1] - base[1], dz = tip[2] - base[2];
    const len = Math.hypot(dx, dy, dz);
    if (len < 1e-12) return;
    const ax: Vec3 = [dx / len, dy / len, dz / len];
    const ref: Vec3 = Math.abs(ax[2]) < 0.9 ? [0, 0, 1] : [1, 0, 0];
    // u = normalize(cross(ref, ax))
    let ux = ref[1] * ax[2] - ref[2] * ax[1];
    let uy = ref[2] * ax[0] - ref[0] * ax[2];
    let uz = ref[0] * ax[1] - ref[1] * ax[0];
    const ul = Math.hypot(ux, uy, uz) || 1;
    ux /= ul;
    uy /= ul;
    uz /= ul;
    const vx = ax[1] * uz - ax[2] * uy;
    const vy = ax[2] * ux - ax[0] * uz;
    const vz = ax[0] * uy - ax[1] * ux;
    const ring: Vec3[] = [];
    const N = 6;
    for (let i = 0; i < N; i++) {
      const a = (i / N) * Math.PI * 2;
      const ca = Math.cos(a) * r;
      const sa = Math.sin(a) * r;
      ring.push([base[0] + ux * ca + vx * sa, base[1] + uy * ca + vy * sa, base[2] + uz * ca + vz * sa]);
    }
    for (let i = 0; i < N; i++) {
      const p0 = ring[i];
      const p1 = ring[(i + 1) % N];
      this.tri(tip, p0, p1, col);
      this.tri(base, p1, p0, col);
    }
  }

  /** 3D arrow from `tail` to `tip` (line shaft + conical head). */
  arrow(tail: Vec3, tip: Vec3, headLen: number, headRad: number, col: Rgb): void {
    const dx = tip[0] - tail[0], dy = tip[1] - tail[1], dz = tip[2] - tail[2];
    const len = Math.hypot(dx, dy, dz);
    if (len < 1e-12) return;
    const hl = Math.min(headLen, len * 0.45);
    const t = (len - hl) / len;
    const base: Vec3 = [tail[0] + dx * t, tail[1] + dy * t, tail[2] + dz * t];
    this.line(tail, base, col);
    this.cone(base, tip, headRad, col);
  }

  /** Shade a skin element face slightly offset along its outward normal to prevent z-fighting. */
  skinFace(nodes: Float64Array, face: IndexedSkinFace, col: Rgb, lift: number): void {
    const c = face.corners;
    const pts: Vec3[] = c.map((nid) => {
      const o = nid * 3;
      return [nodes[o] + face.normal[0] * lift, nodes[o + 1] + face.normal[1] * lift, nodes[o + 2] + face.normal[2] * lift];
    });
    for (let k = 1; k + 1 < pts.length; k++) this.tri(pts[0], pts[k], pts[k + 1], col);
    for (let k = 0; k < pts.length; k++) this.line(pts[k], pts[(k + 1) % pts.length], col);
  }

  finish(): FeaOverlayGeometry {
    return {
      triPositions: Float32Array.from(this.tp),
      triColors: Float32Array.from(this.tc),
      linePositions: Float32Array.from(this.lp),
      lineColors: Float32Array.from(this.lc),
    };
  }
}

/** Downsample indices evenly so dense meshes stay responsive while covering the whole region. */
function sampleStride(n: number, maxCount: number): number {
  return n <= maxCount ? 1 : Math.ceil(n / maxCount);
}

export interface FeaGlyphInputs {
  readonly doc: FeaSetupDoc;
  readonly ctx: ResolveContext;
  readonly showBcs: boolean;
  readonly showLoads: boolean;
  readonly showCouplings: boolean;
  readonly selectedItemId: string | null;
  /** Currently picked entities (awaiting assignment). */
  readonly pickedNodes: readonly number[];
  readonly pickedElements: readonly number[];
  readonly pickedFaces: readonly MeshFaceRef[];
  readonly pickedGeoRefs: readonly TopoRef[];
  readonly geoTopoForPicks: TopoIndex | null;
  readonly hoveredNode?: number | null;
  readonly hoveredElement?: number | null;
  readonly hoveredFace?: MeshFaceRef | null;
}

export interface FeaHoverGlyphInputs {
  readonly mesh: MeshSurfaceIndex | null;
  readonly fallbackBounds?: readonly [number, number, number, number, number, number];
  readonly hoveredNode: number | null;
  readonly hoveredElement: number | null;
  readonly hoveredFace: MeshFaceRef | null;
}

/** Lightweight hover-only highlight geometry for a dedicated `"fea-setup-hover"` overlay layer. */
export function buildFeaSetupHoverGlyphs(inp: FeaHoverGlyphInputs): FeaOverlayGeometry {
  const b = new GeomBuilder();
  const mesh = inp.mesh;
  if (!mesh || (inp.hoveredNode === null && inp.hoveredFace === null && inp.hoveredElement === null)) {
    return b.finish();
  }
  const bounds = mesh.bounds ?? inp.fallbackBounds ?? [0, 0, 0, 1, 1, 1];
  const diag = Math.max(Math.hypot(bounds[3] - bounds[0], bounds[4] - bounds[1], bounds[5] - bounds[2]), 0.1);
  const rNode = Math.max(Math.min(diag * 0.0085, mesh.charSize * 0.32), diag * 0.003);
  const lift = diag * 0.0005;
  const nodes = mesh.vol.nodes;
  if (inp.hoveredNode !== null && inp.hoveredNode >= 0 && inp.hoveredNode < mesh.nodeCount) {
    const o = inp.hoveredNode * 3;
    b.diamond([nodes[o], nodes[o + 1], nodes[o + 2]], rNode * 1.65, C_HOVER);
  }
  if (inp.hoveredFace) {
    const idx = mesh.faceLookup.get(`${inp.hoveredFace.element}:${inp.hoveredFace.localFace}`);
    if (idx !== undefined) b.skinFace(nodes, mesh.skinFaces[idx], C_HOVER, lift * 2);
  }
  if (inp.hoveredElement !== null) {
    const edges = elementWireframeEdges(mesh.vol, inp.hoveredElement);
    for (let k = 0; k + 5 < edges.length; k += 6) {
      b.line([edges[k], edges[k + 1], edges[k + 2]], [edges[k + 3], edges[k + 4], edges[k + 5]], C_HOVER);
    }
  }
  return b.finish();
}

export function buildFeaSetupGlyphs(inp: FeaGlyphInputs): FeaOverlayGeometry {
  const b = new GeomBuilder();
  const mesh = inp.ctx.mesh;
  const bounds = mesh?.bounds ?? inp.ctx.partitionTopo?.bounds ?? [0, 0, 0, 1, 1, 1];
  const diag = Math.max(Math.hypot(bounds[3] - bounds[0], bounds[4] - bounds[1], bounds[5] - bounds[2]), 0.1);
  const rNode = Math.max(Math.min(diag * 0.0085, (mesh?.charSize ?? 0.04) * 0.32), diag * 0.003);
  const arrowLen = diag * 0.085;
  const headLen = arrowLen * 0.28;
  const headRad = arrowLen * 0.11;
  const lift = diag * 0.0005;

  // --- 1. Boundary conditions ---------------------------------------------------------------------
  if (inp.showBcs) {
    for (const bc of inp.doc.bcs) {
      if (!bc.enabled) continue;
      const sel = bc.id === inp.selectedItemId;
      const col = sel ? C_SELECTED_ITEM : C_BC;
      const res = resolveFeaTarget(bc.target, inp.ctx);
      const hasRot = bc.dofs[3] || bc.dofs[4] || bc.dofs[5];
      const pts = res.nodePositions.length ? res.nodePositions : res.centroid ? [res.centroid] : [];
      const stride = sampleStride(pts.length, 240);
      for (let i = 0; i < pts.length; i += stride) {
        const p = pts[i];
        const sz = rNode * (sel ? 1.55 : 1.2);
        // Classic FEA support pyramid pointing into the node from below (-Z).
        b.cone([p[0], p[1], p[2] - sz * 2.1], p, sz * 1.15, col);
        if (hasRot) {
          const rr = sz * 1.35;
          b.line([p[0] - rr, p[1], p[2]], [p[0] + rr, p[1], p[2]], sel ? C_SELECTED_ITEM : C_BC_ROT);
          b.line([p[0], p[1] - rr, p[2]], [p[0], p[1] + rr, p[2]], sel ? C_SELECTED_ITEM : C_BC_ROT);
        }
      }
      if (mesh && sel && res.faces.length) {
        for (const sf of res.faces) b.skinFace(mesh.vol.nodes, sf, C_SELECTED_ITEM, lift);
      }
    }
  }

  // --- 2. Loads (active load case) ----------------------------------------------------------------
  if (inp.showLoads) {
    for (const load of inp.doc.loads) {
      if (!load.enabled || load.loadCaseId !== inp.doc.activeLoadCaseId) continue;
      const sel = load.id === inp.selectedItemId;

      if (load.kind === "gravity") {
        const gMag = Math.hypot(load.accel[0], load.accel[1], load.accel[2]);
        if (gMag < 1e-12) continue;
        const dir: Vec3 = [load.accel[0] / gMag, load.accel[1] / gMag, load.accel[2] / gMag];
        const col = sel ? C_SELECTED_ITEM : C_GRAVITY;
        const corner: Vec3 = [bounds[3] + diag * 0.04, bounds[4] + diag * 0.04, (bounds[2] + bounds[5]) * 0.5];
        const tip: Vec3 = [corner[0] + dir[0] * arrowLen * 1.4, corner[1] + dir[1] * arrowLen * 1.4, corner[2] + dir[2] * arrowLen * 1.4];
        b.arrow(corner, tip, headLen * 1.3, headRad * 1.3, col);
        continue;
      }

      const res = resolveFeaTarget(load.target, inp.ctx);

      if (load.kind === "nodal-force") {
        const col = sel ? C_SELECTED_ITEM : C_LOAD;
        const fMag = Math.hypot(load.force[0], load.force[1], load.force[2]);
        const mMag = Math.hypot(load.moment[0], load.moment[1], load.moment[2]);
        const pts = res.nodePositions.length ? res.nodePositions : res.centroid ? [res.centroid] : [];
        const stride = sampleStride(pts.length, 160);
        for (let i = 0; i < pts.length; i += stride) {
          const p = pts[i];
          if (fMag > 1e-12) {
            const dx = (load.force[0] / fMag) * arrowLen;
            const dy = (load.force[1] / fMag) * arrowLen;
            const dz = (load.force[2] / fMag) * arrowLen;
            // Arrow tail offset behind node so tip points directly at the loaded node.
            b.arrow([p[0] - dx, p[1] - dy, p[2] - dz], p, headLen, headRad, col);
          }
          if (mMag > 1e-12) {
            const mx = (load.moment[0] / mMag) * arrowLen * 0.85;
            const my = (load.moment[1] / mMag) * arrowLen * 0.85;
            const mz = (load.moment[2] / mMag) * arrowLen * 0.85;
            const mCol = sel ? C_SELECTED_ITEM : C_MOMENT;
            const tip1: Vec3 = [p[0] + mx, p[1] + my, p[2] + mz];
            const tip2: Vec3 = [p[0] + mx * 0.72, p[1] + my * 0.72, p[2] + mz * 0.72];
            b.arrow(p, tip1, headLen * 0.85, headRad * 0.85, mCol);
            b.cone([p[0] + mx * 0.45, p[1] + my * 0.45, p[2] + mz * 0.45], tip2, headRad * 0.85, mCol);
          }
        }
      } else if (load.kind === "surface-pressure") {
        const col = sel ? C_SELECTED_ITEM : C_PRESSURE;
        const sign = load.pressure >= 0 ? -1 : 1; // positive pressure pushes inward against outward normal
        if (mesh && res.faces.length) {
          const stride = sampleStride(res.faces.length, 140);
          for (let i = 0; i < res.faces.length; i++) {
            const sf = res.faces[i];
            if (sel) b.skinFace(mesh.vol.nodes, sf, C_SELECTED_ITEM, lift);
            if (i % stride !== 0) continue;
            const n = sf.normal;
            const c = sf.centroid;
            const dx = n[0] * sign * arrowLen * 0.75;
            const dy = n[1] * sign * arrowLen * 0.75;
            const dz = n[2] * sign * arrowLen * 0.75;
            if (sign < 0) b.arrow([c[0] - dx, c[1] - dy, c[2] - dz], c, headLen * 0.85, headRad * 0.85, col);
            else b.arrow(c, [c[0] + dx, c[1] + dy, c[2] + dz], headLen * 0.85, headRad * 0.85, col);
          }
        } else if (res.centroid && res.normal) {
          const c = res.centroid;
          const n = res.normal;
          b.arrow([c[0] + n[0] * arrowLen, c[1] + n[1] * arrowLen, c[2] + n[2] * arrowLen], c, headLen, headRad, col);
        }
      } else if (load.kind === "surface-traction") {
        const col = sel ? C_SELECTED_ITEM : C_LOAD;
        const mag = Math.hypot(load.traction[0], load.traction[1], load.traction[2]);
        if (mag > 1e-12) {
          const dx = (load.traction[0] / mag) * arrowLen * 0.8;
          const dy = (load.traction[1] / mag) * arrowLen * 0.8;
          const dz = (load.traction[2] / mag) * arrowLen * 0.8;
          if (mesh && res.faces.length) {
            const stride = sampleStride(res.faces.length, 140);
            for (let i = 0; i < res.faces.length; i++) {
              const sf = res.faces[i];
              if (sel) b.skinFace(mesh.vol.nodes, sf, C_SELECTED_ITEM, lift);
              if (i % stride !== 0) continue;
              const c = sf.centroid;
              b.arrow([c[0] - dx, c[1] - dy, c[2] - dz], c, headLen * 0.85, headRad * 0.85, col);
            }
          } else if (res.centroid) {
            const c = res.centroid;
            b.arrow([c[0] - dx, c[1] - dy, c[2] - dz], c, headLen, headRad, col);
          }
        }
      }
    }
  }

  // --- 3. Couplings / MPCs ------------------------------------------------------------------------
  if (inp.showCouplings) {
    for (const cpl of inp.doc.couplings) {
      if (!cpl.enabled) continue;
      const sel = cpl.id === inp.selectedItemId;
      const master = resolveCouplingMaster(cpl.master, inp.ctx);
      const slave = resolveFeaTarget(cpl.slave, inp.ctx);
      const mCol = sel ? C_SELECTED_ITEM : C_MASTER;
      const sCol = sel ? C_SELECTED_ITEM : C_SLAVE;
      b.diamond(master.position, rNode * (sel ? 2.2 : 1.7), mCol);
      const pts = slave.nodePositions.length ? slave.nodePositions : slave.centroid ? [slave.centroid] : [];
      const stride = sampleStride(pts.length, 160);
      for (let i = 0; i < pts.length; i += stride) {
        const p = pts[i];
        b.line(master.position, p, sCol);
        b.diamond(p, rNode * 0.7, sCol);
      }
    }
  }

  // --- 4. Active picks & hover highlight ----------------------------------------------------------
  if (mesh) {
    const nodes = mesh.vol.nodes;
    const strideN = sampleStride(inp.pickedNodes.length, 400);
    for (let i = 0; i < inp.pickedNodes.length; i += strideN) {
      const nid = inp.pickedNodes[i];
      if (nid < 0 || nid >= mesh.nodeCount) continue;
      const o = nid * 3;
      b.diamond([nodes[o], nodes[o + 1], nodes[o + 2]], rNode * 1.45, C_SEL_PICK);
    }

    if (inp.pickedFaces.length) {
      for (const ref of inp.pickedFaces) {
        const idx = mesh.faceLookup.get(`${ref.element}:${ref.localFace}`);
        if (idx === undefined) continue;
        b.skinFace(nodes, mesh.skinFaces[idx], C_SEL_PICK, lift * 1.5);
      }
    }

    if (inp.pickedElements.length) {
      const maxDraw = Math.min(inp.pickedElements.length, 120);
      for (let i = 0; i < maxDraw; i++) {
        const eid = inp.pickedElements[i];
        const tris = elementSurfaceTriangles(mesh.vol, eid);
        for (let k = 0; k + 8 < tris.length; k += 9) {
          b.tri([tris[k], tris[k + 1], tris[k + 2]], [tris[k + 3], tris[k + 4], tris[k + 5]], [tris[k + 6], tris[k + 7], tris[k + 8]], C_SEL_PICK);
        }
        const edges = elementWireframeEdges(mesh.vol, eid);
        for (let k = 0; k + 5 < edges.length; k += 6) {
          b.line([edges[k], edges[k + 1], edges[k + 2]], [edges[k + 3], edges[k + 4], edges[k + 5]], C_SELECTED_ITEM);
        }
      }
    }

    if (inp.hoveredNode != null && inp.hoveredNode >= 0 && inp.hoveredNode < mesh.nodeCount) {
      const o = inp.hoveredNode * 3;
      b.diamond([nodes[o], nodes[o + 1], nodes[o + 2]], rNode * 1.65, C_HOVER);
    }
    if (inp.hoveredFace) {
      const idx = mesh.faceLookup.get(`${inp.hoveredFace.element}:${inp.hoveredFace.localFace}`);
      if (idx !== undefined) b.skinFace(nodes, mesh.skinFaces[idx], C_HOVER, lift * 2);
    }
    if (inp.hoveredElement != null) {
      const edges = elementWireframeEdges(mesh.vol, inp.hoveredElement);
      for (let k = 0; k + 5 < edges.length; k += 6) {
        b.line([edges[k], edges[k + 1], edges[k + 2]], [edges[k + 3], edges[k + 4], edges[k + 5]], C_HOVER);
      }
    }
  }

  // B-rep picks on partition/adjusted layers.
  if (inp.geoTopoForPicks && inp.pickedGeoRefs.length) {
    const topo = inp.geoTopoForPicks;
    for (const ref of inp.pickedGeoRefs) {
      const id = Number(ref.id);
      if (!Number.isFinite(id)) continue;
      if (ref.kind === "face") {
        const f = topo.face(id);
        const first = topo.faceRanges(id)[0];
        const cell = first ? topo.cell(first.cell) : undefined;
        if (!f || !first || !cell) continue;
        const t = cell.positions.subarray(first.range.start * 9, (first.range.start + first.range.count) * 9);
        const n = f.normal ?? f.normalAtPoint ?? [0, 0, 0];
        for (let k = 0; k + 8 < t.length; k += 9) {
          b.tri(
            [t[k] + n[0] * lift, t[k + 1] + n[1] * lift, t[k + 2] + n[2] * lift],
            [t[k + 3] + n[0] * lift, t[k + 4] + n[1] * lift, t[k + 5] + n[2] * lift],
            [t[k + 6] + n[0] * lift, t[k + 7] + n[1] * lift, t[k + 8] + n[2] * lift],
            C_SEL_PICK,
          );
        }
      } else if (ref.kind === "edge") {
        const e = topo.edge(id);
        if (!e) continue;
        const p = e.polyline;
        for (let k = 0; k + 5 < p.length; k += 3) {
          b.line([p[k], p[k + 1], p[k + 2]], [p[k + 3], p[k + 4], p[k + 5]], C_SEL_PICK);
        }
      } else if (ref.kind === "vertex") {
        const v = topo.model.vertices.find((x) => x.id === id);
        if (v) b.diamond(v.p, rNode * 1.6, C_SEL_PICK);
      } else if (ref.kind === "solid") {
        const c = topo.cell(id);
        if (!c) continue;
        const edgeIds = new Set<number>();
        for (const fr of c.faceRanges) {
          for (const eid of topo.face(fr.faceId)?.edges ?? []) edgeIds.add(eid);
        }
        for (const eid of edgeIds) {
          const e = topo.edge(eid);
          if (!e) continue;
          const p = e.polyline;
          for (let k = 0; k + 5 < p.length; k += 3) {
            b.line([p[k], p[k + 1], p[k + 2]], [p[k + 3], p[k + 4], p[k + 5]], C_SEL_PICK);
          }
        }
      }
    }
  }

  return b.finish();
}
