// startCompileJob's onError: called once when ITS run ends in an error -- the submission, or the
// job once polled (the poll goes on after startCompileJob returns) -- and never on success. The
// jobs slice retries an own worker's failed build on Pyodide from it (jobsSlice.ts).
import {afterEach, beforeEach, mock, test} from "node:test";
import assert from "node:assert/strict";

const {capabilities} = await import("@/services/capabilities");
const {makeStartCompileJob} = await import("@/state/cellbuilder/compileJobRunner");

type JobStatus = typeof capabilities.procedural.jobStatus;
const realJobStatus: JobStatus = capabilities.procedural.jobStatus.bind(capabilities.procedural);
const realFetchLog = capabilities.procedural.fetchCompileLog.bind(capabilities.procedural);

function store() {
    let state: Record<string, unknown> = {compileJob: null};
    const set = ((patch: Record<string, unknown>) => {
        state = {...state, ...patch};
    }) as never;
    const get = (() => state) as never;
    return {set, get, state: () => state};
}

/** Lets the poll's awaited jobStatus and its follow-up writes run. */
const settle = async () => {
    for (let i = 0; i < 10; i++) await Promise.resolve();
};

beforeEach(() => {
    mock.timers.enable({apis: ["setTimeout"]});
    capabilities.procedural.fetchCompileLog = (async () => ({log: ""})) as never;
});

afterEach(() => {
    mock.timers.reset();
    capabilities.procedural.jobStatus = realJobStatus;
    capabilities.procedural.fetchCompileLog = realFetchLog;
});

test("onError: a failed submission", async () => {
    const s = store();
    const errors: string[] = [];
    await makeStartCompileJob(s.set, s.get)(
        "on-error-submit",
        "sim",
        async () => {
            throw new Error("engine not found");
        },
        (e) => errors.push(e),
    );
    assert.deepEqual(errors, ["engine not found"]);
    assert.equal((s.state().compileJob as {status: string}).status, "error");
});

test("onError: a job that fails once polled, after startCompileJob returned", async () => {
    const s = store();
    const errors: string[] = [];
    capabilities.procedural.jobStatus = (async () => ({status: "error", error: "worker could not import the engine"})) as never;
    await makeStartCompileJob(s.set, s.get)(
        "on-error-poll",
        "sim",
        async () => ({job_id: "job-1", derived_key: "out.glb"}),
        (e) => errors.push(e),
    );
    assert.deepEqual(errors, [], "not yet: the job is only queued");
    mock.timers.tick(1500);
    await settle();
    assert.deepEqual(errors, ["worker could not import the engine"]);
});

test("onError: never for a build that succeeds", async () => {
    const s = store();
    const errors: string[] = [];
    await makeStartCompileJob(s.set, s.get)(
        "on-error-cached",
        "sim",
        async () => ({job_id: null, derived_key: "out.glb", cached: true}),
        (e) => errors.push(e),
    );
    assert.deepEqual(errors, []);
});
