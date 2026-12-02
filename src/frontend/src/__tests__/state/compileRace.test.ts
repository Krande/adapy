// commit() auto-compiles when autoCompile is on (documentSlice.ts), fire-and-forget: its own
// call to compile() is never awaited. An explicit compile() landing right behind it finds the
// doc already clean (commit() cleared `dirty` before dispatching its own call), so it reached
// jobsSlice's own compile() with nothing to stop it starting a SECOND startCompileJob for the
// same model/lod -- racing the first one for one shared toast key and one compileJob slot
// (compileJobRunner.ts, shared.ts). Whichever's async enqueue() settled last won that slot and
// that toast; ordered the wrong way round, the toast could be left stuck at its own very first
// "queued" write forever -- the run that actually finished was the one superseded.
//
// jobsSlice.ts's compile() now joins an in-flight build for the same model/lod instead of
// racing a second one; compileJobRunner.ts's own toast writes are additionally guarded so only
// the key's CURRENT run may make them, a second line of defence against the same class of bug
// for any other caller that ever shares a label.

import assert from "node:assert/strict";
import { mock, test } from "node:test";

import type { ProceduralDoc } from "@/services/viewerApi";

await import("../fixtures/panelRealm");

const { useCellBuilderStore } = await import("@/state/cellBuilderStore");
const { capabilities } = await import("@/services/capabilities");
const { authApi } = await import("@/services/api/auth");
const { useConversionStore } = await import("@/state/conversionStore");
const { useExecutionPreferenceStore } = await import("@/state/executionPolicyStore");

const st = () => useCellBuilderStore.getState();
const proc = capabilities.procedural as unknown as Record<string, (...a: unknown[]) => unknown>;

const withASpace: ProceduralDoc = {
  schema_version: "1.1",
  grid: {},
  blueprint: {},
  spaces: [{ NAME: "deckA", INCLUDE: true, X: 0, Y: 0, Z: 0, DX: 10, DY: 10, DZ: 4 }],
  equipments: [],
};

test("commit's own auto-compile and an explicit compile() landing right behind it: one compile job, the toast ends done, not stuck at its own first queued write", async () => {
  const originalCommitModel = proc.commitModel;
  const originalCompileModel = proc.compileModel;
  const originalJobStatus = proc.jobStatus;
  const originalFetchCompileLog = proc.fetchCompileLog;
  const originalMe = authApi.me;
  const originalViewResult = st().viewResult;
  // The job reaching "done" broadcasts cross-tab (proceduralChannel.ts's postPreviewReady),
  // which lazily creates and never closes a module-level BroadcastChannel -- Node's own keeps
  // the event loop (and so the test process) alive for it. Not what this test is about, and
  // nothing here has a follower tab to tell: same gate `postPreviewReady`'s own chan() already
  // reads, same pattern windowBus.test.ts uses to keep its own BroadcastChannel-less case quiet.
  const g = globalThis as { BroadcastChannel?: typeof BroadcastChannel };
  const hadBroadcastChannel = g.BroadcastChannel;
  delete g.BroadcastChannel;

  proc.commitModel = async (..._a: unknown[]) => ({ revision: 2 });
  let compileModelCalls = 0;
  proc.compileModel = async (..._a: unknown[]) => {
    compileModelCalls++;
    return { job_id: "job-1", derived_key: "k1" };
  };
  let jobStatusCalls = 0;
  proc.jobStatus = async (..._a: unknown[]) => {
    jobStatusCalls++;
    return { status: "done", derived_key: "k1", stage: "ready" };
  };
  proc.fetchCompileLog = async (..._a: unknown[]) => ({ text: "", runId: null });
  // Routed to the worker so routing never attempts a real (pyodide/WASM) browser compile here.
  (authApi as unknown as { me: () => Promise<unknown> }).me = async () => ({
    sub: "test",
    email: "",
    displayName: "",
    isAdmin: false,
    scopes: [],
    projects: [],
    worker_access: { enabled: true, allowed_capabilities: [], effective_all: true },
  });
  useExecutionPreferenceStore.getState().setPreferred("procedural_compile", "worker");
  // The job's own "done" autoShow would otherwise try to load the resulting GLB -- not what
  // this test is about, and the ws transport stub this harness runs under does not support it.
  useCellBuilderStore.setState({ viewResult: async () => {} } as never);

  mock.timers.enable({ apis: ["setTimeout"] });
  try {
    st().open("m-compile-race", "Model", 1, withASpace);
    st().setAutoCompile(true);
    useCellBuilderStore.setState({ dirty: true } as never);

    // commit() resolves once its own fire-and-forget compile() call has started -- by then that
    // call's synchronous preamble (jobsSlice.ts's compile()) has already reserved the in-flight
    // slot for this model/lod, closing the race before it opens.
    await st().commit();
    // An explicit compile() landing right behind it: the doc is already clean, so nothing stops
    // it reaching the in-flight check -- which now finds the reservation and joins it.
    const explicit = st().compile();

    // Let enqueue() (compileModel) and the poll loop (jobStatus, every 1500ms) actually run
    // under the fake clock.
    await new Promise((r) => setImmediate(r));
    mock.timers.tick(1500);
    await new Promise((r) => setImmediate(r));

    await explicit;

    assert.equal(compileModelCalls, 1, "one compile() call joins the other instead of racing a second build");
    assert.equal(jobStatusCalls, 1, "a single poll reaches done");
    assert.equal(st().compileJob?.status, "done");
    const toast = useConversionStore.getState().jobs["Procedural: Model"];
    assert.equal(toast?.status, "done", "the toast ends done, not stuck at its own first queued write");
  } finally {
    mock.timers.reset();
    useExecutionPreferenceStore.getState().setPreferred("procedural_compile", null);
    proc.commitModel = originalCommitModel;
    proc.compileModel = originalCompileModel;
    proc.jobStatus = originalJobStatus;
    proc.fetchCompileLog = originalFetchCompileLog;
    (authApi as unknown as { me: () => Promise<unknown> }).me = originalMe;
    useCellBuilderStore.setState({ viewResult: originalViewResult } as never);
    if (hadBroadcastChannel) g.BroadcastChannel = hadBroadcastChannel;
  }
});
