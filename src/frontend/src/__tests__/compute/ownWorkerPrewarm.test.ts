// On a user's own computer every operation runs on the worker first (the installed packages do the
// work), so the background prewarm must never download Pyodide: no core stack and no plugin is
// picked, and every row of the policy keeps the worker.
import assert from "node:assert/strict";
import { afterEach, describe, it } from "node:test";

const model = await import("@/services/compute/executionPolicyModel");
const ep = await import("@/services/compute/executionPolicy");
const P = await import("@/services/compute/pluginPrewarm");
const W = await import("@/utils/pyodide/pluginWheels");
const { useExecutionPolicyStore, useExecutionPreferenceStore } = await import("@/state/executionPolicyStore");
const { useWorkerAccessStore } = await import("@/services/compute/workerAccess");

import type { ExecEngine, ExecOperation } from "@/services/compute/executionPolicyModel";

const GLOBAL = { enabled: true, allowed_capabilities: [], effective_all: true };

/** The defaults with the worker moved to the front of every row. The server builds an own worker's
 *  policy (`execution_policy.default_policy("own", ...)`) and the page only reads it from `/api/me`;
 *  this is the fully worker-first case, the one that must leave Pyodide untouched. */
function ownWorkerPolicy(): Record<ExecOperation, Record<string, ExecEngine[]>> {
  const out = model.defaultExecutionPolicy();
  for (const op of model.EXEC_OPERATIONS) {
    for (const [q, engines] of Object.entries(out[op])) {
      out[op][q] = ["worker", ...engines.filter((e) => e !== "worker")];
    }
  }
  return out;
}

const MANIFEST = W.parsePluginWheelsManifest({
  plugins: {
    engine: { wheel: "engine_pkg-1.0.0-py3-none-any.whl", deps: ["adapy"] },
    job: { wheel: "job_pkg-3.0.0-py3-none-any.whl", entrypoint: "job_pkg.run:main", deps: ["adapy"] },
  },
});

afterEach(() => {
  useExecutionPolicyStore.setState({ policy: null });
  useExecutionPreferenceStore.setState({ preferred: {} });
  useWorkerAccessStore.setState({ policy: null, loaded: false });
});

describe("an own worker", () => {
  it("lists the worker in every row of the default policy", () => {
    const d = model.defaultExecutionPolicy();
    for (const op of model.EXEC_OPERATIONS) {
      for (const [q, engines] of Object.entries(d[op])) assert.ok(engines.includes("worker"), `${op} ${q}: ${engines}`);
    }
  });

  it("prewarms no Pyodide stack and no plugin when every row is worker-first", () => {
    useWorkerAccessStore.setState({ policy: GLOBAL, loaded: true });
    useExecutionPolicyStore.setState({ policy: ownWorkerPolicy() });
    const policy = useExecutionPolicyStore.getState().policy;
    for (const op of model.EXEC_OPERATIONS) {
      for (const q of Object.keys(policy?.[op] ?? {})) {
        assert.equal(P.pyodideFirst(ep.engineOrder(op, q)), false, `${op} ${q} runs Pyodide first`);
      }
    }
    // What RestModeUI hands the prewarm, and what the plugin prewarm picks.
    assert.deepEqual(P.selectPrewarmStacks((op) => ep.engineOrder(op, "*", { policy })), []);
    assert.deepEqual(P.prewarmCandidates(MANIFEST), []);
  });
});
