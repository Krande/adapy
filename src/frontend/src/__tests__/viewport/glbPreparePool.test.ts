// Models prepared for the WebGPU renderer in workers (viewport/native/glbPrepare.ts): the pool that
// runs them -- a few at a time, a lost worker costing only its own job -- and the models prepared
// ahead of a bulk load's turn, each for the scene frame it will be loaded into. The workers here
// are stand-ins the test answers for.
import assert from "node:assert/strict";
import {afterEach, test} from "node:test";

import type {PrepareReply, PrepareWorker} from "@/viewport/native/glbPrepare";
import type {LoadGlbOptions} from "@/viewport/adacpp/types";

// The stores read the browser's storage when imported.
await import("../fixtures/panelRealm");
const {placeInSceneFrame, resetSceneFrame, setSceneOffset} = await import("@/state/sceneFrameStore");
const {
    beginGlbPreparing,
    FEATURE_EDGE_ANGLE_DEG,
    GlbPreparePool,
    glbPreparingAvailable,
    glbPreparingState,
    glbReadOptions,
    nativeFeatureEdgeAngle,
    prepareGlbAhead,
    prepareWorkerCount,
    setGlbPrepareBackend,
    takePreparedGlb,
    dropPreparedGlbs,
} = await import("@/viewport/native/glbPrepare");
const {showInNativeViewport, useNativeViewport} = await import("@/viewport/native/nativeModel");
const {usePerfStore} = await import("@/state/perfStore");

const settle = () => new Promise((r) => setImmediate(r));
/** What `work` resolved with, or "pending" when it has not by now: a load must never wait on it. */
const soon = <T>(work: Promise<T>): Promise<T | "pending"> =>
    Promise.race([work, settle().then(settle).then(() => "pending" as const)]);
const quietly = async <T>(work: () => T | Promise<T>): Promise<{value: T; warned: number}> => {
    const warn = console.warn;
    let warned = 0;
    console.warn = () => void warned++;
    try {
        return {value: await work(), warned};
    } finally {
        console.warn = warn;
    }
};

/** Stand-in workers: every job posted is kept until the test answers it. */
function workers() {
    const made: FakeWorker[] = [];
    class FakeWorker implements PrepareWorker {
        onmessage: PrepareWorker["onmessage"] = null;
        onerror: PrepareWorker["onerror"] = null;
        onmessageerror: PrepareWorker["onmessageerror"] = null;
        terminated = false;
        job: {id: number; glb: ArrayBuffer; opts: LoadGlbOptions} | null = null;
        jobs = 0;
        postMessage(message: {id: number; glb: ArrayBuffer; opts: LoadGlbOptions}) {
            assert.equal(this.job, null, "a worker was sent a second job before it answered the first");
            assert.equal(this.terminated, false, "a job was sent to a worker that was ended");
            this.job = message;
            this.jobs++;
        }
        terminate() {
            this.terminated = true;
        }
        /** Answer the job it has: a blob naming the job's file, with a heap of `heap` bytes. */
        answer(heap = 1 << 20, reply?: Partial<PrepareReply>) {
            const job = this.job!;
            this.job = null;
            const blob = new Uint8Array([new Uint8Array(job.glb)[0], 0xb1]);
            this.onmessage?.({data: {id: job.id, ok: true, blob, heap, ...reply} as PrepareReply});
        }
        crash(message = "out of memory") {
            this.job = null;
            this.onerror?.({message});
        }
    }
    const busy = () => made.filter((w) => w.job && !w.terminated);
    return {made, busy, alive: () => made.filter((w) => !w.terminated), make: () => (made.push(new FakeWorker()), made.at(-1)!)};
}

const glb = (n: number) => new Uint8Array([n, 1, 2, 3]).buffer;
const opts = glbReadOptions(30, [0, 0, 0], false);

test("the pool prepares at most its size at once, in the order asked", async () => {
    const w = workers();
    const pool = new GlbPreparePool(3, w.make);
    const results = Array.from({length: 10}, (_, i) => pool.prepare(glb(i), opts));
    let peak = 0;
    const order: number[] = [];
    for (let guard = 0; guard < 100 && w.busy().length; guard++) {
        peak = Math.max(peak, w.busy().length);
        const next = w.busy().sort((a, b) => a.job!.id - b.job!.id)[0];
        order.push(new Uint8Array(next.job!.glb)[0]);
        next.answer();
        await settle();
    }
    assert.equal(peak, 3, "three workers, three models at once");
    assert.equal(w.made.length, 3, "no more workers than the pool's size were ever made");
    assert.deepEqual(order, [0, 1, 2, 3, 4, 5, 6, 7, 8, 9]);
    assert.deepEqual((await Promise.all(results)).map((b) => b![0]), [0, 1, 2, 3, 4, 5, 6, 7, 8, 9], "each model gets its own blob");
    pool.terminate();
    assert.equal(w.alive().length, 0);
});

test("a worker that dies costs its own model only: that one is loaded directly, the rest are prepared", async () => {
    const w = workers();
    const pool = new GlbPreparePool(2, w.make);
    const results = [0, 1, 2, 3].map((i) => pool.prepare(glb(i), opts));
    const {warned} = await quietly(() => w.made[0].crash());
    assert.equal(warned, 1);
    assert.equal(await soon(results[0]), null, "the model the worker died on is answered null");
    assert.equal(w.made[0].terminated, true);
    for (let guard = 0; guard < 20 && w.busy().length; guard++) {
        w.busy()[0].answer();
        await settle();
    }
    assert.deepEqual((await Promise.all(results.slice(1))).map((b) => b?.[0]), [1, 2, 3]);
    assert.equal(pool.disabled, null);
});

test("workers that keep dying end the pool: every model is then loaded directly, at once", async () => {
    const w = workers();
    const pool = new GlbPreparePool(1, w.make);
    const results = [0, 1, 2, 3, 4].map((i) => pool.prepare(glb(i), opts));
    await quietly(async () => {
        for (let i = 0; i < 3; i++) w.busy()[0].crash();
    });
    assert.deepEqual(await soon(Promise.all(results)), [null, null, null, null, null]);
    assert.ok(pool.disabled, "the pool says why it stopped");
    assert.equal(await pool.prepare(glb(9), opts), null);
    assert.equal(w.alive().length, 0);
    assert.equal(w.made.length, 3, "no worker is started once the pool has stopped");
});

test("a module that cannot prepare (older, or it does not start in a worker) ends the pool", async () => {
    const w = workers();
    const pool = new GlbPreparePool(2, w.make);
    const results = [0, 1, 2].map((i) => pool.prepare(glb(i), opts));
    await quietly(() => w.made[0].answer(0, {ok: false, unsupported: true, error: "no prepareGlb"} as Partial<PrepareReply>));
    assert.deepEqual(await soon(Promise.all(results)), [null, null, null]);
    assert.match(pool.disabled ?? "", /no prepareGlb/);
    assert.equal(w.alive().length, 0);
});

test("a file a worker cannot read is answered null, and the pool goes on", async () => {
    const w = workers();
    const pool = new GlbPreparePool(1, w.make);
    const results = [0, 1].map((i) => pool.prepare(glb(i), opts));
    w.made[0].answer(0, {ok: false, error: "unreadable"} as Partial<PrepareReply>);
    assert.equal(await results[0], null);
    await settle();
    w.busy()[0].answer();
    assert.equal((await results[1])![0], 1);
    assert.equal(pool.disabled, null);
});

test("a worker whose heap grew large is ended after its job, and the next job gets a fresh one", async () => {
    const w = workers();
    const pool = new GlbPreparePool(1, w.make, 100);
    const first = pool.prepare(glb(0), opts);
    const second = pool.prepare(glb(1), opts);
    w.made[0].answer(101);
    assert.equal((await first)![0], 0, "the job that grew the heap is still answered");
    assert.equal(w.made[0].terminated, true, "a heap over the limit is not kept");
    assert.equal(w.made.length, 2);
    w.made[1].answer(100);
    await second;
    assert.equal(w.made[1].terminated, false, "a heap at the limit is");
    assert.equal(pool.workers, 1);
});

test("ending the pool answers what was waiting, and a cancelled job is never sent", async () => {
    const w = workers();
    const pool = new GlbPreparePool(1, w.make);
    const ticket = {cancelled: false};
    const running = pool.prepare(glb(0), opts);
    const cancelled = pool.prepare(glb(1), opts, "b", ticket);
    const third = pool.prepare(glb(2), opts);
    ticket.cancelled = true;
    w.made[0].answer();
    await running;
    assert.equal(await cancelled, null);
    assert.equal(new Uint8Array(w.made[0].job!.glb)[0], 2, "the cancelled model was skipped");
    pool.terminate();
    assert.equal(await third, null);
    assert.equal(w.made[0].terminated, true);
});

// --- two jobs a worker: the next one is with the worker before it has answered -------------------

/** Stand-in workers that keep the jobs sent to them in a queue of their own, as a real one does. */
function queueingWorkers() {
    const made: QueueingWorker[] = [];
    class QueueingWorker implements PrepareWorker {
        onmessage: PrepareWorker["onmessage"] = null;
        onerror: PrepareWorker["onerror"] = null;
        onmessageerror: PrepareWorker["onmessageerror"] = null;
        terminated = false;
        jobs: {id: number; glb: ArrayBuffer; opts: LoadGlbOptions}[] = [];
        peak = 0;
        postMessage(message: {id: number; glb: ArrayBuffer; opts: LoadGlbOptions}) {
            assert.equal(this.terminated, false, "a job was sent to a worker that was ended");
            this.jobs.push(message);
            this.peak = Math.max(this.peak, this.jobs.length);
        }
        terminate() {
            this.terminated = true;
        }
        files() {
            return this.jobs.map((j) => new Uint8Array(j.glb)[0]);
        }
        answer(heap = 1 << 20) {
            const job = this.jobs.shift()!;
            this.onmessage?.({data: {id: job.id, ok: true, blob: new Uint8Array([new Uint8Array(job.glb)[0], 0xb1]), heap}});
        }
        crash(message = "out of memory") {
            this.jobs = [];
            this.onerror?.({message});
        }
    }
    return {made, make: () => (made.push(new QueueingWorker()), made.at(-1)!)};
}

test("with two jobs a worker, every worker has a job before any has two, and none ever has three", async () => {
    const w = queueingWorkers();
    const pool = new GlbPreparePool(2, w.make, undefined, 2);
    const results = Array.from({length: 7}, (_, i) => pool.prepare(glb(i), opts));
    assert.equal(w.made.length, 2);
    assert.deepEqual(w.made.map((x) => x.files()), [[0, 2], [1, 3]], "the second job of each follows the first of all");
    // A worker that answers already has its next job: nothing waits for this thread to send one.
    w.made[0].answer();
    assert.deepEqual(w.made[0].files(), [2, 4]);
    for (let guard = 0; guard < 20 && w.made.some((x) => x.jobs.length); guard++) {
        for (const worker of w.made) if (worker.jobs.length) worker.answer();
        await settle();
    }
    assert.deepEqual((await Promise.all(results)).map((b) => b![0]), [0, 1, 2, 3, 4, 5, 6], "each model gets its own blob");
    assert.deepEqual(w.made.map((x) => x.peak), [2, 2]);
    assert.equal(w.made.length, 2, "no more workers than the pool's size were ever made");
});

test("a worker over the heap limit answers the job already with it, gets no other, and is then ended", async () => {
    const w = queueingWorkers();
    const pool = new GlbPreparePool(1, w.make, 100, 2);
    const results = [0, 1, 2].map((i) => pool.prepare(glb(i), opts));
    assert.deepEqual(w.made[0].files(), [0, 1]);
    w.made[0].answer(101);
    assert.equal((await results[0])![0], 0);
    assert.equal(w.made[0].terminated, false, "the job it had been sent is still its to answer");
    assert.deepEqual(w.made[0].files(), [1], "a worker on its way out is sent nothing more");
    assert.equal(w.made.length, 1, "and no worker is started beside it: the pool's size is a bound on heaps");
    w.made[0].answer(101);
    assert.equal((await results[1])![0], 1);
    assert.equal(w.made[0].terminated, true);
    assert.deepEqual(w.made[1].files(), [2], "the model that waited goes to a fresh worker");
    w.made[1].answer(100);
    assert.equal((await results[2])![0], 2);
    assert.equal(pool.workers, 1);
});

test("a worker that dies with a job waiting behind costs only the job it was on", async () => {
    const w = queueingWorkers();
    const pool = new GlbPreparePool(1, w.make, undefined, 2);
    const results = [0, 1, 2].map((i) => pool.prepare(glb(i), opts));
    assert.deepEqual(w.made[0].files(), [0, 1]);
    const {warned} = await quietly(() => w.made[0].crash());
    assert.equal(warned, 1);
    assert.equal(await soon(results[0]), null, "the model the worker died on is loaded directly");
    assert.equal(w.made[0].terminated, true);
    assert.deepEqual(w.made[1].files(), [1, 2], "the one that waited behind it is prepared first, by another worker");
    w.made[1].answer();
    w.made[1].answer();
    assert.deepEqual((await Promise.all(results.slice(1))).map((b) => b![0]), [1, 2]);
    assert.equal(pool.disabled, null);
});

test("ending the pool answers every job a worker had, the one it was on and the one behind", async () => {
    const w = queueingWorkers();
    const pool = new GlbPreparePool(1, w.make, undefined, 2);
    const results = [0, 1, 2].map((i) => pool.prepare(glb(i), opts));
    pool.terminate();
    assert.deepEqual(await soon(Promise.all(results)), [null, null, null]);
    assert.equal(w.made[0].terminated, true);
    assert.equal(pool.workers, 0);
});

test("half the processors prepare models, four at most, and the stored count overrides it", () => {
    assert.equal(prepareWorkerCount(64, null), 4);
    assert.equal(prepareWorkerCount(8, null), 4);
    assert.equal(prepareWorkerCount(4, null), 2);
    assert.equal(prepareWorkerCount(1, null), 1);
    assert.equal(prepareWorkerCount(8, "0"), 0, "0 turns preparing off");
    assert.equal(prepareWorkerCount(8, "2"), 2);
    assert.equal(prepareWorkerCount(8, "nonsense"), 4);
});

// --- prepared ahead of a load -------------------------------------------------------------------

let w = workers();
let end: (() => void) | null = null;

function begin(size = 2, supported = true) {
    end?.();
    w = workers();
    setGlbPrepareBackend({supported: () => supported, size: () => size, make: w.make});
    resetSceneFrame();
    end = beginGlbPreparing();
}

afterEach(() => {
    end?.();
    end = null;
    setGlbPrepareBackend(null);
    resetSceneFrame();
    useNativeViewport.setState({model: null});
});

test("with no scene frame, preparing ahead does not hold the load: the first model is loaded directly", async () => {
    begin();
    let resolved = false;
    void prepareGlbAhead("u/first", glb(1)).then(() => (resolved = true));
    await settle();
    assert.equal(resolved, true, "the first model's turn would wait for a blob that needs the frame it establishes");
    assert.equal(w.made.length, 0, "nothing is prepared without the offset to bake in");
    assert.equal(await takePreparedGlb("u/first"), null);
    assert.equal(glbPreparingState().ahead, 0);
});

test("models that arrived before the frame are prepared once it is established, at its offset", async () => {
    begin();
    await Promise.all([prepareGlbAhead("u/1", glb(1)), prepareGlbAhead("u/2", glb(2)), prepareGlbAhead("u/3", glb(3))]);
    assert.equal(await takePreparedGlb("u/1"), null, "the first goes in directly");
    // The first model's load places it: the frame is there.
    const offset = placeInSceneFrame([1000, 2000, 0, 1010, 2010, 4], {zIsUp: true, locked: false, reuse: false});
    assert.equal(w.busy().length, 2, "the two that waited are in the workers now");
    assert.deepEqual(w.busy().map((x) => x.job!.opts.offset), [offset, offset]);
    const taking = takePreparedGlb("u/2");
    for (const worker of w.busy()) worker.answer();
    const prepared = await taking;
    assert.deepEqual(prepared?.offset, offset, "the blob says which offset it was made with");
    assert.equal(prepared?.blob[0], 2);
    assert.equal(prepared?.featureEdgeAngleDeg, nativeFeatureEdgeAngle());
    assert.equal(await takePreparedGlb("u/2"), null, "handed over once");
});

test("with a frame, a model's preparation is part of preparing it: it resolves with the blob there", async () => {
    begin();
    setSceneOffset([5, 6, 7]);
    let resolved = false;
    const preparing = prepareGlbAhead("u/a", glb(4), "row a").then(() => (resolved = true));
    await settle();
    assert.equal(resolved, false, "the model is not ready to load before it is prepared");
    assert.deepEqual(w.made[0].job!.opts, glbReadOptions(nativeFeatureEdgeAngle(), [5, 6, 7], false), "read as the scene reads the file");
    w.made[0].answer();
    await preparing;
    assert.deepEqual((await takePreparedGlb("u/a"))?.offset, [5, 6, 7]);
});

test("the feature-edges switch a model was prepared under goes with its blob", async () => {
    begin();
    setSceneOffset([0, 0, 0]);
    const was = usePerfStore.getState().nativeFeatureEdges;
    try {
        usePerfStore.setState({nativeFeatureEdges: false});
        void prepareGlbAhead("u/off", glb(1));
        usePerfStore.setState({nativeFeatureEdges: true});
        void prepareGlbAhead("u/on", glb(2));
        assert.deepEqual(w.made.map((x) => x.job!.opts.featureEdgeAngleDeg), [0, FEATURE_EDGE_ANGLE_DEG]);
        for (const worker of w.busy()) worker.answer();
        assert.equal((await takePreparedGlb("u/off"))?.featureEdgeAngleDeg, 0);
        assert.equal((await takePreparedGlb("u/on"))?.featureEdgeAngleDeg, FEATURE_EDGE_ANGLE_DEG);
    } finally {
        usePerfStore.setState({nativeFeatureEdges: was});
    }
});

/** A GLB whose JSON names an animation. */
function animatedGlb(): ArrayBuffer {
    let text = JSON.stringify({asset: {version: "2.0"}, animations: [{name: "slide", channels: [], samplers: []}]});
    text += " ".repeat((4 - (text.length % 4)) % 4);
    const bytes = new Uint8Array(20 + text.length);
    const view = new DataView(bytes.buffer);
    view.setUint32(0, 0x46546c67, true);
    view.setUint32(4, 2, true);
    view.setUint32(8, bytes.length, true);
    view.setUint32(12, text.length, true);
    view.setUint32(16, 0x4e4f534a, true);
    bytes.set(new TextEncoder().encode(text), 20);
    return bytes.buffer;
}

test("nothing is prepared for an animated model, outside a bulk load, or where the module cannot", async () => {
    begin();
    setSceneOffset([0, 0, 0]);
    assert.equal(await soon(prepareGlbAhead("u/animated", animatedGlb())), undefined);
    assert.equal(w.made.length, 0, "a file with animations goes through loadGlb");
    end!();
    assert.equal(glbPreparingAvailable(), false);
    assert.equal(await soon(prepareGlbAhead("u/late", glb(1))), undefined);
    assert.equal(w.made.length, 0, "no bulk load is running");
    begin(2, false);
    setSceneOffset([0, 0, 0]);
    assert.equal(await soon(prepareGlbAhead("u/old", glb(1))), undefined);
    assert.equal(w.made.length, 0, "the page's module has no prepareGlb");
    begin(0);
    setSceneOffset([0, 0, 0]);
    assert.equal(await soon(prepareGlbAhead("u/off", glb(1))), undefined);
    assert.equal(w.made.length, 0, "preparing is switched off");
    assert.equal(glbPreparingState().ahead, 0);
});

test("the end of the last bulk load ends the workers and lets go of what was never loaded", async () => {
    begin();
    const second = beginGlbPreparing();
    setSceneOffset([0, 0, 0]);
    void prepareGlbAhead("u/1", glb(1));
    void prepareGlbAhead("u/2", glb(2));
    w.made[0].answer();
    await settle();
    end!();
    assert.equal(w.alive().length, 2, "another bulk load is still running");
    assert.equal(glbPreparingState().ahead, 2);
    second();
    assert.equal(w.alive().length, 0);
    assert.deepEqual(glbPreparingState(), {ahead: 0, workers: 0, sessions: 0});
});

test("a cancelled bulk load's models are dropped: one still waiting for a worker is never sent", async () => {
    begin(1);
    setSceneOffset([0, 0, 0]);
    void prepareGlbAhead("u/1", glb(1));
    void prepareGlbAhead("u/2", glb(2));
    dropPreparedGlbs(["u/1", "u/2", "u/never"]);
    assert.equal(glbPreparingState().ahead, 0);
    w.made[0].answer();
    await settle();
    assert.equal(w.made[0].jobs, 1, "the dropped model that had not started was not prepared");
});

test("the model handed to the viewport carries its prepared blob, to be taken once", async () => {
    begin();
    setSceneOffset([1, 2, 3]);
    const preparing = prepareGlbAhead("blob:model", glb(7));
    const realFetch = globalThis.fetch;
    globalThis.fetch = (async () => new Response(new Uint8Array([7, 1, 2, 3]))) as typeof fetch;
    try {
        // The load's turn comes while a worker is still at it: it waits for the blob.
        const shown = showInNativeViewport("blob:model", undefined, "a.glb", "overlay");
        await settle();
        assert.equal(useNativeViewport.getState().model, null, "the model was handed over before its blob was there");
        w.made[0].answer();
        await Promise.all([preparing, shown]);
        const model = useNativeViewport.getState().model!;
        const prepared = model.takePrepared?.();
        assert.deepEqual(prepared?.offset, [1, 2, 3]);
        assert.equal(prepared?.blob[0], 7);
        assert.equal(model.takePrepared?.(), null, "the blob is not kept with the model in the store");
        // A model nothing was prepared for is handed over as before.
        await showInNativeViewport("blob:other", undefined, "b.glb", "overlay");
        assert.equal(useNativeViewport.getState().model!.takePrepared, undefined);
    } finally {
        globalThis.fetch = realFetch;
    }
});
