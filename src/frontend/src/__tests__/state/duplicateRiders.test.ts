// What comes along when a space is duplicated: its equipment, openings and a plugin's rows, chosen on
// the Duplicate panel (startDuplicate / applyDuplicate), and what `duplicateSelection` does for callers
// that know nothing of the panel. duplicateSlice.test.ts has the copy of a plain selection.

import assert from "node:assert/strict";
import { afterEach, beforeEach, test } from "node:test";

import type { BuilderDuplicateRider, BuilderDuplicateRiderContext } from "@/plugins/builderDuplicateRiders";
import type { BuilderRefProvider } from "@/plugins/builderRefs";

await import("../fixtures/panelRealm");

const { useCellBuilderStore } = await import("@/state/cellBuilderStore");
const { registerBuilderRefs } = await import("@/plugins/builderRefs");
const { registerBuilderDuplicateRiders, resetBuilderDuplicateRiders } = await import("@/plugins/builderDuplicateRiders");
const { movableSet, translateSelectionAlongAxis } = await import("@/components/viewer/cellbuilder/multiMove");

const st = () => useCellBuilderStore.getState();
const box = (id: string, kind: string, origin: number[], size: number[], rest: object = {}) => ({ id, name: id, kind, origin, size, params: {}, ...rest });

/** Two spaces of structure S1 side by side (A, B), one of S2 (C). A has equipment by name (pumpA) and by
 *  position only (looseA) and a door; B and C each have one named equipment. */
const CELLS = {
  A: box("A", "cell", [0, 0, 0], [4, 4, 3], { group: "S1" }),
  B: box("B", "cell", [4, 0, 0], [4, 4, 3], { group: "S1" }),
  C: box("C", "cell", [0, 0, 0], [4, 4, 3], { group: "S2" }),
  pumpA: box("pumpA", "equipment", [1, 1, 0], [1, 1, 1], { params: { SPACE_NAME: "A", STRUCTURE_NAME: "S1" } }),
  looseA: box("looseA", "equipment", [2, 2, 0], [1, 1, 1], { params: { STRUCTURE_NAME: "S1" } }),
  doorA: box("doorA", "opening", [-0.1, 1, 0], [0.2, 1, 2], { params: { SPACE_NAME: "A", SPACE_SIDE: "-X", GLOBAL_COORDS: true } }),
  pumpB: box("pumpB", "equipment", [5, 1, 0], [1, 1, 1], { params: { SPACE_NAME: "B", STRUCTURE_NAME: "S1" } }),
  pumpC: box("pumpC", "equipment", [1, 1, 0], [1, 1, 1], { params: { SPACE_NAME: "C", STRUCTURE_NAME: "S2" } }),
};
type Row = { NAME: string; SPACE_NAME: string; STRUCTURE_NAME: string };
const row = (NAME: string, SPACE_NAME: string, STRUCTURE_NAME = "S1"): Row => ({ NAME, SPACE_NAME, STRUCTURE_NAME });
const ROWS = [row("r0", "A"), row("r1", "B"), row("r2", "A"), row("r3", "C", "S2")];

const rows = () => st().docExtras.rows as Row[];
const rowsOn = (space: string) => rows().filter((r) => r.SPACE_NAME === space).map((r) => r.NAME);
const nameOf = (id: string) => st().cells[id]?.name;
const named = (name: string) => Object.values(st().cells).find((c) => c.name === name)!;
const copyNames = (ids: string[] | null | "panel") => (ids as string[]).map(nameOf).sort();

let offs: (() => void)[] = [];
beforeEach(() => {
  st().open("m", "Model", 1, { schema_version: "1.1", grid: {}, blueprint: {}, spaces: [], equipments: [] } as never);
  useCellBuilderStore.setState({
    cells: CELLS,
    groups: [{ name: "S1", blueprint: "bp" }, { name: "S2", blueprint: "bp" }],
    docExtras: { rows: ROWS },
  } as never);
});
afterEach(() => {
  offs.forEach((off) => off());
  offs = [];
  resetBuilderDuplicateRiders();
  st().close();
});

/** A rider of `rows`: a copy of each row on a copied space, of the context's structure only. */
function rowsRider(place: "append" | "after" | "first" = "append", over: Partial<BuilderDuplicateRider> = {}): BuilderDuplicateRiderContext[] {
  const applied: BuilderDuplicateRiderContext[] = [];
  const mine = (ctx: BuilderDuplicateRiderContext) => (r: Row) => ctx.spaceNameMap.has(r.SPACE_NAME) && r.STRUCTURE_NAME === ctx.structure;
  registerBuilderDuplicateRiders({
    id: "rows",
    label: "Rows",
    count: (ctx) => (ctx.docExtras.rows as Row[]).filter(mine(ctx)).length,
    apply: (ctx) => {
      applied.push(ctx);
      const from = ctx.docExtras.rows as Row[];
      const copy = (r: Row) => ({ ...r, NAME: `${r.NAME}_c`, SPACE_NAME: ctx.spaceNameMap.get(r.SPACE_NAME)! });
      const copies = from.filter(mine(ctx)).map(copy);
      if (place === "after") return { ...ctx.docExtras, rows: from.flatMap((r) => (mine(ctx)(r) ? [r, copy(r)] : [r])) };
      return { ...ctx.docExtras, rows: place === "first" ? [...copies, ...from] : [...from, ...copies] };
    },
    ...over,
  });
  return applied;
}

/** A provider of `rows` keyed by POSITION, each row drawn as its space's box, inserting a copy after its source. */
function rowsProvider(over: Partial<BuilderRefProvider> = {}): { calls: { names: string[]; args: unknown[] }[] } {
  const calls: { names: string[]; args: unknown[] }[] = [];
  offs.push(
    registerBuilderRefs({
      owner: "rows",
      project: (extras, cells) =>
        ((extras.rows as Row[]) ?? []).map((r, i) => {
          const space = Object.values(cells).find((c) => c.kind === "cell" && c.name === r.SPACE_NAME && c.group === r.STRUCTURE_NAME);
          return {
            key: `#${i}`, name: r.NAME, kindLabel: "Row", structure: r.STRUCTURE_NAME, space: space?.name,
            origin: space?.origin ?? [0, 0, 0], size: space?.size ?? [0, 0, 0],
          };
        }),
      duplicate: (...args) => {
        const [refs, context] = args;
        const from = rows();
        const picked = refs.map((r) => from[Number(r.key.slice(1))]);
        calls.push({ names: picked.map((r) => r.NAME), args });
        const copies = new Map(picked.map((r) => [r, { ...r, NAME: `${r.NAME}_p`, SPACE_NAME: context?.spaceNameMap?.get(r.SPACE_NAME) ?? r.SPACE_NAME }]));
        const next = from.flatMap((r) => (copies.has(r) ? [r, copies.get(r)!] : [r]));
        st().setDocExtra("rows", next);
        return [...copies.values()].map((c) => `#${next.indexOf(c)}`);
      },
      ...over,
    }),
  );
  return { calls };
}
const refIdOf = (name: string) => Object.values(st().refs).find((r) => r.name === name)!.id;
const selectedRefNames = () => st().selectedRefIds.map((id) => st().refs[id]?.name).sort();
/** Select, open the panel (which must open), untick `off`, apply. */
function duplicate(ids: string[], ...off: string[]): string[] | null {
  st().selectItems(ids, "only");
  assert.equal(st().startDuplicate(), "panel");
  for (const id of off) st().setDuplicateRiderEnabled(id, false);
  return st().applyDuplicate();
}
const kinds = () => st().duplicateRiderKinds().map((k) => [k.id, k.label, k.count, k.enabled]);

// --- the panel's choice ---------------------------------------------------------------------------

test("the panel lists each kind with its count, ticked: equipment by name and by position, openings, a plugin's rows", () => {
  rowsRider();
  st().selectItems(["A"], "only");
  assert.deepEqual(kinds(), [], "nothing while it is closed");
  assert.equal(st().startDuplicate(), "panel");
  assert.deepEqual(kinds(), [["equipments", "Equipments", 2, true], ["openings", "Openings", 1, true], ["rows", "Rows", 2, true]]);
});

test("everything ticked: the space, its equipment, openings and rows, all on the copy; the originals unchanged; one undo step", () => {
  rowsRider();
  const before = { cells: st().cells, rows: rows() };
  const past = st().past.length;
  const ids = duplicate(["A"]);
  assert.deepEqual(copyNames(ids), ["A_01", "doorA_01", "looseA_01", "pumpA_01"]);
  assert.equal(named("pumpA_01").params?.SPACE_NAME, "A_01");
  assert.equal(named("doorA_01").params?.SPACE_NAME, "A_01");
  assert.equal(named("looseA_01").params?.SPACE_NAME, undefined, "one that names no space still names none");
  assert.deepEqual(rowsOn("A_01"), ["r0_c", "r2_c"]);
  for (const [id, c] of Object.entries(before.cells)) assert.equal(st().cells[id], c, `${id} is untouched`);
  assert.deepEqual(rows().slice(0, 4), before.rows);

  assert.equal(st().duplicateDraft, null, "the panel closes");
  assert.deepEqual([...st().selectedCellIds].sort(), [...ids!].sort());
  assert.deepEqual(st().placingCopyIds, ids);
  assert.equal(st().gizmoMode, "translate");
  assert.equal(nameOf(st().selection!.cellId!), "A_01", "the space's copy is the primary pick");

  const after = { cells: st().cells, rows: rows() };
  assert.equal(st().past.length, past + 1);
  st().undo();
  assert.equal(st().cells, before.cells);
  assert.equal(rows(), before.rows);
  st().redo();
  assert.equal(st().cells, after.cells);
  assert.equal(rows(), after.rows);
});

for (const [off, left] of [
  ["equipments", ["A_01", "doorA_01"]],
  ["openings", ["A_01", "looseA_01", "pumpA_01"]],
  ["rows", ["A_01", "doorA_01", "looseA_01", "pumpA_01"]],
] as const) {
  test(`${off} unticked stay behind`, () => {
    const applied = rowsRider();
    assert.deepEqual(copyNames(duplicate(["A"], off)), left);
    assert.equal(applied.length, off === "rows" ? 0 : 1);
    assert.deepEqual(rowsOn("A_01"), off === "rows" ? [] : ["r0_c", "r2_c"]);
  });
}

test("ticking a kind again brings it back", () => {
  st().selectItems(["A"], "only");
  st().startDuplicate();
  st().setDuplicateRiderEnabled("openings", false);
  assert.deepEqual(st().duplicateDraft, { disabledRiders: ["openings"] });
  st().setDuplicateRiderEnabled("openings", true);
  assert.deepEqual(st().duplicateDraft, {});
});

test("cancel changes nothing: no cells, no undo step, redo and selection kept", () => {
  st().addCell("cell", [20, 0, 0], [1, 1, 1]);
  st().undo();
  st().selectItems(["A", "pumpB"], "only");
  const { cells, past, future, selection, selectedCellIds, docExtras } = st();
  assert.ok(future.length);
  st().startDuplicate();
  st().setDuplicateRiderEnabled("equipments", false);
  st().cancelDuplicate();
  const now = st();
  assert.equal(now.duplicateDraft, null);
  assert.deepEqual([now.cells, now.past, now.future, now.selection, now.selectedCellIds, now.docExtras], [cells, past, future, selection, selectedCellIds, docExtras]);
  assert.equal(st().applyDuplicate(), null, "and there is nothing to apply any more");
  assert.equal(st().cells, cells);
});

test("nothing to carry: copied at once, no panel", () => {
  useCellBuilderStore.setState({ cells: { A: CELLS.A } } as never);
  st().selectItems(["A"], "only");
  assert.deepEqual(copyNames(st().startDuplicate()), ["A_01"]);
  assert.equal(st().duplicateDraft, null);
  st().setSelection(null);
  assert.equal(st().startDuplicate(), null);
});

test("everything of the space is selected itself: nothing left to choose, so no panel", () => {
  st().selectItems(["B", "pumpB"], "only");
  assert.deepEqual(copyNames(st().startDuplicate()), ["B_01", "pumpB_01"]);
});

test("another model, or none, closes the panel", () => {
  const doc = { schema_version: "1.1", grid: {}, blueprint: {}, spaces: [], equipments: [] } as never;
  const open = () => {
    useCellBuilderStore.setState({ duplicateDraft: {} });
  };
  open();
  st().open("m", "Model", 2, doc);
  assert.equal(st().duplicateDraft, null, "the same model opened again");
  open();
  useCellBuilderStore.setState({ active: { modelId: "other", name: "Other", revision: 1 } });
  assert.equal(st().duplicateDraft, null, "swapped without open()");
  open();
  st().close();
  assert.equal(st().duplicateDraft, null);
});

test("one copy panel at a time", () => {
  st().selectItems(["A"], "only");
  st().openMirror();
  st().startDuplicate();
  assert.equal(st().mirrorDraft, null);
  st().openMirror();
  assert.equal(st().duplicateDraft, null);
});

// --- several spaces, several structures, mixed selections --------------------------------------------

test("an item two selected spaces could both claim is counted and copied once", () => {
  // By position only, with its centre on the wall A and B share.
  useCellBuilderStore.setState({ cells: { A: CELLS.A, B: CELLS.B, mid: box("mid", "equipment", [3.5, 1, 0], [1, 1, 1], { params: { STRUCTURE_NAME: "S1" } }) } } as never);
  st().selectItems(["A", "B"], "only");
  st().startDuplicate();
  assert.deepEqual(kinds(), [["equipments", "Equipments", 1, true]]);
  assert.deepEqual(copyNames(st().applyDuplicate()), ["A_01", "B_01", "mid_01"]);
});

test("spaces of several structures: a rider is called once per structure with its part of the map, and the counts summed", () => {
  const applied = rowsRider();
  st().selectItems(["A", "C", "B"], "only");
  st().startDuplicate();
  assert.deepEqual(kinds().at(-1), ["rows", "Rows", 4, true]);
  st().applyDuplicate();
  assert.deepEqual(
    applied.map((c) => [c.structure, Object.fromEntries(c.spaceNameMap)]),
    [["S1", { A: "A_01", B: "B_01" }], ["S2", { C: "C_01" }]],
  );
  assert.deepEqual([rowsOn("A_01"), rowsOn("B_01"), rowsOn("C_01")], [["r0_c", "r2_c"], ["r1_c"], ["r3_c"]]);
  assert.equal(named("pumpC_01").params?.SPACE_NAME, "C_01");
});

test("two structures with a space of the same name: everything goes to its own copy", () => {
  useCellBuilderStore.setState({
    cells: {
      A1: box("A1", "cell", [0, 0, 0], [4, 4, 3], { name: "Room", group: "S1" }),
      A2: box("A2", "cell", [0, 0, 0], [4, 4, 3], { name: "Room", group: "S2" }),
      p1: box("p1", "equipment", [1, 1, 0], [1, 1, 1], { params: { SPACE_NAME: "Room", STRUCTURE_NAME: "S1" } }),
      p2: box("p2", "equipment", [1, 1, 0], [1, 1, 1], { params: { SPACE_NAME: "Room", STRUCTURE_NAME: "S2" } }),
    },
    docExtras: { rows: [row("x1", "Room"), row("x2", "Room", "S2")] },
  } as never);
  const { calls } = rowsProvider();
  st().selectItems(["A1", "A2", "p1", refIdOf("x1"), refIdOf("x2")], "only");
  st().startDuplicate();
  st().applyDuplicate();
  assert.equal(named("p1_01").params?.SPACE_NAME, "Room_01");
  assert.equal(named("p2_01").params?.SPACE_NAME, "Room_02");
  assert.deepEqual([rowsOn("Room_01"), rowsOn("Room_02"), rowsOn("Room")], [["x1_p"], ["x2_p"], ["x1", "x2"]]);
  assert.deepEqual(calls.map((c) => c.names), [["x1"], ["x2"]]);
  assert.deepEqual(selectedRefNames(), ["x1_p", "x2_p"]);
});

test("a space and an equipment elsewhere: the panel opens, and the equipment is copied even with its kind unticked", () => {
  const ids = duplicate(["A", "pumpB"], "equipments", "openings");
  assert.deepEqual(copyNames(ids), ["A_01", "pumpB_01"]);
  assert.equal(named("pumpB_01").params?.SPACE_NAME, "B", "its own space was not copied");
});

test("a selected equipment of a selected space is copied once, with its kind ticked or not", () => {
  assert.deepEqual(copyNames(duplicate(["pumpA", "A"])), ["A_01", "doorA_01", "looseA_01", "pumpA_01"]);
  st().undo();
  assert.deepEqual(copyNames(duplicate(["pumpA", "A"], "equipments")), ["A_01", "doorA_01", "pumpA_01"]);
  assert.equal(named("pumpA_01").params?.SPACE_NAME, "A_01");
});

test("a space and a loft: the panel opens; the loft is copied whole, with a structure of its own where the engine asks for one", () => {
  useCellBuilderStore.setState({
    groups: [...st().groups, { name: "L", blueprint: "loft" }],
    engines: [{ id: "e", slug: st().selectedEngine, name: "e", description: null, revision: 1, loft_profile: { station_types: ["rectangle"], owns_structure: true, honours: [] } }],
  } as never);
  st().addLoftMember();
  const bay = st().cells[st().selection!.cellId!];
  st().setLoftMemberStructure(bay.loft!.member, "L");
  st().selectItems([bay.id], "only");
  assert.notEqual(st().startDuplicate(), "panel", "a loft alone never asks");
  st().undo();
  const ids = duplicate(["A", bay.id])!;
  const copy = st().loftMembers.find((m) => m.NAME !== bay.loft!.member)!;
  assert.equal(st().loftMembers.length, 2);
  assert.equal(copy.STRUCTURE_NAME, "L_01");
  assert.equal(ids.filter((id) => st().cells[id].kind === "loft").length, copy.STATIONS.length - 1, "every bay, once");
  assert.ok(ids.map(nameOf).includes("pumpA_01"));
});

// --- a plugin's rows: selected, covered by a rider, or both ---------------------------------------

for (const place of ["append", "after", "first"] as const) {
  test(`rows selected and covered by a rider are copied once; the rest go to the provider under the keys they have now (rider: ${place})`, () => {
    rowsRider(place);
    const { calls } = rowsProvider();
    const past = st().past.length;
    // r0 is on the copied space, so the rider copies it. r1 and r3 are not.
    duplicate(["A", refIdOf("r0"), refIdOf("r1"), refIdOf("r3")]);
    assert.deepEqual(calls.map((c) => c.names), [["r1", "r3"]]);
    assert.deepEqual(rows().map((r) => r.NAME).sort(), ["r0", "r0_c", "r1", "r1_p", "r2", "r2_c", "r3", "r3_p"]);
    assert.deepEqual(rowsOn("A"), ["r0", "r2"]);
    assert.deepEqual(rowsOn("A_01"), ["r0_c", "r2_c"]);
    assert.deepEqual(selectedRefNames(), ["r0_c", "r1_p", "r3_p"], "the copies of what was selected, by the rider or the provider");
    assert.equal(st().past.length, past + 1);
    st().undo();
    assert.deepEqual(rows(), ROWS);
    assert.deepEqual(Object.values(st().refs).map((r) => r.name), ["r0", "r1", "r2", "r3"]);
    st().redo();
    assert.equal(Object.keys(st().refs).length, 8);
  });
}

test("the rider unticked: a selected row of the copied space is the provider's, told where it goes", () => {
  rowsRider();
  const { calls } = rowsProvider();
  duplicate(["A", refIdOf("r0")], "rows");
  assert.deepEqual(calls.map((c) => c.names), [["r0"]]);
  assert.deepEqual(rowsOn("A_01"), ["r0_p"]);
  assert.deepEqual(rowsOn("A"), ["r0", "r2"]);
});

test("a rider that copies only some of the space's rows leaves the others to the provider", () => {
  const byName = (ctx: BuilderDuplicateRiderContext) => (ctx.docExtras.rows as Row[]).filter((r) => r.NAME === "r2" && ctx.spaceNameMap.has(r.SPACE_NAME));
  rowsRider("append", {
    count: (ctx) => byName(ctx).length,
    apply: (ctx) => ({ ...ctx.docExtras, rows: [...(ctx.docExtras.rows as Row[]), ...byName(ctx).map((r) => ({ ...r, SPACE_NAME: ctx.spaceNameMap.get("A")! }))] }),
  });
  const { calls } = rowsProvider();
  duplicate(["A", refIdOf("r0"), refIdOf("r2")]);
  assert.deepEqual(calls.map((c) => c.names), [["r0"]]);
  assert.deepEqual(rowsOn("A_01").sort(), ["r0_p", "r2"]);
});

test("a provider that takes one argument only, and one with no duplicate, keep working", () => {
  const seen: number[] = [];
  rowsProvider({ duplicate: (refs) => (seen.push(refs.length), []) });
  assert.deepEqual(copyNames(duplicate(["A", refIdOf("r0")])), ["A_01", "doorA_01", "looseA_01", "pumpA_01"]);
  assert.deepEqual(seen, [1]);
  st().undo();
  offs.pop()!();
  rowsProvider({ duplicate: undefined });
  duplicate(["A", refIdOf("r0")]);
  assert.deepEqual(rows(), ROWS, "no verb and no rider: the rows stay as they are");
});

test("a provider that throws does not undo the rest of the copy", () => {
  rowsProvider({ duplicate: () => { throw new Error("no"); } });
  assert.equal(duplicate(["B", refIdOf("r0")])?.length, 2);
  assert.equal(st().txDepth, 0);
});

test("no context when no space is copied", () => {
  const { calls } = rowsProvider();
  st().selectItems([refIdOf("r0")], "only");
  assert.deepEqual(st().startDuplicate(), ["rows:#1"]);
  assert.equal(calls[0].args.length, 1);
});

test("a rider that throws: 0 in count, skipped in apply, and the rest goes on", () => {
  const boom = () => { throw new Error("no"); };
  rowsRider();
  registerBuilderDuplicateRiders({ id: "bad-count", label: "Bad", count: boom, apply: (c) => c.docExtras });
  registerBuilderDuplicateRiders({ id: "bad-apply", label: "Worse", count: () => 1, apply: boom });
  registerBuilderDuplicateRiders({ id: "last", label: "Last", count: () => 1, apply: (c) => ({ ...c.docExtras, last: true }) });
  st().selectItems(["A"], "only");
  st().startDuplicate();
  assert.deepEqual(kinds().map((k) => k[0]), ["equipments", "openings", "rows", "bad-apply", "last"]);
  st().applyDuplicate();
  assert.deepEqual(rowsOn("A_01"), ["r0_c", "r2_c"]);
  assert.equal(st().docExtras.last, true);
});

// --- duplicateSelection: just the selection --------------------------------------------------------

test("duplicateSelection copies just the selection, on the copied space, and runs no rider", () => {
  const applied = rowsRider();
  const { calls } = rowsProvider();
  st().selectItems(["A", "pumpA", "doorA", refIdOf("r0")], "only");
  const ids = st().duplicateSelection()!;
  assert.deepEqual(ids.filter((id) => st().cells[id]).map(nameOf).sort(), ["A_01", "doorA_01", "pumpA_01"]);
  assert.equal(named("pumpA_01").params?.SPACE_NAME, "A_01");
  assert.equal(named("doorA_01").params?.SPACE_NAME, "A_01");
  assert.equal(st().cells.pumpA.params?.SPACE_NAME, "A");
  assert.deepEqual((calls[0].args[1] as { spaceNameMap: Map<string, string> }).spaceNameMap, new Map([["A", "A_01"]]));
  assert.deepEqual(rowsOn("A_01"), ["r0_p"]);
  assert.equal(applied.length, 0);
});

test("the panel and duplicateSelection name the copies alike", () => {
  const cellsOnly = (ids: string[] | null) => ids!.map(nameOf);
  st().selectItems(["A", "B"], "only");
  const direct = cellsOnly(st().duplicateSelection());
  st().undo();
  assert.deepEqual(cellsOnly(duplicate(["A", "B"], "equipments", "openings")), direct);
});

// --- placing the copies ---------------------------------------------------------------------------

for (const ride of [true, false]) {
  test(`a move after duplicating takes the copies only, each once (equipment and openings ${ride ? "" : "not "}moving with their space)`, () => {
    useCellBuilderStore.setState({ moveRidersWithCell: ride });
    try {
      const ids = duplicate(["A"])!;
      const start = st().cells;
      const set = movableSet(st());
      const moving = [...set.entries.map((e) => e.id), ...set.riderIds];
      assert.deepEqual([...moving].sort(), [...ids].sort());
      translateSelectionAlongAxis(1, 10);
      for (const [id, c] of Object.entries(start)) {
        assert.equal(st().cells[id].origin[1], c.origin[1] + (ids.includes(id) ? 10 : 0), c.name);
      }
    } finally {
      useCellBuilderStore.setState({ moveRidersWithCell: true });
    }
  });
}
