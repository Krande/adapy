// Following a plugin's refs through rows being added to its lists, where a ref's key may be the
// row's position (state/cellbuilder/refCopies.ts).

import assert from "node:assert/strict";
import { test } from "node:test";

import { followRefs, pairSpaceCopies } from "@/state/cellbuilder/refCopies";
import type { BuilderRef } from "@/state/cellbuilder/refsSlice";

/** Refs of a list of rows, each keyed by its position. */
const refsOf = (rows: { name: string; space?: string; x?: number; kind?: string }[]): BuilderRef[] =>
  rows.map((r, i) => ({
    id: `rows:#${i}`, owner: "rows", key: `#${i}`, name: r.name, kindLabel: r.kind ?? "Row", space: r.space,
    origin: [r.x ?? 0, 0, 0], size: [1, 1, 1], include: true, look: "box", edit: { move: true, resize: false, rename: false, remove: false },
  }));
const ids = (m: Map<string, BuilderRef>) => Object.fromEntries([...m].map(([id, r]) => [id, r.id]));

test("appended rows leave every key as it was", () => {
  const before = refsOf([{ name: "a", space: "S1" }, { name: "b", space: "S2" }]);
  const after = refsOf([{ name: "a", space: "S1" }, { name: "b", space: "S2" }, { name: "a", space: "S3" }]);
  const { now, added } = followRefs(before, after);
  assert.deepEqual(ids(now), { "rows:#0": "rows:#0", "rows:#1": "rows:#1" });
  assert.deepEqual(added.map((r) => r.id), ["rows:#2"]);
});

test("a row put in before another moves its key: the row is followed, not the key", () => {
  const before = refsOf([{ name: "a", space: "S1" }, { name: "b", space: "S2" }]);
  const after = refsOf([{ name: "a", space: "S3" }, { name: "a", space: "S1" }, { name: "b", space: "S2" }]);
  const { now, added } = followRefs(before, after);
  assert.deepEqual(ids(now), { "rows:#0": "rows:#1", "rows:#1": "rows:#2" });
  assert.deepEqual(added.map((r) => r.id), ["rows:#0"]);
});

test("a row whose space now reads as the copied one, in the same place, is still the same row", () => {
  const { now, added } = followRefs(refsOf([{ name: "a", space: "S1" }]), refsOf([{ name: "a", space: "S2" }, { name: "c", space: "S2" }]));
  assert.deepEqual(ids(now), { "rows:#0": "rows:#0" });
  assert.deepEqual(added.map((r) => r.name), ["c"]);
});

test("a row that cannot be recognised among added ones is left out, not guessed at", () => {
  const { now } = followRefs(refsOf([{ name: "a" }]), refsOf([{ name: "x" }, { name: "y" }]));
  assert.equal(now.size, 0);
});

test("copies on a space are paired by box and kind, then in order; a kind that was not copied has none", () => {
  const on = refsOf([{ name: "a", x: 0 }, { name: "b", x: 5 }, { name: "m", kind: "Mark" }]);
  const pairs = pairSpaceCopies(on, refsOf([{ name: "b_2", x: 5 }, { name: "a_2", x: 9 }]));
  assert.deepEqual(ids(pairs), { "rows:#1": "rows:#0", "rows:#0": "rows:#1" });
});
