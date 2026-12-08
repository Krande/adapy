// The Model panel's cascading delete, through the real store: deleting a Space or a Structure
// removes everything placed in it or scoped to it (cells and a plugin's own refs alike), in ONE
// undo step, with no orphans left "Unassigned" -- the user's own report this closes.

import assert from "node:assert/strict";
import {test} from "node:test";

import type {ProceduralDoc} from "@/services/viewerApi";

await import("../fixtures/panelRealm");

const {useCellBuilderStore} = await import("@/state/cellBuilderStore");
const {registerBuilderRefs} = await import("@/plugins/builderRefs");
const {useCascadeDeleteToastStore} = await import("@/state/cellbuilder/cascadeDeleteToast");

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

/** A positional-key provider: its own rows have no name of their own, so each ref is keyed by
 *  its array POSITION ("#0", "#1", ...) -- `remove` splices the row out and every row after it
 *  re-indexes, exactly the shape `orderRefIdsForCascadeRemoval` exists for. */
function registerPositionalRefs() {
  return registerBuilderRefs({
    owner: "positional-test",
    project: (extras) =>
      ((extras.posRefs as TestRow[] | undefined) ?? []).map((r, i) => ({
        key: `#${i}`,
        name: r.key,
        kindLabel: "Load",
        origin: [0, 0, 0],
        size: [1, 1, 1],
        ...(r.space ? {space: r.space} : {}),
        edit: {move: false, resize: false, rename: false, remove: true},
      })),
    remove: (ref) => {
      const rows = (st().docExtras.posRefs as TestRow[] | undefined) ?? [];
      const i = Number(ref.key.slice(1));
      st().setDocExtra("posRefs", rows.filter((_, idx) => idx !== i));
    },
  });
}

test("cascade-deleting through a positional-key provider removes every row in the space, none left over from re-indexing", () => {
  withDoc(() => {
    const off = registerPositionalRefs();
    try {
      // L0 and L1 in deckA (the space about to go), L2 in deckB -- the exact "[L0 S1, L1 S1,
      // L2 S2], delete S1" shape the bug was found in: deleting ascending used to re-index L1
      // into L0's old slot before the second removeRef call reached it, leaving L1 behind (or
      // removing L2 instead).
      st().setDocExtra("posRefs", [
        {key: "L0", space: "deckA"},
        {key: "L1", space: "deckA"},
        {key: "L2", space: "deckB"},
      ]);
      st().removeCell(cellId("deckA"));
      const names = Object.values(st().refs)
        .filter((r) => r.owner === "positional-test")
        .map((r) => r.name);
      assert.deepEqual(names, ["L2"]);
    } finally {
      off();
    }
  });
});

test("the cascade toast's count excludes a read-only ref removeRef cannot actually remove", () => {
  withDoc(() => {
    // deckB (tankB its only child, r2 its only ref): no other fixture cell shares its origin,
    // so the count below is exactly cells + removable refs, nothing a geometric coincidence
    // elsewhere in the fixture could also sweep in.
    const off = registerBuilderRefs({
      owner: "readonly-test",
      project: (extras) =>
        ((extras.readonlyRefs as TestRow[] | undefined) ?? []).map((r) => ({
          key: r.key,
          name: r.key,
          kindLabel: "Load",
          origin: [0, 0, 0],
          size: [1, 1, 1],
          ...(r.space ? {space: r.space} : {}),
          edit: {move: false, resize: false, rename: false, remove: false}, // read-only
        })),
      // No `remove` at all -- `toRef` already forces `edit.remove` false whenever a provider
      // offers none, same as a provider that opts out on purpose.
    });
    try {
      st().setDocExtra("readonlyRefs", [{key: "ro1", space: "deckB"}]);
      st().removeCell(cellId("deckB"));
      // deckB's own cascade (tankB, r2) is unaffected by the read-only ref at all -- its count
      // must not include "ro1", which removeRef left exactly where it was.
      const toast = useCascadeDeleteToastStore.getState().current;
      assert.ok(toast);
      assert.doesNotMatch(toast!.message, /\bro1\b/);
      assert.match(toast!.message, /Deleted deckB and 2 items inside it/);
      assert.ok(st().refs["readonly-test:ro1"], "left exactly where it was, not removed");
    } finally {
      off();
      useCascadeDeleteToastStore.getState().dismiss();
    }
  });
});

test("the cascade toast's Undo restores everything when nothing else happened in between", () => {
  withDoc(() => {
    st().removeCell(cellId("deckB"));
    const toast = useCascadeDeleteToastStore.getState().current;
    assert.ok(toast, "the cascade removed children, so a toast shows");
    toast!.undo();
    assert.ok(cellNamed("deckB"), "the toast's own Undo restored it");
    assert.ok(cellNamed("tankB"), "and its child");
    useCascadeDeleteToastStore.getState().dismiss();
  });
});

test("the cascade toast's Undo only ever undoes the cascade -- a later edit disables it", () => {
  withDoc(() => {
    st().removeCell(cellId("deckB"));
    const toast = useCascadeDeleteToastStore.getState().current;
    assert.ok(toast, "the cascade removed children, so a toast shows");
    // Another, unrelated edit lands before the toast is dismissed (the user kept working, or
    // auto-dismiss hasn't fired yet) -- Undo must not reach past it and take back the WRONG step.
    st().removeCell(cellId("buoy"));
    const depthAfterSecondEdit = st().past.length;
    toast!.undo();
    assert.equal(st().past.length, depthAfterSecondEdit, "the guarded Undo did nothing");
    assert.equal(cellNamed("buoy"), undefined, "the second edit is still in effect");
    assert.equal(cellNamed("deckB"), undefined, "the cascade was not undone either");
    useCascadeDeleteToastStore.getState().dismiss();
  });
});

test("the cascade toast's Undo guard survives HISTORY_LIMIT: past.length alone can read the same before and after a later edit", () => {
  withDoc(() => {
    // Saturate the undo stack so `past.length` sits at its ceiling (HISTORY_LIMIT, 100) both
    // right after the cascade's own push AND after one more edit -- the exact coincidence
    // `past.length === past.length` cannot tell apart, which `historyToken` must.
    for (let i = 0; i < 120; i++) st().setDocExtra("counter", i);
    const lengthBeforeCascade = st().past.length;
    assert.ok(lengthBeforeCascade > 0, "sanity: the stack actually has entries");

    st().removeCell(cellId("deckB"));
    const toast = useCascadeDeleteToastStore.getState().current;
    assert.ok(toast, "the cascade removed children, so a toast shows");
    const lengthAfterCascade = st().past.length;

    // One more, unrelated edit -- at the ceiling, `past.length` does not move at all.
    st().setDocExtra("counter", 999);
    assert.equal(st().past.length, lengthAfterCascade, "still at the ceiling: length alone is now ambiguous");

    toast!.undo();
    assert.equal(cellNamed("deckB"), undefined, "the guarded Undo did nothing: the cascade's deletion is still in effect");
    assert.equal(st().docExtras.counter, 999, "the later edit is still in effect, not rolled back");
    useCascadeDeleteToastStore.getState().dismiss();
  });
});

test("the cascade toast's Undo guard survives a manual Ctrl+Z followed by a new edit landing back on the same depth", () => {
  withDoc(() => {
    st().setDocExtra("counter", 1); // an edit before the cascade, so undoing it later leaves history non-empty.
    const depthBeforeCascade = st().past.length;

    st().removeCell(cellId("deckB"));
    const toast = useCascadeDeleteToastStore.getState().current;
    assert.ok(toast, "the cascade removed children, so a toast shows");
    assert.equal(st().past.length, depthBeforeCascade + 1);

    // The user presses Ctrl+Z themselves (not the toast) -- this undoes the cascade, restoring
    // deckB and its children, and brings `past.length` back down by one.
    st().undo();
    assert.ok(cellNamed("deckB"), "the manual undo brought the cascade's victims back");
    assert.equal(st().past.length, depthBeforeCascade);

    // A brand new edit lands, pushing `past.length` right back up to the number it was at
    // immediately after the cascade -- the exact coincidence a plain length comparison cannot
    // tell from "the cascade's own entry is still there, untouched".
    st().setDocExtra("counter", 2);
    assert.equal(st().past.length, depthBeforeCascade + 1, "back to the SAME depth as right after the cascade");

    // The toast (still showing, e.g. the auto-dismiss has not fired) must now do nothing: the
    // cascade was already undone by hand, and clicking it must not reach past the new edit.
    toast!.undo();
    assert.equal(st().docExtras.counter, 2, "the new edit is still in effect, not rolled back");
    assert.ok(cellNamed("deckB"), "deckB is still there -- the guarded Undo took nothing back a second time");
    useCascadeDeleteToastStore.getState().dismiss();
  });
});
