import assert from "node:assert/strict";
import {test} from "node:test";

import type {BuilderCell} from "@/state/cellbuilder/types";
import type {BuilderRef} from "@/state/cellbuilder/refsSlice";
import type {CellGroup} from "@/utils/cellbuilder/groups";
import {
  cellIdsForSpace,
  cellIdsForStructure,
  loftMemberNamesForStructure,
  orderRefIdsForCascadeRemoval,
  refIdsForSpace,
  refIdsForStructure,
  spaceNamesInStructure,
} from "@/utils/cellbuilder/cascadeDelete";

// The Model panel's cascading delete, pure half: no orphans left behind by deleting a Space or
// a Structure. Mirrors modelTree.test.ts's own fixture shape.

// Distinct, non-overlapping boxes throughout -- `itemCell`'s geometric fallback (no SPACE_NAME
// at all) would otherwise match any cell sitting at the same default origin as another's box,
// which is exactly the false "placed in" this fixture must NOT produce for "buoy"/"loose".
const box = (id: string, kind: BuilderCell["kind"], origin: [number, number, number], extra: Partial<BuilderCell> = {}): BuilderCell => ({
  id,
  name: id,
  kind,
  origin,
  size: [1, 1, 1],
  params: {},
  ...extra,
});

const groups: CellGroup[] = [
  {name: "Topside", blueprint: "steel_stru"},
  {name: "Jacket", blueprint: "jacket"},
];

const cells: Record<string, BuilderCell> = Object.fromEntries(
  [
    box("deckA", "cell", [0, 0, 0], {size: [4, 4, 3], group: "Topside"}),
    box("deckB", "cell", [10, 0, 0], {size: [4, 4, 3], group: "Topside"}),
    box("leg", "cell", [0, 0, -30], {size: [2, 2, 10], group: "Jacket"}),
    box("loose", "cell", [50, 50, 0]), // no structure at all
    box("pumpA", "equipment", [1, 1, 0], {params: {SPACE_NAME: "deckA"}}),
    box("tankB", "equipment", [11, 1, 0], {params: {SPACE_NAME: "deckB"}}),
    box("doorA", "opening", [2, 0, 0], {params: {SPACE_NAME: "deckA"}}),
    box("clamp", "equipment", [60, 60, 0], {params: {STRUCTURE_NAME: "Jacket"}}), // scoped to Jacket, no space
    box("buoy", "equipment", [-20, -20, 0]), // in no structure, no space, and nowhere near any box
    box("riser_bay0", "loft", [0, 0, -30], {
      size: [1, 1, 5],
      loft: {member: "riser", bay: 0, bandCount: 1, cellName: "riser_bay0", rings: [[], []], stationLo: {TYPE: "circle"}, stationHi: {TYPE: "circle"}, excludeFaces: []} as never,
    }),
  ].map((c) => [c.id, c]),
);
const loftMembers = [{NAME: "riser", STRUCTURE_NAME: "Jacket"}];

const ref = (id: string, extra: Partial<BuilderRef> = {}): BuilderRef => ({
  id,
  owner: "p",
  key: id,
  name: id,
  kindLabel: "Load",
  origin: [0, 0, 0],
  size: [1, 1, 1],
  include: true,
  look: "box",
  edit: {move: false, resize: false, rename: false, remove: true},
  ...extra,
});
const refs: Record<string, BuilderRef> = Object.fromEntries(
  [
    ref("r1", {space: "deckA"}), // in deckA
    ref("r2", {space: "deckB"}), // in deckB (Topside, but a different space)
    ref("r3", {structure: "Jacket"}), // scoped to Jacket directly, no space
    ref("r4", {structure: "*"}), // every structure -- must survive any single deletion
    ref("r5", {space: "leg"}), // in Jacket's own space "leg"
    ref("r6"), // unrelated, no space or structure at all
  ].map((r) => [r.id, r]),
);

test("cellIdsForSpace: the space itself plus everything placed in it (SPACE_NAME, or geometrically)", () => {
  assert.deepEqual([...cellIdsForSpace(cells, cells.deckA)].sort(), ["deckA", "doorA", "pumpA"]);
  assert.deepEqual([...cellIdsForSpace(cells, cells.deckB)].sort(), ["deckB", "tankB"]);
});

test("cellIdsForSpace: just itself for a non-space cell -- nothing can be 'placed in' equipment or an opening", () => {
  assert.deepEqual([...cellIdsForSpace(cells, cells.pumpA)], ["pumpA"]);
});

test("cellIdsForStructure: its spaces, what is placed in them, and anything scoped to it directly -- one pass", () => {
  assert.deepEqual([...cellIdsForStructure(cells, groups, loftMembers, "Topside")].sort(), ["deckA", "deckB", "doorA", "pumpA", "tankB"]);
  assert.deepEqual([...cellIdsForStructure(cells, groups, loftMembers, "Jacket")].sort(), ["clamp", "leg", "riser_bay0"]);
});

test("cellIdsForStructure: 'loose' and 'buoy' (no structure at all) are never swept into either", () => {
  const topside = cellIdsForStructure(cells, groups, loftMembers, "Topside");
  const jacket = cellIdsForStructure(cells, groups, loftMembers, "Jacket");
  assert.equal(topside.has("loose"), false);
  assert.equal(topside.has("buoy"), false);
  assert.equal(jacket.has("loose"), false);
  assert.equal(jacket.has("buoy"), false);
});

test("loftMemberNamesForStructure: by the member's own STRUCTURE_NAME, never a band cell's", () => {
  assert.deepEqual(loftMemberNamesForStructure(loftMembers, "Jacket"), ["riser"]);
  assert.deepEqual(loftMemberNamesForStructure(loftMembers, "Topside"), []);
});

test("spaceNamesInStructure: the NAMEs (not ids) of a structure's own spaces", () => {
  assert.deepEqual(spaceNamesInStructure(cells, "Topside"), new Set(["deckA", "deckB"]));
  assert.deepEqual(spaceNamesInStructure(cells, "Jacket"), new Set(["leg"]));
});

test("refIdsForSpace: by the ref's own .space field, whatever kind drew it (a volume or a face/side slab)", () => {
  assert.deepEqual(refIdsForSpace(refs, "deckA"), ["r1"]);
  assert.deepEqual(refIdsForSpace(refs, "deckB"), ["r2"]);
  assert.deepEqual(refIdsForSpace(refs, "no-such-space"), []);
});

test("refIdsForSpace: a same-named space in a different structure is not swept up (deleting A/deck keeps B/deck's loads)", () => {
  const crossRefs: Record<string, BuilderRef> = Object.fromEntries(
    [
      ref("a-deck-load", {space: "deck", structure: "A"}),
      ref("b-deck-load", {space: "deck", structure: "B"}),
      ref("unscoped-deck-load", {space: "deck"}), // blank structure resolves to whichever is asked
      ref("any-deck-load", {space: "deck", structure: "*"}), // "*" resolves too
    ].map((r) => [r.id, r]),
  );
  assert.deepEqual(
    [...refIdsForSpace(crossRefs, "deck", "A")].sort(),
    ["a-deck-load", "any-deck-load", "unscoped-deck-load"],
  );
  assert.deepEqual(
    [...refIdsForSpace(crossRefs, "deck", "B")].sort(),
    ["any-deck-load", "b-deck-load", "unscoped-deck-load"],
  );
});

test("refIdsForStructure: scoped to it directly, or placed in one of its own spaces -- never '*' (every structure)", () => {
  const jacketSpaces = spaceNamesInStructure(cells, "Jacket");
  assert.deepEqual([...refIdsForStructure(refs, "Jacket", jacketSpaces)].sort(), ["r3", "r5"]);
  const topsideSpaces = spaceNamesInStructure(cells, "Topside");
  assert.deepEqual([...refIdsForStructure(refs, "Topside", topsideSpaces)].sort(), ["r1", "r2"]);
});

test("refIdsForStructure: a ref for every structure ('*') is never swept up by deleting just one", () => {
  const jacketSpaces = spaceNamesInStructure(cells, "Jacket");
  assert.ok(!refIdsForStructure(refs, "Jacket", jacketSpaces).includes("r4"));
});

test("refIdsForStructure: a same-named space in a different structure is not swept up either", () => {
  // Jacket's own "leg" collides in name with a space of the same name under a second,
  // unrelated structure "Other" -- its ref must survive deleting Jacket.
  const crossCells: Record<string, BuilderCell> = {
    ...cells,
    otherLeg: box("otherLeg", "cell", [200, 200, -30], {size: [2, 2, 10], group: "Other"}),
  };
  const crossRefs: Record<string, BuilderRef> = {
    ...refs,
    r7: ref("r7", {space: "leg", structure: "Other"}), // the OTHER structure's own "leg"
  };
  const jacketSpaces = spaceNamesInStructure(crossCells, "Jacket");
  assert.deepEqual([...refIdsForStructure(crossRefs, "Jacket", jacketSpaces)].sort(), ["r3", "r5"]);
});

test("orderRefIdsForCascadeRemoval: a positional-key provider is removed DESCENDING, so a later row is never shifted under a pending id", () => {
  // A fake positional-key provider: three loads in two spaces, keyed by their array position
  // ("#0".."#2") the way a provider with no name of its own for each row would. Deleting S1
  // must remove L0 and L1 (both in S1) while L2 (in S2) survives -- the regression this guards
  // is deleting ascending, which (once the provider's own project() re-indexes after the first
  // removal) ends up deleting L0 and L2 instead, or leaving L1 behind.
  const posRefs: Record<string, BuilderRef> = Object.fromEntries(
    [
      ref("pos:#0", {owner: "pos", key: "#0", name: "L0", space: "S1"}),
      ref("pos:#1", {owner: "pos", key: "#1", name: "L1", space: "S1"}),
      ref("pos:#2", {owner: "pos", key: "#2", name: "L2", space: "S2"}),
    ].map((r) => [r.id, r]),
  );
  const toRemove = refIdsForSpace(posRefs, "S1");
  assert.deepEqual([...toRemove].sort(), ["pos:#0", "pos:#1"]);

  const ordered = orderRefIdsForCascadeRemoval(posRefs, toRemove);
  assert.deepEqual([...ordered], ["pos:#1", "pos:#0"]); // highest position first

  // Simulate the provider: removing re-indexes whatever remains, keyed fresh by position.
  let state = [
    {key: "#0", name: "L0", space: "S1"},
    {key: "#1", name: "L1", space: "S1"},
    {key: "#2", name: "L2", space: "S2"},
  ];
  const removeByKey = (key: string) => {
    const i = state.findIndex((r) => r.key === key);
    if (i < 0) return; // a stale id after re-indexing -- the bug this guards against
    state = state.filter((_, idx) => idx !== i).map((r, idx) => ({...r, key: `#${idx}`}));
  };
  for (const id of ordered) removeByKey(id.split(":")[1]);
  assert.deepEqual(state.map((r) => r.name), ["L2"]); // L0 and L1 gone, L2 kept
});
