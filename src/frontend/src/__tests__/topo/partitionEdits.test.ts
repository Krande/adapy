// Partition editing as a draft over the published run: removing an internal face merges its two
// cells (coplanar faces joined, unused edges and vertices dropped), a boundary face is refused, the
// journal feature replays by locator, and the store's undo / revert give the published cells back.
// Synthetic boxes only.

import assert from "node:assert/strict";
import { describe, it } from "node:test";

import { usePartitionStore } from "@/state/partition/partitionStore";
import { deriveTopology } from "@/topo/derive";
import { indexTopo, type TopoModel } from "@/topo/model";
import { classifyCells } from "@/utils/partition/cellClassify";
import { applyTopologyEdits, pendingEdits, removeFaceFeature, removeFaceRefusal, removePartitionFace } from "@/utils/partition/partitionEdits";
import { describeFeature, type JournalFeature } from "@/utils/partition/journal";

import { boxSoup, cellsGlb, THREE_CELLS, TWO_CELLS, type Box } from "./synthetic";

const model = (boxes: readonly Box[]): TopoModel =>
  deriveTopology(
    boxes.map((b, i) => ({ id: i, name: `cell:${i}`, positions: boxSoup(b), attrs: { sources: [`plate_${i}`], technique: "sweep" } })),
    { owner: "o" },
  );
const internal = (m: TopoModel) => m.faces.filter((f) => f.kind === "internal");

describe("removePartitionFace", () => {
  it("merges two boxes into one cell: 6 faces, the station vertices stay, a sweep", () => {
    const m = model(TWO_CELLS);
    assert.equal(m.cells.length, 2);
    const face = internal(m)[0];
    const out = removePartitionFace(m, face.id);
    assert.ok(!("error" in out));
    const r = out.model;
    assert.equal(r.cells.length, 1);
    assert.equal(out.keep, 0);
    assert.equal(out.gone, 1);
    assert.equal(r.faces.length, 6);
    // The removed face's 4 edges go; the rim edges split at x = 1 stay (as the engine's merge keeps them).
    assert.equal(r.edges.length, 16);
    assert.equal(r.vertices.length, 12);
    assert.ok(r.faces.every((f) => f.kind === "boundary" || f.cells.length === 1));
    const cell = r.cells[0];
    assert.deepEqual(cell.attrs.sources, ["plate_0", "plate_1"]);
    assert.deepEqual(cell.attrs.merged_from, [0, 1]);
    assert.equal(cell.volume, 2);
    // Every triangle of both cells but the removed face's, grouped by the faces left.
    assert.equal(cell.positions.length / 9, 24 - 4);
    assert.deepEqual(new Set(cell.faceRanges.map((x) => x.faceId)), new Set(r.faces.map((f) => f.id)));
    assert.equal(classifyCells(r).get(0)!.technique, "sweep");
    assert.equal(cell.attrs.technique, "sweep");
    // Edges name only faces that are left.
    const ids = new Set(r.faces.map((f) => f.id));
    assert.ok(r.edges.every((e) => e.faces.every((f) => ids.has(f))));
  });

  it("refuses a boundary face, with the reason", () => {
    const m = model(TWO_CELLS);
    const boundary = m.faces.find((f) => f.kind === "boundary")!;
    assert.match(removeFaceRefusal(m, boundary.id)!, /boundary face/);
    const out = removePartitionFace(m, boundary.id);
    assert.ok("error" in out && /boundary/.test(out.error));
  });

  it("keeps the neighbour's shared face in three cells", () => {
    const m = model(THREE_CELLS);
    const first = internal(m).find((f) => f.cells.includes(0) && f.cells.includes(1))!;
    const out = removePartitionFace(m, first.id);
    assert.ok(!("error" in out));
    assert.equal(out.model.cells.length, 2);
    const left = internal(out.model);
    assert.equal(left.length, 1);
    assert.deepEqual([...left[0].cells].sort(), [0, 2]);
  });
});

describe("the journal feature", () => {
  it("records run, face, locator, normal, cells and replays by locator", () => {
    const base = indexTopo(model(THREE_CELLS));
    const face = internal(base.model).find((f) => f.cells.includes(1) && f.cells.includes(2))!;
    const f = removeFaceFeature("run-1", base, face.id);
    assert.equal(f.op, "remove_partition_face");
    assert.equal(f.params.run, "run-1");
    assert.equal(f.params.face, `F${face.id}`);
    assert.deepEqual(f.params.cells, ["C1", "C2"]);
    assert.equal((f.params.locator as number[]).length, 3);
    assert.match(describeFeature({ ...f, id: "f1", enabled: true }), /Remove partition F\d+ \(merge C1 \+ C2\)/);
    const journal: JournalFeature[] = [{ ...f, id: "f1", enabled: true }];
    const draft = applyTopologyEdits(base, journal);
    assert.equal(draft.applied, 1);
    assert.equal(draft.outcomes.get("f1")!.status, "ok");
    assert.equal(draft.index.model.cells.length, 2);
    // Disabled: the published topology.
    const off = applyTopologyEdits(base, [{ ...journal[0], enabled: false }]);
    assert.equal(off.index, base);
    assert.equal(off.outcomes.get("f1")!.status, "suppressed");
  });
});

describe("the store's draft", () => {
  it("removes a face, checks the cells, undoes, redoes and reverts", () => {
    const glb = cellsGlb(TWO_CELLS.map((b, i) => ({ name: `joint/${i}/sweep`, positions: boxSoup(b) })));
    usePartitionStore.getState().open({ key: "jobs/demo.partition.json", glb });
    let s = usePartitionStore.getState();
    assert.equal(s.error, null);
    assert.equal(s.index!.model.cells.length, 2);
    assert.equal(s.cellClasses!.size, 2);
    const boundary = s.index!.model.faces.find((f) => f.kind === "boundary")!;
    assert.match(s.removePartitionFace(boundary.id)!, /boundary/);
    assert.match(usePartitionStore.getState().editNote!, /boundary/);
    const face = internal(s.index!.model)[0];
    assert.equal(s.removePartitionFace(face.id), null);
    s = usePartitionStore.getState();
    assert.equal(s.index!.model.cells.length, 1);
    assert.notEqual(s.index, s.baseIndex);
    assert.equal(s.cellClasses!.get(0)!.technique, "sweep");
    assert.equal(pendingEdits(s.doc!.journal, s.publishedJournal), 1);
    assert.equal(s.lastDomain, "journal");
    assert.ok(s.undoJournal());
    assert.equal(usePartitionStore.getState().index!.model.cells.length, 2);
    assert.ok(usePartitionStore.getState().redoJournal());
    assert.equal(usePartitionStore.getState().index!.model.cells.length, 1);
    usePartitionStore.getState().revertEdits();
    s = usePartitionStore.getState();
    assert.equal(s.index, s.baseIndex);
    assert.equal(pendingEdits(s.doc!.journal, s.publishedJournal), 0);
    s.checkCells();
    assert.equal(usePartitionStore.getState().colourBy, "check");
  });
});
