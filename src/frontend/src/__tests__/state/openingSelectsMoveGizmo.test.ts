// After inserting a door/window/hatch, the new opening is selected AND the gizmo switches
// straight to Move -- the same pair the context menu's own "Move" item sets -- so the usual next
// step (nudge it into its exact spot) needs no extra click.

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
  equipments: [],
  openings: [],
} as unknown as ProceduralDoc;

const st = () => useCellBuilderStore.getState();
const space = () => Object.values(st().cells).find((c) => c.kind === "cell")!;
const added = () => Object.values(st().cells).find((c) => c.kind === "opening")!;

for (const subtype of ["door", "window", "opening"] as const) {
  test(`inserting a ${subtype} selects it and switches to the Move gizmo`, () => {
    st().open("m", "Model", 1, doc);
    // Face 3 = -Y (vertical) for door/window; face 4 = +Z (roof) for the hatch ("opening").
    st().insertOpeningOnFace(space().id, subtype === "opening" ? 4 : 3, subtype);
    const o = added();
    assert.deepEqual(st().selection, { kind: "cell", cellId: o.id }, "the new opening is selected");
    assert.equal(st().gizmoMode, "translate", "the gizmo switches to Move");
    assert.equal(st().gizmoAxisLock, null, "no axis lock carried over");
  });
}
