// Mirror: a window to pick the plane (openMirror/setMirrorDraft), Apply makes a mirrored COPY
// (incl. a mirrored space's own equipment and openings) and ends in Move exactly as
// Duplicate does; Cancel/Esc leaves no change. One undo step for the whole thing. Modelled on
// duplicateSlice.test.ts.

import assert from "node:assert/strict";
import { test, afterEach } from "node:test";

await import("../fixtures/panelRealm");

const { useCellBuilderStore } = await import("@/state/cellBuilderStore");
const { registerBuilderMirrorRiders, resetBuilderMirrorRiders } = await import("@/plugins/builderMirrorRiders");
const { memberToBands } = await import("@/utils/cellbuilder/loft");

afterEach(() => resetBuilderMirrorRiders());

const st = () => useCellBuilderStore.getState();

function model() {
  useCellBuilderStore.setState({
    active: { modelId: "m", name: "demo/demo", revision: 1 },
    cells: {
      room: { id: "room", name: "Room", kind: "cell", group: "Hull", origin: [0, 0, 0], size: [4, 4, 3] },
      pump: { id: "pump", name: "Pump", kind: "equipment", origin: [1, 1, 0], size: [1, 1, 1], rotation: [10, 20, 30], params: {} },
    },
    groups: [{ name: "Hull", blueprint: "bp" }],
    loftMembers: [],
    activeGroup: null,
    selection: null,
    selectedCellIds: [],
    selectedRefIds: [],
    placingCopyIds: null,
    mirrorDraft: null,
  } as never);
  const s = useCellBuilderStore.getState();
  s.insertOpeningOnFace("room", 0, "door"); // +X wall
  s.insertOpeningOnFace("room", 1, "door"); // -X wall
}

const opening = (side: "X" | "-X") => Object.values(st().cells).find((c) => c.kind === "opening" && c.params?.SPACE_SIDE === side)!;

test("openMirror seeds a default draft for the selection; false with nothing selected", () => {
  model();
  st().setSelection(null);
  assert.equal(st().openMirror(), false);
  assert.equal(st().mirrorDraft, null);

  st().selectItems(["room"], "only");
  assert.equal(st().openMirror(), true);
  assert.deepEqual(st().mirrorDraft, { axis: 0, planeMode: "centre", offset: 0 });
});

test("setMirrorDraft patches the open draft; no-op when the panel is closed", () => {
  model();
  st().setMirrorDraft({ axis: 1 }); // panel not open yet
  assert.equal(st().mirrorDraft, null);

  st().selectItems(["room"], "only");
  st().openMirror();
  st().setMirrorDraft({ axis: 2, offset: 1.5 });
  assert.deepEqual(st().mirrorDraft, { axis: 2, planeMode: "centre", offset: 1.5 });
});

test("cancelMirror (Esc) leaves no change at all", () => {
  model();
  st().selectItems(["room"], "only");
  st().openMirror();
  st().setMirrorDraft({ axis: 1, planeMode: "custom", offset: 99 });
  const past = st().past.length;
  const cellsBefore = Object.keys(st().cells).length;

  st().cancelMirror();

  assert.equal(st().mirrorDraft, null);
  assert.equal(Object.keys(st().cells).length, cellsBefore, "no cell added");
  assert.equal(st().past.length, past, "no undo step for opening/editing/cancelling the panel");
});

test("applyMirror mirrors the space about a custom plane, incl. its equipment AND openings, one undo step", () => {
  model();
  const plusXBefore = { ...opening("X") };
  const minusXBefore = { ...opening("-X") };
  const pumpBefore = { ...st().cells.pump };
  const past = st().past.length;

  st().selectItems(["room"], "only"); // the space alone -- its riders are not independently selected
  st().openMirror();
  st().setMirrorDraft({ axis: 0, planeMode: "custom", offset: 10 }); // plane at X = 10

  const ids = st().applyMirror();

  assert.ok(ids && ids.length === 4, "the space, its equipment and both of its openings: 4 copies");
  assert.equal(st().mirrorDraft, null, "the panel closes");
  assert.equal(st().past.length, past + 1, "one undo step for the space and everything it carried");

  // The space: far face (x=4) reflects to 2*10-4=16, so the new origin is 2*10-(0+4)=16.
  const roomCopy = Object.values(st().cells).find((c) => c.name === "Room_01")!;
  assert.deepEqual(roomCopy.origin, [16, 0, 0]);
  assert.deepEqual(roomCopy.size, [4, 4, 3]);

  // The equipment: position mirrors the same way; rotation about the OTHER two axes negates.
  const pumpCopy = Object.values(st().cells).find((c) => c.name === "Pump_01")!;
  assert.equal(pumpCopy.origin[0], 2 * 10 - (pumpBefore.origin[0] + pumpBefore.size[0]));
  assert.deepEqual(pumpCopy.rotation, [10, -20, -30]);

  // Both openings: position mirrors the same way, SPACE_SIDE flips (an X-axis mirror flips an
  // X-axis side), and SPACE_NAME is retargeted to the COPY's own name, never the original's.
  // ids (new copies only) excludes the two untouched originals, so matching by id is unambiguous
  // even though a flipped SPACE_SIDE now reads the same as an untouched opening on the other side.
  const plusXCopy = ids!.map((id) => st().cells[id]).find((c) => c.kind === "opening" && c.params?.SPACE_SIDE === "-X")!;
  assert.equal(plusXCopy.origin[0], 2 * 10 - (plusXBefore.origin[0] + plusXBefore.size[0]));
  assert.equal(plusXCopy.params?.SPACE_NAME, "Room_01");
  const minusXCopy = ids!.map((id) => st().cells[id]).find((c) => c.kind === "opening" && c.params?.SPACE_SIDE === "X")!;
  assert.equal(minusXCopy.origin[0], 2 * 10 - (minusXBefore.origin[0] + minusXBefore.size[0]));
  assert.equal(minusXCopy.params?.SPACE_NAME, "Room_01");

  // Selected and armed to Move, exactly as Duplicate ends.
  assert.deepEqual(st().selectedCellIds.sort(), ids!.sort());
  assert.equal(st().gizmoMode, "translate");
  assert.deepEqual(st().placingCopyIds?.sort(), ids!.sort());

  // The originals are entirely untouched.
  assert.deepEqual(st().cells.room.origin, [0, 0, 0]);
  assert.deepEqual(st().cells.pump, pumpBefore);
});

test("undo reverts the mirrored space and everything it carried, in one step", () => {
  model();
  const cellCountBefore = Object.keys(st().cells).length;
  st().selectItems(["room"], "only");
  st().openMirror();
  st().setMirrorDraft({ axis: 0, planeMode: "custom", offset: 10 });
  st().applyMirror();
  assert.equal(Object.keys(st().cells).length, cellCountBefore + 4);

  st().undo();
  assert.equal(Object.keys(st().cells).length, cellCountBefore, "every copy gone in one undo");
  assert.deepEqual(st().cells.room.origin, [0, 0, 0]);
});

test("mirroring about the selection's own centre lands the copy exactly on top (ready to drag away)", () => {
  model();
  st().selectItems(["room"], "only");
  st().openMirror(); // default draft: axis X, planeMode centre
  st().applyMirror();
  const roomCopy = Object.values(st().cells).find((c) => c.name === "Room_01")!;
  assert.deepEqual(roomCopy.origin, [0, 0, 0], "a box mirrored about its own centre maps onto itself");
  assert.deepEqual(roomCopy.size, [4, 4, 3]);
});

test("applyMirror with nothing selected (or a stale selection) returns null and opens no transaction", () => {
  model();
  st().setSelection(null);
  st().selectItems([], "only");
  assert.equal(st().openMirror(), false);
  // Calling applyMirror with no draft open at all:
  const past = st().past.length;
  assert.equal(st().applyMirror(), null);
  assert.equal(st().past.length, past);
});

test("mirroring equipment selected on its own (without its space) copies just the equipment", () => {
  model();
  st().selectItems(["pump"], "only");
  st().openMirror();
  st().setMirrorDraft({ axis: 0, planeMode: "custom", offset: 10 });
  const ids = st().applyMirror();
  assert.equal(ids?.length, 1);
  assert.equal(st().cells[ids![0]].kind, "equipment");
  assert.equal(Object.values(st().cells).filter((c) => c.kind === "cell").length, 1, "no space was copied");
});

test("mirrorRiderKinds: the builtin Equipments/Openings kinds are present with counts, default ticked", () => {
  model();
  st().selectItems(["room"], "only");
  st().openMirror();
  const kinds = st().mirrorRiderKinds();
  const equip = kinds.find((k) => k.id === "equipments")!;
  const open = kinds.find((k) => k.id === "openings")!;
  assert.equal(equip.count, 1);
  assert.equal(equip.enabled, true);
  assert.equal(open.count, 2);
  assert.equal(open.enabled, true);
});

test("mirrorRiderKinds: empty while the panel is closed", () => {
  model();
  st().selectItems(["room"], "only");
  assert.deepEqual(st().mirrorRiderKinds(), []);
});

test("setMirrorRiderEnabled: unticking 'equipments' leaves the pump out of the mirror and off the kind list", () => {
  model();
  st().selectItems(["room"], "only");
  st().openMirror();
  st().setMirrorRiderEnabled("equipments", false);
  assert.deepEqual(st().mirrorDraft?.disabledRiders, ["equipments"]);
  assert.equal(st().mirrorRiderKinds().find((k) => k.id === "equipments")!.enabled, false);

  st().setMirrorDraft({ axis: 0, planeMode: "custom", offset: 10 });
  const ids = st().applyMirror();
  assert.ok(ids && ids.length === 3, "the space and its two openings, but NOT the pump");
  assert.equal(ids!.map((id) => st().cells[id].kind).filter((k) => k === "equipment").length, 0);
});

test("setMirrorRiderEnabled toggled back on re-includes the kind", () => {
  model();
  st().selectItems(["room"], "only");
  st().openMirror();
  st().setMirrorRiderEnabled("openings", false);
  st().setMirrorRiderEnabled("openings", true);
  assert.equal(st().mirrorDraft?.disabledRiders, undefined, "ticking every kind back on clears the list entirely");
});

test("a registered plugin mirror rider's apply() runs in the SAME undo step as the mirror", () => {
  model();
  let seenStructure: string | null | undefined;
  let seenSpaceMap: Map<string, string> | undefined;
  const off = registerBuilderMirrorRiders({
    id: "test-config",
    label: "Test config",
    count: (c) => (c.spaceNameMap.has("Room") ? 1 : 0),
    apply: (c) => {
      seenStructure = c.structure;
      seenSpaceMap = new Map(c.spaceNameMap);
      return { ...c.docExtras, testConfig: [{ NAME: "row1", SPACE_NAME: c.spaceNameMap.get("Room") }] };
    },
  });
  try {
    st().selectItems(["room"], "only");
    st().openMirror();
    const kinds = st().mirrorRiderKinds();
    assert.equal(kinds.find((k) => k.id === "test-config")?.count, 1, "the panel shows the plugin kind, ticked by default");

    const past = st().past.length;
    st().setMirrorDraft({ axis: 0, planeMode: "custom", offset: 10 });
    st().applyMirror();

    assert.equal(st().past.length, past + 1, "still one undo step for the mirror AND the rider's docExtras patch");
    assert.deepEqual(st().docExtras.testConfig, [{ NAME: "row1", SPACE_NAME: "Room_01" }]);
    assert.equal(seenStructure, "Hull");
    assert.deepEqual(seenSpaceMap && [...seenSpaceMap], [["Room", "Room_01"]]);

    st().undo();
    assert.deepEqual(st().docExtras.testConfig, undefined, "the rider's patch is undone with the rest of the mirror");
  } finally {
    off();
  }
});

test("unticking a plugin rider's kind skips its apply()", () => {
  model();
  let applied = false;
  const off = registerBuilderMirrorRiders({
    id: "test-config",
    label: "Test config",
    count: (c) => (c.spaceNameMap.has("Room") ? 1 : 0),
    apply: (c) => {
      applied = true;
      return { ...c.docExtras, testConfig: [{ NAME: "row1" }] };
    },
  });
  try {
    st().selectItems(["room"], "only");
    st().openMirror();
    st().setMirrorRiderEnabled("test-config", false);
    st().setMirrorDraft({ axis: 0, planeMode: "custom", offset: 10 });
    st().applyMirror();
    assert.equal(applied, false);
    assert.equal(st().docExtras.testConfig, undefined);
  } finally {
    off();
  }
});

// --- mirroring a loft member (previously refused entirely) -----------------

function loftModel() {
  const member = {
    NAME: "Riser",
    STRUCTURE_NAME: "Hull",
    STATIONS: [
      { TYPE: "circle" as const, X: 0, Y: 0, Z: 0, RADIUS: 1 },
      { TYPE: "circle" as const, X: 0, Y: 0, Z: 4, RADIUS: 1 },
    ],
  };
  const cells: Record<string, unknown> = {};
  for (const band of memberToBands(member)) {
    cells[band.cellName] = { id: band.cellName, name: band.cellName, kind: "loft", loft: band, origin: [0, 0, 0], size: [2, 2, 4], params: {} };
  }
  useCellBuilderStore.setState({
    active: { modelId: "m", name: "demo/demo", revision: 1 },
    cells,
    groups: [{ name: "Hull", blueprint: "bp" }],
    loftMembers: [member],
    activeGroup: null,
    selection: null,
    selectedCellIds: [],
    selectedRefIds: [],
    placingCopyIds: null,
    mirrorDraft: null,
  } as never);
}

const bandId = () => Object.values(st().cells).find((c) => c.kind === "loft")!.id;

test("openMirror accepts a loft-only selection (it used to refuse one entirely)", () => {
  loftModel();
  st().selectItems([bandId()], "only");
  assert.equal(st().openMirror(), true);
});

test("applyMirror on a loft band mirrors the WHOLE member (PLACEMENT reflected; STATIONS/STRUCTURE_NAME untouched) under a new name", () => {
  loftModel();
  st().selectItems([bandId()], "only");
  st().openMirror();
  st().setMirrorDraft({ axis: 0, planeMode: "custom", offset: 10 }); // plane at world X = 10
  const before = st().loftMembers[0];
  const ids = st().applyMirror();
  assert.ok(ids && ids.length === 1, "one new bay cell (the mirrored member's one bay)");

  assert.equal(st().loftMembers.length, 2);
  const copy = st().loftMembers.find((m) => m.NAME !== "Riser")!;
  assert.ok(copy, "a new, distinctly-named member");
  assert.equal(copy.NAME, "Riser_01");
  assert.deepEqual(copy.STATIONS, before.STATIONS, "stations untouched -- the reflection lives in PLACEMENT alone");
  assert.equal(copy.STRUCTURE_NAME, "Hull", "stays in the same structure, as a mirrored space keeps its own group");

  // The copy's band is reflected across world X = 10: a station centred at X=0 reflects to X=20.
  const copyRing = memberToBands(copy)[0].rings[0];
  for (const [x] of copyRing) assert.ok(Math.abs(x - 20) < 1e-6 || x > 15); // on/around the mirrored circle

  // Selected and armed for a move, exactly as Duplicate arms it.
  assert.deepEqual(st().selectedCellIds, ids);
  assert.equal(st().gizmoMode, "translate");
});

test("applyMirror on a loft selection is undoable in one step", () => {
  loftModel();
  st().selectItems([bandId()], "only");
  st().openMirror();
  st().setMirrorDraft({ axis: 0, planeMode: "custom", offset: 10 });
  const pastBefore = st().past.length;
  st().applyMirror();
  assert.equal(st().loftMembers.length, 2);
  assert.equal(st().past.length, pastBefore + 1);
  st().undo();
  assert.equal(st().loftMembers.length, 1);
});

test("applyMirror on a loft member whose engine owns one structure per member gets its OWN new structure, the same way duplicate does", () => {
  loftModel();
  useCellBuilderStore.setState({
    groups: [{ name: "Hull", blueprint: "bp", origin: [5, 0, 0], include: false, MODEL_INPUT: "excel" }],
    engines: [{ id: "adapy-default", slug: "adapy-default", name: "adapy-default", description: null, revision: 1, loft_profile: { station_types: ["rectangle", "circle"], owns_structure: true, honours: [] } }],
  } as never);
  st().selectItems([bandId()], "only");
  st().openMirror();
  st().setMirrorDraft({ axis: 0, planeMode: "custom", offset: 10 });
  const groupsBefore = st().groups.length;
  const ids = st().applyMirror();
  assert.ok(ids && ids.length === 1);

  const copy = st().loftMembers.find((m) => m.NAME !== "Riser")!;
  assert.ok(copy);
  assert.notEqual(copy.STRUCTURE_NAME, "Hull", "never shares the original's structure");
  assert.equal(st().groups.length, groupsBefore + 1, "a fresh structure for the mirrored copy");
  const newGroup = st().groups.find((g) => g.name === copy.STRUCTURE_NAME)!;
  assert.ok(newGroup);
  assert.equal(newGroup.blueprint, "bp", "same blueprint as the original's structure");
  assert.deepEqual(newGroup.origin, [5, 0, 0], "copies the source group's origin");
  assert.equal(newGroup.include, false, "copies the source group's include");
  assert.equal(newGroup.MODEL_INPUT, "excel", "copies a non-normalised extra column too");
});
