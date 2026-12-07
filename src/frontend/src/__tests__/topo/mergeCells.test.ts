// Merge cells: every face between the selected cells removed as ONE journal feature (one undo
// step), refused when the cells are not connected through shared faces; replay skips a face that
// is already gone. Synthetic boxes only.

import assert from "node:assert/strict";
import { describe, it } from "node:test";

import { mergeSelectedCells } from "@/components/partition/partitionEditActions";
import { usePartitionStore } from "@/state/partition/partitionStore";
import { deriveTopology } from "@/topo/derive";
import { indexTopo, type TopoModel } from "@/topo/model";
import { classifyCells } from "@/utils/partition/cellClassify";
import { describeFeature, type JournalFeature } from "@/utils/partition/journal";
import { applyTopologyEdits, mergeCells, mergeCellsFeature, mergeRefusal } from "@/utils/partition/partitionEdits";

import { boxSoup, cellsGlb, type Box } from "./synthetic";

// Four boxes in a row along x, and one apart.
const ROW: readonly Box[] = [
  [0, 0, 0, 1, 1, 1],
  [1, 0, 0, 2, 1, 1],
  [2, 0, 0, 3, 1, 1],
  [3, 0, 0, 4, 1, 1],
  [6, 0, 0, 7, 1, 1],
];
const model = (boxes: readonly Box[]): TopoModel =>
  deriveTopology(
    boxes.map((b, i) => ({ id: i, name: `cell:${i}`, positions: boxSoup(b), attrs: { sources: [`plate_${i}`] } })),
    { owner: "o" },
  );

describe("mergeCells", () => {
  it("merges three cells into one sweep (the lowest id stays)", () => {
    const m = model(ROW);
    const out = mergeCells(m, [2, 0, 1]);
    assert.ok(!("error" in out));
    assert.equal(out.keep, 0);
    assert.equal(out.model.cells.length, 3);
    assert.equal(out.removedFaces.length, 2);
    const merged = out.model.cells.find((c) => c.id === 0)!;
    assert.equal(merged.volume, 3);
    assert.equal(classifyCells(out.model).get(0)!.technique, "sweep");
    // The fourth cell still shares a face with the merged one.
    assert.ok(out.model.faces.some((f) => f.kind === "internal" && f.cells.includes(0) && f.cells.includes(3)));
  });

  it("refuses cells not connected through shared faces, and a single cell", () => {
    const m = model(ROW);
    assert.match(mergeRefusal(m, [0, 2])!, /not connected.*C2/);
    assert.match(mergeRefusal(m, [3, 4])!, /not connected/);
    assert.match(mergeRefusal(m, [1])!, /two or more/);
    assert.equal(mergeRefusal(m, [1, 2, 3]), null);
  });
});

describe("the journal op merge_cells", () => {
  it("one feature with every face between the cells; replays by locator; a face already gone is skipped", () => {
    const base = indexTopo(model(ROW));
    const f = mergeCellsFeature("run-1", base, [0, 1, 2]);
    assert.equal(f.op, "merge_cells");
    assert.equal((f.params.faces as unknown[]).length, 2);
    assert.deepEqual((f.params.cells as { cell: string }[]).map((c) => c.cell), ["C0", "C1", "C2"]);
    const feature: JournalFeature = { ...f, id: "m1", enabled: true };
    assert.match(describeFeature(feature), /Merge 3 cells \(C0 \+ C1 \+ C2\)/);
    const draft = applyTopologyEdits(base, [feature]);
    assert.equal(draft.index.model.cells.length, 3);
    assert.equal(draft.outcomes.get("m1")!.status, "ok");
    // The same merge again: its faces are gone, so it fails without changing anything.
    const twice = applyTopologyEdits(base, [feature, { ...feature, id: "m2" }]);
    assert.equal(twice.index.model.cells.length, 3);
    assert.equal(twice.outcomes.get("m2")!.status, "failed");
  });

  it("is one undo step in the store", () => {
    const glb = cellsGlb(ROW.slice(0, 4).map((b, i) => ({ name: `joint/${i}/sweep`, positions: boxSoup(b) })));
    usePartitionStore.getState().open({ key: "jobs/demo.partition.json", glb });
    assert.equal(usePartitionStore.getState().index!.model.cells.length, 4);
    const ids = usePartitionStore.getState().index!.model.cells.map((c) => c.id).slice(0, 3);
    assert.equal(mergeSelectedCells(ids), null);
    assert.equal(usePartitionStore.getState().index!.model.cells.length, 2);
    assert.equal(usePartitionStore.getState().doc!.journal.filter((x) => x.op === "merge_cells").length, 1);
    assert.ok(usePartitionStore.getState().undoJournal());
    assert.equal(usePartitionStore.getState().index!.model.cells.length, 4);
    assert.ok(usePartitionStore.getState().redoJournal());
    assert.equal(usePartitionStore.getState().index!.model.cells.length, 2);
    usePartitionStore.getState().close();
  });
});
