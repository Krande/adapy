// createAndOpenProceduralModel: with no shell hook installed (today's behaviour, and
// Classic always) it creates and opens an empty model exactly as before. With a shell's
// `newModelDoc` hook returning a seed, it creates the model FOR that engine and commits the
// seed's doc before opening -- the same create -> commit -> refetch -> open sequence "New
// model from template" uses (useProceduralModels.ts's createProceduralModelFromTemplate).

import assert from "node:assert/strict";
import { afterEach, test } from "node:test";

import { setDialogHost } from "@/plugins/dialogs";
import { createAndOpenProceduralModel } from "@/utils/cellbuilder/newModel";
import { setBuilderDefaults } from "@/state/cellbuilder/builderDefaults";
import { viewerApi } from "@/services/viewerApi";
import { useCellBuilderStore } from "@/state/cellBuilderStore";
import type { ProceduralDoc, ProceduralModelDetail } from "@/services/api/procedural";

const realCreate = viewerApi.createProceduralModel;
const realCommit = viewerApi.commitProceduralModel;
const realGet = viewerApi.getProceduralModel;

afterEach(() => {
  viewerApi.createProceduralModel = realCreate;
  viewerApi.commitProceduralModel = realCommit;
  viewerApi.getProceduralModel = realGet;
  setBuilderDefaults(null);
  setDialogHost(null);
  useCellBuilderStore.getState().close();
});

function stubPrompt(name: string | null): void {
  setDialogHost({ prompt: async () => name });
}

test("with no seed, creates and opens the empty model exactly as before", async () => {
  stubPrompt("My model");
  const calls: unknown[][] = [];
  viewerApi.createProceduralModel = (async (...args: unknown[]) => {
    calls.push(args);
    const n = args[1] as string;
    return { id: "m1", name: n, revision: 0, created_by: null, created_at: null, updated_at: null, doc: { spaces: [], equipments: [] } } as ProceduralModelDetail;
  }) as unknown as typeof viewerApi.createProceduralModel;
  viewerApi.commitProceduralModel = (async () => {
    throw new Error("must not commit when there is no seed");
  }) as unknown as typeof viewerApi.commitProceduralModel;

  const ok = await createAndOpenProceduralModel("shared");
  assert.equal(ok, true);
  assert.deepEqual(calls, [["shared", "My model"]], "no third argument at all -- the server picks the engine");
  const active = useCellBuilderStore.getState().active;
  assert.equal(active?.modelId, "m1");
  assert.equal(active?.revision, 0);
});

test("a shell's seed creates the model for its engine and commits the doc before opening", async () => {
  stubPrompt("Seeded model");
  const seedDoc: ProceduralDoc = { spaces: [{ NAME: "Space1" }], equipments: [] } as unknown as ProceduralDoc;
  setBuilderDefaults({ newModelDoc: () => ({ engine: "capability-engine", doc: seedDoc }) });

  const calls: string[] = [];
  viewerApi.createProceduralModel = (async (scope: string, n: string, opts?: { engine?: string }) => {
    calls.push(`create(${scope},${n},${opts?.engine})`);
    return { id: "m2", name: n, revision: 0, created_by: null, created_at: null, updated_at: null, doc: { spaces: [], equipments: [] } } as ProceduralModelDetail;
  }) as unknown as typeof viewerApi.createProceduralModel;
  viewerApi.commitProceduralModel = (async (scope: string, id: string, doc: ProceduralDoc, baseRevision: number) => {
    calls.push(`commit(${scope},${id},${JSON.stringify(doc)},${baseRevision})`);
    return { id, revision: 1 };
  }) as unknown as typeof viewerApi.commitProceduralModel;
  viewerApi.getProceduralModel = (async (scope: string, id: string) => {
    calls.push(`get(${scope},${id})`);
    return { id, name: "Seeded model", revision: 1, created_by: null, created_at: null, updated_at: null, doc: { ...seedDoc, engine: "capability-engine" } } as ProceduralModelDetail;
  }) as unknown as typeof viewerApi.getProceduralModel;

  const ok = await createAndOpenProceduralModel("shared");
  assert.equal(ok, true);
  assert.deepEqual(calls, [
    "create(shared,Seeded model,capability-engine)",
    `commit(shared,m2,${JSON.stringify({ ...seedDoc, engine: "capability-engine" })},0)`,
    "get(shared,m2)",
  ]);
  const active = useCellBuilderStore.getState().active;
  assert.equal(active?.modelId, "m2");
  assert.equal(active?.revision, 1, "the revision commit() answered, not whatever get() happens to read back");
});

test("a seed that already names its engine in the doc is committed verbatim (not double-stamped)", async () => {
  stubPrompt("Already tagged");
  const seedDoc: ProceduralDoc = { engine: "capability-engine", spaces: [], equipments: [] } as unknown as ProceduralDoc;
  setBuilderDefaults({ newModelDoc: () => ({ engine: "capability-engine", doc: seedDoc }) });

  let committed: ProceduralDoc | null = null;
  viewerApi.createProceduralModel = (async (_scope: string, n: string) => ({
    id: "m3", name: n, revision: 0, created_by: null, created_at: null, updated_at: null, doc: { spaces: [], equipments: [] },
  })) as unknown as typeof viewerApi.createProceduralModel;
  viewerApi.commitProceduralModel = (async (_scope: string, _id: string, doc: ProceduralDoc) => {
    committed = doc;
    return { id: "m3", revision: 1 };
  }) as unknown as typeof viewerApi.commitProceduralModel;
  viewerApi.getProceduralModel = (async (_scope: string, id: string) => ({
    id, name: "Already tagged", revision: 1, created_by: null, created_at: null, updated_at: null, doc: seedDoc,
  })) as unknown as typeof viewerApi.getProceduralModel;

  await createAndOpenProceduralModel("shared");
  assert.deepEqual(committed, seedDoc);
});

test("a failed newModelDoc lookup falls back to the empty doc rather than failing creation", async () => {
  stubPrompt("Fallback");
  setBuilderDefaults({
    newModelDoc: () => {
      throw new Error("the shell's template lookup is unavailable");
    },
  });
  viewerApi.createProceduralModel = (async (_scope: string, n: string, opts?: unknown) => {
    assert.equal(opts, undefined, "no engine override when the seed lookup failed");
    return { id: "m4", name: n, revision: 0, created_by: null, created_at: null, updated_at: null, doc: { spaces: [], equipments: [] } };
  }) as unknown as typeof viewerApi.createProceduralModel;
  viewerApi.commitProceduralModel = (async () => {
    throw new Error("must not commit when the seed lookup failed");
  }) as unknown as typeof viewerApi.commitProceduralModel;

  const ok = await createAndOpenProceduralModel("shared");
  assert.equal(ok, true);
  assert.equal(useCellBuilderStore.getState().active?.modelId, "m4");
});

test("cancelling the name prompt creates nothing", async () => {
  stubPrompt(null);
  let created = false;
  viewerApi.createProceduralModel = (async () => {
    created = true;
    throw new Error("must not be called");
  }) as unknown as typeof viewerApi.createProceduralModel;
  const ok = await createAndOpenProceduralModel("shared");
  assert.equal(ok, false);
  assert.equal(created, false);
});
