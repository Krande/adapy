// Kill for jobs running in this browser: the toast row's Kill reaches the job, a killed job ends
// "Cancelled" (not "Failed") and never falls back to the next engine, the Pyodide worker is
// interrupted or terminated and recycled with the queued jobs going on, and nothing is uploaded.
import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import test from "node:test";

import React from "react";
import {renderToStaticMarkup} from "react-dom/server";

import {
    CANCELLED_BY_USER,
    JobCancelledError,
    abortable,
    cancelBrowserJob,
    isBrowserJob,
    isUserCancel,
    markCancelled,
    registerBrowserJob,
    resetBrowserJobsForTests,
} from "@/services/compute/browserJobs";
import {runWithFallback, type ExecutionPlan} from "@/services/compute/executionPolicy";
import {killBrowserJob} from "@/components/conversion/conversionProgress/buttons";
import {ConversionRows, LoadRow} from "@/components/conversion/conversionProgress/jobRows";
import {toastRows} from "@/components/conversion/conversionProgress/toastRows";
import {useConversionStore, type ConversionJob} from "@/state/conversionStore";

const job = (over: Partial<ConversionJob> = {}): ConversionJob => ({
    sourceKey: "model.ifc::glb",
    jobId: "pyodide",
    derivedKey: "",
    status: "running",
    progress: 0.4,
    stage: "converting",
    error: null,
    startedAt: 1,
    ...over,
});

const reset = () => {
    resetBrowserJobsForTests();
    useConversionStore.setState({jobs: {}});
};

test("Kill on a row reaches the browser job registered under its store key or job id", () => {
    reset();
    useConversionStore.getState().setJob("model.ifc::glb", job());
    const a = registerBrowserJob({storeKey: "model.ifc::glb"});
    const b = registerBrowserJob({storeKey: "browser-job:j1", jobId: "j1"});
    assert.ok(isBrowserJob("model.ifc::glb") && isBrowserJob("j1"));

    const timers: Array<() => void> = [];
    assert.equal(cancelBrowserJob("model.ifc::glb", {setTimer: (fn) => timers.push(fn)}), true);
    assert.ok(a.signal.aborted && isUserCancel(a.signal.reason));
    assert.equal(useConversionStore.getState().jobs["model.ifc::glb"].status, "cancelled");
    assert.equal(useConversionStore.getState().jobs["model.ifc::glb"].stage, CANCELLED_BY_USER);
    // The row lingers, then goes.
    timers.forEach((t) => t());
    assert.equal(useConversionStore.getState().jobs["model.ifc::glb"], undefined);

    // By the server job id a claimed core job's row may carry.
    assert.equal(killBrowserJob(undefined, "j1"), true);
    assert.ok(b.signal.aborted);
    // A worker job is not a browser job: the caller cancels it on the server.
    assert.equal(killBrowserJob("other::glb", "abc123"), false);
    // A finished job no longer answers.
    const c = registerBrowserJob({storeKey: "done::glb"});
    c.done();
    assert.equal(cancelBrowserJob("done::glb"), false);
});

test("a user's cancel is final: the execution policy does not fall back to the next engine", async () => {
    const plan: ExecutionPlan = {op: "convert", qualifier: ".ifc", engines: ["native", "pyodide", "worker"], browserPath: true};
    const ran: string[] = [];
    await assert.rejects(
        runWithFallback(
            plan,
            {
                native: async () => {
                    ran.push("native");
                    throw new JobCancelledError();
                },
                pyodide: async () => {
                    ran.push("pyodide");
                    return "x";
                },
                worker: async () => {
                    ran.push("worker");
                    return "y";
                },
            },
            {log: () => {}},
        ),
        (err) => isUserCancel(err),
    );
    assert.deepEqual(ran, ["native"]);
    // A failure still falls back.
    const ok = await runWithFallback(
        plan,
        {native: async () => Promise.reject(new Error("boom")), pyodide: async () => "p"},
        {log: () => {}},
    );
    assert.equal(ok.engine, "pyodide");
});

test("abortable rejects at once on Kill and passes a result through otherwise", async () => {
    const c = new AbortController();
    const never = new Promise<number>(() => {});
    const p = abortable(never, c.signal);
    c.abort();
    await assert.rejects(p, (e) => isUserCancel(e));
    assert.equal(await abortable(Promise.resolve(3), new AbortController().signal), 3);
});

test("the toast shows a killed job as Cancelled, and the load row offers Kill on the job feeding it", () => {
    reset();
    const jobs = {
        "a.ifc::glb": job({sourceKey: "a.ifc::glb", status: "cancelled", stage: CANCELLED_BY_USER}),
        "b.step::glb": job({sourceKey: "b.step::glb"}),
    };
    const rows = toastRows(jobs, {loadCurrentName: "b.step", currentClaimed: false});
    assert.deepEqual(rows.inProgress.map((j) => j.storeKey), ["a.ifc::glb"]);
    assert.equal(rows.loadJobKey, "b.step::glb");
    const html = renderToStaticMarkup(<ConversionRows jobs={rows.inProgress} onClearJob={() => {}}/>);
    assert.match(html, /Cancelled/);
    assert.doesNotMatch(html, /aria-label="Kill/); // nothing left to kill

    // A browser job feeding the load: the load row has its Kill.
    registerBrowserJob({storeKey: "b.step::glb"});
    const load = renderToStaticMarkup(<LoadRow name="b.step" job={rows.loadJob} storeKey={rows.loadJobKey}/>);
    assert.match(load, /aria-label="Kill b\.step"/);
    // Not registered and no server id: nothing to kill.
    resetBrowserJobsForTests();
    assert.doesNotMatch(renderToStaticMarkup(<LoadRow name="b.step" job={rows.loadJob} storeKey={rows.loadJobKey}/>), /Kill/);
    // A cancelled load says so.
    assert.match(renderToStaticMarkup(<LoadRow name="b.step" job={job({status: "cancelled"})}/>), /Cancelled/);
});

test("a running browser job's row offers Kill", () => {
    reset();
    registerBrowserJob({storeKey: "c.ifc::glb"});
    const html = renderToStaticMarkup(
        <ConversionRows jobs={[{...job({sourceKey: "c.ifc::glb"}), storeKey: "c.ifc::glb"}]} onClearJob={() => {}}/>,
    );
    assert.match(html, /aria-label="Kill c\.ifc::glb"/);
});

test("markCancelled does not revive a cleared row or reschedule a cancelled one", () => {
    reset();
    let scheduled = 0;
    markCancelled("gone::glb", {setTimer: () => scheduled++});
    assert.equal(useConversionStore.getState().jobs["gone::glb"], undefined);
    useConversionStore.getState().setJob("x::glb", job({status: "cancelled"}));
    markCancelled("x::glb", {setTimer: () => scheduled++});
    assert.equal(scheduled, 0);
});

// --- the Pyodide converter: interrupt, hard kill, recycle, the queue goes on ------------------------

type Listener = (e: {data: unknown}) => void;

/** A stand-in Pyodide worker: boots on the first message; `mode` says how it answers a job. */
class FakeWorker {
    static spawned: FakeWorker[] = [];
    listeners: {message: Listener[]; error: Listener[]} = {message: [], error: []};
    posted: Array<Record<string, unknown>> = [];
    terminated = false;
    constructor(public mode: "hang" | "soft" | "answer") {
        FakeWorker.spawned.push(this);
    }
    addEventListener(type: "message" | "error", fn: Listener) {
        this.listeners[type].push(fn);
    }
    removeEventListener(type: "message" | "error", fn: Listener) {
        this.listeners[type] = this.listeners[type].filter((f) => f !== fn);
    }
    emit(data: unknown) {
        for (const fn of [...this.listeners.message]) fn({data});
    }
    postMessage(msg: Record<string, unknown>) {
        this.posted.push(msg);
        if (this.terminated) return;
        const reply = (data: unknown) => setTimeout(() => !this.terminated && this.emit(data), 1);
        if (msg.type === "boot") reply({type: "ready"});
        else if (msg.type === "cancel" && this.mode === "soft") reply({type: "error", reqId: msg.reqId, message: "KeyboardInterrupt"});
        else if (msg.type === "convert" && this.mode === "answer") reply({type: "result", reqId: msg.reqId, bytes: new Uint8Array([7])});
    }
    terminate() {
        this.terminated = true;
    }
}

/** Wait until the first worker has been sent a job (boot, then the post), bounded at ~2 s, then a
 *  little longer so a job wrongly posted behind it would show. A fixed 30 ms sleep raced slow CI
 *  runners that had not posted the job yet. */
async function untilConvertPosted() {
    const posted = () => FakeWorker.spawned[0]?.posted.some((m) => m.type === "convert") ?? false;
    for (let t = 0; !posted() && t < 200; t++) await new Promise((r) => setTimeout(r, 10));
    await new Promise((r) => setTimeout(r, 10));
}

async function converter(modes: Array<"hang" | "soft" | "answer">) {
    const mod = await import("@/utils/pyodide/pyodide_converter");
    FakeWorker.spawned = [];
    const queue = [...modes];
    mod.__pyodideTesting.reset();
    mod.__pyodideTesting.setWorkerFactory(() => new FakeWorker(queue.shift() ?? "answer") as unknown as Worker);
    return mod;
}

test("a job Python does not stop is killed HARD: the worker is terminated and the queued job runs on a fresh one", async () => {
    const mod = await converter(["hang", "answer"]);
    const kill = new AbortController();
    const first = mod.convertViaPyodide("ifc", new ArrayBuffer(4), {signal: kill.signal});
    // Queued behind it: never posted to the worker that is about to die.
    const second = mod.convertViaPyodide("ifc", new ArrayBuffer(4));
    await untilConvertPosted();
    const w1 = FakeWorker.spawned[0];
    assert.equal(w1.posted.filter((m) => m.type === "convert").length, 1);
    kill.abort();
    await assert.rejects(first, (e) => isUserCancel(e));
    assert.ok(w1.terminated, "the hung worker was terminated");
    assert.ok(w1.posted.some((m) => m.type === "cancel"), "the worker was told first");
    assert.deepEqual(Array.from(await second), [7]);
    assert.equal(FakeWorker.spawned.length, 2, "a fresh worker took the queued job");
    mod.__pyodideTesting.reset();
});

test("a job that stops on the interrupt keeps the warm worker; a job killed while queued never starts", async () => {
    const mod = await converter(["soft"]);
    const kill = new AbortController();
    const first = mod.convertViaPyodide("ifc", new ArrayBuffer(4), {signal: kill.signal});
    const queuedKill = new AbortController();
    const queued = mod.convertViaPyodide("ifc", new ArrayBuffer(4), {signal: queuedKill.signal});
    await untilConvertPosted();
    queuedKill.abort();
    await assert.rejects(queued, (e) => isUserCancel(e));
    kill.abort();
    await assert.rejects(first, (e) => isUserCancel(e));
    const w = FakeWorker.spawned[0];
    assert.equal(w.terminated, false, "stopped softly: the worker stays");
    assert.equal(w.posted.filter((m) => m.type === "convert").length, 1, "the queued job was never posted");
    mod.__pyodideTesting.reset();
});

test("a result that lands after Kill is dropped", async () => {
    const mod = await converter(["hang"]);
    const kill = new AbortController();
    const p = mod.convertViaPyodide("ifc", new ArrayBuffer(4), {signal: kill.signal});
    await untilConvertPosted();
    const w = FakeWorker.spawned[0];
    const reqId = w.posted.find((m) => m.type === "convert")!.reqId;
    kill.abort();
    w.emit({type: "result", reqId, bytes: new Uint8Array([1])});
    await assert.rejects(p, (e) => isUserCancel(e));
    mod.__pyodideTesting.reset();
});

// --- cleanup: what the pipelines and the worker do on Kill -------------------------------------------

const src = (rel: string) => fs.readFileSync(path.resolve(import.meta.dirname, "../..", rel), "utf8");

test("a killed job uploads nothing and ends cancelled, not failed", () => {
    for (const rel of [
        "services/conversion/pyodidePipeline.ts",
        "services/conversion/nativeCadGlbPipeline.ts",
        "services/conversion/nativeBrepWriterPipeline.ts",
    ]) {
        const s = src(rel);
        assert.match(s, /registerBrowserJob\(\{storeKey\}\)/, rel);
        assert.match(s, /throwIfCancelled\(signal\);[\s\S]*?(storeDerived|putDerivedBlob)/, rel);
        assert.match(s, /isUserCancel\(err\)[\s\S]*?status: "cancelled"/, rel);
        assert.match(s, /kill\.done\(\)/, rel);
    }
    // The native sharded run is not retried on one worker after a Kill.
    assert.match(src("services/conversion/nativeCadGlbPipeline.ts"), /if \(isUserCancel\(err\)\) throw err; \/\/ killed: no single-worker retry/);
});

test("the worker ships nothing more once killed, and releases what it holds", () => {
    const w = src("utils/pyodide/pyodide_worker.js");
    // Uploads stop at once.
    assert.match(w, /if \(killRequested\(reqId\)\) throw new Error\(CANCELLED_BY_USER\);/);
    // The interrupt buffer reaches Pyodide; a job killed before it starts never runs.
    assert.match(w, /pyodide\.setInterruptBuffer\(interruptBuffer\)/);
    assert.match(w, /cancelledJobs\.has\(data\.reqId\)/);
    // MEMFS staging and the OPFS copy's sync handles are released in finally blocks a
    // KeyboardInterrupt runs through (a terminated worker releases them with it).
    assert.match(w, /\} finally \{\s*if \(cache\) \{\s*await cache\.close\(\);/);
});

test("what the result lacks of its source is told before the result", async () => {
    const mod = await converter(["hang"]);
    const told: string[][] = [];
    const p = mod.convertViaPyodide("ifc", new ArrayBuffer(4), {target: "step", onWarnings: (lines) => told.push(lines)});
    await untilConvertPosted();
    const w = FakeWorker.spawned[0];
    const {reqId} = w.posted.find((m) => m.type === "convert") as {reqId: number};
    w.emit({type: "result", reqId, bytes: new Uint8Array([7]), warnings: ["1 colours: gone"]});
    assert.deepEqual(Array.from(await p), [7]);
    assert.deepEqual(told, [["1 colours: gone"]]);
    mod.__pyodideTesting.reset();
});

test("the pipeline keeps it on the job and stores it with the result", async () => {
    reset();
    const mod = await converter(["hang"]);
    const {viewerApi} = await import("@/services/viewerApi");
    const {convertViaPyodideAndUpload} = await import("@/services/conversion/pyodidePipeline");
    const api = viewerApi as unknown as Record<string, unknown>;
    const puts: unknown[][] = [];
    const stubs: Record<string, unknown> = {
        auditLocalCreate: async () => null,
        getBlob: async () => new ArrayBuffer(4),
        putDerivedBlob: async (...a: unknown[]) => (puts.push(a), "k.step"),
    };
    const saved = Object.fromEntries(Object.keys(stubs).map((k) => [k, api[k]]));
    Object.assign(api, stubs);
    try {
        const p = convertViaPyodideAndUpload("s", "a.ifc", "step", {sourceEtag: "v1"});
        await untilConvertPosted();
        const w = FakeWorker.spawned[0];
        const {reqId} = w.posted.find((m) => m.type === "convert") as {reqId: number};
        w.emit({type: "result", reqId, bytes: new Uint8Array([7]), warnings: ["1 colours: gone"]});
        assert.equal(await p, "k.step");
        assert.deepEqual(puts[0][4], {sourceEtag: "v1", warnings: ["1 colours: gone"]});
        assert.deepEqual(useConversionStore.getState().jobs["a.ifc::step"].warnings, ["1 colours: gone"]);
    } finally {
        Object.assign(api, saved);
        mod.__pyodideTesting.reset();
        reset();
    }
});
