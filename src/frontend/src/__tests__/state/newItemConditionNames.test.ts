// Batch 6: a brand-new equipment or opening gets CONDITION_NAMES ["*"] (built in every
// condition), never blank. A UI plugin's own Conditions rule (custom-ui's conditionScope.ts;
// this repo only carries the column) reads a blank CONDITION_NAMES as "built only while the
// item's structure has no active condition" -- right for an Excel import that left it blank on
// purpose, wrong for one just placed in the viewer while its structure already has a condition
// active: it would show ticked yet be left out of the build, greyed, with no CONDITION_NAMES
// field to explain why. A copy (Duplicate, Mirror) must NOT get this default: it keeps its
// source's own value, whatever that is.

import assert from "node:assert/strict";
import { test } from "node:test";

import type { ProceduralDoc } from "@/services/viewerApi";

await import("../fixtures/panelRealm");

const { useCellBuilderStore } = await import("@/state/cellBuilderStore");

const doc = {
  schema_version: "1.1",
  grid: {},
  blueprint: {},
  spaces: [{ NAME: "deck", X: 0, Y: 0, Z: 0, DX: 5.2, DY: 7.8, DZ: 3.9 }],
  equipments: [{ NAME: "Pump_01", SPACE_NAME: "deck", GLOBAL_COORDS: true, X: 1, Y: 1, Z: 0, LX: 1, LY: 1, LZ: 1, CONDITION_NAMES: ["loaded"] }],
  openings: [],
} as unknown as ProceduralDoc;

const st = () => useCellBuilderStore.getState();
const space = () => Object.values(st().cells).find((c) => c.kind === "cell")!;
const cellNamed = (name: string) => Object.values(st().cells).find((c) => c.name === name)!;
const lastOfKind = (kind: string) => Object.values(st().cells).filter((c) => c.kind === kind).pop()!;

function withModel(run: () => void): void {
  st().open("m", "Model", 1, doc);
  try {
    run();
  } finally {
    st().close();
  }
}

test("addCell: a new equipment defaults to CONDITION_NAMES [\"*\"]", () => {
  withModel(() => {
    st().addCell("equipment", [2, 2, 0], [1, 1, 1], space().group);
    const eq = lastOfKind("equipment");
    assert.deepEqual(eq.params.CONDITION_NAMES, ["*"]);
  });
});

test("addCell: a new opening defaults to CONDITION_NAMES [\"*\"]", () => {
  withModel(() => {
    st().addCell("opening", [0, 0, 0], [0.3, 1.3, 2.6], space().group);
    const op = lastOfKind("opening");
    assert.deepEqual(op.params.CONDITION_NAMES, ["*"]);
  });
});

test("insertEquipmentIntoCell: a new equipment seated on a cell defaults to CONDITION_NAMES [\"*\"]", () => {
  withModel(() => {
    st().insertEquipmentIntoCell({ equipmentId: null, cellId: space().id, surface: "floor", side: "bottom" });
    const eq = lastOfKind("equipment");
    assert.deepEqual(eq.params.CONDITION_NAMES, ["*"]);
  });
});

test("insertEquipmentIntoCell: RE-seating an EXISTING equipment does not touch its CONDITION_NAMES", () => {
  withModel(() => {
    const e1 = cellNamed("Pump_01").id;
    st().insertEquipmentIntoCell({ equipmentId: e1, cellId: space().id, surface: "floor", side: "bottom" });
    assert.deepEqual(st().cells[e1].params.CONDITION_NAMES, ["loaded"], "kept its own value, not reset to *");
  });
});

test("insertEquipmentAtLocal: a new equipment defaults to CONDITION_NAMES [\"*\"]", () => {
  withModel(() => {
    st().insertEquipmentAtLocal(space().id, [1, 1]);
    const eq = lastOfKind("equipment");
    assert.deepEqual(eq.params.CONDITION_NAMES, ["*"]);
  });
});

test("insertOpeningOnFace: a new door defaults to CONDITION_NAMES [\"*\"]", () => {
  withModel(() => {
    st().insertOpeningOnFace(space().id, 3, "door");
    const op = lastOfKind("opening");
    assert.deepEqual(op.params.CONDITION_NAMES, ["*"]);
  });
});

test("Duplicate keeps the source equipment's own CONDITION_NAMES, not the new-item default", () => {
  withModel(() => {
    const e1 = cellNamed("Pump_01").id;
    st().selectItems([e1], "only");
    const ids = st().duplicateSelection();
    assert.ok(ids && ids.length === 1);
    const copy = st().cells[ids![0]];
    assert.equal(copy.kind, "equipment");
    assert.deepEqual(copy.params.CONDITION_NAMES, ["loaded"], "Duplicate copies the source's value verbatim");
  });
});
