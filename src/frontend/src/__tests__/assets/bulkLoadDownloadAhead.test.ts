// A bulk load's downloads ahead of the scene (components/asset_browser/assetsTab/bulkLoad.ts): each
// node's model is downloaded as part of preparing it, and the bytes held ahead are bounded by a
// budget that is released when the model's load has ended.
import assert from "node:assert/strict";
import { test } from "node:test";

import {
    ByteBudget,
    downloadedAhead,
    loadAsPrepared,
    UNKNOWN_MODEL_BYTES,
    type BulkLoadable,
    type BulkLoadOperation,
} from "@/components/asset_browser/assetsTab/bulkLoad";

const tick = () => new Promise((r) => setTimeout(r, 1));

test("a budget grants what fits and makes the rest wait for a release, in the order asked", async () => {
    const budget = new ByteBudget(100);
    const releaseA = await budget.take(60);
    const order: string[] = [];
    const b = budget.take(50).then((release) => (order.push("b"), release));
    const c = budget.take(10).then((release) => (order.push("c"), release));
    await tick();
    assert.deepEqual(order, [], "b does not fit beside a, and c does not overtake b");
    assert.equal(budget.inUse, 60);
    releaseA();
    const [releaseB, releaseC] = await Promise.all([b, c]);
    assert.deepEqual(order, ["b", "c"]);
    assert.equal(budget.inUse, 60);
    releaseB();
    releaseB(); // a release is good once
    releaseC();
    assert.equal(budget.inUse, 0);
});

test("a model larger than the whole budget is granted when nothing else is held", async () => {
    const budget = new ByteBudget(100);
    const release = await budget.take(500);
    assert.equal(budget.inUse, 500);
    let granted = false;
    const next = budget.take(1).then((r) => ((granted = true), r));
    await tick();
    assert.equal(granted, false, "nothing joins it");
    release();
    (await next)();
    assert.equal(budget.inUse, 0);
});

test("a cancelled wait ends at once and counts nothing", async () => {
    const budget = new ByteBudget(100);
    const releaseA = await budget.take(100);
    const ctrl = new AbortController();
    const waiting = budget.take(50, ctrl.signal);
    const behind = budget.take(40);
    ctrl.abort();
    (await waiting)();
    assert.equal(budget.inUse, 100, "the cancelled one holds nothing, and releasing it frees nothing");
    releaseA();
    (await behind)();
    assert.equal(budget.inUse, 0);
    // Already cancelled when asked: no wait at all.
    (await budget.take(1000, ctrl.signal))();
    assert.equal(budget.inUse, 0);
});

type Prepared = { id: string; bytes?: number };
type Control = BulkLoadable<Prepared, BulkLoadOperation>;

function fakeOp(ctrl = new AbortController()): BulkLoadOperation {
    return { signal: ctrl.signal };
}

test("a node is prepared once its model is downloaded, and holds its bytes until its load has ended", async () => {
    const budget = new ByteBudget(100);
    const events: string[] = [];
    let finishLoad!: () => void;
    const control: Control = {
        prepare: async () => ({ id: "a", bytes: 70 }),
        load: async (p) => {
            await p;
            events.push("load");
            await new Promise<void>((r) => (finishLoad = r));
        },
    };
    const ahead = downloadedAhead<Prepared, Control, BulkLoadOperation>(control, {
        budget,
        bytesOf: (p) => p.bytes,
        download: async (p) => {
            events.push(`download ${p.id} holding ${budget.inUse}`);
        },
    });
    const prepared = ahead.prepare(fakeOp());
    await prepared;
    assert.deepEqual(events, ["download a holding 70"], "the bytes are counted before the download starts");
    const loading = ahead.load(prepared, fakeOp());
    await tick();
    assert.equal(budget.inUse, 70, "still held while the model goes into the scene");
    finishLoad();
    await loading;
    assert.equal(budget.inUse, 0);
});

test("the bytes are let go when the load fails, and a model of unknown size is counted as a default", async () => {
    const budget = new ByteBudget(UNKNOWN_MODEL_BYTES * 4);
    const control: Control = {
        prepare: async () => ({ id: "a" }),
        load: async () => {
            throw new Error("not a GLB");
        },
    };
    const ahead = downloadedAhead<Prepared, Control, BulkLoadOperation>(control, { budget, bytesOf: (p) => p.bytes, download: async () => undefined });
    const prepared = ahead.prepare(fakeOp());
    await prepared;
    assert.equal(budget.inUse, UNKNOWN_MODEL_BYTES);
    await assert.rejects(ahead.load(prepared, fakeOp()), /not a GLB/);
    assert.equal(budget.inUse, 0);
});

test("a failed prepare holds nothing, and its error is still the node's own load's", async () => {
    const budget = new ByteBudget(100);
    let downloads = 0;
    const control: Control = {
        prepare: async () => {
            throw new Error("build failed");
        },
        load: async (p) => {
            await p;
        },
    };
    const ahead = downloadedAhead<Prepared, Control, BulkLoadOperation>(control, { budget, bytesOf: () => 10, download: async () => void downloads++ });
    const prepared = ahead.prepare(fakeOp());
    await assert.rejects(ahead.load(prepared, fakeOp()), /build failed/);
    assert.equal(downloads, 0);
    assert.equal(budget.inUse, 0);
});

test("a bulk load never holds more downloaded models than the budget, whatever the window", async () => {
    const budget = new ByteBudget(100);
    let peak = 0;
    const loaded: string[] = [];
    const controls = Array.from({ length: 12 }, (_, i): Control => {
        const id = `m${i}`;
        return downloadedAhead<Prepared, Control, BulkLoadOperation>(
            {
                prepare: async () => {
                    await tick();
                    return { id, bytes: 40 };
                },
                load: async (p) => {
                    await p;
                    await tick();
                    loaded.push(id);
                },
            },
            {
                budget,
                bytesOf: (p) => p.bytes,
                download: async () => {
                    peak = Math.max(peak, budget.inUse);
                    await tick();
                },
            },
        );
    });
    await loadAsPrepared<Prepared, Control, BulkLoadOperation>(controls, fakeOp(), 8);
    assert.equal(loaded.length, 12, "every model was loaded: nothing waits for ever on the budget");
    assert.ok(peak <= 100, `at most the budget is held at once (peak ${peak})`);
    assert.equal(budget.inUse, 0);
});

test("cancelling a bulk load frees the nodes waiting on the budget", async () => {
    const budget = new ByteBudget(100);
    const ctrl = new AbortController();
    const op = fakeOp(ctrl);
    let gate!: () => void;
    const first = downloadedAhead<Prepared, Control, BulkLoadOperation>(
        { prepare: async () => ({ id: "a", bytes: 100 }), load: async (p) => void (await p) },
        { budget, bytesOf: (p) => p.bytes, download: () => new Promise<void>((r) => (gate = r)) },
    );
    const second = downloadedAhead<Prepared, Control, BulkLoadOperation>(
        { prepare: async () => ({ id: "b", bytes: 100 }), load: async (p) => void (await p) },
        { budget, bytesOf: (p) => p.bytes, download: async () => undefined },
    );
    const done = loadAsPrepared<Prepared, Control, BulkLoadOperation>([first, second], op, 2);
    await tick();
    ctrl.abort();
    gate();
    await done;
    await tick();
    assert.ok(budget.inUse <= 100, "the second node's wait ended without taking the budget over");
});
