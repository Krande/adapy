// Whether the open models can be read again, asked the way a load would read them, before they are taken off the screen.
import assert from "node:assert/strict";
import {afterEach, beforeEach, mock, test} from "node:test";

await import("../fixtures/panelRealm");
const {capabilities} = await import("@/services/capabilities");
const {putLocalDerived, clearLocalDerived} = await import("@/services/conversion/localDerived");
const {prefetchModel, dropPrefetchedModels} = await import("@/utils/scene/modelPrefetch");
const {resetDirectStoreProbe} = await import("@/utils/scene/directStoreProbe");
const {READ_CHECK_MS, modelsReadableAgain} = await import("@/utils/scene/modelsReadable");

const files = capabilities.files as unknown as Record<string, unknown>;
const saved = {requestDownloadUrl: files.requestDownloadUrl, blobUrl: files.blobUrl};
const realFetch = globalThis.fetch;
const stored = (glbKey: string, more = {}) => ({sourceName: glbKey, bytes: {from: "storage" as const, scope: "s", glbKey}, ...more});
const at = (url: string) => ({sourceName: url, bytes: {from: "url" as const, url}});
const flush = async () => {
    for (let i = 0; i < 20; i++) await new Promise((r) => setImmediate(r));
};

/** What answers, by address: a status, or "hangs". Everything else is refused. */
let answers: Record<string, number | "hangs"> = {};
let asked: string[] = [];
let bodies = 0;
beforeEach(() => {
    [answers, asked, bodies] = [{}, [], 0];
    resetDirectStoreProbe();
    files.requestDownloadUrl = async (_scope: string, key: string) => ({url: `store/${key}`});
    files.blobUrl = (_scope: string, key: string) => `server/${key}`;
    globalThis.fetch = (async (url: string) => {
        asked.push(url);
        const answer = answers[url];
        if (answer === "hangs") return await new Promise(() => {});
        const body = new ReadableStream({cancel: () => void bodies--});
        bodies++;
        return new Response(body, {status: answer ?? 404});
    }) as unknown as typeof fetch;
});
afterEach(() => {
    globalThis.fetch = realFetch;
    Object.assign(files, saved);
    clearLocalDerived();
});

test("a stored model that is gone can't be read again; one that is there can, without its body", async () => {
    assert.equal(await modelsReadableAgain([stored("gone.glb")]), false);
    answers["store/here.glb"] = 200;
    bodies = 0;
    assert.equal(await modelsReadableAgain([stored("here.glb")]), true);
    assert.equal(bodies, 0, "every body was ended");
});

test("a direct address that fails leaves the model readable through the server, as a load reads it", async () => {
    answers["server/a.glb"] = 200;
    assert.equal(await modelsReadableAgain([stored("a.glb")]), true);
    files.requestDownloadUrl = async () => Promise.reject(Object.assign(new Error("x failed: 404"), {status: 404}));
    assert.equal(await modelsReadableAgain([stored("a.glb")]), true, "the server serves keys the store does not hold");
    assert.equal(await modelsReadableAgain([stored("a.glb", {published: true})]), false, "of a publish the refusal is final");
});

test("what this browser holds needs no server", async () => {
    putLocalDerived("s", "made.glb", new Uint8Array([1]));
    await prefetchModel("server/ahead.glb", {download: async () => new ArrayBuffer(1)});
    const bytes = {sourceName: "b", bytes: {from: "bytes" as const, bytes: new Uint8Array([1])}};
    assert.equal(await modelsReadableAgain([stored("made.glb"), stored("ahead.glb", {published: true}), bytes]), true);
    assert.deepEqual(asked, []);
    dropPrefetchedModels(["server/ahead.glb"]);
});

test("models are asked for side by side, each for a limited time", async () => {
    mock.timers.enable({apis: ["setTimeout"]});
    try {
        Object.assign(answers, {"u/1": "hangs", "u/2": "hangs", "u/3": 200});
        let said: boolean | null = null;
        void modelsReadableAgain([at("u/1"), at("u/2"), at("u/3")]).then((r) => (said = r));
        await flush();
        assert.deepEqual(asked, ["u/1", "u/2", "u/3"]);
        mock.timers.tick(READ_CHECK_MS - 1);
        await flush();
        assert.equal(said, null);
        mock.timers.tick(1);
        await flush();
        assert.equal(said, false);

        files.requestDownloadUrl = () => new Promise(() => {}); // not even an address
        said = null;
        void modelsReadableAgain([stored("a.glb")]).then((r) => (said = r));
        await flush();
        mock.timers.tick(READ_CHECK_MS);
        await flush();
        assert.equal(said, false);
    } finally {
        mock.timers.reset();
    }
});

test("the first model that can't be read is the answer: the others are not waited for", async () => {
    answers["u/1"] = "hangs";
    assert.equal(await modelsReadableAgain([at("u/1"), at("u/gone")]), false);
});
