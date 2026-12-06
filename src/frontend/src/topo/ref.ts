// P1 -- topology references and locators, shared by every topology consumer (the FEM > Partition
// mode first; Topology Output's face picking and the cell builder through adapters).
//
// A `TopoRef` names one entity for the life of a loaded model: which model owns it, what kind it
// is and its id there (`ada.topo@1` ids, a STEP face id, a builder cell id...). Ids are session
// handles. What is PERSISTED (a journal feature, a saved group, a seed) names its target by a
// `TopoLocator` instead -- a point (and for a face optionally a normal) -- resolved again on the
// next build, the way Abaqus's `findAt` replays a journal:
//
//   cell:   a point inside it;      face: a point on it (+ normal);
//   edge:   its midpoint;           vertex: its position.
//
// A locator that matches more than one entity is AMBIGUOUS and fails loudly with the candidates;
// it never takes the nearest. The algorithm matches the reference `ada.cadit.topo_glb.locate`
// (Python) and the adacpp `locate()` still to come.
//
// No three.js, no stores: node-testable.

export type TopoKind = "solid" | "face" | "edge" | "vertex";

/** The pick filter's granularities, in Tab order. `solid` is a partition's cell. */
export const TOPO_KINDS: readonly TopoKind[] = ["solid", "face", "edge", "vertex"];

export type Vec3 = readonly [number, number, number];

/** One topological entity of a loaded model. */
export interface TopoRef {
  /** The model or builder that owns the entity (a partition document key, a source key...). */
  readonly owner: string;
  readonly kind: TopoKind;
  /** The entity's id in its owner's current build. */
  readonly id: number | string;
  /** A sub-index where one id has several pieces (a face range's sequence number). */
  readonly seq?: number;
}

/** A persisted reference: where the entity is, not what it was numbered. */
export interface TopoLocator {
  readonly kind: TopoKind;
  readonly point: Vec3;
  /** A face's normal (either sign matches: an internal face has two). */
  readonly normal?: Vec3;
}

/** A stable string key for sets and maps. */
export function refKey(r: Pick<TopoRef, "owner" | "kind" | "id">): string {
  return `${r.owner}|${r.kind}|${r.id}`;
}

export function sameRef(a: TopoRef | null | undefined, b: TopoRef | null | undefined): boolean {
  return !!a && !!b && a.owner === b.owner && a.kind === b.kind && a.id === b.id;
}

/** A short label: `cell 12`, `face 214`, `edge 311`, `vertex 5`. */
export function refLabel(r: Pick<TopoRef, "kind" | "id">): string {
  return `${r.kind === "solid" ? "cell" : r.kind} ${r.id}`;
}

/** Tab cycles the pick filter (Shift+Tab backwards), as the cell builder's selection mode does. */
export function nextKind(kind: TopoKind, backwards = false): TopoKind {
  const i = TOPO_KINDS.indexOf(kind);
  const n = TOPO_KINDS.length;
  return TOPO_KINDS[(i + (backwards ? n - 1 : 1)) % n];
}

// --- locating ----------------------------------------------------------------------------------

export type LocateResult =
  | { readonly status: "ok"; readonly id: number; readonly candidates: readonly number[] }
  | { readonly status: "ambiguous"; readonly id: null; readonly candidates: readonly number[] }
  | { readonly status: "none"; readonly id: null; readonly candidates: readonly number[] };

/** What a locator is matched against: the geometry of one build, by entity kind. */
export interface LocatorIndex {
  /** Cells as closed triangle soups (9 floats per triangle), by cell id. */
  cellSoups(): Iterable<readonly [number, ArrayLike<number>]>;
  /** Faces as triangle soups, with their planar normal (null when curved). */
  faceSoups(): Iterable<readonly [number, ArrayLike<number>, Vec3 | null]>;
  /** Edges as polylines (3 floats per point). */
  edgePolylines(): Iterable<readonly [number, ArrayLike<number>]>;
  vertices(): Iterable<readonly [number, Vec3]>;
}

/** Resolve `loc` within `tol`: one id, or the candidates when there are none or several. */
export function locate(index: LocatorIndex, loc: TopoLocator, tol: number): LocateResult {
  const p = loc.point;
  const hits: number[] = [];
  switch (loc.kind) {
    case "solid":
      for (const [id, soup] of index.cellSoups()) if (pointInSoup(soup, p)) hits.push(id);
      break;
    case "face": {
      const n = loc.normal ? unit(loc.normal) : null;
      for (const [id, soup, fn] of index.faceSoups()) {
        if (distToSoup(soup, p) > tol) continue;
        if (n && fn && Math.abs(dot(unit(fn), n)) < 0.999) continue;
        hits.push(id);
      }
      break;
    }
    case "edge":
      for (const [id, poly] of index.edgePolylines()) if (poly.length >= 6 && distToPolyline(poly, p) <= tol) hits.push(id);
      break;
    case "vertex":
      for (const [id, v] of index.vertices()) if (Math.hypot(v[0] - p[0], v[1] - p[1], v[2] - p[2]) <= tol) hits.push(id);
      break;
  }
  if (hits.length === 1) return { status: "ok", id: hits[0], candidates: hits };
  return hits.length ? { status: "ambiguous", id: null, candidates: hits } : { status: "none", id: null, candidates: hits };
}

/** An error a replay raises for a locator that does not resolve to exactly one entity. */
export class LocatorError extends Error {
  constructor(
    readonly locator: TopoLocator,
    readonly result: Exclude<LocateResult, { status: "ok" }>,
  ) {
    super(
      result.status === "ambiguous"
        ? `${locator.kind} locator at ${fmt(locator.point)} is ambiguous: ${result.candidates.length} candidates (${result.candidates.slice(0, 8).join(", ")}${result.candidates.length > 8 ? ", ..." : ""})`
        : `${locator.kind} locator at ${fmt(locator.point)} matches nothing`,
    );
    this.name = "LocatorError";
  }
}

/** `locate`, throwing a `LocatorError` unless exactly one entity matches. */
export function locateOne(index: LocatorIndex, loc: TopoLocator, tol: number): number {
  const r = locate(index, loc, tol);
  if (r.status !== "ok") throw new LocatorError(loc, r);
  return r.id;
}

const fmt = (p: Vec3) => `(${p.map((v) => +v.toPrecision(5)).join(", ")})`;

// --- geometry helpers (exported for the adapters and tests) ------------------------------------

export function dot(a: Vec3, b: Vec3): number {
  return a[0] * b[0] + a[1] * b[1] + a[2] * b[2];
}

export function unit(a: Vec3): Vec3 {
  const n = Math.hypot(a[0], a[1], a[2]);
  return n > 0 ? [a[0] / n, a[1] / n, a[2] / n] : a;
}

/** Ray parity along a skewed direction (misses the edges of axis-aligned meshes). */
export function pointInSoup(soup: ArrayLike<number>, p: Vec3): boolean {
  const d = unit([0.5773, 0.5774, 0.5785]);
  let crossings = 0;
  for (let i = 0; i + 8 < soup.length; i += 9) {
    const e1 = [soup[i + 3] - soup[i], soup[i + 4] - soup[i + 1], soup[i + 5] - soup[i + 2]];
    const e2 = [soup[i + 6] - soup[i], soup[i + 7] - soup[i + 1], soup[i + 8] - soup[i + 2]];
    const h = [d[1] * e2[2] - d[2] * e2[1], d[2] * e2[0] - d[0] * e2[2], d[0] * e2[1] - d[1] * e2[0]];
    const a = e1[0] * h[0] + e1[1] * h[1] + e1[2] * h[2];
    if (Math.abs(a) < 1e-14) continue;
    const f = 1 / a;
    const s = [p[0] - soup[i], p[1] - soup[i + 1], p[2] - soup[i + 2]];
    const u = f * (s[0] * h[0] + s[1] * h[1] + s[2] * h[2]);
    if (u < 0 || u > 1) continue;
    const q = [s[1] * e1[2] - s[2] * e1[1], s[2] * e1[0] - s[0] * e1[2], s[0] * e1[1] - s[1] * e1[0]];
    const v = f * (d[0] * q[0] + d[1] * q[1] + d[2] * q[2]);
    if (v < 0 || u + v > 1) continue;
    const t = f * (e2[0] * q[0] + e2[1] * q[1] + e2[2] * q[2]);
    if (t > 1e-12) crossings++;
  }
  return crossings % 2 === 1;
}

/** Distance from `p` to the nearest triangle of a soup. */
export function distToSoup(soup: ArrayLike<number>, p: Vec3): number {
  let best = Infinity;
  for (let i = 0; i + 8 < soup.length; i += 9) {
    best = Math.min(best, distToTriangle(soup, i, p));
    if (best === 0) break;
  }
  return best;
}

function distToTriangle(s: ArrayLike<number>, i: number, p: Vec3): number {
  const a: Vec3 = [s[i], s[i + 1], s[i + 2]];
  const b: Vec3 = [s[i + 3], s[i + 4], s[i + 5]];
  const c: Vec3 = [s[i + 6], s[i + 7], s[i + 8]];
  const ab = sub(b, a);
  const ac = sub(c, a);
  const n = cross(ab, ac);
  const nn = Math.hypot(n[0], n[1], n[2]);
  if (nn > 0) {
    const nu: Vec3 = [n[0] / nn, n[1] / nn, n[2] / nn];
    const dist = dot(sub(p, a), nu);
    const proj: Vec3 = [p[0] - dist * nu[0], p[1] - dist * nu[1], p[2] - dist * nu[2]];
    const ap = sub(proj, a);
    const d00 = dot(ab, ab);
    const d01 = dot(ab, ac);
    const d11 = dot(ac, ac);
    const d20 = dot(ap, ab);
    const d21 = dot(ap, ac);
    const den = d00 * d11 - d01 * d01;
    if (den !== 0) {
      const v = (d11 * d20 - d01 * d21) / den;
      const w = (d00 * d21 - d01 * d20) / den;
      if (v >= -1e-9 && w >= -1e-9 && v + w <= 1 + 1e-9) return Math.abs(dist);
    }
  }
  return Math.min(segDist(a, b, p), segDist(b, c, p), segDist(c, a, p));
}

/** Distance from `p` to a polyline (3 floats per point). */
export function distToPolyline(poly: ArrayLike<number>, p: Vec3): number {
  let best = Infinity;
  for (let i = 0; i + 5 < poly.length; i += 3) {
    best = Math.min(best, segDist([poly[i], poly[i + 1], poly[i + 2]], [poly[i + 3], poly[i + 4], poly[i + 5]], p));
  }
  return best;
}

function segDist(a: Vec3, b: Vec3, p: Vec3): number {
  const ab = sub(b, a);
  const den = dot(ab, ab);
  const t = den > 0 ? Math.max(0, Math.min(1, dot(sub(p, a), ab) / den)) : 0;
  return Math.hypot(a[0] + ab[0] * t - p[0], a[1] + ab[1] * t - p[1], a[2] + ab[2] * t - p[2]);
}

export function sub(a: Vec3, b: Vec3): Vec3 {
  return [a[0] - b[0], a[1] - b[1], a[2] - b[2]];
}

export function cross(a: Vec3, b: Vec3): Vec3 {
  return [a[1] * b[2] - a[2] * b[1], a[2] * b[0] - a[0] * b[2], a[0] * b[1] - a[1] * b[0]];
}
