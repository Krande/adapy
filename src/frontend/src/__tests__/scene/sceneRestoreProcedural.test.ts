// The procedural model (Topology Input) open in the builder is recorded by id
// (utils/scene/sceneRecord.ts's `procedural`) and reopened on a reload, at its last saved
// revision, alongside the restored Output model -- without the ?procedural= deep link, which is
// stripped from the URL once read and so cannot survive a reload on its own. Fetched through
// `capabilities.procedural.fetchModel` (the capability seam `utils/scene` is on), not `viewerApi`
// directly.

import assert from "node:assert/strict";
import { test } from "node:test";

await import("../fixtures/panelRealm");

const { useCellBuilderStore } = await import("@/state/cellBuilderStore");
const { capabilities } = await import("@/services/capabilities");
const { readSceneRecord, writeSceneRecord, EMPTY_SCENE_RECORD } = await import("@/utils/scene/sceneRecord");
const { restoreProcedural, restoreScene } = await import("@/utils/scene/sceneRestore");
const { lastOpenOrigin } = await import("@/state/cellbuilder/documentSlice");

type FetchModel = typeof capabilities.procedural.fetchModel;
const realFetch: FetchModel = capabilities.procedural.fetchModel.bind(capabilities.procedural);
function stubFetch(fn: FetchModel) {
  capabilities.procedural.fetchModel = fn;
}

const SCOPE = "shared";

const doc = { schema_version: "1.1", grid: {}, blueprint: {}, spaces: [], equipments: [] };

test.afterEach(() => {
  stubFetch(realFetch);
  useCellBuilderStore.getState().close();
  writeSceneRecord(SCOPE, EMPTY_SCENE_RECORD);
});

test("no recorded procedural model: a no-op", async () => {
  const note = await restoreProcedural(EMPTY_SCENE_RECORD, SCOPE);
  assert.equal(note, null);
  assert.equal(useCellBuilderStore.getState().active, null);
});

test("already the builder's active model (a deep link got there first): left alone, not refetched", async () => {
  useCellBuilderStore.getState().open("m1", "Beam frame", 3, doc as never);
  let asked = 0;
  stubFetch(async (source) => {
    asked++;
    return realFetch(source);
  });
  const note = await restoreProcedural({ v: 1, models: [], camera: null, procedural: { modelId: "m1", name: "Beam frame" } }, SCOPE);
  assert.equal(note, null);
  assert.equal(asked, 0, "not refetched: the right model is already open");
});

test("reopens the recorded model at whatever revision the server now has, without revealing the panel", async () => {
  const asked: Array<{ scope?: string | null; modelId?: string | null }> = [];
  stubFetch(async (source) => {
    asked.push(source);
    return { available: true, doc: doc as never, id: source.modelId!, name: "Beam frame", revision: 7 };
  });
  useCellBuilderStore.getState().setPanelVisible(false);
  const note = await restoreProcedural({ v: 1, models: [], camera: null, procedural: { modelId: "m1", name: "Beam frame (old name)" } }, SCOPE);
  assert.equal(note, null);
  assert.deepEqual(asked, [{ scope: SCOPE, modelId: "m1" }]);
  const active = useCellBuilderStore.getState().active;
  assert.equal(active?.modelId, "m1");
  assert.equal(active?.revision, 7, "the server's current (last saved) revision, not one remembered in the record");
  assert.equal(useCellBuilderStore.getState().panelVisible, false, "{reveal: false}: a reload does not pop the panel open");
  assert.equal(lastOpenOrigin(), "restore", "marked so a shell can tell this open from an explicit Storage one");
});

test("a model that resolves with no revision (a transport that cannot answer, e.g. websocket) is treated as unavailable", async () => {
  stubFetch(async () => ({ available: true, doc: doc as never })); // no id/name/revision
  const note = await restoreProcedural({ v: 1, models: [], camera: null, procedural: { modelId: "m1", name: "Beam frame" } }, SCOPE);
  assert.match(note ?? "", /no longer in storage/);
  assert.equal(useCellBuilderStore.getState().active, null);
});

test("a model no longer in storage (REST's 404, gone: true) is dropped from the record quietly, with a note", async () => {
  stubFetch(async () => ({ available: false, gone: true }));
  writeSceneRecord(SCOPE, { v: 1, models: [], camera: null, procedural: { modelId: "gone", name: "Old model" } });
  const note = await restoreProcedural(readSceneRecord(SCOPE), SCOPE);
  assert.match(note ?? "", /no longer in storage/);
  assert.match(note ?? "", /Old model/);
  assert.equal(readSceneRecord(SCOPE).procedural, undefined, "dropped from the stored record");
  assert.equal(useCellBuilderStore.getState().active, null);
});

test("a transient failure (available: false, not confirmed gone) keeps the record and tries again next time", async () => {
  stubFetch(async () => ({ available: false })); // a 500, a dropped connection -- not a 404
  writeSceneRecord(SCOPE, { v: 1, models: [], camera: null, procedural: { modelId: "m1", name: "Beam frame" } });
  const note = await restoreProcedural(readSceneRecord(SCOPE), SCOPE);
  assert.equal(note, null, "no 'gone' note for something that may well still be there");
  assert.deepEqual(readSceneRecord(SCOPE).procedural, { modelId: "m1", name: "Beam frame" }, "kept, to be tried again on the next load");
  assert.equal(useCellBuilderStore.getState().active, null, "not opened either -- there is no doc to open it with");
});

test("fetchModel throwing (it never should, but defensively) is treated the same conservative way", async () => {
  stubFetch(async () => {
    throw new Error("network error");
  });
  writeSceneRecord(SCOPE, { v: 1, models: [], camera: null, procedural: { modelId: "m1", name: "Beam frame" } });
  const note = await restoreProcedural(readSceneRecord(SCOPE), SCOPE);
  assert.equal(note, null);
  assert.deepEqual(readSceneRecord(SCOPE).procedural, { modelId: "m1", name: "Beam frame" }, "kept");
});

test("restoreScene (end to end, once per page): reopens the recorded procedural model alongside an otherwise-empty restore", async () => {
  stubFetch(async (source) => {
    assert.equal(source.scope, SCOPE);
    return { available: true, doc: doc as never, id: source.modelId!, name: "Beam frame", revision: 2 };
  });
  writeSceneRecord(SCOPE, { v: 1, models: [], camera: null, procedural: { modelId: "m-e2e", name: "Beam frame" } });
  await restoreScene();
  assert.equal(useCellBuilderStore.getState().active?.modelId, "m-e2e");
});
