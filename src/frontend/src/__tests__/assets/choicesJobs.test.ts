// The provider options panel's choices jobs: never an empty save, attach instead of a duplicate,
// a result that arrives after the wait gave up is still picked up, and "survey again".
import { strict as assert } from "node:assert";
import { test } from "node:test";

import { choicesKey, createChoicesJobs, type ChoicesJobsDeps } from "../../assets/choicesJobs";
import type { CollectionRequestApi, CollectionRequestDeps } from "../../assets/collectionRequest";
import type { AssetCollectionRequest } from "../../services/assetScopeCollections";

const REQ: AssetCollectionRequest = {
  pluginId: "exporter",
  options: { action: "list-choices" },
  collectionOption: "project",
  label: "List choices",
  requiresAdmin: true,
};

/** A job server: `status` is what every poll answers until changed; `summary` what the job left. */
function fakeServer(init: { status?: string; error?: string | null; summary?: unknown } = {}) {
  const state = { status: init.status ?? "done", error: init.error ?? null, summary: init.summary as unknown };
  const started: Record<string, unknown>[] = [];
  const polls: string[] = [];
  let n = 0;
  const api: CollectionRequestApi = {
    async pluginJob(_pluginId, body) {
      started.push(body.options);
      n += 1;
      return { job_id: `j${n}`, derived_key: `j${n}.json`, scope: "providers" };
    },
    async publish() {
      throw new Error("a choices job publishes nothing");
    },
    async jobStatus(jobId) {
      polls.push(jobId);
      return { status: state.status, stage: "surveying", error: state.error };
    },
    async readJson() {
      if (state.summary === undefined) throw new Error("no summary");
      return state.summary;
    },
  };
  // A clock that jumps a minute per wait, so a 15 min wait gives up after 15 polls.
  let t = 0;
  const deps: CollectionRequestDeps = { api, wait: async () => void (t += 60_000), now: () => t };
  return { state, started, polls, deps };
}

function memoryStorage() {
  const m = new Map<string, string>();
  return {
    getItem: (k: string) => m.get(k) ?? null,
    setItem: (k: string, v: string) => void m.set(k, v),
    removeItem: (k: string) => void m.delete(k),
    m,
  };
}

function jobsWith(extra: Partial<ChoicesJobsDeps> = {}) {
  const saved: unknown[] = [];
  const jobs = createChoicesJobs({
    save: async (collection, providerId, answer) => void saved.push({ collection, providerId, answer }),
    ...extra,
  });
  return { jobs, saved };
}

const GOOD = {
  option_choices: { dbs: [{ value: "A", description: "unread: locked by another session" }] },
  sites_surveyed: true,
  inventory_surveyed_at: "2026-12-01T10:00:00Z",
  inventory_fresh: true,
  warnings: ["one database could not be read"],
};

test("a good answer is saved as the listing, with its warnings and survey", async () => {
  const srv = fakeServer({ summary: GOOD });
  const { jobs, saved } = jobsWith();
  const run = await jobs.start(srv.deps, "s", "ALPHA", "vendor", REQ);
  assert.equal(run.phase, "done");
  assert.equal(saved.length, 1);
  const { answer } = saved[0] as { answer: { options: unknown; warnings: string[]; survey: unknown } };
  assert.deepEqual(answer.options, { dbs: [{ value: "A", label: "A", description: "unread: locked by another session" }] });
  assert.deepEqual(answer.warnings, ["one database could not be read"]);
  assert.deepEqual(answer.survey, { surveyed: true, at: "2026-12-01T10:00:00Z", fresh: true });
});

for (const [why, summary] of [
  ["no option_choices", { warnings: ["timed out reading the source"] }],
  ["an empty option_choices", { option_choices: {} }],
  ["a summary that is not an object", "garbage"],
  ["no summary at all", undefined],
] as const) {
  test(`a job that finishes with ${why} saves nothing and says so`, async () => {
    const srv = fakeServer({ summary });
    const { jobs, saved } = jobsWith();
    const run = await jobs.start(srv.deps, "s", "ALPHA", "vendor", REQ);
    assert.equal(run.phase, "failed");
    assert.equal(saved.length, 0);
    if (run.phase !== "failed") return;
    assert.match(run.message, /done/);
    assert.match(run.message, /saved listing was kept/);
    if (why === "no option_choices") assert.deepEqual(run.warnings, ["timed out reading the source"]);
  });
}

test("a job that fails saves nothing; its status, error and warnings are shown", async () => {
  const srv = fakeServer({ status: "error", error: "source unreachable", summary: { warnings: ["survey aborted"] } });
  const { jobs, saved } = jobsWith();
  const run = await jobs.start(srv.deps, "s", "ALPHA", "vendor", REQ);
  assert.equal(saved.length, 0);
  assert.equal(run.phase, "failed");
  if (run.phase !== "failed") return;
  assert.match(run.message, /error: source unreachable/);
  assert.deepEqual(run.warnings, ["survey aborted"]);
});

test("an option listed with no choices IS an answer, and is saved", async () => {
  const srv = fakeServer({ summary: { option_choices: { dbs: [] } } });
  const { jobs, saved } = jobsWith();
  assert.equal((await jobs.start(srv.deps, "s", "ALPHA", "vendor", REQ)).phase, "done");
  assert.equal(saved.length, 1);
});

test("survey again sends the declared refresh options over the job's own, collection and stamp untouched", async () => {
  const srv = fakeServer({ summary: GOOD });
  const { jobs } = jobsWith();
  await jobs.start(srv.deps, "s", "ALPHA", "vendor", REQ, { refresh: true });
  assert.equal(srv.started[0].refresh, true);
  assert.equal(srv.started[0].action, "list-choices");
  assert.equal(srv.started[0].project, "ALPHA");
  assert.equal(typeof srv.started[0].requested_at, "string");
  await jobs.start(srv.deps, "s", "ALPHA", "vendor", REQ);
  assert.equal("refresh" in srv.started[1], false, "a plain listing sends no refresh");
});

test("starting while a job runs for the same collection attaches to it -- one job, one answer", async () => {
  const srv = fakeServer({ status: "running", summary: GOOD });
  const { jobs, saved } = jobsWith({ waitMs: 10 * 60_000 });
  const first = jobs.start(srv.deps, "s", "ALPHA", "vendor", REQ);
  // Reopened, any spelling of the collection: the same job.
  const second = jobs.start(srv.deps, "s", "alpha", "vendor", REQ, { refresh: true });
  srv.state.status = "done";
  const [a, b] = await Promise.all([first, second]);
  assert.equal(srv.started.length, 1);
  assert.equal(a, b);
  assert.equal(saved.length, 1);
});

test("a wait that gives up leaves the job stalled; check again picks the late result up", async () => {
  const srv = fakeServer({ status: "running", summary: GOOD });
  const { jobs, saved } = jobsWith();
  const run = await jobs.start(srv.deps, "s", "ALPHA", "vendor", REQ);
  assert.equal(run.phase, "stalled");
  assert.equal(saved.length, 0);
  if (run.phase === "stalled") assert.match(run.message, /still running.*not cancelled/);
  // A second click while stalled follows the same job, it does not start another.
  srv.state.status = "done";
  const later = await jobs.start(srv.deps, "s", "ALPHA", "vendor", REQ);
  assert.equal(srv.started.length, 1);
  assert.equal(later.phase, "done");
  assert.equal(saved.length, 1);
});

test("resume (opening the panel) waits for a stalled job again", async () => {
  const srv = fakeServer({ status: "running", summary: GOOD });
  const { jobs, saved } = jobsWith();
  await jobs.start(srv.deps, "s", "ALPHA", "vendor", REQ);
  srv.state.status = "done";
  const run = await jobs.resume(srv.deps, "ALPHA", "vendor");
  assert.equal(run?.phase, "done");
  assert.equal(jobs.get(choicesKey("ALPHA", "vendor"))?.phase, "done");
  assert.equal(saved.length, 1);
  assert.equal(srv.started.length, 1);
});

test("a job running across a reload is found in storage and followed, not started again", async () => {
  const storage = memoryStorage();
  const srv = fakeServer({ status: "running", summary: GOOD });
  const before = jobsWith({ storage });
  await before.jobs.start(srv.deps, "s", "ALPHA", "vendor", REQ);
  assert.equal(storage.m.size, 1);

  // A fresh page: nothing in memory, the job in storage.
  srv.state.status = "done";
  const after = jobsWith({ storage });
  const run = await after.jobs.resume(srv.deps, "ALPHA", "vendor");
  assert.equal(run?.phase, "done");
  assert.equal(after.saved.length, 1);
  assert.equal(srv.started.length, 1);
  assert.equal(storage.m.size, 0, "a finished job is forgotten");
});

test("resume with nothing known does nothing", async () => {
  const srv = fakeServer();
  const { jobs } = jobsWith({ storage: memoryStorage() });
  assert.equal(await jobs.resume(srv.deps, "ALPHA", "vendor"), undefined);
  assert.equal(srv.polls.length, 0);
});

test("a job that cannot be started is a failure, and the slot is free again", async () => {
  const srv = fakeServer({ summary: GOOD });
  const { jobs } = jobsWith();
  const api = { ...srv.deps.api, pluginJob: async () => Promise.reject(new Error("403 forbidden")) };
  const run = await jobs.start({ ...srv.deps, api }, "s", "ALPHA", "vendor", REQ);
  assert.equal(run.phase, "failed");
  if (run.phase === "failed") assert.match(run.message, /403 forbidden/);
  assert.equal((await jobs.start(srv.deps, "s", "ALPHA", "vendor", REQ)).phase, "done");
});

test("subscribers hear every change of phase", async () => {
  const srv = fakeServer({ summary: GOOD });
  const { jobs } = jobsWith();
  const phases: (string | undefined)[] = [];
  const off = jobs.subscribe(() => phases.push(jobs.get(choicesKey("ALPHA", "vendor"))?.phase));
  await jobs.start(srv.deps, "s", "ALPHA", "vendor", REQ);
  off();
  assert.equal(phases[0], "running");
  assert.equal(phases.at(-1), "done");
});
