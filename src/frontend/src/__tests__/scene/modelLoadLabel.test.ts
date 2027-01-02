// What the progress row says while a stored model loads: the file's own name, not its encoded key.

import assert from "node:assert/strict";
import { test } from "node:test";

await import("../fixtures/panelRealm");
const { loadGLTF } = await import("@/components/viewer/sceneHelpers/asyncModelLoader");
const { useConversionStore } = await import("@/state/conversionStore");

const BLOBS = "http://localhost/api/scopes/shared/blobs/";

test("a file in a folder is named by its own name on the load row", async () => {
  const realFetch = globalThis.fetch;
  globalThis.fetch = (async () => new Response("", { status: 404 })) as typeof fetch;
  const said: string[] = [];
  const stop = useConversionStore.subscribe((s) => {
    const job = s.jobs["model-load"];
    if (job) said.push(`${job.derivedKey}: ${job.stage}`);
  });
  try {
    for (const key of [encodeURIComponent("models/a b.glb"), "models%2F50%.glb"]) await assert.rejects(loadGLTF(BLOBS + key));
  } finally {
    stop();
    useConversionStore.getState().clearJob("model-load");
    globalThis.fetch = realFetch;
  }
  assert.deepEqual(said, ["a b.glb: Loading a b.glb", "a b.glb: Load failed", "50%.glb: Loading 50%.glb", "50%.glb: Load failed"]);
});
