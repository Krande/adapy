// Contacts and crevices between the input bodies of a partition run. Pure.
//
// Contacts are the convex-contact clash check's (`adacpp_clash`, the wasm worker in
// `utils/clashContacts`): pairs of bodies touching or overlapping. The same call, asked with a
// security margin of `maxGap`, also returns the pairs that are near but apart -- those are the
// candidates the crevice check looks at, face by face, here.
//
// A crevice is one of:
//   "gap"   -- two faces of different bodies, near-parallel (opposing normals within
//              `parallelTolDeg`), overlapping in projection, with a mean gap 0 < g <= maxGap
//              over the overlap;
//   "acute" -- two faces of different bodies that touch along a line and open from it at an angle
//              under `maxAngleDeg`, with no joint (a filled crevice / weld) recorded there.
//              Each stretch of the line on both faces is one of its own.
// Each comes with its body pair, gap, opening angle, area (gap) or length (acute) and location.
//
// The Python mirror is `ada.clash.crevices` (same definition, same defaults); the shared cases are
// `__tests__/topo/fixtures/crevice_cases.json`.

export type Vec3 = [number, number, number];

/** A body as a triangle soup: 9 numbers per triangle. */
export interface BodySoup {
  readonly name: string;
  readonly positions: ArrayLike<number>;
}

export interface CreviceOptions {
  /** Largest gap that is still a crevice (model units). */
  readonly maxGap: number;
  /** Largest opening angle of touching faces that is still a crevice (degrees). */
  readonly maxAngleDeg: number;
  /** Opposing faces within this of parallel are "near-parallel" (degrees). */
  readonly parallelTolDeg: number;
  /** Distances under this are touching (model units). */
  readonly touchTol: number;
  /** Overlaps smaller than this are dropped (model units squared). */
  readonly minArea: number;
}

export const CREVICE_DEFAULT_MAX_GAP_MM = 3;
export const CREVICE_DEFAULT_MAX_ANGLE_DEG = 30;

/** Options in model units, the user's values given in mm; `mmPerUnit` is 1000 for a model in metres. */
export function creviceOptions(mmPerUnit: number, user: { maxGapMm?: number; maxAngleDeg?: number } = {}): CreviceOptions {
  const u = mmPerUnit > 0 ? mmPerUnit : 1000;
  return {
    maxGap: (user.maxGapMm ?? CREVICE_DEFAULT_MAX_GAP_MM) / u,
    maxAngleDeg: user.maxAngleDeg ?? CREVICE_DEFAULT_MAX_ANGLE_DEG,
    parallelTolDeg: 2,
    touchTol: 0.01 / u,
    minArea: (0.1 / u) ** 2,
  };
}

/** mm per model unit from a report's `frame.units` ("m" when not said). */
export function mmPerUnit(units: unknown): number {
  return units === "mm" ? 1 : units === "cm" ? 10 : 1000;
}

export type CreviceKind = "gap" | "acute";

export interface CreviceItem {
  readonly id: string;
  readonly kind: CreviceKind;
  readonly bodies: readonly [string, string];
  /** The gap (model units): the faces' distance for "gap", 0 for "acute". */
  readonly gap: number;
  /** The opening angle (degrees): ~0 for "gap". */
  readonly angleDeg: number;
  /** Overlap area ("gap"), else null. */
  readonly area: number | null;
  /** Touching length ("acute"), else null. */
  readonly length: number | null;
  readonly location: Vec3;
  /** What to draw: the overlap as triangles at mid-gap ("gap"), the touching segment ("acute"). */
  readonly triangles: readonly number[];
  readonly segment: readonly number[];
}

export interface ContactItem {
  readonly id: string;
  /** "overlap": interpenetrating; "touch": within the touching tolerance. */
  readonly kind: "overlap" | "touch";
  readonly bodies: readonly [string, string];
  /** Signed distance: negative is overlap. */
  readonly distance: number;
  readonly area: number;
  readonly location: Vec3;
  /** Contact patch outlines as segments (x,y,z pairs), when the engine gave patches. */
  readonly segment: readonly number[];
}

/** A recorded joint (a filled crevice / weld): an acute crevice near one is not reported. */
export interface Joint {
  readonly bodies: readonly string[];
  readonly locator: Vec3;
}

// ── vector helpers ─────────────────────────────────────────────────────────────────────────────

const dot = (a: ArrayLike<number>, b: ArrayLike<number>) => a[0] * b[0] + a[1] * b[1] + a[2] * b[2];
const cross = (a: ArrayLike<number>, b: ArrayLike<number>): Vec3 => [a[1] * b[2] - a[2] * b[1], a[2] * b[0] - a[0] * b[2], a[0] * b[1] - a[1] * b[0]];
const sub = (a: ArrayLike<number>, b: ArrayLike<number>): Vec3 => [a[0] - b[0], a[1] - b[1], a[2] - b[2]];
const norm = (a: ArrayLike<number>) => Math.hypot(a[0], a[1], a[2]);
const unit = (a: Vec3): Vec3 => {
  const l = norm(a);
  return l > 0 ? [a[0] / l, a[1] / l, a[2] / l] : [0, 0, 0];
};
const DEG = Math.PI / 180;

// ── planar faces ───────────────────────────────────────────────────────────────────────────────

export interface PlanarFace {
  readonly n: Vec3;
  readonly d: number;
  /** Its triangles, 9 numbers each. */
  readonly tris: number[];
  area: number;
}

/** A soup's triangles grouped by plane (normal within 1 degree, offset within `tol`). */
export function planarFaces(positions: ArrayLike<number>, tol: number): PlanarFace[] {
  const faces: PlanarFace[] = [];
  const cosTol = Math.cos(1 * DEG);
  for (let i = 0; i + 8 < positions.length; i += 9) {
    const a: Vec3 = [positions[i], positions[i + 1], positions[i + 2]];
    const b: Vec3 = [positions[i + 3], positions[i + 4], positions[i + 5]];
    const c: Vec3 = [positions[i + 6], positions[i + 7], positions[i + 8]];
    const cr = cross(sub(b, a), sub(c, a));
    const area2 = norm(cr);
    if (area2 <= 1e-18) continue;
    const n: Vec3 = [cr[0] / area2, cr[1] / area2, cr[2] / area2];
    const d = dot(n, a);
    let f = faces.find((x) => dot(x.n, n) > cosTol && Math.abs(x.d - d) <= tol);
    if (!f) faces.push((f = { n, d, tris: [], area: 0 }));
    f.tris.push(...a, ...b, ...c);
    f.area += area2 / 2;
  }
  return faces;
}

/** Two unit vectors spanning the plane normal to `n`. */
function basis(n: Vec3): [Vec3, Vec3] {
  const t: Vec3 = Math.abs(n[0]) < 0.9 ? [1, 0, 0] : [0, 1, 0];
  const u = unit(cross(n, t));
  return [u, cross(n, u)];
}

type P2 = [number, number];

/** Sutherland-Hodgman: polygon `subject` clipped by convex polygon `clip` (both CCW). */
function clipPoly(subject: P2[], clip: P2[]): P2[] {
  let out = subject;
  for (let i = 0; i < clip.length && out.length; i++) {
    const a = clip[i];
    const b = clip[(i + 1) % clip.length];
    const side = (p: P2) => (b[0] - a[0]) * (p[1] - a[1]) - (b[1] - a[1]) * (p[0] - a[0]);
    const input = out;
    out = [];
    for (let k = 0; k < input.length; k++) {
      const p = input[k];
      const q = input[(k + 1) % input.length];
      const sp = side(p);
      const sq = side(q);
      if (sp >= 0) out.push(p);
      if (sp >= 0 !== sq >= 0) {
        const t = sp / (sp - sq);
        out.push([p[0] + (q[0] - p[0]) * t, p[1] + (q[1] - p[1]) * t]);
      }
    }
  }
  return out;
}

const polyArea = (p: P2[]) => {
  let s = 0;
  for (let i = 0; i < p.length; i++) s += p[i][0] * p[(i + 1) % p.length][1] - p[(i + 1) % p.length][0] * p[i][1];
  return s / 2;
};

function project(tris: number[], o: Vec3, u: Vec3, v: Vec3): P2[][] {
  const out: P2[][] = [];
  for (let i = 0; i + 8 < tris.length; i += 9) {
    const t: P2[] = [0, 3, 6].map((k) => {
      const p = sub([tris[i + k], tris[i + k + 1], tris[i + k + 2]], o);
      return [dot(p, u), dot(p, v)] as P2;
    });
    out.push(polyArea(t) < 0 ? [t[0], t[2], t[1]] : t);
  }
  return out;
}

// ── crevices between two faces ────────────────────────────────────────────────────────────────

interface GapHit {
  gap: number;
  area: number;
  location: Vec3;
  triangles: number[];
}

/** The gap crevice between face `fa` and the opposing face `fb`, or null.
 *
 *  Both faces are seen along the direction halfway between their normals, and the gap is the distance of
 *  their planes at the middle of the overlap -- its mean over the overlap. So neither face comes first: the
 *  answer is the same with the two exchanged. */
export function gapBetween(fa: PlanarFace, fb: PlanarFace, opts: CreviceOptions): GapHit | null {
  if (dot(fa.n, fb.n) > -Math.cos(opts.parallelTolDeg * DEG)) return null;
  const n = unit(sub(fa.n, fb.n));
  // The planes' distance along n where p is seen: linear in p, the same anywhere along n.
  const c = dot(fa.n, n);
  const slope = [0, 1, 2].map((k) => (fa.n[k] + fb.n[k]) / c) as Vec3;
  const offset = (fa.d + fb.d) / c;
  for (const f of [fa, fb]) {
    // The overlap is within both faces, so its gap is between what each one's corners see.
    const [lo, hi] = reach(f, [0, 0, 0], slope);
    if (hi - offset <= opts.touchTol || lo - offset > opts.maxGap) return null;
  }
  const [u, v] = basis(n);
  const pa = project(fa.tris, [0, 0, 0], u, v);
  const pb = project(fb.tris, [0, 0, 0], u, v);
  let area = 0;
  let cx = 0;
  let cy = 0;
  const pieces: P2[][] = [];
  for (const ta of pa)
    for (const tb of pb) {
      const poly = clipPoly(tb, ta);
      if (poly.length < 3) continue;
      const a = polyArea(poly);
      if (a <= 0) continue;
      area += a;
      for (let k = 1; k + 1 < poly.length; k++) {
        const piece = [poly[0], poly[k], poly[k + 1]];
        const w = polyArea(piece);
        cx += (w * (piece[0][0] + piece[1][0] + piece[2][0])) / 3;
        cy += (w * (piece[0][1] + piece[1][1] + piece[2][1])) / 3;
        pieces.push(piece);
      }
    }
  if (area < opts.minArea || area <= 0) return null;
  const seen = (p: P2) => [0, 1, 2].map((k) => u[k] * p[0] + v[k] * p[1]) as Vec3;
  const gapAt = (q: Vec3) => dot(slope, q) - offset;
  // Halfway between the planes: on the first one, and half its gap on.
  const lift = (p: P2) => {
    const q = seen(p);
    const t = (fa.d - dot(fa.n, q)) / c + gapAt(q) / 2;
    return [q[0] + n[0] * t, q[1] + n[1] * t, q[2] + n[2] * t];
  };
  const middle: P2 = [cx / area, cy / area];
  const gap = gapAt(seen(middle));
  if (!(gap > opts.touchTol && gap <= opts.maxGap)) return null;
  return { gap, area, location: lift(middle) as Vec3, triangles: pieces.flatMap((piece) => piece.flatMap(lift)) };
}

/** Where the line p0 + t w runs inside triangle `tri` (in the triangle's plane), or null. */
function lineInTriangle(tri: number[], k: number, n: Vec3, p0: Vec3, w: Vec3, tol: number): [number, number] | null {
  const v = [0, 3, 6].map((j) => [tri[k + j], tri[k + j + 1], tri[k + j + 2]] as Vec3);
  let lo = -Infinity;
  let hi = Infinity;
  for (let i = 0; i < 3; i++) {
    const a = v[i];
    const b = v[(i + 1) % 3];
    const c = v[(i + 2) % 3];
    let m = unit(cross(n, sub(b, a)));
    if (dot(m, sub(c, a)) < 0) m = [-m[0], -m[1], -m[2]];
    // dot(m, p0 + t w - a) >= -tol
    const s = dot(m, sub(p0, a)) + tol;
    const r = dot(m, w);
    if (Math.abs(r) < 1e-12) {
      if (s < 0) return null;
      continue;
    }
    const t = -s / r;
    if (r > 0) lo = Math.max(lo, t);
    else hi = Math.min(hi, t);
  }
  return lo <= hi ? [lo, hi] : null;
}

/** The stretches of line (p0, w) inside face `f`, in order. Its triangles' stretches are one where they
 *  meet; a face is every triangle in a plane, so it may be in several pieces, and the line leave it between
 *  them. */
function lineInFace(f: PlanarFace, p0: Vec3, w: Vec3, tol: number): [number, number][] {
  const found: [number, number][] = [];
  for (let k = 0; k + 8 < f.tris.length; k += 9) {
    const r = lineInTriangle(f.tris, k, f.n, p0, w, tol);
    if (r) found.push(r);
  }
  found.sort((a, b) => a[0] - b[0]);
  const out: [number, number][] = [];
  for (const r of found) {
    const last = out[out.length - 1];
    if (last && r[0] <= last[1]) last[1] = Math.max(last[1], r[1]);
    else out.push(r);
  }
  return out;
}

/** How far face `f` reaches from the line (through p0) in direction e: [min, max] over its vertices. */
function reach(f: PlanarFace, p0: Vec3, e: Vec3): [number, number] {
  let lo = Infinity;
  let hi = -Infinity;
  for (let i = 0; i < f.tris.length; i += 3) {
    const s = dot(e, sub([f.tris[i], f.tris[i + 1], f.tris[i + 2]], p0));
    lo = Math.min(lo, s);
    hi = Math.max(hi, s);
  }
  return [lo, hi];
}

interface AcuteHit {
  angleDeg: number;
  length: number;
  location: Vec3;
  segment: number[];
}

/** The acute crevices where faces `fa` and `fb` touch along a line: one for each stretch of it on both. */
export function acuteStretches(fa: PlanarFace, fb: PlanarFace, opts: CreviceOptions): AcuteHit[] {
  const c = dot(fa.n, fb.n);
  const denom = 1 - c * c;
  if (denom < 1e-9) return [];
  const w = unit(cross(fa.n, fb.n));
  const p0: Vec3 = [0, 1, 2].map((k) => ((fa.d - fb.d * c) * fa.n[k] + (fb.d - fa.d * c) * fb.n[k]) / denom) as Vec3;
  const ia = lineInFace(fa, p0, w, opts.touchTol);
  const ib = ia.length ? lineInFace(fb, p0, w, opts.touchTol) : [];
  const common = ia.flatMap((a) => ib.map((b) => [Math.max(a[0], b[0]), Math.min(a[1], b[1])])).filter(([lo, hi]) => hi - lo > opts.touchTol);
  if (!common.length) return [];
  // Each face's direction away from the line, on the outer side of the other face.
  const side = (f: PlanarFace, other: PlanarFace): { e: Vec3; oneSided: boolean } | null => {
    let e = unit(cross(w, f.n));
    if (dot(other.n, e) < 0) e = [-e[0], -e[1], -e[2]];
    const [mn, mx] = reach(f, p0, e);
    if (mx <= opts.touchTol) return null;
    return { e, oneSided: mn >= -opts.touchTol };
  };
  const sa = side(fa, fb);
  const sb = side(fb, fa);
  // Both faces running through the line is an intersection, not a crevice.
  if (!sa || !sb || (!sa.oneSided && !sb.oneSided)) return [];
  const angleDeg = Math.acos(Math.max(-1, Math.min(1, dot(sa.e, sb.e)))) / DEG;
  if (!(angleDeg > opts.parallelTolDeg && angleDeg < opts.maxAngleDeg)) return [];
  const at = (t: number) => [0, 1, 2].map((k) => p0[k] + w[k] * t);
  return common.map(([lo, hi]) => ({ angleDeg, length: hi - lo, location: at((lo + hi) / 2) as Vec3, segment: [...at(lo), ...at(hi)] }));
}

/** The longest of the `acuteStretches` of `fa` and `fb`, or null. */
export function acuteBetween(fa: PlanarFace, fb: PlanarFace, opts: CreviceOptions): AcuteHit | null {
  return acuteStretches(fa, fb, opts).reduce<AcuteHit | null>((best, a) => (best && best.length >= a.length ? best : a), null);
}

// ── bodies ─────────────────────────────────────────────────────────────────────────────────────

type Box = [number, number, number, number, number, number];

function boxOf(p: ArrayLike<number>): Box {
  const b: Box = [Infinity, Infinity, Infinity, -Infinity, -Infinity, -Infinity];
  for (let i = 0; i + 2 < p.length; i += 3)
    for (let k = 0; k < 3; k++) {
      b[k] = Math.min(b[k], p[i + k]);
      b[k + 3] = Math.max(b[k + 3], p[i + k]);
    }
  return b;
}

const boxesNear = (a: Box, b: Box, m: number) => [0, 1, 2].every((k) => a[k] <= b[k + 3] + m && b[k] <= a[k + 3] + m);

/** Body pairs whose boxes are within `margin` (the broad phase when the wasm module is not there). */
export function nearPairs(bodies: readonly BodySoup[], margin: number): [number, number][] {
  const boxes = bodies.map((b) => boxOf(b.positions));
  const out: [number, number][] = [];
  for (let i = 0; i < bodies.length; i++) for (let j = i + 1; j < bodies.length; j++) if (boxesNear(boxes[i], boxes[j], margin)) out.push([i, j]);
  return out;
}

const pairKey = (a: string, b: string) => (a < b ? `${a}\u0000${b}` : `${b}\u0000${a}`);

/** The crevices between `bodies`, looking at `pairs` (by default: every pair whose boxes are
 *  within `maxGap`). An acute crevice within reach of a `joints` entry of the same pair is left out. */
export function findCrevices(bodies: readonly BodySoup[], opts: CreviceOptions, pairs?: readonly (readonly [number, number])[], joints: readonly Joint[] = []): CreviceItem[] {
  const faces = new Map<number, PlanarFace[]>();
  const facesOf = (i: number) => faces.get(i) ?? faces.set(i, planarFaces(bodies[i].positions, opts.touchTol)).get(i)!;
  const jointsBy = new Map<string, Vec3[]>();
  for (const j of joints) if (j.bodies.length >= 2) (jointsBy.get(pairKey(j.bodies[0], j.bodies[1])) ?? jointsBy.set(pairKey(j.bodies[0], j.bodies[1]), []).get(pairKey(j.bodies[0], j.bodies[1]))!).push(j.locator);
  const out: CreviceItem[] = [];
  for (const [i0, j0] of pairs ?? nearPairs(bodies, opts.maxGap + opts.touchTol)) {
    const [i, j] = i0 < j0 ? [i0, j0] : [j0, i0];
    if (i === j) continue;
    const names: [string, string] = [bodies[i].name, bodies[j].name];
    const fi = facesOf(i);
    const fj = facesOf(j);
    if (fi.length * fj.length > 250_000) continue;
    const near = jointsBy.get(pairKey(...names)) ?? [];
    for (const fa of fi)
      for (const fb of fj) {
        const g = gapBetween(fa, fb, opts);
        if (g) {
          out.push({ id: `crevice-${out.length + 1}`, kind: "gap", bodies: names, gap: g.gap, angleDeg: 0, area: g.area, length: null, location: g.location, triangles: g.triangles, segment: [] });
          continue;
        }
        for (const a of acuteStretches(fa, fb, opts)) {
          const r = Math.max(a.length / 2, opts.maxGap * 10);
          if (near.some((p) => norm(sub(p, a.location)) <= r)) continue;
          out.push({ id: `crevice-${out.length + 1}`, kind: "acute", bodies: names, gap: 0, angleDeg: a.angleDeg, area: null, length: a.length, location: a.location, triangles: [], segment: a.segment });
        }
      }
  }
  return out;
}

/** Face-to-face contacts (opposing faces within the touching tolerance, overlapping): what the
 *  contacts list falls back to when the wasm module is not in this viewer. */
export function findFaceContacts(bodies: readonly BodySoup[], opts: CreviceOptions, pairs?: readonly (readonly [number, number])[]): ContactItem[] {
  const touch: CreviceOptions = { ...opts, maxGap: opts.touchTol, touchTol: -opts.touchTol };
  const out: ContactItem[] = [];
  for (const [i0, j0] of pairs ?? nearPairs(bodies, opts.touchTol)) {
    const [i, j] = i0 < j0 ? [i0, j0] : [j0, i0];
    let area = 0;
    let loc: Vec3 | null = null;
    for (const fa of planarFaces(bodies[i].positions, opts.touchTol))
      for (const fb of planarFaces(bodies[j].positions, opts.touchTol)) {
        const g = gapBetween(fa, fb, touch);
        if (!g) continue;
        if (!loc || g.area > area) loc = g.location;
        area += g.area;
      }
    if (loc) out.push({ id: `contact-${out.length + 1}`, kind: "touch", bodies: [bodies[i].name, bodies[j].name], distance: 0, area, location: loc, segment: [] });
  }
  return out;
}

// ── the wasm module's columns ─────────────────────────────────────────────────────────────────

/** What `findConvexContacts` returns (the columns used here). */
export interface ConvexColumns {
  readonly pairs: ArrayLike<number>;
  readonly near1: ArrayLike<number>;
  readonly near2: ArrayLike<number>;
  readonly penetrationDepth: ArrayLike<number>;
  readonly contactArea: ArrayLike<number>;
  readonly patchOffsets?: ArrayLike<number>;
  readonly patchPointOffsets?: ArrayLike<number>;
  readonly patchPoints1?: ArrayLike<number>;
}

/** The engine's rows as contacts (distance <= `touchTol`: touching or overlapping) and the pairs
 *  within the margin that are apart (the crevice candidates). */
export function splitConvexColumns(raw: ConvexColumns, names: readonly string[], touchTol: number): { contacts: ContactItem[]; nearPairs: [number, number][] } {
  const contacts: ContactItem[] = [];
  const near: [number, number][] = [];
  const seen = new Set<string>();
  const n = raw.penetrationDepth.length;
  for (let q = 0; q < n; q++) {
    const i = raw.pairs[2 * q];
    const j = raw.pairs[2 * q + 1];
    const k = `${Math.min(i, j)}:${Math.max(i, j)}`;
    if (!seen.has(k)) {
      seen.add(k);
      near.push([Math.min(i, j), Math.max(i, j)]);
    }
    const dist = raw.penetrationDepth[q];
    if (dist > touchTol) continue;
    const segment: number[] = [];
    if (raw.patchOffsets && raw.patchPointOffsets && raw.patchPoints1) {
      for (let p = raw.patchOffsets[q]; p < raw.patchOffsets[q + 1]; p++) {
        const a = raw.patchPointOffsets[p];
        const b = raw.patchPointOffsets[p + 1];
        for (let v = a; v < b; v++) {
          const w = v + 1 < b ? v + 1 : a;
          for (const x of [v, w]) segment.push(raw.patchPoints1[3 * x], raw.patchPoints1[3 * x + 1], raw.patchPoints1[3 * x + 2]);
        }
      }
    }
    const location = [0, 1, 2].map((c) => (raw.near1[3 * q + c] + raw.near2[3 * q + c]) / 2) as Vec3;
    contacts.push({ id: `contact-${contacts.length + 1}`, kind: dist < -touchTol ? "overlap" : "touch", bodies: [names[i], names[j]], distance: dist, area: raw.contactArea[q], location, segment });
  }
  return { contacts, nearPairs: near };
}

/** Bodies as the mesh soup `findConvexContacts` takes (each body's triangles unindexed). */
export function soupOf(bodies: readonly BodySoup[]): { vertices: Float64Array; vertexOffsets: Uint32Array; triangles: Uint32Array; triangleOffsets: Uint32Array } {
  const nv = bodies.reduce((s, b) => s + Math.floor(b.positions.length / 9) * 3, 0);
  const vertices = new Float64Array(nv * 3);
  const triangles = new Uint32Array(nv);
  const vertexOffsets = new Uint32Array(bodies.length + 1);
  const triangleOffsets = new Uint32Array(bodies.length + 1);
  let v = 0;
  bodies.forEach((b, k) => {
    const m = Math.floor(b.positions.length / 9) * 3;
    for (let i = 0; i < m * 3; i++) vertices[v * 3 + i] = b.positions[i];
    for (let i = 0; i < m; i++) triangles[v + i] = i;
    v += m;
    vertexOffsets[k + 1] = v;
    triangleOffsets[k + 1] = v / 3;
  });
  return { vertices, vertexOffsets, triangles, triangleOffsets };
}
