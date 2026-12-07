// The 3D mouse in the partition panes: it drives the pane under the pointer, else the one used last,
// through the main viewer's one driver (`setSpaceMouseTarget`).

import assert from "node:assert/strict";
import { describe, it } from "node:test";

import { setSpaceMouseTarget, spaceMouseTarget } from "@/utils/spacemouse/spaceMouseTarget";
import { createPaneFocus } from "@/utils/partition/paneFocus";
import type { ViewportApi } from "@/viewport/api/viewportApi";

describe("3D mouse pane targeting", () => {
  it("is the pane under the pointer, else the last one used, else the first", () => {
    const f = createPaneFocus(["input", "partition", "mesh"] as const);
    assert.equal(f.current(), "input");
    f.enter("mesh");
    assert.equal(f.current(), "mesh");
    f.leave("mesh");
    assert.equal(f.current(), "mesh");
    f.press("partition");
    f.leave("partition");
    f.enter("input");
    assert.equal(f.current(), "input");
    f.leave("input");
    assert.equal(f.current(), "input");
  });

  it("the driver moves the named view while one is set, the viewport on screen otherwise", () => {
    const screen = { kind: "native" } as unknown as ViewportApi;
    const pane = { kind: "native" } as unknown as ViewportApi;
    assert.equal(spaceMouseTarget(screen), screen);
    const undo = setSpaceMouseTarget(() => pane);
    assert.equal(spaceMouseTarget(screen), pane);
    undo();
    assert.equal(spaceMouseTarget(screen), screen);
    assert.equal(spaceMouseTarget({ kind: "three" } as unknown as ViewportApi), null);
  });
});
