// `lastOpenOrigin()` tells a shell that reacts to every model open (switching its own mode,
// say) whether THIS open was the page's own reload restore -- which only wants the same model
// and mode back, never a mode switch -- from an ordinary one, which a shell may still want to
// switch for (a Storage row click, say).

import assert from "node:assert/strict";
import { test } from "node:test";

import type { ProceduralDoc } from "@/services/viewerApi";

await import("../fixtures/panelRealm");

const { useCellBuilderStore } = await import("@/state/cellBuilderStore");
const { lastOpenOrigin } = await import("@/state/cellbuilder/documentSlice");

const st = () => useCellBuilderStore.getState();

const doc = { schema_version: "1.1", grid: {}, blueprint: {}, spaces: [], equipments: [] } as unknown as ProceduralDoc;

test("null for an ordinary open (a Storage row, a template, a brand-new model) -- no opts at all", () => {
  st().close();
  st().open("m1", "Model 1", 1, doc);
  assert.equal(lastOpenOrigin(), null);
  st().close();
});

test("null for an explicit {reveal} with no origin", () => {
  st().close();
  st().open("m1", "Model 1", 1, doc, { reveal: false });
  assert.equal(lastOpenOrigin(), null);
  st().close();
});

test('"restore" for the one caller that asks for it (sceneRestore\'s restoreProcedural)', () => {
  st().close();
  st().open("m1", "Model 1", 1, doc, { reveal: false, origin: "restore" });
  assert.equal(lastOpenOrigin(), "restore");
  st().close();
});

test("the next open overwrites it -- a restore does not leak into a later, ordinary open", () => {
  st().close();
  st().open("m1", "Model 1", 1, doc, { origin: "restore" });
  assert.equal(lastOpenOrigin(), "restore");
  st().open("m2", "Model 2", 1, doc);
  assert.equal(lastOpenOrigin(), null, "the second open names no origin, so it reads as ordinary");
  st().close();
});

test("close() clears it: nothing is open, so there is no 'why' to answer", () => {
  st().close();
  st().open("m1", "Model 1", 1, doc, { origin: "restore" });
  assert.equal(lastOpenOrigin(), "restore");
  st().close();
  assert.equal(lastOpenOrigin(), null);
});
