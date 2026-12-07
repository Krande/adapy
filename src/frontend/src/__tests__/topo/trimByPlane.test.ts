// trim_by_plane: the cells on the remove side go in the draft (the faces they shared become the
// kept cells' boundary), each cell's distance from the control plane, the journal feature replayed
// by locator. Synthetic boxes only.

import assert from "node:assert/strict";
import { describe, it } from "node:test";

import { deriveTopology } from "@/topo/derive";
import { indexTopo, type TopoModel } from "@/topo/model";
import { trimFeature } from "@/utils/partition/feedback";
import { describeFeature, replayJournal, type JournalFeature } from "@/utils/partition/journal";
import { applyTopologyEdits, cellPlaneDistances, removeCells, topologyKey } from "@/utils/partition/partitionEdits";

import { boxSoup, THREE_CELLS, type Box } from "./synthetic";

const model = (boxes: readonly Box[]): TopoModel =>
  deriveTopology(
    boxes.map((b, i) => ({ id: i, name: `cell:${i}`, positions: boxSoup(b), attrs: { sources: [`plate_${i}`] } })),
    { owner: "o" },
  );

describe("removeCells", () => {
  it("drops a cell; the face it shared becomes the neighbour's boundary, outward from it", () => {
    const m = model(THREE_CELLS);
    const shared = m.faces.find((f) => f.cells.includes(1) && f.cells.includes(2))!;
    const r = removeCells(m, [2]);
    assert.equal(r.cells.length, 2);
    const f = r.faces.find((x) => x.id === shared.id)!;
    assert.equal(f.kind, "boundary");
    assert.deepEqual([...f.cells], [1]);
    // Outward from C1: +x.
    assert.equal(f.normal![0], 1);
    assert.ok(r.edges.every((e) => e.faces.every((id) => r.faces.some((x) => x.id === id))));
    assert.ok(r.faces.every((x) => !x.cells.includes(2)));
  });
});

describe("the journal op trim_by_plane", () => {
  it("records control, bodies and remove side; the cells go as a draft; the max distance per cell", () => {
    const base = indexTopo(model(THREE_CELLS));
    // The control: the face between C0 and C1 (x = 1); remove C1 and C2.
    const face = base.model.faces.find((f) => f.cells.includes(0) && f.cells.includes(1))!;
    const f = trimFeature("run-1", { ref: { owner: "o", kind: "face", id: face.id }, index: base }, [1, 2], base);
    assert.equal(f.op, "trim_by_plane");
    assert.deepEqual(f.params.bodies, ["plate_1", "plate_2"]);
    const control = f.params.control as { face: string; normal: number[] };
    assert.equal(control.face, `F${face.id}`);
    assert.equal(Math.abs(control.normal[0]), 1);
    const feature: JournalFeature = { ...f, id: "t1", enabled: true };
    assert.match(describeFeature(feature), /Remove 2 cells at the plane of F/);
    const draft = applyTopologyEdits(base, [feature]);
    assert.equal(draft.index.model.cells.length, 1);
    assert.equal(draft.outcomes.get("t1")!.status, "ok");
    assert.equal(replayJournal(draft.index, [feature]).outcomes[0].status, "ok");
    assert.notEqual(topologyKey([feature]), "[]");
    const d = cellPlaneDistances(base, [1, 2], [1, 0, 0], 1);
    assert.deepEqual(d.map((x) => [x.cell, x.max, x.side]), [
      [1, 1, "+"],
      [2, 2, "+"],
    ]);
  });
});
