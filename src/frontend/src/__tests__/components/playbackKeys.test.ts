// The playback transport's [ / ] marker keys and the builder's own Next/Prev face
// (core:builder-next-element/-prev-element) are both capture-phase `window` listeners: under the
// default profile (F/D) they never collide, but a controls profile that moves the builder's keys
// onto [ / ] (GeniE does, to free F for its own Fit all) puts both widgets after the very same
// key. With the builder shown, the builder must win outright -- not whichever widget happened to
// mount (add its listener) first.

import assert from "node:assert/strict";
import { test } from "node:test";

await import("../fixtures/panelRealm");

const { keyBelongsElsewhere, playbackKeyAction } = await import("@/components/playback/playbackKeys");
const { setShortcutOverrides } = await import("@/layout/shortcuts");
const { setBuilderVisibilityHost } = await import("@/state/cellbuilder/builderVisibility");
const { GENIE_KEYS } = await import("@/utils/camera/controlProfiles");

function event(key: string): { key: string; target: null; ctrlKey: boolean; metaKey: boolean; shiftKey: boolean; altKey: boolean } {
  return { key, target: null, ctrlKey: false, metaKey: false, shiftKey: false, altKey: false };
}

const noopHost = {
  cellsShown: () => true,
  selected: () => [],
  all: () => [],
  hide: () => {},
  unhide: () => {},
  unhideAll: () => {},
  showComplement: () => {},
  anyHidden: () => false,
};

function reset() {
  setShortcutOverrides(undefined);
}

test("default profile (F/D): ] still belongs to the playback transport, builder shown or not", () => {
  reset();
  const undo = setBuilderVisibilityHost(noopHost);
  const action = playbackKeyAction(event("]"))!;
  assert.equal(keyBelongsElsewhere(event("]"), action), false);
  undo();
  assert.equal(keyBelongsElsewhere(event("]"), action), false);
});

test("GeniE's keys (Next/Prev face on ]/[) win over the transport's own marker keys while the builder is shown", () => {
  reset();
  setShortcutOverrides(GENIE_KEYS);
  const undo = setBuilderVisibilityHost(noopHost);
  const next = playbackKeyAction(event("]"))!;
  const prev = playbackKeyAction(event("["))!;
  assert.equal(keyBelongsElsewhere(event("]"), next), true, "the builder's Next face is on ] under GeniE");
  assert.equal(keyBelongsElsewhere(event("["), prev), true, "and its Prev face is on [");
  undo();
  reset();
});

test("GeniE's keys, but the builder is NOT shown: the transport keeps its own marker keys", () => {
  reset();
  setShortcutOverrides(GENIE_KEYS);
  const next = playbackKeyAction(event("]"))!;
  assert.equal(keyBelongsElsewhere(event("]"), next), false, "no builder host lent at all");
  const undo = setBuilderVisibilityHost({ ...noopHost, cellsShown: () => false });
  assert.equal(keyBelongsElsewhere(event("]"), next), false, "a host, but its cells are not shown");
  undo();
  reset();
});

test("GeniE's keys do not touch the step (arrow) action's own rules", () => {
  reset();
  setShortcutOverrides(GENIE_KEYS);
  const undo = setBuilderVisibilityHost(noopHost);
  const step = playbackKeyAction({ ...event("ArrowRight") })!;
  assert.equal(step.kind, "step");
  assert.equal(keyBelongsElsewhere(event("ArrowRight"), step), true, "the builder shown already claims the arrows, same as before this fix");
  undo();
  reset();
});
