// The partition run feed (dev only): the run list helpers, the diff between two runs by locator,
// the feedback a save sends back, and a feed run opened with its report -- synthetic boxes only.
import assert from "node:assert/strict";
import { describe, it } from "node:test";

import { feedKey, feedRunOf, fmtCoverage, newRuns, previousRun, type FeedRun } from "@/services/partitionFeed";
import { usePartitionStore } from "@/state/partition/partitionStore";
import { deriveTopology } from "@/topo/derive";
import { indexTopo, locatorOf } from "@/topo/model";
import { feedbackBody } from "@/utils/partition/feedback";
import { diffCounts, diffRuns } from "@/utils/partition/runDiff";

import { boxSoup, cellsGlb, THREE_CELLS, TWO_CELLS, type Box } from "./synthetic";

const run = (run_id: string, coverage?: number): FeedRun => ({ run_id, finished_at: "2026-01-01T00:00:00+00:00", files: ["partition.json", "topo.glb"], coverage });

function index(boxes: readonly Box[], techniques: string[], owner = "feed:x") {
  return indexTopo(deriveTopology(boxes.map((b, i) => ({ id: i, name: `cell:${i}`, positions: boxSoup(b), attrs: { technique: techniques[i] ?? "sweep" } })), { owner }));
}

describe("the run list", () => {
  it("finds new runs, the run before, and formats coverage", () => {
    const list = [run("r3", 0.931), run("r2"), run("r1")];
    assert.deepEqual(newRuns([run("r2"), run("r1")], list).map((r) => r.run_id), ["r3"]);
    assert.deepEqual(newRuns(null, list).length, 3);
    assert.equal(previousRun(list, "r3")?.run_id, "r2");
    assert.equal(previousRun(list, "r1"), null);
    assert.equal(fmtCoverage(0.931), "93.1 %");
    assert.equal(fmtCoverage(undefined), "—");
    assert.equal(feedRunOf(feedKey("r3")), "r3");
    assert.equal(feedRunOf("models/a.partition.json"), null);
  });
});

describe("diff against the previous run", () => {
  it("matches cells by locator: same, changed technique, new (cut) cells", () => {
    // Before: two unit cubes. After: the second cube cut in two along x, and the first re-classed.
    const before = index(TWO_CELLS, ["sweep", "sweep"]);
    const after = index(
      [
        [0, 0, 0, 1, 1, 1],
        [1, 0, 0, 1.5, 1, 1],
        [1.5, 0, 0, 2, 1, 1],
      ],
      ["free", "sweep", "sweep"],
    );
    const diff = diffRuns(before, after);
    assert.deepEqual([...diff.entries()].sort(), [
      [0, "changed"],
      [1, "new"],
      [2, "new"],
    ]);
    assert.deepEqual(diffCounts(diff, 3), { new: 2, changed: 1, same: 0 });
    assert.equal(diffRuns(before, index(TWO_CELLS, ["sweep", "sweep"])).size, 0);
  });
});

describe("feedback and notes", () => {
  it("a save sends the journal ops, notes by id and locator, and the reference", () => {
    const ix = index(THREE_CELLS, ["sweep", "free", "sweep"], "feed:r1");
    const owner = ix.model.owner;
    const cell = { owner, kind: "solid" as const, id: 1 };
    const body = feedbackBody(
      "r1",
      ix,
      [
        { id: "f0", op: "auto_partition", enabled: true, targets: [], params: {} },
        { id: "f1", op: "cut_cell_by_edge_extrusion", enabled: true, targets: [locatorOf(ix, cell)!], params: {} },
      ],
      [{ ref: cell, text: " cut through here " }],
      [{ owner, kind: "solid", id: 2 }],
    );
    assert.deepEqual(body.journal.map((f) => (f as { op: string }).op), ["cut_cell_by_edge_extrusion"]);
    assert.equal(body.notes.length, 1);
    const n = body.notes[0];
    assert.deepEqual([n.entity, n.kind, n.id, n.text], ["C1", "solid", 1, "cut through here"]);
    const loc = n.locator as { kind: string; point: number[] };
    assert.equal(loc.kind, "solid");
    assert.deepEqual(loc.point.map((v) => +v.toFixed(9)), [1.5, 0.5, 0.5]);
    assert.match(body.reference, /^partition r1( build \S+)?:\ncell C1 .*free\ncell C2 /);
  });

  it("a feed run opens with its report on the cells; notes mark it unsaved", () => {
    const glb = cellsGlb(TWO_CELLS.map((b, i) => ({ name: `j/${i}/sweep`, positions: boxSoup(b) })));
    usePartitionStore.getState().open({
      key: feedKey("r7"),
      glb,
      feed: { runId: "r7", report: { coverage: 0.5, cells: [{ id: 1, status: "unmeshed", reason: "no sweep path" }] } },
    });
    const s = usePartitionStore.getState();
    assert.equal(s.error, null);
    assert.equal(s.doc?.name, "r7");
    assert.equal(s.index!.cell(1)!.attrs.report_status, "unmeshed");
    assert.equal(s.index!.cell(1)!.attrs.reason, "no sweep path");
    assert.ok(!s.dirty);
    s.setNote({ owner: feedKey("r7"), kind: "solid", id: 1 }, "split here");
    assert.ok(usePartitionStore.getState().dirty);
    assert.equal(usePartitionStore.getState().notes.size, 1);
    usePartitionStore.getState().setFeedDiff(new Map([[1, "new"]]), "r6");
    assert.equal(usePartitionStore.getState().feed?.against, "r6");
  });
});
