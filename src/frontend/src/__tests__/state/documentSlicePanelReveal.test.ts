// Opening a procedural model always reveals the Builder panel in core's own UI (no shell modes),
// as it always has. In a MODED shell the panel's state is left exactly as it is by default --
// the shell decides whether a Storage open should switch to it (a follow-up for shells to make
// their own call on); `open(..., {reveal})` lets a caller say so explicitly either way (a scene
// restore always asks for `{reveal: false}`).

import assert from "node:assert/strict";
import { test } from "node:test";

import type { ProceduralDoc } from "@/services/viewerApi";

await import("../fixtures/panelRealm");

const { useCellBuilderStore } = await import("@/state/cellBuilderStore");
const { setShellModes } = await import("@/layout/shellModes");

const st = () => useCellBuilderStore.getState();

const doc = { schema_version: "1.1", grid: {}, blueprint: {}, spaces: [], equipments: [] } as unknown as ProceduralDoc;

function reset() {
  st().close();
  setShellModes([]);
}

test("core's own UI (no shell modes): open() always reveals the panel, as before", () => {
  reset();
  st().setPanelVisible(false);
  st().open("m1", "Model 1", 1, doc);
  assert.equal(st().panelVisible, true);
  reset();
});

test("a moded shell: open() leaves the panel's state as it is", () => {
  reset();
  setShellModes([{ id: "t-mode", label: "Mode", order: 0 }]);
  st().setPanelVisible(false);
  st().open("m1", "Model 1", 1, doc);
  assert.equal(st().panelVisible, false, "unchanged: a storage open in a moded shell does not force the panel open");

  st().setPanelVisible(true);
  st().open("m2", "Model 2", 1, doc);
  assert.equal(st().panelVisible, true, "unchanged the other way too");
  reset();
});

test("an explicit {reveal} always wins, moded shell or not", () => {
  reset();
  setShellModes([{ id: "t-mode", label: "Mode", order: 0 }]);
  st().setPanelVisible(false);
  st().open("m1", "Model 1", 1, doc, { reveal: true });
  assert.equal(st().panelVisible, true, "explicit reveal, even in a moded shell");

  st().setPanelVisible(true);
  st().open("m2", "Model 2", 1, doc, { reveal: false });
  assert.equal(st().panelVisible, true, "{reveal:false} means 'leave it', not 'hide it': still true here");

  reset();
  st().setPanelVisible(true);
  st().open("m3", "Model 3", 1, doc, { reveal: false });
  assert.equal(st().panelVisible, true, "core's own UI, {reveal:false}: left as it was (true)");
  st().close();
  st().setPanelVisible(false);
  st().open("m4", "Model 4", 1, doc, { reveal: false });
  assert.equal(st().panelVisible, false, "and left false when it was false");
  reset();
});
