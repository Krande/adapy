// The asset-build pool: a Sources-tab bulk load's builds run side by side in several Pyodide
// workers (the main one first, extra ones only while every worker is busy), every other browser
// job stays on the main worker, and the bulk load puts models into the scene as their builds
// finish -- a site, or any element inside one, alike: each is one node build.
import assert from "node:assert/strict";
import test from "node:test";

import { loadAsPrepared, prepareWindow, type BulkLoadable, type BulkLoadOperation } from "@/components/asset_browser/assetsTab/bulkLoad";
import { assetBuildPoolSize, MAX_ASSET_BUILD_WORKERS } from "@/utils/pyodide/assetBuildPool";
import { loadPluginWheelsManifest } from "@/utils/pyodide/pluginWheels";

test("the pool is half the cores and one worker per 2 GB, at least one and at most the cap", () => {
    assert.equal(assetBuildPoolSize({ hardwareConcurrency: 16, deviceMemory: 8 }), MAX_ASSET_BUILD_WORKERS);
    assert.equal(assetBuildPoolSize({ hardwareConcurrency: 4, deviceMemory: 8 }), 2);
    assert.equal(assetBuildPoolSize({ hardwareConcurrency: 16, deviceMemory: 4 }), 2);
    assert.equal(assetBuildPoolSize({ hardwareConcurrency: 1, deviceMemory: 0.5 }), 1);
    // No hints (a browser that reports neither): 4 cores, 8 GB assumed.
    assert.equal(assetBuildPoolSize({}), 2);
});

test("a bulk load prepares one node more than there are build workers, and never fewer than eight", () => {
    assert.equal(prepareWindow(1), 8);
    assert.equal(prepareWindow(4), 8);
    assert.equal(prepareWindow(9), 10);
});

// --- the pool, over stand-in workers ----------------------------------------------------------------

type Listener = (e: { data: unknown }) => void;

/** A stand-in Pyodide worker: boots on the first message, answers a plugin job when `finish` is
 *  called with its reqId (so a test decides who finishes first), and a conversion at once. */
class FakeWorker {
    static spawned: FakeWorker[] = [];
    listeners: { message: Listener[]; error: Listener[] } = { message: [], error: [] };
    posted: Array<Record<string, unknown>> = [];
    terminated = false;
    constructor() {
        FakeWorker.spawned.push(this);
    }
    addEventListener(type: "message" | "error", fn: Listener) {
        this.listeners[type].push(fn);
    }
    removeEventListener(type: "message" | "error", fn: Listener) {
        this.listeners[type] = this.listeners[type].filter((f) => f !== fn);
    }
    emit(data: unknown) {
        for (const fn of [...this.listeners.message]) fn({ data });
    }
    postMessage(msg: Record<string, unknown>) {
        this.posted.push(msg);
        const reply = (data: unknown) => setTimeout(() => !this.terminated && this.emit(data), 1);
        if (msg.type === "boot") reply({ type: "ready" });
        else if (msg.type === "convert") reply({ type: "result", reqId: msg.reqId, bytes: new Uint8Array([7]) });
    }
    jobs(): Array<Record<string, unknown>> {
        return this.posted.filter((m) => m.type === "run-plugin-job");
    }
    finish(job: Record<string, unknown>) {
        this.emit({ type: "plugin-result", reqId: job.reqId, summary: { ok: true, node: (job.options as { node?: string }).node }, localArtefacts: [] });
    }
    terminate() {
        this.terminated = true;
    }
}

const MANIFEST = { plugins: { "asset-build-example": { wheel: "asset_build_example-1.0.0-py3-none-any.whl" } } };

async function pool(size: number) {
    const mod = await import("@/utils/pyodide/pyodide_converter");
    FakeWorker.spawned = [];
    mod.__pyodideTesting.reset();
    mod.__pyodideTesting.setWorkerFactory(() => new FakeWorker() as unknown as Worker);
    mod.__pyodideTesting.setBuildPoolSize(size);
    await loadPluginWheelsManifest((async () => new Response(JSON.stringify(MANIFEST))) as typeof fetch, true);
    return mod;
}

const build = (mod: Awaited<ReturnType<typeof pool>>, node: string) =>
    mod.runAssetBuildViaPyodide({ pluginId: "asset-build-example", scope: "s", options: { node } });

/** Wait (bounded) until `n` plugin jobs have been posted across the workers. */
async function untilJobs(n: number) {
    const count = () => FakeWorker.spawned.reduce((sum, w) => sum + w.jobs().length, 0);
    for (let t = 0; count() < n && t < 200; t++) await new Promise((r) => setTimeout(r, 5));
    await new Promise((r) => setTimeout(r, 10));
    return count();
}

test("builds asked for together run side by side, one worker each, up to the pool size", async () => {
    const mod = await pool(3);
    const builds = ["site-a", "site-b", "/SITE-C/ZONE-1"].map((n) => build(mod, n));
    assert.equal(await untilJobs(3), 3);
    assert.equal(FakeWorker.spawned.length, 3, "a worker per build");
    assert.deepEqual(
        FakeWorker.spawned.map((w) => w.jobs().length),
        [1, 1, 1],
        "every build is on its own worker at the same time",
    );
    // A fourth waits on a busy worker; the pool does not grow past its size.
    const fourth = build(mod, "site-d");
    await new Promise((r) => setTimeout(r, 20));
    assert.equal(FakeWorker.spawned.length, 3);
    // Finished in reverse: each answer reaches its own caller.
    for (const w of [...FakeWorker.spawned].reverse()) w.finish(w.jobs()[0]);
    const answers = await Promise.all(builds);
    assert.deepEqual(
        answers.map((a) => a.summary.node),
        ["site-a", "site-b", "/SITE-C/ZONE-1"],
    );
    assert.equal(await untilJobs(4), 4, "the queued build ran once a worker was free");
    const busy = FakeWorker.spawned.find((w) => w.jobs().length === 2)!;
    busy.finish(busy.jobs()[1]);
    assert.equal((await fourth).summary.node, "site-d");
    mod.__pyodideTesting.reset();
});

test("one build at a time stays on the warm main worker: no extra worker is spawned", async () => {
    const mod = await pool(4);
    for (const node of ["site-a", "site-b"]) {
        const p = build(mod, node);
        const n = await untilJobs(node === "site-a" ? 1 : 2);
        const w = FakeWorker.spawned[0];
        w.finish(w.jobs()[n - 1]);
        await p;
    }
    assert.equal(FakeWorker.spawned.length, 1);
    assert.equal(mod.__pyodideTesting.buildLaneCount, 1);
    mod.__pyodideTesting.reset();
});

test("other browser jobs stay on the main worker while builds fill the extra ones", async () => {
    const mod = await pool(2);
    const a = build(mod, "site-a");
    const b = build(mod, "site-b");
    await untilJobs(2);
    assert.equal(FakeWorker.spawned.length, 2);
    // A conversion queues behind the main worker's build, never on the extra build worker.
    const conversion = mod.convertViaPyodide("ifc", new ArrayBuffer(4));
    const [main, extra] = FakeWorker.spawned;
    main.finish(main.jobs()[0]);
    assert.deepEqual(Array.from(await conversion), [7]);
    assert.ok(main.posted.some((m) => m.type === "convert"));
    assert.ok(!extra.posted.some((m) => m.type === "convert"));
    extra.finish(extra.jobs()[0]);
    await Promise.all([a, b]);
    mod.__pyodideTesting.reset();
});

test("an extra build worker is terminated once idle; the main worker stays", async () => {
    const mod = await pool(2);
    mod.__pyodideTesting.setBuildLaneIdleMs(20);
    const a = build(mod, "site-a");
    const b = build(mod, "site-b");
    await untilJobs(2);
    const [main, extra] = FakeWorker.spawned;
    main.finish(main.jobs()[0]);
    extra.finish(extra.jobs()[0]);
    await Promise.all([a, b]);
    assert.equal(mod.__pyodideTesting.buildLaneCount, 2);
    await new Promise((r) => setTimeout(r, 60));
    assert.equal(extra.terminated, true, "the idle extra worker was terminated");
    assert.equal(main.terminated, false, "the main worker is never retired");
    assert.equal(mod.__pyodideTesting.buildLaneCount, 1);
    mod.__pyodideTesting.reset();
});

// --- the bulk load: prepared side by side, loaded as ready ------------------------------------------

function deferred<T>() {
    let resolve!: (v: T) => void;
    let reject!: (e: unknown) => void;
    const promise = new Promise<T>((res, rej) => {
        resolve = res;
        reject = rej;
    });
    return { promise, resolve, reject };
}

type Prepared = { id: string };
type Control = BulkLoadable<Prepared, BulkLoadOperation>;

function fakeOp(): BulkLoadOperation {
    return { signal: new AbortController().signal };
}

function controls(ids: string[], log: string[]) {
    const gates = new Map(ids.map((id) => [id, deferred<Prepared>()]));
    const prepared: string[] = [];
    const list: Control[] = ids.map((id) => ({
        prepare: () => {
            prepared.push(id);
            return gates.get(id)!.promise;
        },
        load: async (p?: Promise<Prepared>) => {
            await p?.catch(() => undefined);
            log.push(id);
        },
    }));
    return { list, gates, prepared };
}

const run = (list: Control[], op: BulkLoadOperation, width: number) =>
    loadAsPrepared<Prepared, Control, BulkLoadOperation>(list, op, width);
const ok = (id: string): Prepared => ({ id });

const tick = () => new Promise((r) => setTimeout(r, 1));

test("a bulk load puts models into the scene in the order their builds finish", async () => {
    const log: string[] = [];
    const { list, gates } = controls(["a", "b", "c"], log);
    const done = run(list, fakeOp(), 3);
    gates.get("c")!.resolve(ok("c"));
    await tick();
    assert.deepEqual(log, ["c"], "the first build to finish loads first");
    // A failed build is still loaded (its error is the node's own) and does not stop the rest.
    gates.get("a")!.reject(new Error("build failed"));
    gates.get("b")!.resolve(ok("b"));
    await done;
    assert.deepEqual(log.sort(), ["a", "b", "c"]);
});

test("a bulk load prepares at most `width` nodes at once, starting the next as one is taken", async () => {
    const log: string[] = [];
    const { list, gates, prepared } = controls(["a", "b", "c", "d", "e"], log);
    const done = run(list, fakeOp(), 2);
    await tick();
    assert.deepEqual(prepared, ["a", "b"]);
    gates.get("b")!.resolve(ok("b"));
    await tick();
    assert.deepEqual(prepared, ["a", "b", "c"]);
    for (const id of ["a", "c", "d", "e"]) {
        gates.get(id)!.resolve(ok(id));
        await tick();
    }
    await done;
    assert.equal(log.length, 5);
});

test("a cancelled bulk load asks for nothing more", async () => {
    const log: string[] = [];
    const { list, gates, prepared } = controls(["a", "b", "c"], log);
    const ctrl = new AbortController();
    const done = run(list, { signal: ctrl.signal }, 1);
    ctrl.abort();
    gates.get("a")!.resolve(ok("a"));
    await done;
    assert.deepEqual(prepared, ["a"]);
});
