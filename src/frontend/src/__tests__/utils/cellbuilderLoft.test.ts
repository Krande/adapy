import assert from "node:assert/strict";
import { test } from "node:test";

import {
  applyPlacement,
  bandBounds,
  bandFaceIds,
  insertStation,
  memberToBands,
  mirrorMember,
  removeStation,
  retypeStation,
  rotateForAxis,
  seedLoftMember,
  seedLoftMemberOnPlane,
  setExcludeFace,
  setMemberAxis,
  setMemberIncluded,
  setMemberStructure,
  remapExcludeFaces,
  setStationIncluded,
  setStationName,
  setStationParam,
  stationRingPoints,
  stationVertexCount,
  translateMember,
  withRemappedExcludeFaces,
  type LoftMemberDoc,
  type LoftStation,
} from "../../utils/cellbuilder/loft";

test("rectangle station ring = 4 corners centred at X/Y in the z==Z plane", () => {
  const st: LoftStation = {
    TYPE: "rectangle",
    X: 1,
    Y: 2,
    Z: 5,
    WIDTH: 4,
    HEIGHT: 2,
  };
  const ring = stationRingPoints(st);
  assert.equal(ring.length, 4);
  // corners at (X ± W/2, Y ± H/2, Z), order (-,-),(+,-),(+,+),(-,+)
  assert.deepEqual(ring[0], [-1, 1, 5]);
  assert.deepEqual(ring[1], [3, 1, 5]);
  assert.deepEqual(ring[2], [3, 3, 5]);
  assert.deepEqual(ring[3], [-1, 3, 5]);
});

test("circle station ring = SEGMENTS points of RADIUS around X/Y", () => {
  const st: LoftStation = {
    TYPE: "circle",
    X: 0,
    Y: 0,
    Z: 0,
    RADIUS: 2,
    SEGMENTS: 8,
  };
  const ring = stationRingPoints(st);
  assert.equal(ring.length, 8);
  // first sample at angle 0 -> (X+R, Y, Z)
  assert.ok(Math.abs(ring[0][0] - 2) < 1e-9);
  assert.ok(Math.abs(ring[0][1] - 0) < 1e-9);
  assert.equal(ring[0][2], 0);
  // every point sits on the radius circle in the z==Z plane
  for (const p of ring) {
    assert.ok(Math.abs(Math.hypot(p[0], p[1]) - 2) < 1e-9);
    assert.equal(p[2], 0);
  }
});

test("circle SEGMENTS defaults to 36 (matching the build) and floors to >= 3", () => {
  assert.equal(
    stationRingPoints({ TYPE: "circle", X: 0, Y: 0, Z: 0, RADIUS: 1 }).length,
    36,
  );
  assert.equal(
    stationRingPoints({
      TYPE: "circle",
      X: 0,
      Y: 0,
      Z: 0,
      RADIUS: 1,
      SEGMENTS: 2,
    }).length,
    3,
  );
});

test("rounded rectangle (CORNER_RADIUS > 0) emits the 12-point layout, sharp stays 4", () => {
  const sharp: LoftStation = { TYPE: "rectangle", X: 0, Y: 0, Z: 0, WIDTH: 4, HEIGHT: 2 };
  assert.equal(stationRingPoints(sharp).length, 4);
  const rounded: LoftStation = { ...sharp, CORNER_RADIUS: 0.5 };
  const ring = stationRingPoints(rounded);
  assert.equal(ring.length, 12);
  // Every point sits on the sharp rectangle's boundary or strictly inside its footprint
  // (rounding only cuts corners, it never grows the outline).
  for (const [x, y] of ring) {
    assert.ok(x >= -2 - 1e-9 && x <= 2 + 1e-9);
    assert.ok(y >= -1 - 1e-9 && y <= 1 + 1e-9);
  }
  // The corner vertex itself is not present (it is cut); the two tangent points flanking
  // the bottom-left corner are inset by CORNER_RADIUS along each edge.
  assert.ok(ring.some((p) => Math.abs(p[0] - (-2 + 0.5)) < 1e-9 && Math.abs(p[1] - -1) < 1e-9));
  assert.ok(ring.some((p) => Math.abs(p[0] - -2) < 1e-9 && Math.abs(p[1] - (-1 + 0.5)) < 1e-9));
});

test("rotateForAxis: Z is identity, Y maps (x,y,z)->(x,z,-y), X maps (x,y,z)->(z,y,-x)", () => {
  const p: [number, number, number] = [1, 2, 3];
  assert.deepEqual(rotateForAxis(p, "Z"), p);
  assert.deepEqual(rotateForAxis(p, "Y"), [1, 3, -2]);
  assert.deepEqual(rotateForAxis(p, "X"), [3, 2, -1]);
});

test("stationRingPoints rotates onto LOFT_AXIS before PLACEMENT", () => {
  const st: LoftStation = { TYPE: "rectangle", X: 1, Y: 0, Z: 5, WIDTH: 2, HEIGHT: 2 };
  // corner (0,-1,5) authored -> LOFT_AXIS "Y" maps (x,y,z)->(x,z,-y) -> (0,5,1)
  const ring = stationRingPoints(st, null, "Y");
  assert.deepEqual(ring[0], [0, 5, 1]);
});

test("an 'intersection' station has no outline of its own (stationRingPoints)", () => {
  assert.deepEqual(
    stationRingPoints({ TYPE: "intersection", X: 0, Y: 0, Z: 1 }),
    [],
  );
});

test("applyPlacement is identity for a null matrix, and applies a row-major affine", () => {
  assert.deepEqual(applyPlacement(null, [1, 2, 3]), [1, 2, 3]);
  // translate by (10, 20, 30)
  const t = [
    [1, 0, 0, 10],
    [0, 1, 0, 20],
    [0, 0, 1, 30],
    [0, 0, 0, 1],
  ];
  assert.deepEqual(applyPlacement(t, [1, 2, 3]), [11, 22, 33]);
  // 90deg rotation about Z (row-major): (1,0,0) -> (0,1,0)
  const rz = [
    [0, -1, 0, 0],
    [1, 0, 0, 0],
    [0, 0, 1, 0],
    [0, 0, 0, 1],
  ];
  const r = applyPlacement(rz, [1, 0, 0]);
  assert.ok(Math.abs(r[0]) < 1e-9);
  assert.ok(Math.abs(r[1] - 1) < 1e-9);
});

test("PLACEMENT is baked into a station ring (nested 4x4 and flat 16 agree)", () => {
  const st: LoftStation = {
    TYPE: "rectangle",
    X: 0,
    Y: 0,
    Z: 0,
    WIDTH: 2,
    HEIGHT: 2,
  };
  const nested = [
    [1, 0, 0, 100],
    [0, 1, 0, 0],
    [0, 0, 1, 0],
    [0, 0, 0, 1],
  ];
  const flat = [1, 0, 0, 100, 0, 1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1];
  const a = stationRingPoints(st, nested);
  const b = stationRingPoints(st, flat);
  assert.deepEqual(a, b);
  // corner (-1,-1,0) shifted +100 in X
  assert.deepEqual(a[0], [99, -1, 0]);
});

test("memberToBands splits N stations into N-1 bays with matching rings + ids", () => {
  const member: LoftMemberDoc = {
    NAME: "FLOATER",
    STATIONS: [
      { TYPE: "rectangle", X: 0, Y: 0, Z: 0, WIDTH: 2, HEIGHT: 2 },
      { TYPE: "rectangle", X: 0, Y: 0, Z: 3, WIDTH: 2, HEIGHT: 2 },
      { TYPE: "rectangle", X: 0, Y: 0, Z: 6, WIDTH: 4, HEIGHT: 4 },
    ],
  };
  const bands = memberToBands(member);
  assert.equal(bands.length, 2); // 3 stations -> 2 bays
  assert.equal(bands[0].cellName, "FLOATER_bay0");
  assert.equal(bands[1].cellName, "FLOATER_bay1");
  assert.equal(bands[0].bandCount, 2);
  // band i is swept STATIONS[i] -> STATIONS[i+1]
  assert.equal(bands[0].bay, 0);
  assert.deepEqual(bands[0].rings[0], stationRingPoints(member.STATIONS[0]));
  assert.deepEqual(bands[0].rings[1], stationRingPoints(member.STATIONS[1]));
  assert.deepEqual(bands[1].rings[0], stationRingPoints(member.STATIONS[1]));
  assert.deepEqual(bands[1].rings[1], stationRingPoints(member.STATIONS[2]));
  // station metadata carried through for the info panel
  assert.equal(bands[1].stationLo, member.STATIONS[1]);
  assert.equal(bands[1].stationHi, member.STATIONS[2]);
});

test("memberToBands marks an INCLUDE=false member's bands, not hides them; needs >= 2 stations", () => {
  const base: LoftStation[] = [
    { TYPE: "circle", X: 0, Y: 0, Z: 0, RADIUS: 1 },
    { TYPE: "circle", X: 0, Y: 0, Z: 2, RADIUS: 1 },
  ];
  // An excluded member still produces its bands (the viewer draws them dashed/ghosted via
  // utils/cellbuilder/include.ts, instead of making them disappear outright).
  const excluded = memberToBands({ NAME: "SKIP", INCLUDE: false, STATIONS: base });
  assert.equal(excluded.length, 1);
  assert.equal(excluded[0].included, false);
  assert.deepEqual(memberToBands({ NAME: "ONE", STATIONS: [base[0]] }), []);
  const ok = memberToBands({ NAME: "OK", STATIONS: base });
  assert.equal(ok.length, 1);
  assert.equal(ok[0].included, true); // absent INCLUDE -> included
});

test("memberToBands skips an INCLUDE=false STATION entirely, as if never authored", () => {
  const stations: LoftStation[] = [
    { TYPE: "circle", X: 0, Y: 0, Z: 0, RADIUS: 1 },
    { TYPE: "circle", X: 0, Y: 0, Z: 1, RADIUS: 5, INCLUDE: false }, // skipped
    { TYPE: "circle", X: 0, Y: 0, Z: 2, RADIUS: 1 },
  ];
  const bands = memberToBands({ NAME: "M", STATIONS: stations });
  assert.equal(bands.length, 1); // 3 authored, 1 excluded -> 2 included -> 1 bay
  assert.equal(bands[0].stationLo.Z, 0);
  assert.equal(bands[0].stationHi.Z, 2);
});

test("memberToBands resolves an 'intersection' station by Z-fraction interpolation between its explicit neighbours", () => {
  const stations: LoftStation[] = [
    { TYPE: "rectangle", X: 0, Y: 0, Z: 0, WIDTH: 2, HEIGHT: 2 },
    { TYPE: "intersection", X: 0, Y: 0, Z: 1 }, // 1/4 of the way from Z=0 to Z=4
    { TYPE: "rectangle", X: 0, Y: 0, Z: 4, WIDTH: 10, HEIGHT: 10 },
  ];
  const bands = memberToBands({ NAME: "M", STATIONS: stations });
  assert.equal(bands.length, 2);
  // The intersection's resolved ring is 1/4 of the way from the Z=0 corner (-1,-1,0) to the
  // Z=4 corner (-5,-5,4): (-2, -2, 1).
  const mid = bands[0].rings[1][0];
  assert.ok(Math.abs(mid[0] - -2) < 1e-9);
  assert.ok(Math.abs(mid[1] - -2) < 1e-9);
  assert.ok(Math.abs(mid[2] - 1) < 1e-9);
  // Both bands see the SAME resolved intersection ring (band0's hi == band1's lo).

  assert.deepEqual(bands[0].rings[1], bands[1].rings[0]);
});

test("an unresolvable intersection (no explicit neighbour on one side) falls back to its one neighbour, never throws", () => {
  const stations: LoftStation[] = [
    { TYPE: "intersection", X: 0, Y: 0, Z: 0 },
    { TYPE: "rectangle", X: 0, Y: 0, Z: 1, WIDTH: 2, HEIGHT: 2 },
  ];
  const bands = memberToBands({ NAME: "M", STATIONS: stations });
  assert.equal(bands.length, 1);
  // No explicit station below it to interpolate from -- falls back to its one (hi) neighbour's
  // ring verbatim, a degenerate (zero-height) band rather than a thrown error.
  assert.deepEqual(bands[0].rings[0], bands[0].rings[1]);
});

test("memberToBands applies the member PLACEMENT to every band ring", () => {
  const member: LoftMemberDoc = {
    NAME: "M",
    PLACEMENT: [
      [1, 0, 0, 5],
      [0, 1, 0, 0],
      [0, 0, 1, 0],
      [0, 0, 0, 1],
    ],
    STATIONS: [
      { TYPE: "rectangle", X: 0, Y: 0, Z: 0, WIDTH: 2, HEIGHT: 2 },
      { TYPE: "rectangle", X: 0, Y: 0, Z: 1, WIDTH: 2, HEIGHT: 2 },
    ],
  };
  const [band] = memberToBands(member);
  // lower ring's first corner (-1,-1,0) shifted +5 in X
  assert.deepEqual(band.rings[0][0], [4, -1, 0]);
});

// --- Phase 3a: pure loft-editing helpers -----------------------------------

const threeStations = (): LoftStation[] => [
  { TYPE: "rectangle", X: 0, Y: 0, Z: 0, WIDTH: 2, HEIGHT: 2 },
  { TYPE: "rectangle", X: 0, Y: 0, Z: 3, WIDTH: 2, HEIGHT: 2 },
  { TYPE: "rectangle", X: 0, Y: 0, Z: 6, WIDTH: 4, HEIGHT: 4 },
];

test("setStationParam changes only that station's ring, keeps others identical", () => {
  const member: LoftMemberDoc = { NAME: "M", STATIONS: threeStations() };
  const next = setStationParam(member, 1, "WIDTH", 8);
  // A new member + new STATIONS array (immutable — for undo/zustand).
  assert.notEqual(next, member);
  assert.notEqual(next.STATIONS, member.STATIONS);
  assert.equal(next.STATIONS[1].WIDTH, 8);
  // Stations 0 and 2 are untouched (same objects), station 1 is a new object.
  assert.equal(next.STATIONS[0], member.STATIONS[0]);
  assert.equal(next.STATIONS[2], member.STATIONS[2]);
  assert.notEqual(next.STATIONS[1], member.STATIONS[1]);
  // Only station 1's ring changes.
  const before = memberToBands(member);
  const after = memberToBands(next);
  assert.deepEqual(after[0].rings[0], before[0].rings[0]); // station 0 ring
  assert.notDeepEqual(after[0].rings[1], before[0].rings[1]); // station 1 ring
  assert.deepEqual(after[1].rings[1], before[1].rings[1]); // station 2 ring
});

test("setStationParam clamps WIDTH/HEIGHT/RADIUS to >= 0 but allows negative Z", () => {
  const member: LoftMemberDoc = { NAME: "M", STATIONS: threeStations() };
  assert.equal(setStationParam(member, 0, "WIDTH", -5).STATIONS[0].WIDTH, 0);
  assert.equal(setStationParam(member, 0, "Z", -5).STATIONS[0].Z, -5);
  // A no-op set returns the SAME member ref (no spurious undo step).
  assert.equal(setStationParam(member, 0, "WIDTH", 2), member);
  // Out-of-range index is a no-op.
  assert.equal(setStationParam(member, 9, "WIDTH", 1), member);
});

test("insertStation (interior) adds a midpoint bay and preserves the other bays", () => {
  const member: LoftMemberDoc = { NAME: "M", STATIONS: threeStations() };
  const before = memberToBands(member);
  const next = insertStation(member, 0); // split bay 0 (s0 -> s1)
  assert.equal(next.STATIONS.length, 4);
  const after = memberToBands(next);
  assert.equal(after.length, before.length + 1); // one more bay
  // The inserted station is the midpoint of s0 and s1 (Z 0 and 3 -> 1.5).
  assert.equal(next.STATIONS[1].Z, 1.5);
  // Bay 0's lo ring is unchanged; the untouched trailing bay's geometry is
  // preserved (original bay1 s1->s2 == new bay2).
  assert.deepEqual(after[0].rings[0], before[0].rings[0]);
  assert.deepEqual(after[2].rings[0], before[1].rings[0]);
  assert.deepEqual(after[2].rings[1], before[1].rings[1]);
});

test("insertStation past the last station duplicates it (extends the member)", () => {
  const member: LoftMemberDoc = { NAME: "M", STATIONS: threeStations() };
  const next = insertStation(member, 2); // after the last station
  assert.equal(next.STATIONS.length, 4);
  // Z steps by the last spacing (6 - 3 = 3) -> 9.
  assert.equal(next.STATIONS[3].Z, 9);
  assert.equal(next.STATIONS[3].WIDTH, member.STATIONS[2].WIDTH);
});

test("removeStation drops a station, merges bays, refuses below 2", () => {
  const member: LoftMemberDoc = { NAME: "M", STATIONS: threeStations() };
  const next = removeStation(member, 1);
  assert.equal(next.STATIONS.length, 2);
  assert.equal(memberToBands(next).length, 1);
  // The surviving stations keep their geometry (s0 and s2).
  assert.deepEqual(
    memberToBands(next)[0].rings[1],
    memberToBands(member)[1].rings[1],
  );
  // A 2-station member refuses removal (same ref -> no-op / no undo step).
  const twoStation: LoftMemberDoc = {
    NAME: "M",
    STATIONS: threeStations().slice(0, 2),
  };
  assert.equal(removeStation(twoStation, 0), twoStation);
});

test("translateMember shifts every ring by delta and round-trips as a nested 4x4", () => {
  const member: LoftMemberDoc = { NAME: "M", STATIONS: threeStations() };
  const before = memberToBands(member);
  const next = translateMember(member, [10, -4, 2]);
  // PLACEMENT is a nested 4x4 (what the backend TopoLoftMember accepts).
  assert.ok(Array.isArray(next.PLACEMENT));
  const mat = next.PLACEMENT as number[][];
  assert.equal(mat.length, 4);
  assert.ok(mat.every((r) => r.length === 4));
  assert.deepEqual([mat[0][3], mat[1][3], mat[2][3]], [10, -4, 2]);
  // Every band ring point is shifted by exactly delta.
  const after = memberToBands(next);
  for (let b = 0; b < before.length; b++) {
    for (let r = 0; r < 2; r++) {
      for (let i = 0; i < before[b].rings[r].length; i++) {
        const p0 = before[b].rings[r][i];
        const p1 = after[b].rings[r][i];
        assert.ok(Math.abs(p1[0] - (p0[0] + 10)) < 1e-9);
        assert.ok(Math.abs(p1[1] - (p0[1] - 4)) < 1e-9);
        assert.ok(Math.abs(p1[2] - (p0[2] + 2)) < 1e-9);
      }
    }
  }
  // A zero delta is a no-op (same ref).
  assert.equal(translateMember(member, [0, 0, 0]), member);
});

test("translateMember composes with an existing PLACEMENT (adds to its column)", () => {
  const member: LoftMemberDoc = {
    NAME: "M",
    PLACEMENT: [
      [1, 0, 0, 5],
      [0, 1, 0, 0],
      [0, 0, 1, 0],
      [0, 0, 0, 1],
    ],
    STATIONS: threeStations().slice(0, 2),
  };
  const next = translateMember(member, [0, 3, 0]);
  const mat = next.PLACEMENT as number[][];
  assert.deepEqual([mat[0][3], mat[1][3], mat[2][3]], [5, 3, 0]);
  // Does not mutate the source matrix.
  assert.equal((member.PLACEMENT as number[][])[1][3], 0);
});

// --- Phase 3b: loft-native face ids + face exclude --------------------------

test("bandFaceIds: rectangle band = edges 0-3 + cap_lo/cap_hi, member-relative", () => {
  const member: LoftMemberDoc = {
    NAME: "FLOATER",
    STATIONS: [
      { TYPE: "rectangle", X: 0, Y: 0, Z: 0, WIDTH: 2, HEIGHT: 2 },
      { TYPE: "rectangle", X: 0, Y: 0, Z: 3, WIDTH: 2, HEIGHT: 2 },
    ],
  };
  const [band] = memberToBands(member);
  const { edges, caps } = bandFaceIds(band);
  // A rectangle station has 4 ring vertices -> 4 side panels.
  assert.deepEqual(edges, [
    "bay0:edge0",
    "bay0:edge1",
    "bay0:edge2",
    "bay0:edge3",
  ]);
  assert.deepEqual(caps, ["bay0:cap_lo", "bay0:cap_hi"]);
  // Ids are MEMBER-RELATIVE (no "FLOATER:" prefix — that's what EXCLUDE_FACES holds).
  for (const id of [...edges, ...caps]) assert.ok(!id.includes("FLOATER"));
});

test("bandFaceIds: circle band = edges 0..S-1 + caps; bay index tracks the band", () => {
  const S = 8;
  const member: LoftMemberDoc = {
    NAME: "COL",
    STATIONS: [
      { TYPE: "circle", X: 0, Y: 0, Z: 0, RADIUS: 1, SEGMENTS: S },
      { TYPE: "circle", X: 0, Y: 0, Z: 2, RADIUS: 1, SEGMENTS: S },
      { TYPE: "circle", X: 0, Y: 0, Z: 4, RADIUS: 1, SEGMENTS: S },
    ],
  };
  const bands = memberToBands(member);
  const b0 = bandFaceIds(bands[0]);
  assert.equal(b0.edges.length, S);
  assert.equal(b0.edges[0], "bay0:edge0");
  assert.equal(b0.edges[S - 1], `bay0:edge${S - 1}`);
  assert.deepEqual(b0.caps, ["bay0:cap_lo", "bay0:cap_hi"]);
  // The second band's ids carry its own bay index.
  const b1 = bandFaceIds(bands[1]);
  assert.equal(b1.edges[0], "bay1:edge0");
  assert.deepEqual(b1.caps, ["bay1:cap_lo", "bay1:cap_hi"]);
});

test("stationVertexCount matches stationRingPoints (4 rect, SEGMENTS circle, floor 3)", () => {
  assert.equal(stationVertexCount({ TYPE: "rectangle", X: 0, Y: 0, Z: 0 }), 4);
  assert.equal(
    stationVertexCount({ TYPE: "circle", X: 0, Y: 0, Z: 0, SEGMENTS: 12 }),
    12,
  );
  // Default 36 (matching the build) and floored to >= 3 — same rule as stationRingPoints.
  assert.equal(stationVertexCount({ TYPE: "circle", X: 0, Y: 0, Z: 0 }), 36);
  assert.equal(
    stationVertexCount({ TYPE: "circle", X: 0, Y: 0, Z: 0, SEGMENTS: 2 }),
    3,
  );
  // A rounded rectangle's 12-point layout, vs a sharp one's 4.
  assert.equal(
    stationVertexCount({ TYPE: "rectangle", X: 0, Y: 0, Z: 0, CORNER_RADIUS: 0.5 }),
    12,
  );
});

test("setExcludeFace toggles: add then remove leaves EXCLUDE_FACES empty", () => {
  const member: LoftMemberDoc = {
    NAME: "M",
    STATIONS: [
      { TYPE: "rectangle", X: 0, Y: 0, Z: 0, WIDTH: 2, HEIGHT: 2 },
      { TYPE: "rectangle", X: 0, Y: 0, Z: 1, WIDTH: 2, HEIGHT: 2 },
    ],
  };
  // Add: a new member (immutable) with the member-relative id present.
  const added = setExcludeFace(member, "bay0:edge2", true);
  assert.notEqual(added, member);
  assert.deepEqual(added.EXCLUDE_FACES, ["bay0:edge2"]);
  // A cap id can be excluded too.
  const added2 = setExcludeFace(added, "bay0:cap_lo", true);
  assert.deepEqual(added2.EXCLUDE_FACES, ["bay0:edge2", "bay0:cap_lo"]);
  // Remove both -> back to empty (a member the backend treats as un-excluded).
  const removed = setExcludeFace(
    setExcludeFace(added2, "bay0:cap_lo", false),
    "bay0:edge2",
    false,
  );
  assert.deepEqual(removed.EXCLUDE_FACES, []);
  // No-op toggles return the SAME ref (no spurious undo step).
  assert.equal(setExcludeFace(member, "bay0:edge2", false), member);
  assert.equal(setExcludeFace(added, "bay0:edge2", true), added);
});

test("memberToBands carries the member's EXCLUDE_FACES onto every band", () => {
  const member: LoftMemberDoc = {
    NAME: "M",
    EXCLUDE_FACES: ["bay0:edge1"],
    STATIONS: [
      { TYPE: "rectangle", X: 0, Y: 0, Z: 0, WIDTH: 2, HEIGHT: 2 },
      { TYPE: "rectangle", X: 0, Y: 0, Z: 1, WIDTH: 2, HEIGHT: 2 },
      { TYPE: "rectangle", X: 0, Y: 0, Z: 2, WIDTH: 2, HEIGHT: 2 },
    ],
  };
  for (const band of memberToBands(member))
    assert.deepEqual(band.excludeFaces, ["bay0:edge1"]);
  // Absent EXCLUDE_FACES -> an empty (never undefined) array on the band.
  const plain: LoftMemberDoc = { NAME: "P", STATIONS: member.STATIONS };
  assert.deepEqual(memberToBands(plain)[0].excludeFaces, []);
});

// --- remapExcludeFaces: excluding/inserting/removing a station renumbers bayK ids ----------- #

test("remapExcludeFaces shifts a later bay's ids down when an EARLIER station is excluded", () => {
  const stations: LoftStation[] = [
    { TYPE: "rectangle", X: 0, Y: 0, Z: 0, WIDTH: 2, HEIGHT: 2 }, // 0
    { TYPE: "rectangle", X: 0, Y: 0, Z: 1, WIDTH: 2, HEIGHT: 2 }, // 1 -- about to be excluded
    { TYPE: "rectangle", X: 0, Y: 0, Z: 2, WIDTH: 2, HEIGHT: 2 }, // 2
    { TYPE: "rectangle", X: 0, Y: 0, Z: 3, WIDTH: 2, HEIGHT: 2 }, // 3
  ];
  // Before: bay0 = [0,1], bay1 = [1,2], bay2 = [2,3]. "bay2:edge0" addresses the [2,3] bay.
  const before: LoftMemberDoc = { NAME: "M", STATIONS: stations, EXCLUDE_FACES: ["bay2:edge0"] };
  const after: LoftMemberDoc = { ...before, STATIONS: stations.map((s, i) => (i === 1 ? { ...s, INCLUDE: false } : s)) };
  // After excluding station 1: bay0 = [0,2], bay1 = [2,3] -- the [2,3] pair is now bay1, not
  // bay2. The id must follow it there, not stay stale at "bay2" (which no longer exists) nor
  // silently vanish.
  assert.deepEqual(remapExcludeFaces(before, after), ["bay1:edge0"]);
});

test("remapExcludeFaces drops ids on a bay whose own endpoints changed, keeps the rest", () => {
  const stations: LoftStation[] = [
    { TYPE: "rectangle", X: 0, Y: 0, Z: 0, WIDTH: 2, HEIGHT: 2 }, // 0
    { TYPE: "rectangle", X: 0, Y: 0, Z: 1, WIDTH: 2, HEIGHT: 2 }, // 1 -- excluded: bay0 [0,1] is gone
    { TYPE: "rectangle", X: 0, Y: 0, Z: 2, WIDTH: 2, HEIGHT: 2 }, // 2
  ];
  const before: LoftMemberDoc = {
    NAME: "M",
    STATIONS: stations,
    EXCLUDE_FACES: ["bay0:edge1", "bay1:cap_hi"], // bay0=[0,1] (dies), bay1=[1,2] (becomes bay0)
  };
  const after: LoftMemberDoc = { ...before, STATIONS: stations.map((s, i) => (i === 1 ? { ...s, INCLUDE: false } : s)) };
  // bay0's own pair [0,1] no longer exists as a bay (1 is excluded) -- its id is dropped.
  // bay1's pair [1,2] -- wait, station 1 is now excluded, so [1,2] doesn't survive either; the
  // single surviving bay is [0,2]. Neither original bay's endpoint pair survives unchanged, so
  // BOTH ids are dropped (there is no honest bay to carry them onto).
  assert.deepEqual(remapExcludeFaces(before, after), []);
});

test("remapExcludeFaces carries an id through untouched when its own bay's endpoints are unchanged", () => {
  const stations: LoftStation[] = [
    { TYPE: "rectangle", X: 0, Y: 0, Z: 0, WIDTH: 2, HEIGHT: 2 }, // 0
    { TYPE: "rectangle", X: 0, Y: 0, Z: 1, WIDTH: 2, HEIGHT: 2 }, // 1
    { TYPE: "rectangle", X: 0, Y: 0, Z: 2, WIDTH: 2, HEIGHT: 2 }, // 2
    { TYPE: "rectangle", X: 0, Y: 0, Z: 3, WIDTH: 2, HEIGHT: 2 }, // 3
  ];
  // Exclude station 3 (the LAST one): bay2 = [2,3] disappears entirely; bay0 = [0,1] and
  // bay1 = [1,2] are both untouched and keep their own numbers.
  const before: LoftMemberDoc = { NAME: "M", STATIONS: stations, EXCLUDE_FACES: ["bay0:edge2", "bay1:cap_lo"] };
  const after: LoftMemberDoc = { ...before, STATIONS: stations.map((s, i) => (i === 3 ? { ...s, INCLUDE: false } : s)) };
  assert.deepEqual(remapExcludeFaces(before, after), ["bay0:edge2", "bay1:cap_lo"]);
});

test("remapExcludeFaces is the identity (no bay change) and withRemappedExcludeFaces no-ops when the member carries no EXCLUDE_FACES", () => {
  const stations: LoftStation[] = [
    { TYPE: "rectangle", X: 0, Y: 0, Z: 0, WIDTH: 2, HEIGHT: 2 },
    { TYPE: "rectangle", X: 0, Y: 0, Z: 1, WIDTH: 2, HEIGHT: 2 },
  ];
  const before: LoftMemberDoc = { NAME: "M", STATIONS: stations };
  const after = insertStation(before, 0);
  assert.deepEqual(remapExcludeFaces(before, after), []);
  assert.equal(withRemappedExcludeFaces(before, after), after, "same ref -- nothing to remap");
});

test("withRemappedExcludeFaces remaps on insertStation and removeStation, mirroring setLoftStationIncluded's own remap", () => {
  const stations: LoftStation[] = [
    { TYPE: "rectangle", X: 0, Y: 0, Z: 0, WIDTH: 2, HEIGHT: 2 }, // 0
    { TYPE: "rectangle", X: 0, Y: 0, Z: 2, WIDTH: 2, HEIGHT: 2 }, // 1
    { TYPE: "rectangle", X: 0, Y: 0, Z: 4, WIDTH: 2, HEIGHT: 2 }, // 2
  ];
  // bay0 = [0,1], bay1 = [1,2]. Insert a midpoint station splitting bay0 -- bay1's own pair
  // [1,2] is untouched, but it is renumbered (bay0's split adds a bay ahead of it) to bay2.
  const before: LoftMemberDoc = { NAME: "M", STATIONS: stations, EXCLUDE_FACES: ["bay0:cap_lo", "bay1:edge0"] };
  const inserted = insertStation(before, 0);
  const afterInsert = withRemappedExcludeFaces(before, inserted);
  // bay0's own endpoints changed (split in two) -- its id is dropped; bay1's pair [1,2] (now the
  // THIRD bay, index 2) keeps its id, renumbered.
  assert.deepEqual(afterInsert.EXCLUDE_FACES, ["bay2:edge0"]);

  // Removing that same inserted station is the exact inverse: back to the original numbering.
  const removed = removeStation(afterInsert, 1);
  const afterRemove = withRemappedExcludeFaces(afterInsert, removed);
  assert.deepEqual(afterRemove.EXCLUDE_FACES, ["bay1:edge0"]);
});

test("bandBounds gives the AABB (min corner + size) of both rings", () => {
  const member: LoftMemberDoc = {
    NAME: "M",
    STATIONS: [
      { TYPE: "rectangle", X: 0, Y: 0, Z: 0, WIDTH: 2, HEIGHT: 2 },
      { TYPE: "rectangle", X: 0, Y: 0, Z: 4, WIDTH: 6, HEIGHT: 2 },
    ],
  };
  const [band] = memberToBands(member);
  const { origin, size } = bandBounds(band);
  assert.deepEqual(origin, [-3, -1, 0]); // widest half-width 3, z from 0
  assert.deepEqual(size, [6, 2, 4]);
});

test("seedLoftMember makes a valid 2-station circle member at the origin", () => {
  const m = seedLoftMember("LOFT_01", [1, 2, 3], 6);
  assert.equal(m.NAME, "LOFT_01");
  assert.equal(m.STATIONS.length, 2);
  assert.equal(m.STATIONS[0].TYPE, "circle");
  assert.deepEqual(
    [m.STATIONS[0].X, m.STATIONS[0].Y, m.STATIONS[0].Z],
    [1, 2, 3],
  );
  assert.equal(m.STATIONS[1].Z, 9); // z + spacing
  // decomposes into exactly one bay (N-1)
  assert.equal(memberToBands(m).length, 1);
});

test("retypeStation swaps section dims and is identity on the same type", () => {
  const circle: LoftStation = { TYPE: "circle", X: 0, Y: 0, Z: 0, RADIUS: 4, SEGMENTS: 12 };
  const rect = retypeStation(circle, "rectangle");
  assert.equal(rect.TYPE, "rectangle");
  assert.equal(rect.WIDTH, 8); // 2 * radius
  assert.equal(rect.HEIGHT, 8);
  assert.equal(rect.RADIUS, undefined);
  assert.equal(rect.SEGMENTS, 12); // carried through
  const back = retypeStation(rect, "circle");
  assert.equal(back.TYPE, "circle");
  assert.equal(back.RADIUS, 4); // max(w,h)/2
  assert.equal(back.WIDTH, undefined);
  // identity when already the target type (same reference)
  assert.equal(retypeStation(circle, "circle"), circle);
});

test("seedLoftMemberOnPlane grows a rectangle tube out of a face plane", () => {
  // Plane centred at C; identity rotation → extrudes along +Z, base ring on C.
  const C = [5, 2.5, 1.5];
  const placement = [
    [1, 0, 0, C[0]],
    [0, 1, 0, C[1]],
    [0, 0, 1, C[2]],
    [0, 0, 0, 1],
  ];
  const m = seedLoftMemberOnPlane("L1", placement, 4, 2, 3);
  assert.equal(m.STATIONS.length, 2);
  assert.equal(m.STATIONS[0].TYPE, "rectangle");
  assert.equal(m.STATIONS[0].WIDTH, 4);
  assert.equal(m.STATIONS[0].HEIGHT, 2);
  assert.equal(m.STATIONS[0].Z, 0);
  assert.equal(m.STATIONS[1].Z, 3); // extruded one spacing along local +Z (the normal)
  // Base ring is centred on the plane centre C (local origin maps to translation).
  const ring = stationRingPoints(m.STATIONS[0], m.PLACEMENT);
  const cx = ring.reduce((a, p) => a + p[0], 0) / ring.length;
  const cy = ring.reduce((a, p) => a + p[1], 0) / ring.length;
  const cz = ring.reduce((a, p) => a + p[2], 0) / ring.length;
  assert.ok(Math.abs(cx - C[0]) < 1e-9);
  assert.ok(Math.abs(cy - C[1]) < 1e-9);
  assert.ok(Math.abs(cz - C[2]) < 1e-9);
});

// --- structure/include routing, mirroring, Z-sorted insert ------------------

test("bandFaceIds reads the band's own resolved ring length (correct for a rounded rectangle)", () => {
  const stations: LoftStation[] = [
    { TYPE: "rectangle", X: 0, Y: 0, Z: 0, WIDTH: 4, HEIGHT: 2, CORNER_RADIUS: 0.5 },
    { TYPE: "rectangle", X: 0, Y: 0, Z: 1, WIDTH: 4, HEIGHT: 2, CORNER_RADIUS: 0.5 },
  ];
  const [band] = memberToBands({ NAME: "M", STATIONS: stations });
  const { edges } = bandFaceIds(band);
  assert.equal(edges.length, 12); // not 4 -- the rounded 12-point layout
});

test("setMemberStructure sets/clears STRUCTURE_NAME, no-ops when unchanged", () => {
  const member: LoftMemberDoc = { NAME: "M", STATIONS: [] };
  const named = setMemberStructure(member, "Jacket");
  assert.equal(named.STRUCTURE_NAME, "Jacket");
  assert.notEqual(named, member);
  assert.equal(setMemberStructure(named, "Jacket"), named); // no-op
  const cleared = setMemberStructure(named, null);
  assert.equal(cleared.STRUCTURE_NAME, undefined);
  assert.equal(setMemberStructure(member, null), member); // already none -- no-op
  assert.equal(setMemberStructure(member, "  "), member); // blank == none
});

test("setMemberIncluded flips member.INCLUDE, no-ops when unchanged", () => {
  const member: LoftMemberDoc = { NAME: "M", STATIONS: [] };
  const excluded = setMemberIncluded(member, false);
  assert.equal(excluded.INCLUDE, false);
  assert.notEqual(excluded, member);
  assert.equal(setMemberIncluded(excluded, false), excluded); // no-op
  const included = setMemberIncluded(excluded, true);
  assert.equal(included.INCLUDE, true);
  assert.equal(setMemberIncluded(member, true), member); // absent INCLUDE already reads true
});

test("mirrorMember reflects every band ring across the plane, stations/LOFT_AXIS untouched", () => {
  const member: LoftMemberDoc = {
    NAME: "M",
    STATIONS: [
      { TYPE: "rectangle", X: 0, Y: 0, Z: 0, WIDTH: 2, HEIGHT: 2 },
      { TYPE: "rectangle", X: 0, Y: 0, Z: 1, WIDTH: 2, HEIGHT: 2 },
    ],
  };
  const before = memberToBands(member)[0];
  const mirrored = mirrorMember(member, 0, 10); // reflect across world X = 10
  assert.deepEqual(mirrored.STATIONS, member.STATIONS); // stations untouched
  const after = memberToBands(mirrored)[0];
  for (let r = 0; r < 2; r++) {
    for (let i = 0; i < before.rings[r].length; i++) {
      assert.ok(Math.abs(after.rings[r][i][0] - (20 - before.rings[r][i][0])) < 1e-9);
      assert.equal(after.rings[r][i][1], before.rings[r][i][1]);
      assert.equal(after.rings[r][i][2], before.rings[r][i][2]);
    }
  }
});

test("mirrorMember composes with an existing PLACEMENT (reflects the already-placed geometry)", () => {
  const member: LoftMemberDoc = {
    NAME: "M",
    PLACEMENT: [
      [1, 0, 0, 5],
      [0, 1, 0, 0],
      [0, 0, 1, 0],
      [0, 0, 0, 1],
    ],
    STATIONS: [
      { TYPE: "circle", X: 0, Y: 0, Z: 0, RADIUS: 1 },
      { TYPE: "circle", X: 0, Y: 0, Z: 1, RADIUS: 1 },
    ],
  };
  const before = memberToBands(member)[0];
  const mirrored = mirrorMember(member, 1, 0); // reflect across world Y = 0
  const after = memberToBands(mirrored)[0];
  for (const p of [...after.rings[0], ...after.rings[1]]) {
    // every point's Y is the negative of SOME point in the original ring set at the same X/Z
    assert.ok([...before.rings[0], ...before.rings[1]].some((b) => Math.abs(b[0] - p[0]) < 1e-9 && Math.abs(b[1] + p[1]) < 1e-9 && Math.abs(b[2] - p[2]) < 1e-9));
  }
});

test("insertStation keeps STATIONS sorted by Z even when the inserted entry lands out of order", () => {
  const member: LoftMemberDoc = {
    NAME: "M",
    STATIONS: [
      { TYPE: "circle", X: 0, Y: 0, Z: 0, RADIUS: 1 },
      { TYPE: "circle", X: 0, Y: 0, Z: 10, RADIUS: 1 },
    ],
  };
  // Insert after index 0 (midpoint Z=5) -- already sorted, but pin the invariant explicitly.
  const next = insertStation(member, 0);
  const zs = next.STATIONS.map((s) => s.Z);
  assert.deepEqual(zs, [...zs].sort((a, b) => a - b));
  assert.deepEqual(zs, [0, 5, 10]);
});

test("setStationName sets/clears a station's NAME, no-ops when unchanged", () => {
  const member: LoftMemberDoc = { NAME: "M", STATIONS: [{ TYPE: "circle", X: 0, Y: 0, Z: 0, RADIUS: 1 }] };
  const named = setStationName(member, 0, "Keel");
  assert.equal(named.STATIONS[0].NAME, "Keel");
  assert.notEqual(named, member);
  assert.equal(setStationName(named, 0, "Keel"), named); // no-op
  assert.equal(setStationName(named, 0, "").STATIONS[0].NAME, undefined, "blank clears it");
  assert.equal(setStationName(named, 0, "  ").STATIONS[0].NAME, undefined, "whitespace-only clears it too");
  assert.equal(setStationName(member, 0, undefined), member); // already none -- no-op
  assert.equal(setStationName(member, 9, "x"), member); // out of range -- no-op
});

test("setStationIncluded flips a station's own INCLUDE, no-ops when unchanged", () => {
  const member: LoftMemberDoc = { NAME: "M", STATIONS: [{ TYPE: "circle", X: 0, Y: 0, Z: 0, RADIUS: 1 }] };
  const excluded = setStationIncluded(member, 0, false);
  assert.equal(excluded.STATIONS[0].INCLUDE, false);
  assert.notEqual(excluded, member);
  assert.equal(setStationIncluded(excluded, 0, false), excluded); // no-op
  assert.equal(setStationIncluded(member, 0, true), member); // absent INCLUDE already reads true
});

test("setMemberAxis sets LOFT_AXIS, clears it back to absent for 'Z', no-ops when unchanged", () => {
  const member: LoftMemberDoc = { NAME: "M", STATIONS: [] };
  const onY = setMemberAxis(member, "Y");
  assert.equal(onY.LOFT_AXIS, "Y");
  assert.notEqual(onY, member);
  assert.equal(setMemberAxis(onY, "Y"), onY); // no-op
  const backToZ = setMemberAxis(onY, "Z");
  assert.equal(backToZ.LOFT_AXIS, undefined, "Z (the default) is cleared, not stored literally");
  assert.equal(setMemberAxis(member, "Z"), member); // already Z (absent) -- no-op
});
