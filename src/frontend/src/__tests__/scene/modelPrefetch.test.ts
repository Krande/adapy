// A model's bytes downloaded ahead of its load (utils/scene/modelPrefetch.ts): handed over once, a
// failed download left to the loader's own fetch, and nothing held after a cancelled bulk load.
import assert from "node:assert/strict";
import { test } from "node:test";

import { dropPrefetchedModels, prefetchedModelCount, prefetchModel, takePrefetchedModel } from "@/utils/scene/modelPrefetch";

function fakeFetch(bodies: Record<string, number[] | number>) {
  const calls: { url: string; init?: RequestInit }[] = [];
  const fetch = async (url: string, init?: RequestInit): Promise<Response> => {
    calls.push({ url, init });
    const body = bodies[url];
    if (typeof body === "number") return new Response(null, { status: body, statusText: "nope" });
    return new Response(new Uint8Array(body ?? []));
  };
  return { fetch, calls };
}

test("bytes downloaded ahead are handed over once", async () => {
  const { fetch, calls } = fakeFetch({ "https://x/a.glb": [1, 2, 3] });
  await prefetchModel("https://x/a.glb", { fetch, headers: { Authorization: "Bearer t" } });
  assert.deepEqual(calls[0].init?.headers, { Authorization: "Bearer t" });

  const bytes = await takePrefetchedModel("https://x/a.glb");
  assert.deepEqual([...new Uint8Array(bytes!)], [1, 2, 3]);
  assert.equal(await takePrefetchedModel("https://x/a.glb"), null);
  assert.equal(prefetchedModelCount(), 0);
});

test("a URL already being downloaded is not downloaded twice", async () => {
  const { fetch, calls } = fakeFetch({ "https://x/b.glb": [4] });
  await Promise.all([prefetchModel("https://x/b.glb", { fetch }), prefetchModel("https://x/b.glb", { fetch })]);
  assert.equal(calls.length, 1);
  dropPrefetchedModels(["https://x/b.glb"]);
});

test("a failed download resolves, and leaves the load to the loader", async () => {
  const { fetch } = fakeFetch({ "https://x/c.glb": 401 });
  await prefetchModel("https://x/c.glb", { fetch });
  assert.equal(await takePrefetchedModel("https://x/c.glb"), null);
  assert.equal(prefetchedModelCount(), 0);

  const throwing = async (): Promise<Response> => {
    throw new TypeError("network down");
  };
  await prefetchModel("https://x/d.glb", { fetch: throwing });
  assert.equal(await takePrefetchedModel("https://x/d.glb"), null);
});

test("a loader that asks while the download is still under way waits for it", async () => {
  let release!: () => void;
  const gate = new Promise<void>((resolve) => (release = resolve));
  const fetch = async (): Promise<Response> => {
    await gate;
    return new Response(new Uint8Array([9]));
  };
  void prefetchModel("https://x/e.glb", { fetch });
  const taking = takePrefetchedModel("https://x/e.glb");
  release();
  assert.deepEqual([...new Uint8Array((await taking)!)], [9]);
});

test("what a cancelled bulk load never loaded is dropped", async () => {
  const { fetch } = fakeFetch({ "https://x/f.glb": [1], "https://x/g.glb": [2] });
  await prefetchModel("https://x/f.glb", { fetch });
  await prefetchModel("https://x/g.glb", { fetch });
  assert.equal(prefetchedModelCount(), 2);
  dropPrefetchedModels(["https://x/f.glb", "https://x/g.glb", "https://x/never.glb"]);
  assert.equal(prefetchedModelCount(), 0);
  assert.equal(await takePrefetchedModel("https://x/f.glb"), null);
});
