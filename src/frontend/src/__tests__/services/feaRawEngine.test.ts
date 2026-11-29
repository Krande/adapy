// The on-request bake of a step the browser's base bake left out (a stored case listed in
// combination_steps with ``stored``), and of a combination that needs the source records:
// the case cache first, then the "fea_bake" policy's engines in order -- the browser's
// Pyodide bake, the worker as the explicit fallback -- with one bake per case however many
// ask, the step picker told how it is going, and the first writer's copy winning.

import assert from "node:assert/strict";
import { afterEach, describe, it } from "node:test";

import type { EngineRunners, ExecutionPlan } from "../../services/compute/executionPolicy";
import { runWithFallback } from "../../services/compute/executionPolicy";
import type { FeaCaseOverlay, FeaCombinationStep, FeaManifest } from "../../services/viewerApi";
import type { CaseEngine, CaseStatusInfo } from "../../services/fea/feaCaseResolver";
import {
  caseStatus,
  chooseCaseEngine,
  clearCaseCache,
  resolveCase,
  setRawCaseEngine,
} from "../../services/fea/feaCaseResolver";
import { bakingStage, cachedOverlayPath, makeRawCaseEngine, overlayMatches, type RawEngineDeps } from "../../services/fea/feaRawEngine";

const STORED: FeaCombinationStep = {
  n: 3,
  stored: true,
  complex: false,
  terms: [[3, 1, 0]],
  coefficients: [[1, 0]],
  needs_raw: true,
  raw_reason: "stored case not baked; baked from the source records on request",
  recipe_hash: "c0ffee12".padEnd(64, "0"),
};

const MANIFEST = {
  bake_version: 9,
  baked_steps: [1],
  fields: [],
  combination_steps: [STORED],
  lazy_cases: { version: 1, server: true, client_tier_a: false, cases_prefix: "cases/" },
} as unknown as FeaManifest;

const SOURCE = { scope: "s" as never, sourceKey: "results/deck.sin" };

function overlay(step = STORED, bv = 9): FeaCaseOverlay {
  return {
    version: 1,
    kind: "fea_case",
    bake_version: bv,
    prefix: "",
    case: { n: step.n, recipe_hash: step.recipe_hash },
    producer: { engine: "numpy", tier: "raw" },
    fields: [],
  };
}

const PLAN = (engines: ExecutionPlan["engines"]): ExecutionPlan => ({ op: "fea_bake", qualifier: ".sin", engines, browserPath: true });

function deps(over: Partial<RawEngineDeps> & { engines?: ExecutionPlan["engines"] } = {}) {
  const calls = { bake: 0, cached: 0, server: [] as boolean[] };
  const d: RawEngineDeps = {
    plan: () => PLAN(over.engines ?? ["pyodide", "worker"]),
    runWithFallback: <T,>(plan: ExecutionPlan, runners: EngineRunners<T>, opts?: { label?: string }) =>
      runWithFallback(plan, runners, { ...opts, log: () => {} }),
    cached: async () => {
      calls.cached++;
      return null;
    },
    bake: async (_req, _ctx, onProgress) => {
      calls.bake++;
      onProgress("baking step 3", 0.5);
      return { overlay: overlay(), alreadyCached: false };
    },
    server: (explicit) => {
      calls.server.push(explicit);
      return {
        kind: "server",
        async resolve() {
          return { overlay: overlay(), computed: true };
        },
      };
    },
    ...over,
  };
  return { d, calls };
}

afterEach(() => {
  setRawCaseEngine(undefined);
  clearCaseCache();
});

describe("on-request bake of an unbaked step", () => {
  it("a stored step the bake left out goes to the raw engine, which bakes it in the browser", async () => {
    const { d, calls } = deps();
    const seen: CaseStatusInfo[] = [];
    const engine = makeRawCaseEngine(d);
    const res = await engine.resolve({ ...SOURCE, manifest: MANIFEST, step: STORED }, (i) => seen.push(i));
    assert.equal(res.engine, "local");
    assert.equal(res.computed, true);
    assert.equal(calls.bake, 1);
    assert.equal(calls.cached, 1, "the case cache is asked first");
    assert.deepEqual(calls.server, []);
    assert.equal(seen[0].stage, "baking step 3 in the browser");
    assert.ok(seen.some((i) => i.status === "computing" && i.progress === 0.5 && /baking step 3/.test(i.stage ?? "")));
  });

  it("a cached case is served without a bake", async () => {
    const { d, calls } = deps({ cached: async () => overlay() });
    const res = await makeRawCaseEngine(d).resolve({ ...SOURCE, manifest: MANIFEST, step: STORED }, () => {});
    assert.equal(res.computed, false);
    assert.equal(calls.bake, 0);
  });

  it("a cached overlay of another recipe or bake is not the case", () => {
    const req = { ...SOURCE, manifest: MANIFEST, step: STORED };
    assert.equal(overlayMatches(overlay(), req), true);
    assert.equal(overlayMatches(overlay({ ...STORED, recipe_hash: "f".repeat(64) }), req), false);
    assert.equal(overlayMatches(overlay(STORED, 8), req), false);
    assert.equal(overlayMatches(null, req), false);
    assert.equal(cachedOverlayPath(req), "cases/3-c0ffee12/fea.case.json");
  });

  it("first writer wins: a case another viewer stored meanwhile is read, not re-sent", async () => {
    let n = 0;
    const theirs = { ...overlay(), producer: { engine: "numpy", tier: "raw" as const, uploaded: true } };
    const { d } = deps({
      cached: async () => (n++ === 0 ? null : theirs),
      bake: async () => ({ overlay: overlay(), alreadyCached: true }),
    });
    const res = await makeRawCaseEngine(d).resolve({ ...SOURCE, manifest: MANIFEST, step: STORED }, () => {});
    assert.equal(res.overlay, theirs);
    assert.equal(res.computed, false);
  });

  it("a failed browser bake falls back to the worker, as an explicit (judged) choice", async () => {
    const { d, calls } = deps({
      bake: async () => {
        throw new Error("wasm conversion made no progress for 120s; worker terminated");
      },
    });
    const res = await makeRawCaseEngine(d).resolve({ ...SOURCE, manifest: MANIFEST, step: STORED }, () => {});
    assert.equal(res.engine, "server");
    assert.deepEqual(calls.server, [true]);
  });

  it("a policy that puts the worker first never bakes in the browser", async () => {
    const { d, calls } = deps({ engines: ["worker", "pyodide"] });
    await makeRawCaseEngine(d).resolve({ ...SOURCE, manifest: MANIFEST, step: STORED }, () => {});
    assert.equal(calls.bake, 0);
    // The worker chosen over a browser path is an explicit, judged choice.
    assert.deepEqual(calls.server, [true]);
  });

  it("concurrent requests for the step share one bake, and the picker sees its status", async () => {
    let release!: () => void;
    const gate = new Promise<void>((r) => (release = r));
    const { d, calls } = deps({
      bake: async (_r, _c, onProgress) => {
        calls.bake++;
        onProgress("decoding", 0.25);
        await gate;
        return { overlay: overlay(), alreadyCached: false };
      },
    });
    setRawCaseEngine(makeRawCaseEngine(d));
    const a = resolveCase(MANIFEST, SOURCE, 3);
    const b = resolveCase(MANIFEST, SOURCE, 3);
    await new Promise((r) => setTimeout(r, 0));
    await new Promise((r) => setTimeout(r, 0));
    const status = caseStatus(SOURCE.sourceKey, STORED);
    assert.equal(status.status, "computing");
    assert.match(status.stage ?? "", /baking step 3/);
    release();
    const [ra, rb] = await Promise.all([a, b]);
    assert.equal(ra, rb);
    assert.equal(calls.bake, 1, "one bake however many ask");
    assert.equal(ra.relPrefix, "cases/3-c0ffee12/");
    assert.deepEqual(caseStatus(SOURCE.sourceKey, STORED), { status: "ready", computed: true });
    // A later request is served from the page's cache: no second bake.
    await resolveCase(MANIFEST, SOURCE, 3);
    assert.equal(calls.bake, 1);
  });

  it("chooseCaseEngine sends a needs_raw case to the raw engine once one is wired", () => {
    const fake: CaseEngine = { kind: "local", resolve: async () => ({ overlay: overlay(), computed: false }) };
    assert.equal(chooseCaseEngine(MANIFEST, STORED).kind, "server"); // no Worker here
    setRawCaseEngine(fake);
    assert.equal(chooseCaseEngine(MANIFEST, STORED).kind, "local");
  });

  it("names the stage after what is baked", () => {
    assert.equal(bakingStage({ step: STORED }), "baking step 3 in the browser");
    assert.equal(bakingStage({ step: { ...STORED, stored: false, n: 101 } }, "server"), "baking case 101 on the server");
  });
});
