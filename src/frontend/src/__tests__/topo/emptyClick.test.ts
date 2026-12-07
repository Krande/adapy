// A click on empty space in a partition pane clears the selection -- every kind -- unless Shift /
// Ctrl (additive) or Alt is held, as in the main viewer; the clearing is one undo step.
import assert from "node:assert/strict";
import { describe, it } from "node:test";

import { clearPaneSelection } from "@/components/partition/partitionEditActions";
import { usePartitionStore } from "@/state/partition/partitionStore";
import { useViewerHistoryStore } from "@/state/viewerHistoryStore";
import type { TopoKind } from "@/topo/ref";
import { useTopoSelection } from "@/topo/selectionStore";
import { emptyClickClears } from "@/utils/partition/pickGesture";

describe("an empty click", () => {
  it("clears unless additive or Alt, and never when something is under the pointer", () => {
    assert.equal(emptyClickClears(false, false, false), true);
    assert.equal(emptyClickClears(true, false, false), false);
    assert.equal(emptyClickClears(false, true, false), false);
    assert.equal(emptyClickClears(false, false, true), false);
  });

  const kinds: [string, TopoKind, string][] = [
    ["cells", "solid", "part"],
    ["faces", "face", "part"],
    ["edges", "edge", "part"],
    ["vertices", "vertex", "part"],
    ["input ids", "face", "input"],
  ];
  for (const [name, kind, owner] of kinds) {
    it(`clears selected ${name}`, () => {
      useTopoSelection.getState().select([{ owner, kind, id: 3 }]);
      assert.equal(useTopoSelection.getState().items.length, 1);
      assert.ok(clearPaneSelection());
      assert.equal(useTopoSelection.getState().items.length, 0);
      assert.equal(useTopoSelection.getState().primary, null);
    });
  }

  it("clears picked input bodies, and nothing selected is a no-op", () => {
    usePartitionStore.getState().set({ inputSelection: ["body_a"] });
    assert.ok(clearPaneSelection());
    assert.deepEqual(usePartitionStore.getState().inputSelection, []);
    assert.equal(clearPaneSelection(), false);
  });

  it("is one undo step for faces and bodies together", async () => {
    useTopoSelection.getState().select([{ owner: "part", kind: "face", id: 7 }]);
    usePartitionStore.getState().set({ inputSelection: ["body_b"] });
    clearPaneSelection();
    assert.ok(useViewerHistoryStore.getState().undo());
    await Promise.resolve();
    assert.equal(useTopoSelection.getState().items.length, 1);
    assert.deepEqual(usePartitionStore.getState().inputSelection, ["body_b"]);
  });
});
