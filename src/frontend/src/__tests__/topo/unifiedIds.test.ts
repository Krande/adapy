// One cell id space (report.json `cell_ids: "unified"`): the ids are used as they are; older runs
// keep the `attrs.partition_id` remap. Synthetic boxes only.

import assert from "node:assert/strict";
import { describe, it } from "node:test";

import { withReport } from "@/state/partition/partitionStore";
import { deriveTopology } from "@/topo/derive";
import { indexTopo } from "@/topo/model";
import { partitionIdMap } from "@/utils/partition/meshPane";

import { boxSoup, TWO_CELLS } from "./synthetic";

// Partition ids swapped against the topology ids (as an older run can have them).
const model = () => deriveTopology(TWO_CELLS.map((b, i) => ({ id: i, name: `cell:${i}`, positions: boxSoup(b), attrs: { partition_id: 1 - i } })), { owner: "o" });
const cells = [
  { id: 0, status: "meshed", reason: "zero" },
  { id: 1, status: "failed", reason: "one" },
];

describe("cell ids", () => {
  it("older runs: report cells and mesh blocks map through attrs.partition_id", () => {
    const m = withReport(model(), { cells });
    assert.equal(m.cells[0].attrs.report_reason, "one");
    assert.deepEqual(partitionIdMap(indexTopo(m)), [[1, 0], [0, 1]]);
  });

  it("unified runs: the ids are the topology's, no remap", () => {
    const m = withReport(model(), { cells, cell_ids: "unified" });
    assert.equal(m.cells[0].attrs.report_reason, "zero");
    assert.equal(partitionIdMap(indexTopo(m)), null);
    // The publisher's object form too.
    const o = withReport(model(), { cells, cell_ids: { space: "topology", unified: true } });
    assert.equal(o.cells[0].attrs.report_reason, "zero");
  });
});
