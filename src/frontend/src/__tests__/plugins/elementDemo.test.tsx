// The element-demo plugin (packages/plugins/element-demo): a selection-count chip placed through
// the viewport overlay registry, reading only `@/viewer-core/state`. And the status bar's selection
// count, ported onto the same surface.

import assert from "node:assert/strict";
import { test } from "node:test";

await import("../fixtures/panelRealm");

const React = (await import("react")).default;
const { renderToStaticMarkup } = await import("react-dom/server");
const demo = await import("@adapy-plugins/element-demo");
const { chipLabel, SelectionCountChip } = await import("../../../packages/plugins/element-demo/src/SelectionCountChip");
const { overlaysAt } = await import("@/layout/viewportOverlays");
const { SelectionStatusItem, selectionStatusText } = await import("@/layout/SelectionStatusItem");
const { StatusItem } = await import("@/layout/StatusBar");
const { setActiveViewport } = await import("@/viewport/api/viewportApi");

/** A viewport with `n` objects selected (all the snapshot reads). */
function selecting(n: number) {
  const refs = Array.from({ length: n }, (_, i) => ({ model: "m", id: String(i) }));
  return setActiveViewport({
    selectionCount: () => refs.length,
    selection: () => refs,
    selectionToken: () => n,
    onSelectionChange: () => () => {},
  } as never);
}

test("the chip's words, and nothing with nothing selected", () => {
  assert.equal(chipLabel(0), null);
  assert.equal(chipLabel(1), "1 selected");
  assert.equal(chipLabel(12), "12 selected");
});

test("register() places the chip through the overlay registry, shown only while enabled", () => {
  const g = globalThis as Record<string, unknown>;
  demo.register();
  const spec = overlaysAt("bottom-left").find((o) => o.id === demo.SELECTION_CHIP_OVERLAY_ID);
  assert.ok(spec, "registered at bottom-left");
  assert.equal(spec!.owner, demo.ELEMENT_DEMO_ID);
  assert.equal(spec!.when?.(), false, "dormant by default");
  g.__ADA_ELEMENT_DEMO__ = true;
  try {
    assert.equal(spec!.when?.(), true);
  } finally {
    delete g.__ADA_ELEMENT_DEMO__;
  }
});

test("the chip and the status item render the selection count from the snapshot", () => {
  const off = selecting(3);
  try {
    const chip = renderToStaticMarkup(React.createElement(SelectionCountChip));
    assert.match(chip, /data-testid="element-demo-selection-count"/);
    assert.match(chip, />3 selected</);
    const status = renderToStaticMarkup(React.createElement(SelectionStatusItem, { frame: StatusItem }));
    assert.match(status, /3 objects selected/);
  } finally {
    off();
  }
  assert.equal(renderToStaticMarkup(React.createElement(SelectionCountChip)), "", "nothing selected: no chip");
  assert.equal(selectionStatusText(0), "Nothing selected");
  assert.equal(selectionStatusText(1), "1 object selected");
});
