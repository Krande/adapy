import assert from "node:assert/strict";
import test from "node:test";

import {cachedModule, resolveModuleUrl} from "@/utils/wasm/emscriptenLoader";

// A worker bundled inline runs from a blob: URL, which a root-relative module
// specifier cannot be resolved against; the loader makes it absolute first.

test("a root-relative module URL is made absolute against the origin", () => {
    assert.equal(resolveModuleUrl("/wasm/adacpp_extrude.js", "http://127.0.0.1:8080"), "http://127.0.0.1:8080/wasm/adacpp_extrude.js");
});

test("absolute, protocol-relative and relative URLs are left alone", () => {
    assert.equal(resolveModuleUrl("https://cdn.example/x.js", "http://h"), "https://cdn.example/x.js");
    assert.equal(resolveModuleUrl("//cdn.example/x.js", "http://h"), "//cdn.example/x.js");
    assert.equal(resolveModuleUrl("./x.js", "http://h"), "./x.js");
});

test("without a usable origin the URL is passed through", () => {
    assert.equal(resolveModuleUrl("/wasm/x.js", undefined), "/wasm/x.js");
    assert.equal(resolveModuleUrl("/wasm/x.js", "null"), "/wasm/x.js");
});

// cachedModule: one instance per URL for the life of the worker, except that a failed
// load is forgotten. A worker that kept the rejected promise failed every later call
// until the page was reloaded.

function countingLoader(outcomes: Array<"fail" | "ok">) {
    const calls: string[] = [];
    const load = async (url: string) => {
        const outcome = outcomes[calls.length] ?? "ok";
        calls.push(url);
        if (outcome === "fail") throw new Error(`load ${calls.length} failed`);
        return {url, load: calls.length};
    };
    return {calls, load};
}

test("a module is loaded once and shared", async () => {
    const {calls, load} = countingLoader(["ok"]);
    const [a, b] = await Promise.all([cachedModule("/wasm/once.js", load), cachedModule("/wasm/once.js", load)]);
    const c = await cachedModule("/wasm/once.js", load);
    assert.equal(calls.length, 1);
    assert.equal(a, b);
    assert.equal(a, c);
});

test("a first load that rejects is forgotten: the second call loads again and succeeds", async () => {
    const {calls, load} = countingLoader(["fail", "ok"]);
    await assert.rejects(cachedModule("/wasm/retry.js", load), /load 1 failed/);
    const mod = await cachedModule("/wasm/retry.js", load);
    assert.deepEqual(mod, {url: "/wasm/retry.js", load: 2});
    // and the good module is now the cached one
    assert.equal(await cachedModule("/wasm/retry.js", load), mod);
    assert.equal(calls.length, 2);
});

test("callers waiting on the failed load all get its rejection, from one load", async () => {
    const {calls, load} = countingLoader(["fail", "ok"]);
    const results = await Promise.allSettled([cachedModule("/wasm/shared.js", load), cachedModule("/wasm/shared.js", load)]);
    assert.deepEqual(results.map((r) => r.status), ["rejected", "rejected"]);
    assert.equal(calls.length, 1);
});

test("a loader that throws synchronously is a failed load, and is retried", async () => {
    let n = 0;
    const load = (url: string): Promise<string> => {
        n += 1;
        if (n === 1) throw new Error("sync failure");
        return Promise.resolve(url);
    };
    await assert.rejects(cachedModule("/wasm/sync.js", load), /sync failure/);
    assert.equal(await cachedModule("/wasm/sync.js", load), "/wasm/sync.js");
});

test("modules are cached per URL", async () => {
    const {calls, load} = countingLoader(["fail", "ok"]);
    await assert.rejects(cachedModule("/wasm/a.js", load));
    assert.deepEqual(await cachedModule("/wasm/b.js", load), {url: "/wasm/b.js", load: 2});
    assert.deepEqual(calls, ["/wasm/a.js", "/wasm/b.js"]);
});
