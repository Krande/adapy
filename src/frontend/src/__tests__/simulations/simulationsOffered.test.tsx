// The Robotic Simulations panel is offered while the server lists a provider OR the open scope has
// runs the caller may see: with no worker online the server lists no provider, and the runs already
// made must still be reachable to replay. A deployment with neither shows no button at all. In the
// panel, such a run keeps its Replay (the plugin is resolved from the run's own provider id), and the
// panel says new runs need a worker.
import assert from "node:assert/strict";
import { test } from "node:test";

const { setServerState } = await import("../fixtures/panelRealm");

const React = (await import("react")).default;
const { renderToStaticMarkup } = await import("react-dom/server");
const { AdaViewerProvider } = await import("@/state/AdaViewerContext");
const { SimulationsBody } = await import("@/components/simulations/SimulationsPanel");
const { simulationsOffered, useSimulationStore } = await import("@/state/simulationStore");
const { CORE_PANEL_IDS, corePanelSpecs } = await import("@/layout/corePanels");
const { loadRunsUnlessHeld } = await import("@/state/simulationScopeSync");
const R = await import("@/plugins/registry");

const robotRun = (id: string) =>
  ({
    run_id: id,
    status: "done",
    provider: { id: "robot", domain: "robotics", engine: "gazebo", version: "1" },
    parameters: {},
    artefacts: [{ name: "model.glb", key: `_simulations/${id}/artefacts/model.glb`, role: "model", partial: false, size: 10 }],
    summary: {},
    created_at: "2026-11-23T08:00:00Z",
  }) as never;

const batch = { id: "b1", label: "press", provider: { id: "robot", domain: "robotics" }, providers: [], count: 1 } as never;
const provider = { id: "robot", domain: "robotics", title: "Robot", online: true } as never;

const panel = () => corePanelSpecs().find((p) => p.id === CORE_PANEL_IDS.simulations)!;
const env = { restMode: true } as never;

test("the rule: a provider, a run or a batch offers the panel; none of them, nothing", () => {
  assert.equal(simulationsOffered({ providers: [], runs: [], batches: [] }), false);
  assert.equal(simulationsOffered({ providers: [provider], runs: [], batches: [] }), true);
  assert.equal(simulationsOffered({ providers: [], runs: [robotRun("r1")], batches: [] }), true);
  assert.equal(simulationsOffered({ providers: [], runs: [], batches: [batch] }), true);
});

test("the top-bar button: offered with zero providers and visible runs, not with neither", () => {
  setServerState(useSimulationStore, { providers: [], runs: [], batches: [] } as never);
  assert.equal(panel().available!(env), false, "a deployment with no providers and no runs shows no button");
  setServerState(useSimulationStore, { providers: [], runs: [robotRun("r1")], batches: [] } as never);
  assert.equal(panel().available!(env), true, "no worker online, runs to replay: the button is there");
  setServerState(useSimulationStore, { providers: [], runs: [], batches: [batch] } as never);
  assert.equal(panel().available!(env), true, "a batch of runs counts too");
  assert.equal(panel().available!({ restMode: false } as never), false, "never without the REST server");
  setServerState(useSimulationStore, { providers: [], runs: [], batches: [] } as never);
});

test("the open scope's runs are read once per scope, so the button can follow them", async () => {
  const asked: string[] = [];
  const fake = {
    getState: () => ({ runsScope: asked.at(-1) ?? null, loadRuns: async (s: string) => void asked.push(s) }),
  };
  loadRunsUnlessHeld("user:me" as never, fake as never);
  loadRunsUnlessHeld("user:me" as never, fake as never);
  loadRunsUnlessHeld("shared" as never, fake as never);
  assert.deepEqual(asked, ["user:me", "shared"]);
});

test("Replay is offered on a robot run with zero providers, and the panel says new runs need a worker", () => {
  R.registerPlugin({
    id: "test-robot-replay",
    version: "1.0.0",
    coreApiRange: ">=1.0 <2.0",
    schemaVersion: 1,
    simulationProviders: [{ id: "robot", providerId: "robot", openResult: async () => {}, openResultLabel: "Replay" }],
  } as never);
  try {
    setServerState(useSimulationStore, {
      providers: [],
      providersLoaded: true,
      providersError: null,
      runs: [robotRun("r1")],
      batches: [],
      loadProviders: async () => {},
      loadRuns: async () => {},
    } as never);
    const html = renderToStaticMarkup(
      React.createElement(AdaViewerProvider, null, React.createElement(SimulationsBody, { initialRunsOpen: true })),
    );
    assert.match(html, /data-run-id="r1"/);
    assert.match(html, />Replay</, "the plugin's Replay, resolved from the run's provider id alone");
    assert.match(html, /data-simulations-start-unavailable/);
    assert.match(html, /New runs cannot be started until a worker is online/);
  } finally {
    R.resetRegistry();
    setServerState(useSimulationStore, { providers: [], runs: [], batches: [] } as never);
  }
});
