// M opens the Mirror panel for the current builder selection, wired through the key handler
// exactly as Shift+D wires duplicateSelection (duplicateSlice.test.ts's own "wired through the
// keyboard handler" test). Bare M only -- Shift+M stays core's own "open the Measure tab", so the
// builder must never claim it.

import assert from "node:assert/strict";
import { test } from "node:test";

import type { ProceduralDoc } from "@/services/viewerApi";

await import("../fixtures/panelRealm");

const { useCellBuilderStore } = await import("@/state/cellBuilderStore");
const { onKeyDown } = await import("@/components/viewer/cellbuilder/keyboard");

const st = () => useCellBuilderStore.getState();
const cellId = (name: string) => Object.values(st().cells).find((c) => c.name === name)!.id;

const doc = {
  schema_version: "1.1",
  grid: {},
  blueprint: {},
  spaces: [{ NAME: "Space_01", X: 0, Y: 0, Z: 0, DX: 4, DY: 4, DZ: 3 }],
} as unknown as ProceduralDoc;

function withModel(run: () => void): void {
  st().open("m", "Model", 1, doc);
  try {
    run();
  } finally {
    st().close();
  }
}

function press(key: string, shift = false): KeyboardEvent & { defaultPrevented: boolean } {
  const ev = {
    key: shift ? key.toUpperCase() : key,
    code: `Key${key.toUpperCase()}`,
    shiftKey: shift,
    ctrlKey: false,
    metaKey: false,
    altKey: false,
    target: null,
    defaultPrevented: false,
    preventDefault() {
      this.defaultPrevented = true;
    },
    stopPropagation() {},
  };
  return ev as unknown as KeyboardEvent & { defaultPrevented: boolean };
}

test("M opens the Mirror panel for the selected cell and claims the key", () => {
  withModel(() => {
    const s1 = cellId("Space_01");
    st().selectItems([s1], "only");
    assert.equal(st().mirrorDraft, null);

    const ev = press("m");
    onKeyDown({} as never, ev);

    assert.ok(st().mirrorDraft, "the panel opened");
    assert.equal(ev.defaultPrevented, true, "the key is claimed, like Shift+D's");
    st().cancelMirror(); // leave no panel open behind this test
  });
});

test("bare M with nothing selected leaves the key unclaimed (no panel, no preventDefault)", () => {
  withModel(() => {
    st().setSelection(null);
    st().selectItems([], "only");

    const ev = press("m");
    onKeyDown({} as never, ev);

    assert.equal(st().mirrorDraft, null);
    assert.equal(ev.defaultPrevented, false);
  });
});

test("Shift+M is left alone -- the builder never claims core's own Measure-tab chord", () => {
  withModel(() => {
    const s1 = cellId("Space_01");
    st().selectItems([s1], "only");

    const ev = press("m", true);
    onKeyDown({} as never, ev);

    assert.equal(st().mirrorDraft, null, "Shift+M does not open Mirror");
    assert.equal(ev.defaultPrevented, false, "left for core's dispatcher to claim as Shift+M");
  });
});
