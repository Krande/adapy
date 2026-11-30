// Equipment and openings riding along with their space: on a MOVE every one of the space's
// openings follows (not only its equipment, as before); on a RESIZE only the openings on the one
// dragged side shift — the opposite side's own face did not move. Both are one undo step, same
// as a move/resize that carries nothing. See utils/cellbuilder/spaceRiders.ts, cellsSlice.ts
// (moveCellAndRiders, resizeCellWithOpenings).

import assert from "node:assert/strict";
import { test } from "node:test";

await import("../fixtures/panelRealm");

const { useCellBuilderStore } = await import("@/state/cellBuilderStore");
const { equipmentRiders, openingRiders, openingRidersOnSide } = await import("@/utils/cellbuilder/spaceRiders");

function model() {
  useCellBuilderStore.setState({
    active: { modelId: "m", name: "demo/demo", revision: 1 },
    cells: {
      room: { id: "room", name: "Room", kind: "cell", group: "Hull", origin: [0, 0, 0], size: [4, 4, 3] },
      pump: { id: "pump", name: "Pump", kind: "equipment", origin: [1, 1, 0], size: [1, 1, 1], params: {} },
    },
    groups: [{ name: "Hull", blueprint: "bp" }],
    loftMembers: [],
    activeGroup: null,
    selection: null,
    selectedCellIds: [],
    placingCopyIds: null,
  } as never);
  const st = useCellBuilderStore.getState();
  // A door on the +X wall (face 0) and one on the -X wall (face 1): opposite sides.
  st.insertOpeningOnFace("room", 0, "door");
  st.insertOpeningOnFace("room", 1, "door");
}

const st = () => useCellBuilderStore.getState();
const doorOn = (side: "X" | "-X") =>
  Object.values(st().cells).find((c) => c.kind === "opening" && c.params?.SPACE_SIDE === side)!;

test("equipmentRiders/openingRiders: everything belonging to the space, by structure/SPACE_NAME", () => {
  model();
  const room = st().cells.room;
  assert.deepEqual(equipmentRiders(st(), room), ["pump"]);
  const openings = openingRiders(st(), room);
  assert.equal(openings.size, 2);
  const plusX = doorOn("X");
  const minusX = doorOn("-X");
  assert.equal(openings.get(plusX.id), 0, "BOX_FACE_SIDES index for +X");
  assert.equal(openings.get(minusX.id), 1, "BOX_FACE_SIDES index for -X");
  assert.deepEqual(openingRidersOnSide(st(), room, 0), [plusX.id]);
  assert.deepEqual(openingRidersOnSide(st(), room, 1), [minusX.id]);
});

test("equipmentRiders: a unit seated onto the ROOF rides along too, by its own SPACE_NAME, not geometry", () => {
  // Reproduces the report "mirroring a space mirrors its openings but not its equipments":
  // equipment seated onto a roof (or hung below a floor) has its centre OUTSIDE the host
  // cell's box on purpose (placeInCell's "top"/"bottom" sides) -- a pure centre-inside-the-box
  // rule missed it even though its SPACE_NAME names this room.
  model();
  const room = st().cells.room;
  useCellBuilderStore.setState({
    cells: {
      ...st().cells,
      fan: {
        id: "fan",
        name: "Fan",
        kind: "equipment",
        // Sits ON TOP of the room's roof (z = room top = 3): its centre (z=3.5) is above the
        // room's own Z range [0,3], so the old geometric-only rule never matched it.
        origin: [1, 1, 3],
        size: [1, 1, 1],
        params: { SPACE_NAME: "Room", SPACE_LOC: "ROOF" },
      },
    },
  } as never);
  const ids = equipmentRiders(st(), room);
  assert.ok(ids.includes("fan"), "the roof-mounted unit rides with its named space");
  assert.ok(ids.includes("pump"), "the geometric (unnamed) unit still rides too");
});

test("equipmentRiders: a unit named to a DIFFERENT space never falls back to this one's geometry", () => {
  model();
  const room = st().cells.room;
  useCellBuilderStore.setState({
    cells: {
      ...st().cells,
      // Geometrically inside "room", but explicitly seated elsewhere: must not ride with "room".
      elsewhere: {
        id: "elsewhere",
        name: "Elsewhere",
        kind: "equipment",
        origin: [1, 1, 0],
        size: [1, 1, 1],
        params: { SPACE_NAME: "SomeOtherRoom" },
      },
    },
  } as never);
  assert.ok(!equipmentRiders(st(), room).includes("elsewhere"));
});

test("moveCellAndRiders: a move carries the equipment AND every opening, in one undo step", () => {
  model();
  const plusX = doorOn("X");
  const minusX = doorOn("-X");
  const pumpStart = [...st().cells.pump.origin];
  const plusXStart = [...st().cells[plusX.id].origin];
  const minusXStart = [...st().cells[minusX.id].origin];
  const pastBefore = st().past.length;

  st().moveCellAndRiders("room", [10, 5, 0], ["pump"], [plusX.id, minusX.id]);

  assert.deepEqual(st().cells.room.origin, [10, 5, 0]);
  // Every rider moved by the same delta (+10, +5, 0) as the space.
  assert.deepEqual(st().cells.pump.origin, [pumpStart[0] + 10, pumpStart[1] + 5, pumpStart[2]]);
  assert.deepEqual(st().cells[plusX.id].origin, [plusXStart[0] + 10, plusXStart[1] + 5, plusXStart[2]]);
  assert.deepEqual(st().cells[minusX.id].origin, [minusXStart[0] + 10, minusXStart[1] + 5, minusXStart[2]]);
  // SPACE_NAME/SPACE_SIDE still agree with the moved space (rehomed against the new position).
  assert.equal(st().cells[plusX.id].params?.SPACE_SIDE, "X");
  assert.equal(st().cells[minusX.id].params?.SPACE_SIDE, "-X");
  assert.equal(st().past.length, pastBefore + 1, "one undo step for the space plus every rider");

  st().undo();
  assert.deepEqual(st().cells.room.origin, [0, 0, 0]);
  assert.deepEqual(st().cells.pump.origin, pumpStart);
  assert.deepEqual(st().cells[plusX.id].origin, plusXStart);
  assert.deepEqual(st().cells[minusX.id].origin, minusXStart);
});

test("translateCellAlongAxis (the Blender G,X,2,Enter numeric nudge): a move carries the equipment AND every opening too", () => {
  // A door added through a row menu's own side item ("Add door (+X side)") -- which goes
  // through this same insertOpeningOnFace -- was not carried when its space moved by typing a
  // distance into the gizmo HUD's locked-axis field (CellBuilderGizmoHud.tsx ->
  // translateCellAlongAxis), even though the identical drag/modal-move paths
  // (moveCellAndRiders) already carry it. The opening's own SPACE_NAME/SPACE_SIDE were never
  // the problem -- translateCellAlongAxis simply never looked at riders at all.
  model();
  const plusX = doorOn("X");
  const minusX = doorOn("-X");
  const pumpStart = [...st().cells.pump.origin];
  const plusXStart = [...st().cells[plusX.id].origin];
  const minusXStart = [...st().cells[minusX.id].origin];

  st().translateCellAlongAxis("room", 1, 2); // 2 m along Y, as the e2e scenario does

  assert.deepEqual(st().cells.room.origin, [0, 2, 0]);
  assert.deepEqual(st().cells.pump.origin, [pumpStart[0], pumpStart[1] + 2, pumpStart[2]], "the equipment rode along");
  assert.deepEqual(st().cells[plusX.id].origin, [plusXStart[0], plusXStart[1] + 2, plusXStart[2]], "the +X door rode along");
  assert.deepEqual(st().cells[minusX.id].origin, [minusXStart[0], minusXStart[1] + 2, minusXStart[2]], "the -X door rode along");
  // SPACE_NAME/SPACE_SIDE still agree with the moved space.
  assert.equal(st().cells[plusX.id].params?.SPACE_SIDE, "X");
  assert.equal(st().cells[minusX.id].params?.SPACE_SIDE, "-X");

  st().undo();
  assert.deepEqual(st().cells.room.origin, [0, 0, 0]);
  assert.deepEqual(st().cells.pump.origin, pumpStart);
  assert.deepEqual(st().cells[plusX.id].origin, plusXStart);
  assert.deepEqual(st().cells[minusX.id].origin, minusXStart);
});

test("translateCellAlongAxis: with 'Move equipment and openings with the space' off, a move carries nothing", () => {
  model();
  const plusX = doorOn("X");
  const pumpStart = [...st().cells.pump.origin];
  const plusXStart = [...st().cells[plusX.id].origin];

  useCellBuilderStore.setState({ moveRidersWithCell: false } as never);
  st().translateCellAlongAxis("room", 1, 2);

  assert.deepEqual(st().cells.room.origin, [0, 2, 0], "the space itself still moves");
  assert.deepEqual(st().cells.pump.origin, pumpStart, "its equipment does not follow");
  assert.deepEqual(st().cells[plusX.id].origin, plusXStart, "nor its door");

  useCellBuilderStore.setState({ moveRidersWithCell: true } as never);
});

test("resizeCellWithOpenings (applyFaceExtension): only the DRAGGED side's opening shifts", () => {
  model();
  const plusX = doorOn("X");
  const minusX = doorOn("-X");
  const plusXStart = [...st().cells[plusX.id].origin];
  const minusXStart = [...st().cells[minusX.id].origin];
  const pastBefore = st().past.length;

  // Extend the +X face (faceIndex 0) outward by 1 m: that face moves from x=4 to x=5.
  st().applyFaceExtension("room", 0, 1);

  assert.deepEqual(st().cells.room.size, [5, 4, 3], "the space grew along +X");
  assert.deepEqual(st().cells.room.origin, [0, 0, 0], "a positive face's drag never moves the origin");
  assert.equal(st().cells[plusX.id].origin[0], plusXStart[0] + 1, "the +X door shifted with its face");
  assert.deepEqual(st().cells[minusX.id].origin, minusXStart, "the -X door's own face never moved: untouched");
  assert.equal(st().past.length, pastBefore + 1, "one undo step for the resize and the opening it carried");

  st().undo();
  assert.deepEqual(st().cells.room.size, [4, 4, 3]);
  assert.deepEqual(st().cells[plusX.id].origin, plusXStart);
  assert.deepEqual(st().cells[minusX.id].origin, minusXStart);
});

test("resizeCellWithOpenings (setEdgeLength): the positive face's own opening shifts, the negative one's does not", () => {
  model();
  const plusX = doorOn("X");
  const minusX = doorOn("-X");
  const plusXStart = [...st().cells[plusX.id].origin];
  const minusXStart = [...st().cells[minusX.id].origin];

  // setEdgeLength keeps the origin fixed -- so, like applyFaceExtension(+X), it is the +X
  // face that moves.
  st().setEdgeLength("room", 0, 6);

  assert.deepEqual(st().cells.room.size, [6, 4, 3]);
  assert.equal(st().cells[plusX.id].origin[0], plusXStart[0] + 2, "the +X face moved by 2 (4 -> 6)");
  assert.deepEqual(st().cells[minusX.id].origin, minusXStart);
});

test("resizeCellWithOpenings: with 'Move equipment and openings with the space' off, a resize carries nothing", () => {
  model();
  const plusX = doorOn("X");
  const minusX = doorOn("-X");
  const plusXStart = [...st().cells[plusX.id].origin];
  const minusXStart = [...st().cells[minusX.id].origin];

  useCellBuilderStore.setState({ moveRidersWithCell: false } as never);
  st().applyFaceExtension("room", 0, 1);

  assert.deepEqual(st().cells.room.size, [5, 4, 3], "the space itself still resizes");
  assert.deepEqual(st().cells[plusX.id].origin, plusXStart, "its door does not follow, same as the -X one");
  assert.deepEqual(st().cells[minusX.id].origin, minusXStart);

  useCellBuilderStore.setState({ moveRidersWithCell: true } as never);
});

test("setEdgeLength: with the toggle off, no opening shifts either", () => {
  model();
  const plusX = doorOn("X");
  const minusX = doorOn("-X");
  const plusXStart = [...st().cells[plusX.id].origin];
  const minusXStart = [...st().cells[minusX.id].origin];

  useCellBuilderStore.setState({ moveRidersWithCell: false } as never);
  st().setEdgeLength("room", 0, 6);

  assert.deepEqual(st().cells.room.size, [6, 4, 3]);
  assert.deepEqual(st().cells[plusX.id].origin, plusXStart);
  assert.deepEqual(st().cells[minusX.id].origin, minusXStart);

  useCellBuilderStore.setState({ moveRidersWithCell: true } as never);
});

test("placingCopyIds scopes riders to the copy itself, never the original's", () => {
  model();
  const room = st().cells.room;
  // A duplicate lands exactly on top of the original, so a plain "centre inside"/"on this
  // face" test would otherwise also catch the ORIGINAL's own equipment and openings.
  useCellBuilderStore.setState({ placingCopyIds: ["pump-copy"] } as never);
  assert.deepEqual(equipmentRiders(st(), room), [], "the original's own equipment is not swept in");
  assert.equal(openingRiders(st(), room).size, 0, "nor its openings");

  useCellBuilderStore.setState({
    cells: { ...st().cells, "pump-copy": { ...st().cells.pump, id: "pump-copy", name: "Pump copy" } },
    placingCopyIds: ["pump-copy"],
  } as never);
  assert.deepEqual(equipmentRiders(st(), room), ["pump-copy"], "but the copy itself rides");
});
