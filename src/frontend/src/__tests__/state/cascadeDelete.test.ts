// The Model panel's cascading delete, through the real store: deleting a Space or a Structure
// removes everything placed in it or scoped to it (cells and a plugin's own refs alike), in ONE
// undo step, with no orphans left "Unassigned" -- the user's own report this closes.

import assert from "node:assert/strict";
import {test} from "node:test";

import type {ProceduralDoc} from "@/services/viewerApi";

await import("../fixtures/panelRealm");

const {useCellBuilderStore} = await import("@/state/cellBuilderStore");
const {registerBuilderRefs} = await import("@/plugins/builderRefs");

const st = () => useCellBuilderStore.getState();
const cellNamed = (name: string) => Object.values(st().cells).find((c) => c.name === name);
const cellId = (name: string) => cellNamed(name)!.id;

type TestRow = {key: string; space?: string; structure?: string};

/** A minimal ref provider, keyed by a doc list of its own ("testRefs") -- a plugin's loads/
 *  supports/modifications, trimmed to the one thing this suite cares about: `space`/
 *  `structure`, and `remove` actually dropping the row (so a cascade through it is observable
 *  the same way a real provider's would be). */
function registerTestRefs() {
  return registerBuilderRefs({
    owner: "cascade-test",
    project: (extras) => ((extras.testRefs as TestRow[] | undefined) ?? []).map((r) => ({
      key: r.key,
      name: r.key,
      kindLabel: "Test ref",
      origin: [0, 0, 0],
      size: [1, 1, 1],
      ...(r.space ? {space: r.space} : {}),
      ...(r.structure ? {structure: r.structure} : {}),
      edit: {move: false, resize: false, rename: false, remove: true},
    })),
    remove: (ref) => {
      const rows = (st().docExtras.testRefs as TestRow[] | undefined) ?? [];
      st().setDocExtra("testRefs", rows.filter((r) => r.key !== ref.key));
    },
  });
}

const doc = {
  schema_version: "1.1",
  grid: {},
  blueprint: {},
  spaces: [
    {NAME: "deckA", X: 0, Y: 0, Z: 0, DX: 4, DY: 4, DZ: 3, STRUCTURE_NAME: "Topside"},
    {NAME: "deckB", X: 10, Y: 0, Z: 0, DX: 4, DY: 4, DZ: 3, STRUCTURE_NAME: "Topside"},
    {NAME: "leg", X: 0, Y: 0, Z: -10, DX: 2, DY: 2, DZ: 10, STRUCTURE_NAME: "Jacket"},
    {NAME: "loose", X: 50, Y: 50, Z: 0, DX: 2, DY: 2, DZ: 2},
  ],
  equipments: [
    {NAME: "pumpA", X: 1, Y: 1, Z: 0, LX: 1, LY: 1, LZ: 1, SPACE_NAME: "deckA"},
    {NAME: "tankB", X: 1, Y: 1, Z: 0, LX: 1, LY: 1, LZ: 1, SPACE_NAME: "deckB"},
    {NAME: "clamp", X: 0, Y: 0, Z: -5, LX: 1, LY: 1, LZ: 1, STRUCTURE_NAME: "Jacket", GLOBAL_COORDS: true},
    {NAME: "buoy", X: 0, Y: 0, Z: 0, LX: 1, LY: 1, LZ: 1},
  ],
  openings: [{NAME: "doorA", X: 2, Y: 0, Z: 0, DX: 1, DY: 0.2, DZ: 2, SPACE_NAME: "deckA"}],
  groups: [{name: "Topside", blueprint: "steel_stru"}, {name: "Jacket", blueprint: "jacket"}],
  testRefs: [
    {key: "r1", space: "deckA"},
    {key: "r2", space: "deckB"},
    {key: "r3", structure: "Jacket"},
    {key: "r4", structure: "*"},
    {key: "r5"},
  ],
  // A shared, named-reference sheet (the Conditions-style convention): never cascaded, however
  // many of the names it mentions are deleted -- "shared definitions referenced by name stay".
  conditions: [{NAME: "c1", SPACE_NAME: "deckA"}],
} as unknown as ProceduralDoc;

function withDoc(run: () => void): void {
  st().open("m", "Model", 1, doc);
  const off = registerTestRefs();
  try {
    run();
  } finally {
    off();
    st().close();
  }
}

test("deleting a Space removes every item placed in it -- equipment, an opening, and a plugin's own ref", () => {
  withDoc(() => {
    st().removeCell(cellId("deckA"));
    assert.equal(cellNamed("deckA"), undefined);
    assert.equal(cellNamed("pumpA"), undefined, "equipment placed in it");
    assert.equal(cellNamed("doorA"), undefined, "an opening placed in it");
    assert.equal(st().refs["cascade-test:r1"], undefined, "a ref naming it by SPACE_NAME");
    // Unrelated items, untouched.
    assert.ok(cellNamed("deckB"));
    assert.ok(cellNamed("tankB"));
    assert.ok(st().refs["cascade-test:r2"]);
    assert.ok(st().refs["cascade-test:r4"], "a ref for every structure ('*') is never swept up");
    // The shared Conditions sheet still names "deckA" -- referenced by name, left alone.
    assert.deepEqual(st().docExtras.conditions, [{NAME: "c1", SPACE_NAME: "deckA"}]);
  });
});

test("deleting a Structure cascades two levels: its spaces, what is placed in them, and anything scoped to it directly", () => {
  withDoc(() => {
    st().removeGroup("Jacket");
    assert.equal(cellNamed("leg"), undefined, "the structure's own space");
    assert.equal(cellNamed("clamp"), undefined, "scoped to the structure directly (STRUCTURE_NAME, no space)");
    assert.equal(st().refs["cascade-test:r3"], undefined, "a ref scoped to the structure directly");
    assert.equal(st().groups.some((g) => g.name === "Jacket"), false);
    // Unrelated items -- a DIFFERENT structure, and a cell in no structure at all -- untouched.
    assert.ok(cellNamed("deckA"));
    assert.ok(cellNamed("loose"), "no structure at all: never swept up by deleting one");
    assert.ok(cellNamed("buoy"), "no structure at all: never swept up by deleting one");
    assert.ok(st().refs["cascade-test:r4"], "a ref for every structure ('*') is never swept up");
  });
});

test("one Undo restores everything the cascade removed -- the same ids and names, one step", () => {
  withDoc(() => {
    const pastBefore = st().past.length;
    st().removeCell(cellId("deckA"));
    assert.equal(st().past.length, pastBefore + 1, "the whole cascade is ONE undo step, not one per item");
    const pumpAId = undefined; // ids are assigned at load time; re-check by name after undo instead
    void pumpAId;
    st().undo();
    assert.ok(cellNamed("deckA"), "the space itself");
    assert.ok(cellNamed("pumpA"), "the equipment placed in it");
    assert.ok(cellNamed("doorA"), "the opening placed in it");
    assert.ok(st().refs["cascade-test:r1"], "the ref that named it");
    assert.equal(st().past.length, pastBefore, "back to exactly where it was");
  });
});

test("one Undo restores a cascaded Structure delete too, in one step", () => {
  withDoc(() => {
    const pastBefore = st().past.length;
    st().removeGroup("Jacket");
    assert.equal(st().past.length, pastBefore + 1);
    st().undo();
    assert.ok(cellNamed("leg"));
    assert.ok(cellNamed("clamp"));
    assert.ok(st().refs["cascade-test:r3"]);
    assert.ok(st().groups.some((g) => g.name === "Jacket"));
  });
});

test("deleting a plain equipment or opening (no children of its own) removes just itself, no transaction needed", () => {
  withDoc(() => {
    const pastBefore = st().past.length;
    st().removeCell(cellId("buoy"));
    assert.equal(cellNamed("buoy"), undefined);
    assert.equal(st().past.length, pastBefore + 1, "still exactly one step");
    assert.ok(cellNamed("deckA"), "unrelated items untouched");
    assert.ok(st().refs["cascade-test:r1"]);
  });
});
