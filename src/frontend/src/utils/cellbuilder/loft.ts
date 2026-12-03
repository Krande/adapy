/**
 * Pure geometry for the read-only loft (swept-band) cell viewer — no three.js,
 * node-testable. Mirrors the Phase 2a backend contract
 * (ada.topology.entities.LoftStation / TopoLoftMember): a member with N
 * INCLUDED stations decomposes into N-1 inter-station bands; band i is swept
 * between the i-th and (i+1)-th included station, named `${NAME}_bay${i}`
 * (matching the compiled cell metadata member=NAME, station_lo=i, station_hi=i+1
 * so a picked band links to the same cell). A station ring is redrawn directly
 * from its params: rectangle = 4 corners (12 when CORNER_RADIUS > 0) centred at
 * (X,Y) from WIDTH/HEIGHT in the z==Z plane; circle = SEGMENTS-sampled polygon
 * of RADIUS; "intersection" has no outline of its own and is linearly
 * interpolated (vertex-by-vertex, by Z) between its bracketing included
 * explicit stations, exactly as the backend `TopoLoftMember._station_poly_loops`
 * resolves it. The resolved local points are then rotated onto the member's
 * LOFT_AXIS (identity for "Z", the authored frame) and finally placed by
 * PLACEMENT (a 4x4 row-major affine, identity when absent) — the same order
 * the backend applies (`_rotate_loop_for_axis` before `PLACEMENT`).
 */

import type { Vec3 } from "./snap";

/** The spine axis a member's stations are stacked along (TopoLoftMember.LOFT_AXIS). */
export type LoftAxis = "X" | "Y" | "Z";

/** One authored station: a section profile at a spine position. Extra keys are
 * carried through (the info panel only reads the curated subset). */
export interface LoftStation {
  TYPE: "rectangle" | "circle" | "intersection";
  /** Optional per-station label (addressing/editing only). */
  NAME?: string;
  /** Include this station in the build (default true); false skips it entirely,
   * same as it was never authored (mirrors the backend LoftStation.INCLUDE). */
  INCLUDE?: boolean;
  X: number;
  Y: number;
  Z: number;
  WIDTH?: number;
  HEIGHT?: number;
  /** Corner-rounding radius of a rectangle section (0/absent = sharp). */
  CORNER_RADIUS?: number;
  RADIUS?: number;
  SEGMENTS?: number;
  [k: string]: unknown;
}

/** One authored loft member as it appears in the procedural doc's
 * ``loft_members`` array. Re-emitted verbatim on commit (read-only slice). */
export interface LoftMemberDoc {
  NAME: string;
  STRUCTURE_NAME?: string;
  INCLUDE?: boolean;
  STATIONS: LoftStation[];
  /** Optional 4x4 row-major affine (nested list or flat 16); identity when
   * absent. Applied to every station ring point, AFTER the LOFT_AXIS rotation. */
  PLACEMENT?: number[][] | number[] | null;
  /** Spine axis the authored stations are stacked along (default "Z", the
   * stations' own Z field); "X"/"Y" rotates the whole stack to run along that
   * axis instead, before PLACEMENT (mirrors the backend TopoLoftMember.LOFT_AXIS). */
  LOFT_AXIS?: LoftAxis;
  THICKNESS?: number;
  SURFACE_ONLY?: boolean;
  /** Member-relative loft face ids to drop at build (Phase 3b), e.g.
   * `"bay0:edge2"` / `"bay0:cap_lo"`. Matches the backend
   * `TopoLoftMember.EXCLUDE_FACES`; round-trips through the doc and omits the
   * addressed plate on recompile. Absent/`[]` = nothing excluded. */
  EXCLUDE_FACES?: string[];
  /** User-defined extended metadata for this loft member (the entity's METADATA
   * map). Compiler-ignored; round-trips verbatim through the doc to the DB. */
  METADATA?: Record<string, unknown>;
  [k: string]: unknown;
}

/** A closed ring of world-frame points (rectangle = 4/12, circle = SEGMENTS). */
export type Ring = Vec3[];

/** Derived metadata carried on a loft-band BuilderCell — the two placed rings
 * plus the identity/param info the renderer + info panel need. */
export interface LoftBand {
  member: string;
  /** Band index i (0-based); a member with N included stations has N-1 bays. */
  bay: number;
  /** Total bays in the parent member (i of `bandCount`). */
  bandCount: number;
  /** Cell name matching the compiled metadata: `${member}_bay${i}`. */
  cellName: string;
  /** [lo ring, hi ring] — swept bottom -> top, world (placed) points. */
  rings: [Ring, Ring];
  stationLo: LoftStation;
  stationHi: LoftStation;
  /** `stationLo`/`stationHi`'s RAW index into `member.STATIONS` -- distinct from `bay`, which
   * counts only among INCLUDED stations. Editing a station (setLoftStationParam and friends)
   * always needs the raw `STATIONS` index, so a caller must use these, never `bay`/`bay + 1`,
   * once any station in the member is excluded (bug: band.bay used as the raw index edited the
   * wrong station past the first excluded one). */
  stationLoIndex: number;
  stationHiIndex: number;
  /** The parent member's member-relative excluded face ids (Phase 3b) — carried
   * on the band so the viewer proxy can dim/hide the removed side panels and the
   * info panel can show each face's exclude state. See `bandFaceIds`. */
  excludeFaces: string[];
  /** Whether the MEMBER itself is included in the build (member.INCLUDE !== false).
   * A band whose member is excluded still exists here — the viewer draws it
   * dashed/ghosted (utils/cellbuilder/include.ts), it no longer vanishes outright. */
  included: boolean;
}

/** Matches the backend LoftStation.SEGMENTS default (36 — the loft tool's
 * CircleSection default), not the viewer's old, stale 16. */
const DEFAULT_SEGMENTS = 36;

/** Normalize a PLACEMENT (nested 4x4 or flat 16, row-major) to 4 rows of 4.
 * Returns null for an absent/malformed matrix (treated as identity). */
function normPlacement(
  p: number[][] | number[] | null | undefined,
): number[][] | null {
  if (p == null) return null;
  // Flat 16 -> 4x4.
  if (typeof p[0] === "number") {
    const flat = p as number[];
    if (flat.length !== 16) return null;
    return [
      [flat[0], flat[1], flat[2], flat[3]],
      [flat[4], flat[5], flat[6], flat[7]],
      [flat[8], flat[9], flat[10], flat[11]],
      [flat[12], flat[13], flat[14], flat[15]],
    ];
  }
  const rows = p as number[][];
  if (rows.length !== 4 || rows.some((r) => r.length !== 4)) return null;
  return rows;
}

/** Apply a row-major 4x4 affine to a point (identity when mat is null). */
export function applyPlacement(mat: number[][] | null, pt: Vec3): Vec3 {
  if (!mat) return pt;
  const [x, y, z] = pt;
  return [
    mat[0][0] * x + mat[0][1] * y + mat[0][2] * z + mat[0][3],
    mat[1][0] * x + mat[1][1] * y + mat[1][2] * z + mat[1][3],
    mat[2][0] * x + mat[2][1] * y + mat[2][2] * z + mat[2][3],
  ];
}

/** `pt` rotated from the stations' authored (LOFT_AXIS="Z") frame onto `axis` —
 * a rigid rotation about the local origin, applied BEFORE PLACEMENT. Identity
 * for "Z". Mirrors the backend `TopoLoftMember._rotate_loop_for_axis`:
 * "Y" maps (x,y,z) -> (x,z,-y); "X" maps (x,y,z) -> (z,y,-x). */
export function rotateForAxis(pt: Vec3, axis: LoftAxis): Vec3 {
  const [x, y, z] = pt;
  if (axis === "Y") return [x, z, -y];
  if (axis === "X") return [z, y, -x];
  return pt;
}

/** `sqrt(2)/2`, the diagonal inset fraction the rounded-corner layout uses. */
const SQRT2_2 = Math.SQRT2 / 2;

/** The rectangle's local (pre-placement, centred-on-origin) 2D outline — byte-
 * identical in LAYOUT to the backend `_rectangle_local_xy`'s rounded branch:
 * 3 points per corner (edge-tangent -> arc midpoint -> edge-tangent), CCW from
 * the bottom-left. `force_12pt`'s sharp/rounded WIRE-PAIRING rule (upgrading a
 * sharp rectangle to 12 points so it pairs 1:1 with a rounded neighbour in
 * `BRepOffsetAPI_ThruSections`) is a build-only concern with no visual effect on
 * this preview (a mismatched ring-vertex-count band already degrades to a
 * single whole-band material, see `meshRebuild.ts`) — left out here. */
function roundedRectangleLocalXY(
  w: number,
  h: number,
  r: number,
): [number, number][] {
  const k = r * SQRT2_2;
  return [
    [-w + r, -h],
    [-w + r - k, -h + r - k],
    [-w, -h + r],
    [-w, h - r],
    [-w + r - k, h - r + k],
    [-w + r, h],
    [w - r, h],
    [w - r + k, h - r + k],
    [w, h - r],
    [w, -h + r],
    [w - r + k, -h + r - k],
    [w - r, -h],
  ];
}

/** The local points (pre-axis-rotation, pre-placement) of an EXPLICIT (non-
 * "intersection") station's closed outline, centred at (X,Y) in the z==Z plane.
 * Rounded corners for CORNER_RADIUS>0; SEGMENTS-sampled circle. Order:
 * rectangle sharp (-,-),(+,-),(+,+),(-,+); circle CCW from angle 0 — both match
 * the backend `LoftStation.to_poly_loop`. */
function explicitStationPoints(station: LoftStation): Vec3[] {
  const { X, Y, Z } = station;
  if (station.TYPE === "circle") {
    const r = station.RADIUS ?? 0;
    const n = Math.max(3, Math.floor(station.SEGMENTS ?? DEFAULT_SEGMENTS));
    const pts: Vec3[] = [];
    for (let i = 0; i < n; i++) {
      const a = (2 * Math.PI * i) / n;
      pts.push([X + r * Math.cos(a), Y + r * Math.sin(a), Z]);
    }
    return pts;
  }
  // rectangle (default)
  const w = (station.WIDTH ?? 0) / 2;
  const h = (station.HEIGHT ?? 0) / 2;
  const cr = station.CORNER_RADIUS ?? 0;
  const local: [number, number][] =
    cr > 0
      ? roundedRectangleLocalXY(w, h, cr)
      : [
          [-w, -h],
          [w, -h],
          [w, h],
          [-w, h],
        ];
  return local.map(([dx, dy]) => [X + dx, Y + dy, Z] as Vec3);
}

/** The closed ring of world points for an EXPLICIT station (rectangle/circle),
 * LOFT_AXIS-rotated then PLACEMENT applied. `[]` for an "intersection" station
 * — it has no outline of its own; resolve it via `memberToBands` (which uses
 * `includedStationRings` below), mirroring the backend `to_poly_loop`'s refusal. */
export function stationRingPoints(
  station: LoftStation,
  placement?: number[][] | number[] | null,
  loftAxis: LoftAxis = "Z",
): Ring {
  if (station.TYPE === "intersection") return [];
  const mat = normPlacement(placement);
  return explicitStationPoints(station).map((pt) =>
    applyPlacement(mat, rotateForAxis(pt, loftAxis)),
  );
}

/** One included station's resolved station + world ring, plus its RAW index into the member's
 * full `STATIONS` array (distinct from its position among included stations) -- what a caller
 * editing the station (setLoftStationParam and friends, which index `member.STATIONS` directly)
 * must address it by. */
interface ResolvedStation {
  station: LoftStation;
  ring: Ring;
  rawIndex: number;
}

/** Per-station world rings for every INCLUDED station (authored order
 * preserved), resolving "intersection" stations by linear interpolation
 * (vertex-by-vertex, by Z) between their nearest included EXPLICIT neighbours —
 * mirrors the backend `TopoLoftMember._station_poly_loops`. Unlike the backend
 * (which raises on an unresolvable member), this is a best-effort PREVIEW: a
 * station that cannot be bracketed (no explicit neighbour on one side, or
 * neighbours with a different vertex count) falls back to whichever neighbour
 * it does have, so an invalid doc still shows SOMETHING rather than crashing
 * the viewer — the backend's own validator is what refuses it at build time. */
function includedStationRings(
  stations: readonly LoftStation[],
  placement: number[][] | number[] | null | undefined,
  loftAxis: LoftAxis,
): ResolvedStation[] {
  const includedWithIndex = stations
    .map((st, rawIndex) => ({ st, rawIndex }))
    .filter(({ st }) => st.INCLUDE !== false);
  const included = includedWithIndex.map(({ st }) => st);
  const explicitIdx: number[] = [];
  const localPts: (Vec3[] | null)[] = included.map((st, i) => {
    if (st.TYPE === "intersection") return null;
    explicitIdx.push(i);
    return explicitStationPoints(st);
  });
  for (let i = 0; i < included.length; i++) {
    if (localPts[i]) continue;
    const st = included[i];
    let below: number | undefined;
    for (const j of explicitIdx) if (j < i) below = j;
    const above = explicitIdx.find((j) => j > i);
    const loPts = below !== undefined ? localPts[below] : null;
    const hiPts = above !== undefined ? localPts[above] : null;
    if (loPts && hiPts && loPts.length === hiPts.length) {
      const lo = included[below as number];
      const hi = included[above as number];
      const t = hi.Z === lo.Z ? 0 : (st.Z - lo.Z) / (hi.Z - lo.Z);
      localPts[i] = loPts.map((lp, k) => {
        const hp = hiPts[k];
        return [
          lp[0] + t * (hp[0] - lp[0]),
          lp[1] + t * (hp[1] - lp[1]),
          lp[2] + t * (hp[2] - lp[2]),
        ] as Vec3;
      });
    } else {
      localPts[i] = loPts ?? hiPts ?? [[st.X, st.Y, st.Z]];
    }
  }
  const mat = normPlacement(placement);
  return included.map((station, i) => ({
    station,
    ring: (localPts[i] as Vec3[]).map((pt) =>
      applyPlacement(mat, rotateForAxis(pt, loftAxis)),
    ),
    rawIndex: includedWithIndex[i].rawIndex,
  }));
}

/** Split a member into its N-1 swept bands (empty when fewer than 2 included
 * stations resolve). An excluded member (`INCLUDE === false`) still produces
 * its bands — `LoftBand.included` carries the flag so the viewer draws them
 * dashed/ghosted (utils/cellbuilder/include.ts) instead of hiding them. */
export function memberToBands(member: LoftMemberDoc): LoftBand[] {
  const stations = member.STATIONS ?? [];
  const loftAxis: LoftAxis =
    member.LOFT_AXIS === "X" || member.LOFT_AXIS === "Y" ? member.LOFT_AXIS : "Z";
  const resolved = includedStationRings(stations, member.PLACEMENT, loftAxis);
  if (resolved.length < 2) return [];
  const included = member.INCLUDE !== false;
  const bandCount = resolved.length - 1;
  const excludeFaces = Array.isArray(member.EXCLUDE_FACES)
    ? member.EXCLUDE_FACES
    : [];
  const out: LoftBand[] = [];
  for (let i = 0; i < bandCount; i++) {
    out.push({
      member: member.NAME,
      bay: i,
      bandCount,
      cellName: `${member.NAME}_bay${i}`,
      rings: [resolved[i].ring, resolved[i + 1].ring],
      stationLo: resolved[i].station,
      stationHi: resolved[i + 1].station,
      stationLoIndex: resolved[i].rawIndex,
      stationHiIndex: resolved[i + 1].rawIndex,
      excludeFaces,
      included,
    });
  }
  return out;
}

/** The number of ring vertices (= profile edges) a station's section produces:
 * 4 for a sharp rectangle, 12 rounded, SEGMENTS for a circle (floored to >= 3,
 * default 36). Meaningless for a raw "intersection" station (it has no outline
 * of its own) — `bandFaceIds` reads the band's own RESOLVED ring length
 * instead, which is always correct, intersection included. */
export function stationVertexCount(station: LoftStation): number {
  if (station.TYPE === "circle") {
    return Math.max(3, Math.floor(station.SEGMENTS ?? DEFAULT_SEGMENTS));
  }
  if (station.TYPE === "intersection") return 4;
  return (station.CORNER_RADIUS ?? 0) > 0 ? 12 : 4;
}

/** The MEMBER-RELATIVE loft face ids of one band cell, matching the backend
 * `loft_face_id_str` numbering (see `ada.topology.graph`):
 *
 * * `edges[k]` = `"bay{bay}:edge{k}"` — the swept side panel of profile edge `k`
 *   (station vertex `k` -> `k+1`), for `k` in `0 .. edgeCount-1` where
 *   `edgeCount` is the band's own resolved lo-ring vertex count (4/12
 *   rectangle, SEGMENTS circle, or an intersection's interpolated count);
 * * `caps` = `["bay{bay}:cap_lo", "bay{bay}:cap_hi"]` — the two end-cap faces
 *   (coplanar with the band's low / high station profile).
 *
 * These are exactly the strings `TopoLoftMember.EXCLUDE_FACES` addresses. Note
 * the backend only PLATES `cap_lo` on the first band and `cap_hi` on the last
 * (interior caps are unplated), so excluding an interior cap is a harmless
 * no-op — the ids are still returned so the numbering stays deterministic. */
export function bandFaceIds(band: LoftBand): {
  edges: string[];
  caps: string[];
} {
  // `band.rings` is always populated by `memberToBands`; guarded here too since several tests
  // build a `LoftBand` by hand (UI-only fixtures) without bothering with real ring geometry.
  const n = band.rings?.[0]?.length || stationVertexCount(band.stationLo);
  const edges: string[] = [];
  for (let k = 0; k < n; k++) edges.push(`bay${band.bay}:edge${k}`);
  const caps = [`bay${band.bay}:cap_lo`, `bay${band.bay}:cap_hi`];
  return { edges, caps };
}

/** Add (`excluded=true`) or remove (`false`) a MEMBER-RELATIVE loft face id in
 * the member's EXCLUDE_FACES (Phase 3b), returning a NEW member (immutable, for
 * undo/zustand) — or the SAME member ref when already in the wanted state (no
 * spurious undo step). Creates the array when absent. The ids are the
 * member-relative strings from `bandFaceIds` (e.g. `"bay0:edge2"`), exactly what
 * the backend `TopoLoftMember.EXCLUDE_FACES` consumes. */
export function setExcludeFace(
  member: LoftMemberDoc,
  faceId: string,
  excluded: boolean,
): LoftMemberDoc {
  const cur = Array.isArray(member.EXCLUDE_FACES) ? member.EXCLUDE_FACES : [];
  const has = cur.includes(faceId);
  if (excluded === has) return member;
  return {
    ...member,
    EXCLUDE_FACES: excluded
      ? [...cur, faceId]
      : cur.filter((f) => f !== faceId),
  };
}

/** `before`'s `EXCLUDE_FACES` (member-relative `"bay{i}:edge{k}"`/`"bay{i}:cap_lo"`/`"cap_hi"`
 * ids, see `bandFaceIds`), remapped onto `after`'s bay numbering -- excluding/re-including,
 * inserting or deleting a STATION shifts which bay number sweeps which pair of stations (a bay
 * is numbered by its position among INCLUDED stations, `memberToBands`), so an id addressing
 * "bay2" before the edit can mean an entirely different pair of stations after it.
 *
 * A face id carries over to whichever bay, in `after`, sweeps the EXACT SAME pair of station
 * objects (compared by reference -- every station edit here replaces only the ONE station it
 * touches, via `setStationIncluded`/`insertStation`/`removeStation`'s own `.slice()` + splice,
 * leaving every other station's object identity untouched, so this is an exact match, never a
 * heuristic). A bay whose own endpoints changed (a station toggled/inserted/removed right at its
 * edge) has its ids DROPPED rather than guessed onto a neighbour -- the same conservative choice
 * `remapLoftSelection` already makes for the SELECTION across a structural edit. */
export function remapExcludeFaces(before: LoftMemberDoc, after: LoftMemberDoc): string[] {
  const prev = Array.isArray(before.EXCLUDE_FACES) ? before.EXCLUDE_FACES : [];
  if (!prev.length) return [];
  const beforeBands = memberToBands(before);
  const afterBands = memberToBands(after);
  const bayMap = new Map<number, number>(); // old bay index -> new bay index
  for (const ob of beforeBands) {
    const match = afterBands.find((nb) => nb.stationLo === ob.stationLo && nb.stationHi === ob.stationHi);
    if (match) bayMap.set(ob.bay, match.bay);
  }
  const out: string[] = [];
  for (const id of prev) {
    const m = /^bay(\d+):(.+)$/.exec(id);
    if (!m) {
      out.push(id); // not this shape at all -- pass through rather than silently drop it
      continue;
    }
    const newBay = bayMap.get(Number(m[1]));
    if (newBay !== undefined) out.push(`bay${newBay}:${m[2]}`);
    // else: dropped -- this bay's own endpoints changed in the edit, so there is no honest bay
    // to carry the exclusion onto.
  }
  return out;
}

/** `after`, with its `EXCLUDE_FACES` remapped from `before`'s bay numbering (see
 * `remapExcludeFaces`) -- a no-op (same ref) when `before` carried none, so a member that never
 * used face-exclude stays byte-identical across every other station edit. */
export function withRemappedExcludeFaces(before: LoftMemberDoc, after: LoftMemberDoc): LoftMemberDoc {
  if (!before.EXCLUDE_FACES?.length) return after;
  return { ...after, EXCLUDE_FACES: remapExcludeFaces(before, after) };
}

/** Member structure membership (STRUCTURE_NAME). Pure so both the loft slice's
 * own action and the places that must route a BOX-cell seam onto it
 * (blueprintsSlice's `setCellGroup`, when the cell is a loft band) share ONE
 * rule rather than two store actions calling each other inside a history
 * snapshot (see loftSlice.ts's `setLoftMemberStructure`). `null`/blank clears
 * it. Returns the SAME member ref when nothing changes (no spurious undo step). */
export function setMemberStructure(
  member: LoftMemberDoc,
  structureName: string | null,
): LoftMemberDoc {
  const name = structureName && structureName.trim() ? structureName : undefined;
  if ((member.STRUCTURE_NAME ?? undefined) === name) return member;
  const next: LoftMemberDoc = { ...member };
  if (name === undefined) delete next.STRUCTURE_NAME;
  else next.STRUCTURE_NAME = name;
  return next;
}

/** Set a member's LOFT_AXIS ("X"/"Y"/"Z", default "Z" when absent). Pure, same-ref no-op rule. */
export function setMemberAxis(member: LoftMemberDoc, axis: LoftAxis): LoftMemberDoc {
  const cur: LoftAxis = member.LOFT_AXIS === "X" || member.LOFT_AXIS === "Y" ? member.LOFT_AXIS : "Z";
  if (cur === axis) return member;
  const next: LoftMemberDoc = { ...member };
  if (axis === "Z") delete next.LOFT_AXIS;
  else next.LOFT_AXIS = axis;
  return next;
}

/** Member-level INCLUDE (distinct from a station's own). Pure for the same
 * reason `setMemberStructure` is — shared by the loft slice's own action and
 * `cellsSlice.setCellsIncluded`'s loft-band routing. Same-ref no-op. */
export function setMemberIncluded(
  member: LoftMemberDoc,
  include: boolean,
): LoftMemberDoc {
  if ((member.INCLUDE ?? true) === include) return member;
  return { ...member, INCLUDE: include };
}

// --- Section-dimension keys that must never go negative (a width/radius < 0
// has no geometric meaning). X/Y/Z (positions) may be any sign. ---------------
const NON_NEGATIVE_STATION_KEYS = new Set(["WIDTH", "HEIGHT", "RADIUS", "CORNER_RADIUS"]);

/** Numeric station keys averaged when interpolating a new mid-station. */
const INTERP_KEYS = ["X", "Y", "Z", "WIDTH", "HEIGHT", "RADIUS", "CORNER_RADIUS"] as const;

// --- Pure loft-editing helpers (Phase 3a) ----------------------------------
// Each returns a NEW LoftMemberDoc (new STATIONS array + new station objects)
// so the store can snapshot for undo and zustand sees a changed reference. They
// keep the member valid for the backend TopoLoftMember (>= 2 stations, section
// dims >= 0) so a recompile rebuilds the edited geometry. No three.js.

/** Set one numeric param (Z/X/Y/WIDTH/HEIGHT/RADIUS/SEGMENTS/CORNER_RADIUS) on
 * a single station. WIDTH/HEIGHT/RADIUS/CORNER_RADIUS are clamped to >= 0.
 * Returns the member unchanged (same ref) when the index is out of range or
 * nothing changes. */
export function setStationParam(
  member: LoftMemberDoc,
  stationIndex: number,
  key: string,
  value: number,
): LoftMemberDoc {
  const stations = member.STATIONS ?? [];
  if (stationIndex < 0 || stationIndex >= stations.length) return member;
  let v = Number(value);
  if (!Number.isFinite(v)) return member;
  if (NON_NEGATIVE_STATION_KEYS.has(key)) v = Math.max(0, v);
  const cur = stations[stationIndex];
  if (cur[key] === v) return member;
  const nextStation: LoftStation = { ...cur, [key]: v };
  const nextStations = stations.slice();
  nextStations[stationIndex] = nextStation;
  return { ...member, STATIONS: nextStations };
}

/** Set (or clear, with a blank/undefined) a single station's NAME. Pure, same-ref no-op rule as
 * `setStationParam`'s sibling helpers. */
export function setStationName(
  member: LoftMemberDoc,
  stationIndex: number,
  name: string | undefined,
): LoftMemberDoc {
  const stations = member.STATIONS ?? [];
  if (stationIndex < 0 || stationIndex >= stations.length) return member;
  const trimmed = name?.trim() || undefined;
  const cur = stations[stationIndex];
  if ((cur.NAME ?? undefined) === trimmed) return member;
  const nextStation: LoftStation = { ...cur };
  if (trimmed === undefined) delete nextStation.NAME;
  else nextStation.NAME = trimmed;
  const nextStations = stations.slice();
  nextStations[stationIndex] = nextStation;
  return { ...member, STATIONS: nextStations };
}

/** Set a single station's own INCLUDE (default true; false skips it entirely at build AND in
 * this preview -- see `includedStationRings`). Pure, same-ref no-op rule as `setStationParam`. */
export function setStationIncluded(
  member: LoftMemberDoc,
  stationIndex: number,
  include: boolean,
): LoftMemberDoc {
  const stations = member.STATIONS ?? [];
  if (stationIndex < 0 || stationIndex >= stations.length) return member;
  const cur = stations[stationIndex];
  if ((cur.INCLUDE ?? true) === include) return member;
  const nextStations = stations.slice();
  nextStations[stationIndex] = { ...cur, INCLUDE: include };
  return { ...member, STATIONS: nextStations };
}

/** `stations`, re-sorted ascending by Z (stable: ties keep their relative
 * order) — the invariant `insertStation` keeps so a station landed/edited out
 * of order (an interpolated intersection, say) still sweeps bottom to top. */
function sortedByZ(stations: readonly LoftStation[]): LoftStation[] {
  return stations
    .map((st, i) => ({ st, i }))
    .sort((a, b) => Number(a.st.Z) - Number(b.st.Z) || a.i - b.i)
    .map(({ st }) => st);
}

/** Insert a station after ``afterIndex``, splitting that bay into two. For an
 * interior bay the new station is the midpoint (numeric fields averaged, TYPE +
 * SEGMENTS from the lo station); after the last station it duplicates it, Z
 * stepped by the last spacing (or +1). New bay count = old + 1. The result is
 * re-sorted by Z (a no-op in the usual midpoint/extend cases above; keeps the
 * invariant when a caller inserts at an out-of-order Z, e.g. from a station
 * field edit right after). */
export function insertStation(
  member: LoftMemberDoc,
  afterIndex: number,
): LoftMemberDoc {
  const stations = member.STATIONS ?? [];
  if (stations.length < 1) return member;
  const lo = Math.min(Math.max(afterIndex, 0), stations.length - 1);
  const hiIdx = lo + 1;
  let newStation: LoftStation;
  if (hiIdx <= stations.length - 1) {
    const a = stations[lo];
    const b = stations[hiIdx];
    const mid: LoftStation = { ...a };
    for (const k of INTERP_KEYS) {
      const av = a[k as keyof LoftStation];
      const bv = b[k as keyof LoftStation];
      if (typeof av === "number" && typeof bv === "number")
        (mid as Record<string, unknown>)[k] = (av + bv) / 2;
      else if (typeof av === "number") (mid as Record<string, unknown>)[k] = av;
      else if (typeof bv === "number") (mid as Record<string, unknown>)[k] = bv;
    }
    newStation = mid;
  } else {
    const last = stations[lo];
    const prev = lo > 0 ? stations[lo - 1] : null;
    const dz = prev ? Number(last.Z) - Number(prev.Z) : 1;
    newStation = { ...last, Z: Number(last.Z) + (dz || 1) };
  }
  const nextStations = stations.slice();
  nextStations.splice(hiIdx, 0, newStation);
  return { ...member, STATIONS: sortedByZ(nextStations) };
}

/** Remove the station at ``stationIndex``, merging its two adjacent bays.
 * Refuses (returns the member unchanged) when it would drop below 2 stations —
 * the backend TopoLoftMember minimum. */
export function removeStation(
  member: LoftMemberDoc,
  stationIndex: number,
): LoftMemberDoc {
  const stations = member.STATIONS ?? [];
  if (stations.length <= 2) return member;
  if (stationIndex < 0 || stationIndex >= stations.length) return member;
  const nextStations = stations.slice();
  nextStations.splice(stationIndex, 1);
  return { ...member, STATIONS: nextStations };
}

/** Normalize a member's PLACEMENT to a nested 4x4 (identity when absent). */
export function placementRows4(member: LoftMemberDoc): number[][] {
  const m = normPlacement(member.PLACEMENT);
  if (m) return m.map((r) => r.slice());
  return [
    [1, 0, 0, 0],
    [0, 1, 0, 0],
    [0, 0, 1, 0],
    [0, 0, 0, 1],
  ];
}

/** Translate the whole member by ``delta`` in world coordinates by adding it to
 * the PLACEMENT translation column. Because a point maps as ``A·p + t``, adding
 * ``delta`` to ``t`` shifts every placed ring point by exactly ``delta``
 * regardless of any rotation/mirror in the linear part — so it moves cleanly
 * whether or not the member already had a PLACEMENT. Emits a nested 4x4 (what
 * the backend TopoLoftMember.PLACEMENT accepts). */
export function translateMember(
  member: LoftMemberDoc,
  delta: Vec3,
): LoftMemberDoc {
  if (!delta[0] && !delta[1] && !delta[2]) return member;
  const rows = placementRows4(member);
  rows[0][3] += delta[0];
  rows[1][3] += delta[1];
  rows[2][3] += delta[2];
  return { ...member, PLACEMENT: rows };
}

/** The whole member reflected across a world-space plane (axis 0/1/2 = X/Y/Z,
 * at world position ``planePosition``) — composed entirely into PLACEMENT
 * (STATIONS and LOFT_AXIS untouched), the same way `translateMember` composes a
 * translation into it. For a row-major affine with an implicit homogeneous row
 * `[0,0,0,1]`, left-multiplying by the reflection matrix (identity except row
 * `axis`: `-1` on the diagonal, `+2*planePosition` translation) negates the
 * member's existing row `axis` in full and adds `2*planePosition` to its
 * translation term; every other row (including the implicit one) is unchanged.
 * Used by the Mirror panel (mirrorSlice.ts) — mirrorBox's own AABB reflection
 * does not apply to a swept member, whose shape survives only when the
 * reflection is a single whole-member affine, never a per-band box flip. */
export function mirrorMember(
  member: LoftMemberDoc,
  axis: 0 | 1 | 2,
  planePosition: number,
): LoftMemberDoc {
  const rows = placementRows4(member);
  const row = rows[axis].map((v) => -v);
  row[3] += 2 * planePosition;
  rows[axis] = row;
  return { ...member, PLACEMENT: rows };
}

/** Axis-aligned bounding box (min corner + size) of a band's two rings. Used
 * for the BuilderCell origin/size fields (loft cells are drawn from their
 * rings, not this box, but the box keeps box-oriented plumbing safe). */
export function bandBounds(band: LoftBand): { origin: Vec3; size: Vec3 } {
  const pts = [...band.rings[0], ...band.rings[1]];
  const min: Vec3 = [Infinity, Infinity, Infinity];
  const max: Vec3 = [-Infinity, -Infinity, -Infinity];
  for (const p of pts) {
    for (let a = 0; a < 3; a++) {
      if (p[a] < min[a]) min[a] = p[a];
      if (p[a] > max[a]) max[a] = p[a];
    }
  }
  if (!pts.length) return { origin: [0, 0, 0], size: [0, 0, 0] };
  return {
    origin: min,
    size: [max[0] - min[0], max[1] - min[1], max[2] - min[2]],
  };
}

// --- Keyboard authoring helpers (pure, node-testable) -----------------------

const DEFAULT_STATION_RADIUS = 2;

/** A fresh 2-station circle loft member seeded at `origin`, with the top
 * station `spacing` metres up the spine — the minimum valid member the backend
 * accepts (>= 2 stations). Used by the keyboard "new loft" action. */
export function seedLoftMember(
  name: string,
  origin: Vec3,
  spacing: number,
): LoftMemberDoc {
  const [x, y, z] = origin;
  const station = (sz: number): LoftStation => ({
    TYPE: "circle",
    X: x,
    Y: y,
    Z: sz,
    RADIUS: DEFAULT_STATION_RADIUS,
    SEGMENTS: DEFAULT_SEGMENTS,
  });
  return {
    NAME: name,
    INCLUDE: true,
    STATIONS: [station(z), station(z + spacing)],
    THICKNESS: 0.01,
    SURFACE_ONLY: true,
    EXCLUDE_FACES: [],
  };
}

/** Seed a 2-station RECTANGLE loft whose base sits on a given plane and extrudes
 * along the plane normal by `spacing`. `placement` is a 4x4 (rotation columns =
 * the plane's in-plane U / V axes and its normal N, translation = the plane
 * centre), so the local sections — centred rectangles in the local XY plane,
 * stacked along local +Z — land on the face and grow out along its normal.
 * Used by "L on a selected face": a tube growing out of that face, sized to it. */
export function seedLoftMemberOnPlane(
  name: string,
  placement: number[][],
  width: number,
  height: number,
  spacing: number,
): LoftMemberDoc {
  const station = (sz: number): LoftStation => ({
    TYPE: "rectangle",
    X: 0,
    Y: 0,
    Z: sz,
    WIDTH: width,
    HEIGHT: height,
  });
  return {
    NAME: name,
    INCLUDE: true,
    PLACEMENT: placement,
    STATIONS: [station(0), station(spacing)],
    THICKNESS: 0.01,
    SURFACE_ONLY: true,
    EXCLUDE_FACES: [],
  };
}

/** Convert a station's section between rectangle and circle, seeding sensible
 * dimensions from whatever the other section carried (identity when already the
 * target type). Keeps X/Y/Z/SEGMENTS; swaps WIDTH·HEIGHT <-> RADIUS. Converting
 * FROM "intersection" seeds a default-sized target (it carried no dims of its
 * own); converting TO "intersection" drops every section-dimension key (it
 * resolves its outline from its neighbours, not from WIDTH/HEIGHT/RADIUS). */
export function retypeStation(
  station: LoftStation,
  type: "rectangle" | "circle" | "intersection",
): LoftStation {
  if (station.TYPE === type) return station;
  const next: LoftStation = { ...station, TYPE: type };
  if (type === "intersection") {
    delete next.WIDTH;
    delete next.HEIGHT;
    delete next.RADIUS;
    delete next.CORNER_RADIUS;
    delete next.SEGMENTS;
    return next;
  }
  if (type === "circle") {
    next.RADIUS =
      station.RADIUS ??
      (Math.max(station.WIDTH ?? 0, station.HEIGHT ?? 0) / 2 ||
        DEFAULT_STATION_RADIUS);
    next.SEGMENTS = station.SEGMENTS ?? DEFAULT_SEGMENTS;
    delete next.WIDTH;
    delete next.HEIGHT;
    delete next.CORNER_RADIUS;
  } else {
    const side = (station.RADIUS ?? 0) * 2 || DEFAULT_STATION_RADIUS * 2;
    next.WIDTH = station.WIDTH ?? side;
    next.HEIGHT = station.HEIGHT ?? side;
    delete next.RADIUS;
  }
  return next;
}
