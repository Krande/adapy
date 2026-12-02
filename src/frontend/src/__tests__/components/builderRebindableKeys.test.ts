// The builder's Next / Prev face keys (F / D by default) are no longer hard-coded -- a
// controls profile (or the Shortcut Keys dialog) may move them, same as any other key, through
// `core:builder-next-element` / `-prev-element`'s `rebindable` flag (layout/coreShortcutTable.ts).
// The GeniE profile moves them to ] / [ so F is free for its own Fit all.

import assert from "node:assert/strict";
import { test } from "node:test";

await import("../fixtures/panelRealm");

const { useCellBuilderStore } = await import("@/state/cellBuilderStore");
const { onKeyDown } = await import("@/components/viewer/cellbuilder/keyboard");
const { setShortcutOverrides, coreShortcutKeys } = await import("@/layout/shortcuts");
const { useControlsProfileStore } = await import("@/state/controlsProfileStore");
const { GENIE_PROFILE_ID, DEFAULT_PROFILE_ID } = await import("@/utils/camera/controlProfiles");
const { layoutStore } = await import("@/layout/layoutStore");

const cell = { id: "s1", name: "S1", kind: "cell", origin: [0, 0, 0], size: [4, 4, 3] };

function stubCtx(): Record<string, unknown> {
  const any: unknown = new Proxy(function () {}, { get: (_t, p) => (p === Symbol.toPrimitive ? () => 0 : any), apply: () => any, set: () => true });
  const base: Record<string, unknown> = { numEntry: null, placeEntry: null, equipEntry: null, openEntry: null, modalMove: null, loftActive: null };
  return new Proxy(base, { get: (t, p) => (p in t ? t[p as string] : any), set: (t, p, v) => ((t[p as string] = v), true) });
}

function press(key: string): KeyboardEvent {
  return {
    key, code: key, shiftKey: false, ctrlKey: false, metaKey: false, altKey: false, repeat: false, target: null,
    preventDefault() {}, stopPropagation() {},
  } as unknown as KeyboardEvent;
}

test("by default F / D cycle the selected face, as always", () => {
  const realGetState = useCellBuilderStore.getState;
  let dir: number | null = null;
  const state = { active: { modelId: "m", name: "demo", revision: 1 }, cells: { s1: cell }, selection: { kind: "face", cellId: "s1", faceIndex: 0 }, mode: "idle", cycleSelectionElement: (d: 1 | -1) => (dir = d) };
  (useCellBuilderStore as unknown as { getState: () => unknown }).getState = () => state;
  try {
    onKeyDown(stubCtx() as never, press("f"));
    assert.equal(dir, 1, "F: next");
    dir = null;
    onKeyDown(stubCtx() as never, press("d"));
    assert.equal(dir, -1, "D: previous");
  } finally {
    (useCellBuilderStore as unknown as { getState: typeof realGetState }).getState = realGetState;
  }
});

test("rebound (an override on the chosen local key): the new chord cycles, F / D no longer do", () => {
  const realGetState = useCellBuilderStore.getState;
  let dir: number | null = null;
  const state = { active: { modelId: "m", name: "demo", revision: 1 }, cells: { s1: cell }, selection: { kind: "face", cellId: "s1", faceIndex: 0 }, mode: "idle", cycleSelectionElement: (d: 1 | -1) => (dir = d) };
  (useCellBuilderStore as unknown as { getState: () => unknown }).getState = () => state;
  setShortcutOverrides({ "core:builder-next-element": "]", "core:builder-prev-element": "[" });
  try {
    assert.equal(coreShortcutKeys("core:builder-next-element"), "]");
    onKeyDown(stubCtx() as never, press("f"));
    assert.equal(dir, null, "F no longer means next: it is free for something else (Fit all)");
    onKeyDown(stubCtx() as never, press("]"));
    assert.equal(dir, 1, "] is the rebound next");
    dir = null;
    onKeyDown(stubCtx() as never, press("["));
    assert.equal(dir, -1, "[ is the rebound previous");
  } finally {
    (useCellBuilderStore as unknown as { getState: typeof realGetState }).getState = realGetState;
    setShortcutOverrides({});
  }
});

test("unbound (null override): neither the default key nor any other fires it", () => {
  const realGetState = useCellBuilderStore.getState;
  let dir: number | null = null;
  const state = { active: { modelId: "m", name: "demo", revision: 1 }, cells: { s1: cell }, selection: { kind: "face", cellId: "s1", faceIndex: 0 }, mode: "idle", cycleSelectionElement: (d: 1 | -1) => (dir = d) };
  (useCellBuilderStore as unknown as { getState: () => unknown }).getState = () => state;
  setShortcutOverrides({ "core:builder-next-element": null });
  try {
    assert.equal(coreShortcutKeys("core:builder-next-element"), undefined);
    onKeyDown(stubCtx() as never, press("f"));
    assert.equal(dir, null);
  } finally {
    (useCellBuilderStore as unknown as { getState: typeof realGetState }).getState = realGetState;
    setShortcutOverrides({});
  }
});

test("the GeniE controls profile moves Next/Prev face to ]/[ through the layout prefs", () => {
  const before = useControlsProfileStore.getState();
  try {
    useControlsProfileStore.getState().choose(GENIE_PROFILE_ID);
    assert.equal(coreShortcutKeys("core:builder-next-element"), "]");
    assert.equal(coreShortcutKeys("core:builder-prev-element"), "[");
    assert.equal(coreShortcutKeys("core:fit-all"), "F");
    assert.equal(coreShortcutKeys("core:command-palette"), "C");
  } finally {
    useControlsProfileStore.getState().choose(DEFAULT_PROFILE_ID);
    useControlsProfileStore.setState({ custom: before.custom, activeId: DEFAULT_PROFILE_ID, appliedKeys: undefined });
    layoutStore.getState().resetKeyOverrides();
  }
});
