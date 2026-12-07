// Crevices from report.json: parsed (the tab hidden without the field), overridden by the journal's
// fill_crevice / skip_crevice at their locator, and drawn as a box round the locator. Synthetic data.
import assert from "node:assert/strict";
import { describe, it } from "node:test";

import { boxOf, creviceBox, creviceFeature, creviceFrame, creviceOverride, markerSize, parseCrevices, type Box } from "@/utils/partition/crevices";
import { describeFeature, type JournalFeature } from "@/utils/partition/journal";

const report = {
  crevices: [
    { bodies: ["plate_a", "plate_b"], locator: [1, 2, 3], width: 0.004, added_volume: 1.2e-6, status: "filled", reason: "" },
    { bodies: ["plate_a", "stiffener"], locator: [0, 0, 1], width: 0.02, status: "skipped", reason: "wider than the fill limit" },
    { bodies: ["x"], status: "filled" }, // no locator: dropped
  ],
};

describe("crevices", () => {
  it("are parsed from the report; no field means no tab", () => {
    assert.equal(parseCrevices({}), null);
    assert.equal(parseCrevices(null), null);
    assert.deepEqual(parseCrevices({ crevices: [] }), []);
    const cs = parseCrevices(report)!;
    assert.equal(cs.length, 2);
    assert.deepEqual(cs[0].locator, [1, 2, 3]);
    assert.equal(cs[0].addedVolume, 1.2e-6);
    assert.equal(cs[1].status, "skipped");
    assert.equal(cs[1].addedVolume, null);
    assert.equal(cs[1].reason, "wider than the fill limit");
  });

  it("take the last enabled fill / skip journal op at their locator", () => {
    const [filled, skipped] = parseCrevices(report)!;
    const feat = (f: Omit<JournalFeature, "id" | "enabled">, id: string, enabled = true): JournalFeature => ({ ...f, id, enabled });
    const journal = [feat(creviceFeature(filled, "skipped"), "f1"), feat(creviceFeature(skipped, "filled"), "f2"), feat(creviceFeature(skipped, "skipped"), "f3", false)];
    assert.equal(creviceOverride(filled, journal, 1e-6), "skipped");
    assert.equal(creviceOverride(skipped, journal, 1e-6), "filled");
    assert.equal(creviceOverride(skipped, [], 1e-6), null);
    assert.equal(journal[0].op, "skip_crevice");
    assert.deepEqual(journal[1].params.locator, [0, 0, 1]);
    assert.match(describeFeature(journal[1]), /^Fill crevice at \(0/);
  });

  it("are drawn as a box round the locator, never smaller than the floor", () => {
    const [filled] = parseCrevices(report)!;
    assert.equal(markerSize(filled, 0.01), 0.01);
    assert.equal(markerSize(filled, 0.001), 0.004);
    const box = creviceBox(filled, 2);
    assert.equal(box.positions.length, 24);
    assert.equal(box.indices.length, 36);
    assert.equal(box.segments.length, 12 * 6);
    const xs = Array.from(box.positions).filter((_, i) => i % 3 === 0);
    assert.deepEqual([Math.min(...xs), Math.max(...xs)], [0, 2]);
  });

  it("zoom-to frames the crevice with the near part of its bodies' cells, not the whole model", () => {
    const [filled] = parseCrevices(report)!; // at (1, 2, 3), width 0.004
    // A long plate through the crevice, a cell of it far away, and one beside it.
    const plate: Box = [-100, 1.9, 2.9, 100, 2.1, 3.1];
    const far: Box = [50, 50, 50, 51, 51, 51];
    const beside: Box = [1.05, 2, 3, 1.2, 2.3, 3.2];
    const f = creviceFrame(filled, [plate, far, beside], 0.5);
    // Reach is max(4 * width, floor) = 0.5: the plate is cut to it, the far cell left out.
    assert.deepEqual(f.map((v) => Math.round(v * 1000) / 1000), [0.5, 1.75, 2.75, 1.5, 2.3, 3.25]);
    // No cell near: the marker in a floor-sized box.
    const alone = creviceFrame(filled, [far], 0.2);
    assert.ok(Math.abs(alone[3] - alone[0] - 0.2) < 1e-9);
    assert.deepEqual(boxOf([0, 0, 0, 1, 2, 3]), [0, 0, 0, 1, 2, 3]);
    assert.equal(boxOf([]), null);
  });
});