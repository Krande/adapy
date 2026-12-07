// Shift+H in the partition mode: which cells a topology selection hides, and that the key does not
// fire while typing. Synthetic boxes only.
import assert from "node:assert/strict";
import { describe, it } from "node:test";

import { deriveTopology } from "@/topo/derive";
import { applyDisplayOp, hideCells } from "@/topo/displayGroups";
import { indexTopo } from "@/topo/model";
import { cellsToHide, isHideKey } from "@/utils/partition/hideSelection";

import { boxSoup, THREE_CELLS } from "./synthetic";

const index = indexTopo(deriveTopology(THREE_CELLS.map((b, i) => ({ id: i, name: `cell:${i}`, positions: boxSoup(b) })), { owner: "o" }));

describe("Shift+H", () => {
  it("hides picked cells and both cells of a picked internal face; edges and vertices hide nothing", () => {
    const internal = index.model.faces.find((f) => f.kind === "internal" && f.cells.includes(2))!;
    const items = [
      { owner: "o", kind: "solid" as const, id: 0 },
      { owner: "o", kind: "face" as const, id: internal.id },
      { owner: "o", kind: "edge" as const, id: 0 },
      { owner: "other", kind: "solid" as const, id: 9 },
    ];
    assert.deepEqual(cellsToHide(index, items), [0, 1, 2]);
    // Through the view state the partition and mesh panes share; "All" brings them back.
    const view = hideCells({ hidden: new Set(), ghost: new Set() }, cellsToHide(index, items));
    assert.equal(view.hidden.size, 3);
    assert.equal(applyDisplayOp([0, 1, 2], view, [0, 1, 2], "replace").hidden.size, 0);
  });

  it("is Shift+H only, and never while typing in a text field", () => {
    const key = (over: Record<string, unknown>) =>
      ({ key: "H", shiftKey: true, ctrlKey: false, metaKey: false, altKey: false, target: { tagName: "CANVAS" }, ...over }) as unknown as Parameters<typeof isHideKey>[0];
    assert.ok(isHideKey(key({})));
    assert.ok(isHideKey(key({ key: "h" })));
    assert.ok(!isHideKey(key({ shiftKey: false })));
    assert.ok(!isHideKey(key({ ctrlKey: true })));
    assert.ok(!isHideKey(key({ target: { tagName: "INPUT" } })));
    assert.ok(!isHideKey(key({ target: { tagName: "TEXTAREA" } })));
    assert.ok(!isHideKey(key({ target: { tagName: "DIV", isContentEditable: true } })));
  });
});
