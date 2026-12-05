// The read-only group-colour-override seam (viewer-core 1.51.0): a shell drawing its own copy of
// a structure's colour (the Docked UI's grid overlay, say) can now read the user's own "Colour by
// group" swatch instead of only ever seeing a palette-by-position colour -- `groupColorOverrides`
// is exactly `coloursOf`'s own shape, and `onGroupColorOverrideChange` notifies a redraw.

import assert from "node:assert/strict";
import { afterEach, test } from "node:test";

const { useGroupViewStore, groupColorOverrides, onGroupColorOverrideChange } = await import(
  "@/state/cellbuilder/groupViewStore"
);

afterEach(() => {
  useGroupViewStore.setState({ colours: {}, hiddenGroups: [], colourByGroup: false });
});

test("groupColorOverrides reads a model's own overrides, stable-empty for a model with none", () => {
  assert.deepEqual(groupColorOverrides("m1"), {});
  assert.deepEqual(groupColorOverrides(null), {});
  assert.deepEqual(groupColorOverrides(undefined), {});

  useGroupViewStore.getState().setGroupColour("m1", "Hull", "#ff0000");
  assert.deepEqual(groupColorOverrides("m1"), { Hull: "#ff0000" });
  // A different model's own set is untouched.
  assert.deepEqual(groupColorOverrides("m2"), {});
});

test("groupColorOverrides is read-only data -- groupColor's own overrides shape, straight through", () => {
  useGroupViewStore.getState().setGroupColour("m1", "Hull", "#00ff00");
  useGroupViewStore.getState().setGroupColour("m1", "Topside", "#0000ff");
  const overrides = groupColorOverrides("m1");
  assert.deepEqual(overrides, { Hull: "#00ff00", Topside: "#0000ff" });
  // A group with no override of its own is simply absent -- the caller's own palette fallback
  // (groupColor's own `overrides` default) applies.
  assert.equal((overrides as Record<string, string>)["Deck"], undefined);
});

test("onGroupColorOverrideChange fires on a set, a clear-by-rename-away, but not on an unrelated change", () => {
  let fired = 0;
  const off = onGroupColorOverrideChange(() => fired++);
  try {
    useGroupViewStore.getState().setColourByGroup(true); // unrelated: no colours write
    assert.equal(fired, 0);

    useGroupViewStore.getState().setGroupColour("m1", "Hull", "#ff0000");
    assert.equal(fired, 1);

    useGroupViewStore.getState().setHiddenGroups(["Hull"]); // unrelated: no colours write
    assert.equal(fired, 1);

    useGroupViewStore.getState().renameGroup("m1", "Hull", "Hull2");
    assert.equal(fired, 2);
    assert.deepEqual(groupColorOverrides("m1"), { Hull2: "#ff0000" });
  } finally {
    off();
  }
});

test("onGroupColorOverrideChange's unsubscribe stops further notifications", () => {
  let fired = 0;
  const off = onGroupColorOverrideChange(() => fired++);
  off();
  useGroupViewStore.getState().setGroupColour("m1", "Hull", "#ff0000");
  assert.equal(fired, 0);
});
