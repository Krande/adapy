// A loft band's structure and include state are the MEMBER's (STRUCTURE_NAME / INCLUDE), never
// the band cell's own `group`/`params.INCLUDE` --
// so the seams that already repair a box cell (setCellGroup, setCellsIncluded) must route a
// loft band onto the member instead of writing fields nothing reads back
// (utils/cellbuilder/include.ts's itemStructure/isItemIncluded).

import assert from "node:assert/strict";
import { test } from "node:test";

await import("../fixtures/panelRealm");

const { useCellBuilderStore } = await import("@/state/cellBuilderStore");
const { memberToBands } = await import("@/utils/cellbuilder/loft");

const st = () => useCellBuilderStore.getState();

function model() {
  const members = [{ NAME: "Riser", STRUCTURE_NAME: "Jacket", STATIONS: [
    { TYPE: "circle" as const, X: 0, Y: 0, Z: 0, RADIUS: 1 },
    { TYPE: "circle" as const, X: 0, Y: 0, Z: 4, RADIUS: 1 },
  ] }];
  const cells: Record<string, unknown> = {};
  for (const m of members) {
    for (const band of memberToBands(m)) {
      cells[band.cellName] = { id: band.cellName, name: band.cellName, kind: "loft", loft: band, origin: [0, 0, 0], size: [2, 2, 4], params: {} };
    }
  }
  useCellBuilderStore.setState({
    active: { modelId: "m", name: "demo/demo", revision: 1 },
    cells,
    loftMembers: members,
    groups: [
      { name: "Jacket", blueprint: "jacket" },
      { name: "Topside", blueprint: "steel_stru" },
    ],
    activeGroup: null,
    selection: null,
    selectedCellIds: [],
    selectedRefIds: [],
    dirty: false,
    past: [],
    future: [],
  } as never);
}

const bandId = () => Object.values(st().cells).find((c) => c.kind === "loft")!.id;
const member = () => st().loftMembers.find((m) => m.NAME === "Riser")!;

test("setLoftMemberStructure moves the member to another structure, rejects an unknown one, undoable", () => {
  model();
  const pastBefore = st().past.length;
  st().setLoftMemberStructure("Riser", "Topside");
  assert.equal(member().STRUCTURE_NAME, "Topside");
  assert.equal(st().dirty, true);
  assert.equal(st().past.length, pastBefore + 1, "one undo step");

  // Rejects a structure the model does not have -- no-op, no undo step.
  const pastAfterMove = st().past.length;
  st().setLoftMemberStructure("Riser", "Nope");
  assert.equal(member().STRUCTURE_NAME, "Topside");
  assert.equal(st().past.length, pastAfterMove);

  // Clears with null.
  st().setLoftMemberStructure("Riser", null);
  assert.equal(member().STRUCTURE_NAME, undefined);

  st().undo();
  assert.equal(member().STRUCTURE_NAME, "Topside");
  st().undo();
  assert.equal(member().STRUCTURE_NAME, "Jacket");
});

test("setLoftMemberIncluded flips the member's INCLUDE and regenerates its bands' `loft.included`", () => {
  model();
  const id = bandId();
  assert.equal(st().cells[id].loft?.included, true);

  st().setLoftMemberIncluded("Riser", false);
  assert.equal(member().INCLUDE, false);
  assert.equal(st().dirty, true);
  // The band cell is regenerated (same name/bay), with the fresh included=false -- it still
  // EXISTS (the viewer draws it dashed/ghosted), never disappears.
  const afterId = bandId();
  assert.equal(st().cells[afterId].loft?.included, false);

  st().setLoftMemberIncluded("Riser", true);
  assert.equal(member().INCLUDE, true);
  assert.equal(bandId() && st().cells[bandId()].loft?.included, true);
});

test("setCellGroup on a loft band routes to the member's STRUCTURE_NAME -- cell.group is never written", () => {
  model();
  const id = bandId();
  st().setCellGroup(id, "Topside");
  assert.equal(member().STRUCTURE_NAME, "Topside");
  assert.equal(st().cells[id].group, undefined, "a loft band's own cell.group stays untouched/unset");

  st().setCellGroup(id, null);
  assert.equal(member().STRUCTURE_NAME, undefined);

  // An unknown group name is rejected, same as for a box cell.
  st().setCellGroup(id, "Topside");
  const pastAfter = st().past.length;
  st().setCellGroup(id, "Nope");
  assert.equal(member().STRUCTURE_NAME, "Topside");
  assert.equal(st().past.length, pastAfter);
});

test("setCellsIncluded on a loft band routes to the member's INCLUDE; several of the SAME member's bays toggle it once", () => {
  model();
  // Grow a second bay on the same member so two cells map to one member.
  useCellBuilderStore.setState((s) => {
    const m = s.loftMembers[0];
    const stations = [...m.STATIONS, { TYPE: "circle" as const, X: 0, Y: 0, Z: 8, RADIUS: 1 }];
    const next = { ...m, STATIONS: stations };
    const cells = { ...s.cells };
    for (const band of memberToBands(next)) {
      cells[band.cellName] = { id: band.cellName, name: band.cellName, kind: "loft", loft: band, origin: [0, 0, 0], size: [2, 2, 4], params: {} } as never;
    }
    return { loftMembers: [next], cells };
  });
  const bayIds = Object.values(st().cells).filter((c) => c.kind === "loft").map((c) => c.id);
  assert.equal(bayIds.length, 2);

  const pastBefore = st().past.length;
  st().setCellsIncluded(bayIds, false);
  assert.equal(member().INCLUDE, false);
  assert.equal(st().past.length, pastBefore + 1, "one undo step for both bays of the one member");
  for (const id of Object.values(st().cells).filter((c) => c.kind === "loft").map((c) => c.id)) {
    assert.equal(st().cells[id].loft?.included, false);
  }

  st().setCellsIncluded(bayIds, true);
  assert.equal(member().INCLUDE, true);
});

// --- LoftInfo fields: per-station NAME/INCLUDE and the member's LOFT_AXIS ---------------------

test("setLoftStationName sets a station's label, undoable", () => {
  model();
  const pastBefore = st().past.length;
  st().setLoftStationName("Riser", 0, "Keel");
  assert.equal(member().STATIONS[0].NAME, "Keel");
  assert.equal(st().past.length, pastBefore + 1);
  st().undo();
  assert.equal(member().STATIONS[0].NAME, undefined);
});

test("setLoftStationIncluded drops a station from the build (and this preview) entirely, regenerating the bands", () => {
  model();
  // Add a third (midpoint) station so excluding it still leaves 2 included (1 bay) -- via the
  // real action, so `cells` is regenerated along with `loftMembers`.
  st().insertLoftStation("Riser", 0);
  const bandsBefore = Object.values(st().cells).filter((c) => c.kind === "loft").length;
  assert.equal(bandsBefore, 2); // 3 stations -> 2 bays

  st().setLoftStationIncluded("Riser", 1, false); // exclude the middle station
  assert.equal(member().STATIONS[1].INCLUDE, false);
  const bandsAfter = Object.values(st().cells).filter((c) => c.kind === "loft").length;
  assert.equal(bandsAfter, 1, "2 included stations left -> 1 bay");

  st().setLoftStationIncluded("Riser", 1, true);
  assert.equal(Object.values(st().cells).filter((c) => c.kind === "loft").length, 2);
});

test("setLoftStationIncluded renumbers EXCLUDE_FACES along with the bays it shifts", () => {
  model();
  // 4 stations -> bay0=[0,1], bay1=[1,2], bay2=[2,3]. Add one via the real action, then address
  // the LAST bay's cap before excluding an earlier station shifts it.
  st().insertLoftStation("Riser", 0); // 3 stations: bay0=[0,1], bay1=[1,2]
  st().insertLoftStation("Riser", 1); // 4 stations: bay0=[0,1], bay1=[1,2], bay2=[2,3]
  st().setLoftFaceExcluded("Riser", "bay2:cap_hi", true);
  assert.deepEqual(member().EXCLUDE_FACES, ["bay2:cap_hi"]);

  st().setLoftStationIncluded("Riser", 1, false); // exclude the 2nd station: bay0=[0,2], bay1=[2,3]
  // The pair [2,3] (station objects, not positions) is now bay1, not bay2 -- the id must follow.
  assert.deepEqual(member().EXCLUDE_FACES, ["bay1:cap_hi"]);

  st().setLoftStationIncluded("Riser", 1, true); // re-include: back to bay0=[0,1], bay1=[1,2], bay2=[2,3]
  assert.deepEqual(member().EXCLUDE_FACES, ["bay2:cap_hi"], "round-trips back to the original numbering");
});

test("setLoftMemberAxis rotates the member's bands onto X/Y, regenerating cells; undoable", () => {
  model();
  const beforeRing = Object.values(st().cells).find((c) => c.kind === "loft")!.loft!.rings[0][0];
  st().setLoftMemberAxis("Riser", "Y");
  assert.equal(member().LOFT_AXIS, "Y");
  const afterRing = Object.values(st().cells).find((c) => c.kind === "loft")!.loft!.rings[0][0];
  // rotateForAxis("Y"): (x,y,z) -> (x,z,-y) -- the ring is NOT the same as before the axis change.
  assert.notDeepEqual(afterRing, beforeRing);

  st().undo();
  assert.equal(member().LOFT_AXIS, undefined);
});
