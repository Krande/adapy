// Partition-mode parity with the viewer: the viewer's own hide / show keys (Shift+H, Shift+U...) and
// commands reach the panes through a visibility host, and pane hides are steps of the viewer's one
// undo history -- a view of its own (a pane window) recorded and put back like the viewport on screen.

import assert from "node:assert/strict";
import { afterEach, describe, it } from "node:test";

import { partitionViewSlices, usePartitionStore } from "@/state/partition/partitionStore";
import { useViewerHistoryStore } from "@/state/viewerHistoryStore";
import { EMPTY_VIEW, hideCells } from "@/topo/displayGroups";
import { recordViewerAction, redoViewerAction, undoViewerAction } from "@/utils/scene/viewerHistory";
import { setVisibilityHost, type VisibilityHost } from "@/utils/scene/visibilityActions";
import { setInputTarget, inputTargetOr } from "@/viewport/api/inputTarget";
import type { ViewportApi } from "@/viewport/api/viewportApi";
import { viewportShortcutHandlers } from "@/viewport/api/viewportShortcuts";

/** A view of its own with a hidden set, as the history sees it. */
function fakePane(): ViewportApi & { hidden: Set<string> } {
  const v = {
    kind: "native",
    hidden: new Set<string>(),
    captureState: () => ({ hidden: new Set(v.hidden), selected: 0 }),
    stateChange: (before: { hidden: Set<string> }) => {
      const now = new Set(v.hidden);
      const hid = [...now].filter((x) => !before.hidden.has(x)).length;
      const showed = [...before.hidden].filter((x) => !now.has(x)).length;
      return { hidden: hid, shown: showed, visibility: hid + showed > 0, selection: false, after: () => ({ hidden: now, selected: 0 }) };
    },
    restoreState: (s: { hidden: Set<string> }) => void (v.hidden = new Set(s.hidden)),
  };
  return v as unknown as ViewportApi & { hidden: Set<string> };
}

afterEach(() => {
  useViewerHistoryStore.setState({ past: [], future: [] });
  usePartitionStore.setState({ view: EMPTY_VIEW });
});

describe("partition panes and the viewer's history", () => {
  it("a pane hide (cells and an input body) is one step: undo brings both back, redo hides them again", () => {
    const pane = fakePane();
    recordViewerAction(
      "hide",
      () => {
        usePartitionStore.setState({ view: hideCells(EMPTY_VIEW, [2, 3]) });
        pane.hidden.add("base_plate");
      },
      { slices: partitionViewSlices, viewports: [pane] },
    );
    assert.equal(useViewerHistoryStore.getState().past.length, 1);
    assert.ok(undoViewerAction());
    assert.equal(usePartitionStore.getState().view.hidden.size, 0);
    assert.equal(pane.hidden.size, 0);
    assert.ok(redoViewerAction());
    assert.deepEqual([...usePartitionStore.getState().view.hidden], [2, 3]);
    assert.deepEqual([...pane.hidden], ["base_plate"]);
  });

  it("an unhide (Show all) is undone the same way", () => {
    const pane = fakePane();
    usePartitionStore.setState({ view: hideCells(EMPTY_VIEW, [1]) });
    pane.hidden.add("stiffener");
    recordViewerAction(
      "show-all",
      () => {
        usePartitionStore.setState({ view: EMPTY_VIEW });
        pane.hidden.clear();
      },
      { slices: partitionViewSlices, viewports: [pane] },
    );
    undoViewerAction();
    assert.deepEqual([...usePartitionStore.getState().view.hidden], [1]);
    assert.deepEqual([...pane.hidden], ["stiffener"]);
  });
});

describe("the viewer's keys in the partition panes", () => {
  const calls: string[] = [];
  const host: VisibilityHost = {
    hideSelection: () => (calls.push("hide"), true),
    hideOthers: () => (calls.push("hide-others"), true),
    showAll: () => (calls.push("show-all"), true),
    showSelection: () => (calls.push("show"), true),
    showComplement: () => (calls.push("complement"), true),
    hasSelection: () => true,
    hasHidden: () => true,
  };
  const keys = viewportShortcutHandlers((run) => run as never) as unknown as Record<string, () => unknown>;

  it("Shift+U (core:show-all), Shift+H, Shift+I and Show selected reach the panes' host", () => {
    const off = setVisibilityHost(host);
    try {
      keys["core:show-all"]();
      keys["core:hide-selected"]();
      keys["core:hide-others"]();
      keys["core:show-selected"]();
      keys["core:show-complement"]();
      assert.deepEqual(calls, ["show-all", "hide", "hide-others", "show", "complement"]);
    } finally {
      off();
    }
  });

  it("fit / view keys act on the pane input is given to", () => {
    let fitted = 0;
    const pane = { kind: "native", fitAll: () => void fitted++ } as unknown as ViewportApi;
    const off = setInputTarget(() => pane);
    try {
      assert.equal(inputTargetOr(null), pane);
      keys["core:fit-all"]();
      assert.equal(fitted, 1);
    } finally {
      off();
    }
    assert.equal(inputTargetOr(null), null);
  });
});
