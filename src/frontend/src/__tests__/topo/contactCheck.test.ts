// Contacts and crevices between bodies (utils/partition/contactCheck.ts): the shared synthetic cases
// (also run by the Python mirror, tests/clash/test_crevices.py) and the engine-column plumbing.
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { describe, it } from "node:test";

import { acuteBetween, creviceOptions, findCrevices, findFaceContacts, mmPerUnit, planarFaces, soupOf, splitConvexColumns, type BodySoup, type Vec3 } from "@/utils/partition/contactCheck";

interface BoxSpec {
  min: number[];
  max: number[];
  rotate_y_deg?: number;
  pivot?: number[];
}
type BodySpec = { name: string } & (BoxSpec | { boxes: BoxSpec[] });
interface Case {
  name: string;
  bodies: BodySpec[];
  joints?: { bodies: string[]; locator: Vec3 }[];
  expect: Record<string, unknown>[];
  contacts: number;
}

const fixture = JSON.parse(readFileSync(new URL("./fixtures/crevice_cases.json", import.meta.url), "utf8")) as { options: { max_gap_mm: number; max_angle_deg: number }; cases: Case[] };

/** A body as a triangle soup, outward-facing: a box, optionally turned about y round a pivot, or several. */
function boxSoup(b: BodySpec): BodySoup {
  return { name: b.name, positions: new Float32Array("boxes" in b ? b.boxes.flatMap(boxPositions) : boxPositions(b)) };
}

function boxPositions(b: BoxSpec): number[] {
  const [x0, y0, z0] = b.min;
  const [x1, y1, z1] = b.max;
  const v: Vec3[] = [0, 1, 2, 3, 4, 5, 6, 7].map((i) => [i & 1 ? x1 : x0, i & 2 ? y1 : y0, i & 4 ? z1 : z0]);
  const quads = [[0, 2, 3, 1], [4, 5, 7, 6], [0, 1, 5, 4], [2, 6, 7, 3], [0, 4, 6, 2], [1, 3, 7, 5]];
  const th = ((b.rotate_y_deg ?? 0) * Math.PI) / 180;
  const p = b.pivot ?? [0, 0, 0];
  const rot = ([x, y, z]: Vec3): Vec3 => {
    const dx = x - p[0];
    const dz = z - p[2];
    return [p[0] + dx * Math.cos(th) + dz * Math.sin(th), y, p[2] - dx * Math.sin(th) + dz * Math.cos(th)];
  };
  const pos: number[] = [];
  for (const [a, bb, c, d] of quads) for (const k of [a, bb, c, a, c, d]) pos.push(...rot(v[k]));
  return pos;
}

const close = (a: number | null, b: number, tol: number, what: string) => assert.ok(a !== null && Math.abs(a - b) <= tol, `${what}: ${a} != ${b}`);
const opts = creviceOptions(1000, { maxGapMm: fixture.options.max_gap_mm, maxAngleDeg: fixture.options.max_angle_deg });

describe("contactCheck: shared crevice cases", () => {
  for (const c of fixture.cases) {
    it(c.name, () => {
      const bodies = c.bodies.map(boxSoup);
      // A body pair has no first and second: the same crevices whichever is given first.
      for (const given of [bodies, [...bodies].reverse()]) {
        const got = findCrevices(given, opts, undefined, c.joints ?? []).sort((x, y) => x.location[1] - y.location[1]);
        assert.equal(got.length, c.expect.length, JSON.stringify(got.map((g) => [g.kind, g.gap, g.angleDeg])));
        c.expect.forEach((e, i) => {
          assert.equal(got[i].kind, e.kind);
          assert.deepEqual([...got[i].bodies], given.map((b) => b.name).filter((n) => (e.bodies as string[]).includes(n)));
          if (typeof e.gap === "number") close(got[i].gap, e.gap, 1e-6, "gap");
          if (typeof e.area === "number") close(got[i].area, e.area, 1e-4, "area");
          if (typeof e.angle_deg === "number") close(got[i].angleDeg, e.angle_deg, 1e-3, "angle");
          if (typeof e.length === "number") close(got[i].length, e.length, 1e-4, "length");
          if (Array.isArray(e.location)) e.location.forEach((x, k) => close(got[i].location[k], x, 1e-4, "location"));
        });
      }
      assert.equal(findFaceContacts(bodies, opts).length, c.contacts);
    });
  }
});

describe("contactCheck: details", () => {
  it("puts a gap crevice's location at mid-gap over the overlap", () => {
    const [cr] = findCrevices(fixture.cases[3].bodies.map(boxSoup), opts);
    close(cr.location[0], 0.75, 1e-5, "x");
    close(cr.location[2], 0.0105, 1e-5, "z");
    assert.equal(cr.triangles.length % 9, 0);
    assert.ok(cr.triangles.length > 0);
  });

  it("puts an acute crevice on its touching line", () => {
    const [cr] = findCrevices(fixture.cases[4].bodies.map(boxSoup), opts);
    close(cr.location[0], 0, 1e-6, "x");
    close(cr.location[2], 0, 1e-6, "z");
    assert.equal(cr.segment.length, 6);
  });

  it("draws a tilted gap halfway between the two faces", () => {
    const tilted = fixture.cases.find((c) => c.name === "gap_measured_over_the_overlap")!;
    const [cr] = findCrevices(tilted.bodies.map(boxSoup), opts);
    for (let i = 0; i < cr.triangles.length; i += 3) {
      const above = 0.001 + (cr.triangles[i] - 0.9) * Math.tan(Math.PI / 180);
      close(cr.triangles[i + 2], 0.01 + above / 2, 1e-5, "z");
    }
  });

  it("does not take crossing faces for an acute crevice", () => {
    const fa = planarFaces(boxSoup({ name: "A", min: [-1, -1, -0.01], max: [1, 1, 0] }).positions, 1e-6).find((f) => f.n[2] > 0.9)!;
    const s = Math.sin((10 * Math.PI) / 180);
    const c = Math.cos((10 * Math.PI) / 180);
    // A face tilted 10 degrees through the line x = 0, on both sides of it.
    const fb = planarFaces(new Float32Array([-c, -1, s, c, 1, -s, c, -1, -s, -c, -1, s, -c, 1, s, c, 1, -s]), 1e-6)[0];
    assert.equal(acuteBetween(fa, fb, opts), null);
  });

  it("reads the units of the report frame", () => {
    assert.equal(mmPerUnit("m"), 1000);
    assert.equal(mmPerUnit("mm"), 1);
    assert.equal(mmPerUnit(undefined), 1000);
    assert.equal(creviceOptions(1).maxGap, 3);
    close(creviceOptions(1000).maxGap, 0.003, 1e-12, "max gap");
    assert.equal(creviceOptions(1000).maxAngleDeg, 30);
  });

  it("builds the engine's soup with local triangle indices", () => {
    const s = soupOf(fixture.cases[0].bodies.map(boxSoup));
    assert.deepEqual(Array.from(s.vertexOffsets), [0, 36, 72]);
    assert.deepEqual(Array.from(s.triangleOffsets), [0, 12, 24]);
    assert.equal(s.triangles[36], 0);
  });

  it("splits the engine's rows into contacts and the near pairs", () => {
    const raw = {
      pairs: new Uint32Array([0, 1, 1, 2]),
      near1: new Float64Array([0, 0, 0, 1, 1, 1]),
      near2: new Float64Array([0, 0, 0, 1, 1, 1.002]),
      penetrationDepth: new Float64Array([-0.001, 0.002]),
      contactArea: new Float64Array([0.5, 0]),
      patchOffsets: new Uint32Array([0, 1, 1]),
      patchPointOffsets: new Uint32Array([0, 3]),
      patchPoints1: new Float64Array([0, 0, 0, 1, 0, 0, 0, 1, 0]),
    };
    const { contacts, nearPairs } = splitConvexColumns(raw, ["A", "B", "C"], 1e-5);
    assert.equal(contacts.length, 1);
    assert.equal(contacts[0].kind, "overlap");
    assert.deepEqual([...contacts[0].bodies], ["A", "B"]);
    assert.equal(contacts[0].area, 0.5);
    assert.equal(contacts[0].segment.length, 18);
    assert.deepEqual(nearPairs, [[0, 1], [1, 2]]);
  });
});
