// Where a browser bake of a SIN reads its record index from (services/fea/sourceIndex.ts): the
// server's, when the "fea_index" policy puts the worker first -- written on request by a worker
// job -- and otherwise none (the browser indexes its own download, as before).

import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import { describe, it } from "node:test";

import type { ExecutionPlan } from "../../services/compute/executionPolicy";
import { resolveSourceIndex, type SourceIndexDeps } from "../../services/fea/sourceIndex";
import { defaultExecutionPolicy, lookupOrder } from "../../services/compute/executionPolicyModel";

const KEY = "_derived/results/deck.sin.fea/fea.sin_index.bin";

function plan(engines: ExecutionPlan["engines"], browserPath = true): ExecutionPlan {
  return { op: "fea_index", qualifier: ".sin", engines, browserPath };
}

function deps(over: Partial<SourceIndexDeps> & { answers?: Array<Awaited<ReturnType<SourceIndexDeps["ask"]>>> } = {}) {
  const asked: boolean[] = [];
  const answers = [...(over.answers ?? [{ status: 200 as const, key: KEY, bytes: 1234 }])];
  let t = 0;
  const d: SourceIndexDeps = {
    ask: async (runOnWorker) => {
      asked.push(runOnWorker);
      const a = answers.shift();
      if (!a) throw new Error("asked too often");
      return a;
    },
    jobStatus: async () => ({ status: "done" }),
    read: (key) => ({ url: `https://api.invalid/blobs/${key}`, headers: { Authorization: "Bearer t" } }),
    plan: () => plan(["worker", "pyodide"]),
    sleep: async (ms) => void (t += ms),
    now: () => t,
    log: () => {},
    ...over,
  };
  return { d, asked };
}

describe("the streamed bake is wired to it", () => {
  const root = path.resolve(import.meta.dirname, "../..");
  const pipeline = fs.readFileSync(path.join(root, "services/conversion/pyodidePipeline.ts"), "utf8");
  const converter = fs.readFileSync(path.join(root, "utils/pyodide/pyodide_converter.ts"), "utf8");

  it("asks for a long-lived source URL and hands the worker what renews it", () => {
    assert.match(pipeline, /requestDownloadUrl\(scope, sourceKey, \{expiresInSeconds: ttl\}\)/);
    assert.match(pipeline, /urlRenewal: viewerApi\.downloadUrlRenewal\(scope, sourceKey, ttl\)/);
    assert.match(pipeline, /\.\.\.\(downloadUrl \? downloadUrl\.renewal : \{\}\),\s*sourceIndex: sourceIndex \?\? undefined,/);
    // The page answers the worker's renewal requests.
    assert.match(converter, /d\.type !== "renew-source-url" \|\| d\.reqId !== reqId/);
    assert.match(converter, /worker\.postMessage\(\{type: "source-url", renewId: d\.renewId, \.\.\.fresh\}\)/);
  });

  it("a base bake resolves the source's record index first", () => {
    assert.match(pipeline, /sourceIndex = await resolveSourceIndex\(/);
  });
});

describe("the record index for a browser bake", () => {
  it("the default policy puts the worker first for it, and the browser after", () => {
    assert.deepEqual(lookupOrder(defaultExecutionPolicy(), "fea_index", ".sin"), ["worker", "pyodide"]);
  });

  it("a stored index is read from where the server says, as the worker choice it is", async () => {
    const { d, asked } = deps();
    const ref = await resolveSourceIndex(d);
    assert.deepEqual(ref, { url: `https://api.invalid/blobs/${KEY}`, headers: { Authorization: "Bearer t" }, size: 1234 });
    assert.deepEqual(asked, [true]);
  });

  it("no index yet: the worker job writing it is waited for, then the index is read", async () => {
    const statuses = ["queued", "running", "done"];
    const stages: string[] = [];
    const { d, asked } = deps({
      answers: [{ status: 202, jobId: "j1" }, { status: 200, key: KEY, bytes: 99 }],
      jobStatus: async () => ({ status: statuses.shift()! }),
      onProgress: (s) => stages.push(s),
    });
    const ref = await resolveSourceIndex(d);
    assert.equal(ref?.size, 99);
    assert.equal(asked.length, 2);
    assert.deepEqual(statuses, []);
    assert.ok(stages.some((s) => /indexing the result records on the server/.test(s)));
  });

  it("the browser first, or no worker, means no server index", async () => {
    for (const engines of [["pyodide", "worker"], ["pyodide"], []] as ExecutionPlan["engines"][]) {
      const { d, asked } = deps({ plan: () => plan(engines) });
      assert.equal(await resolveSourceIndex(d), null, engines.join(","));
      assert.deepEqual(asked, []);
    }
  });

  it("a refusal, a failed job or a job that takes too long: the browser indexes the source itself", async () => {
    const refused = deps({ ask: async () => Promise.reject(new Error("403 the execution policy does not allow")) });
    assert.equal(await resolveSourceIndex(refused.d), null);
    const failed = deps({ answers: [{ status: 202, jobId: "j" }], jobStatus: async () => ({ status: "error", error: "boom" }) });
    assert.equal(await resolveSourceIndex(failed.d), null);
    const slow = deps({ answers: [{ status: 202, jobId: "j" }], jobStatus: async () => ({ status: "running" }) });
    assert.equal(await resolveSourceIndex(slow.d, { waitMs: 10_000 }), null);
  });
});
