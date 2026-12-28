// Every routing path goes through the execution-policy resolver, not a
// hard-coded order. The pipelines need a browser (Pyodide, embind workers), so
// the plans are checked by behaviour and the call sites at the source, as
// builderBrowserFirst.test.ts does for the builder.
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { afterEach, describe, it } from "node:test";

// conversion/index.ts reaches services/auth/oidc.ts (sessionStorage at module load).
const memory = new Map<string, string>();
const storage = {
  getItem: (k: string): string | null => (memory.has(k) ? (memory.get(k) as string) : null),
  setItem: (k: string, v: string): void => void memory.set(k, String(v)),
  removeItem: (k: string): void => void memory.delete(k),
  clear: (): void => memory.clear(),
  key: (): string | null => null,
  get length(): number {
    return memory.size;
  },
};
(globalThis as unknown as { sessionStorage: unknown; localStorage: unknown }).sessionStorage = storage;
(globalThis as unknown as { sessionStorage: unknown; localStorage: unknown }).localStorage = storage;

const { conversionPlan, explicitBrowserEngines, feaBakePlan, workerOptInPlan } = await import("@/services/conversion");
const { runWithFallback } = await import("@/services/compute/executionPolicy");
const { useWorkerAccessStore } = await import("@/services/compute/workerAccess");
const { useExecutionPolicyStore, useExecutionPreferenceStore } = await import("@/state/executionPolicyStore");

const read = (rel: string): string => readFileSync(new URL(`../../${rel}`, import.meta.url), "utf8");
const GLOBAL = { enabled: true, allowed_capabilities: [], effective_all: true };

afterEach(() => {
  useWorkerAccessStore.setState({ policy: null, loaded: false });
  useExecutionPolicyStore.setState({ policy: null });
  useExecutionPreferenceStore.setState({ preferred: {} });
});

describe("conversion and bake plans", () => {
  it("opens STEP/IFC native first, then Pyodide, then (with access) the worker", () => {
    useWorkerAccessStore.setState({ policy: GLOBAL, loaded: true });
    assert.deepEqual(conversionPlan("read", "m/model.ifc", "glb").engines, ["native", "pyodide", "worker"]);
    assert.deepEqual(conversionPlan("read", "m/model.STEP", "glb").engines, ["native", "pyodide", "worker"]);
    // A forced streaming-STEP request skips the native modules.
    // The native B-rep writer does STEP->IFC: it is part of the plan like the CAD->GLB modules.
    assert.deepEqual(conversionPlan("convert", "m/model.stp", "ifc").engines, ["native", "pyodide", "worker"]);
    assert.deepEqual(conversionPlan("read", "m/model.step", "glb", { nativeOff: true }).engines, ["pyodide", "worker"]);
    // Without worker access the worker is not allowed for browser-capable work.
    useWorkerAccessStore.setState({ policy: null, loaded: true });
    assert.deepEqual(conversionPlan("read", "m/model.obj", "glb").engines, ["pyodide"]);
  });

  it("converts IFC to STEP without the native module, whose files hold no readable solids", () => {
    useWorkerAccessStore.setState({ policy: GLOBAL, loaded: true });
    for (const op of ["convert", "read"] as const) {
      assert.deepEqual(conversionPlan(op, "m/model.ifc", "step").engines, ["pyodide", "worker"], op);
    }
    // Picked by hand, native runs on Pyodide, where the policy allows that.
    assert.deepEqual(explicitBrowserEngines("native", "m/model.ifc", "step"), ["native", "pyodide"]);
    useExecutionPolicyStore.setState({ policy: { convert: { "*": ["pyodide"], ".ifc": ["native"] } } });
    assert.throws(() => explicitBrowserEngines("native", "m/model.ifc", "step", ".ifc"), /No native module converts/);
  });

  it("says why nothing runs where the policy allows only the native engine", async () => {
    useWorkerAccessStore.setState({ policy: GLOBAL, loaded: true });
    useExecutionPolicyStore.setState({ policy: { convert: { "*": ["pyodide"], ".ifc": ["native"] } } });
    const plan = conversionPlan("convert", "m/model.ifc", "step");
    assert.deepEqual([plan.engines, plan.browserPath], [[], true]);
    const run = runWithFallback(plan, { native: async () => "native", pyodide: async () => "pyodide" });
    await assert.rejects(run, /no native module converts \.ifc to step/);
    assert.deepEqual(conversionPlan("convert", "m/model.ifc", "glb").engines, ["native"]);
  });

  it("sends what no browser engine reads to the worker for everyone, unjudged", () => {
    const plan = conversionPlan("read", "results/job.odb", "glb");
    assert.deepEqual(plan.engines, ["worker"]);
    assert.equal(plan.browserPath, false);
    const bake = feaBakePlan("results/job.odb");
    assert.deepEqual([bake.engines, bake.browserPath], [["worker"], false]);
    assert.deepEqual(feaBakePlan("results/job.rmed").engines, ["pyodide"]);
    // A FEM input deck opened in the viewer is a mesh-only bake the browser does.
    for (const deck of ["models/deck.inp", "models/deck.fem"]) {
      const plan = feaBakePlan(deck);
      assert.deepEqual([plan.engines, plan.browserPath], [["pyodide"], true], deck);
    }
  });

  it("sends a FEA result pick to the worker as its only path: no browser engine renders one", () => {
    useWorkerAccessStore.setState({ policy: null, loaded: true });
    assert.deepEqual(conversionPlan("read", "r/deck.sif", "glb").engines, ["pyodide"]);
    const pick = conversionPlan("read", "r/deck.sif", "glb", { browserOff: true });
    assert.deepEqual([pick.engines, pick.browserPath], [["worker"], false]);
  });

  it("makes worker-side options an explicit worker choice where the browser could convert", () => {
    useWorkerAccessStore.setState({ policy: GLOBAL, loaded: true });
    const plan = workerOptInPlan(conversionPlan("convert", "m/model.ifc", "step"), "The serializer");
    assert.deepEqual([plan.engines, plan.browserPath], [["worker"], true]);
    // Without worker access it is refused here, saying why, rather than sent to a 403.
    useWorkerAccessStore.setState({ policy: null, loaded: true });
    assert.throws(
      () => workerOptInPlan(conversionPlan("convert", "m/model.ifc", "step"), "The serializer"),
      /The serializer needs the server worker.*Admin Panel/,
    );
    // No browser path: the worker for everyone, unjudged, as before.
    const odb = workerOptInPlan(conversionPlan("convert", "r/job.odb", "glb"), "The serializer");
    assert.deepEqual([odb.engines, odb.browserPath], [["worker"], false]);
  });

  it("follows an administrator's order and the user's preference", () => {
    useWorkerAccessStore.setState({ policy: GLOBAL, loaded: true });
    useExecutionPolicyStore.setState({ policy: { read: { "*": ["pyodide", "worker"], ".ifc": ["pyodide"] } } });
    assert.deepEqual(conversionPlan("read", "m/model.ifc", "glb").engines, ["pyodide"]);
    useExecutionPreferenceStore.getState().setPreferred("read", "worker");
    assert.deepEqual(conversionPlan("read", "m/model.obj", "glb").engines, ["worker", "pyodide"]);
    assert.deepEqual(conversionPlan("read", "m/model.ifc", "glb").engines, ["pyodide"]);
  });
});

describe("an explicit in-browser pick", () => {
  it("runs on the picked engine alone where it converts the pair", () => {
    assert.deepEqual(explicitBrowserEngines("native", "m/model.ifc", "glb"), ["native"]);
    assert.deepEqual(explicitBrowserEngines("native", "m/model.step", "ifc"), ["native"]);
    assert.deepEqual(explicitBrowserEngines("pyodide", "m/model.ifc", "glb"), ["pyodide"]);
  });

  it("a native pick no native module converts falls back to Pyodide, only where Pyodide is allowed", () => {
    assert.deepEqual(explicitBrowserEngines("native", "m/model.ifc", "obj"), ["native", "pyodide"]);
    useExecutionPolicyStore.setState({ policy: { convert: { "*": ["native", "worker"] } } });
    assert.throws(() => explicitBrowserEngines("native", "m/model.ifc", "obj", "ifc"), /No native module converts ifc → obj.*does not allow the pyodide engine/);
    assert.deepEqual(explicitBrowserEngines("native", "m/model.ifc", "glb"), ["native"]);
  });

  it("an engine the policy does not allow is refused", () => {
    useExecutionPolicyStore.setState({ policy: { convert: { "*": ["pyodide"] } } });
    assert.throws(() => explicitBrowserEngines("native", "m/model.ifc", "glb"), /does not allow the native engine/);
  });
});

describe("routing call sites", () => {
  it("conversions and bakes run through runWithFallback with the policy's plan", () => {
    const src = read("services/conversion/index.ts");
    for (const fn of ["ensureConverted", "convertWithSelection", "ensureBakedFeaManifest"]) {
      const start = src.indexOf(`export async function ${fn}(`);
      assert.ok(start >= 0, fn);
      const rest = src.slice(start);
      const body = rest.slice(0, rest.search(/\r?\n\}\r?\n/));
      assert.match(body, /runWithFallback\(/, `${fn} falls back through the resolver`);
    }
    assert.doesNotMatch(src, /workerPreferred\(\)/);
    // The worker runner sends the explicit-choice header only when a browser engine could have run it.
    assert.match(src, /runOnWorker: ctx\.explicitWorker/);
    assert.match(src, /operation,\r?\n/);
  });

  it("the result inventory, server serializers and admin overrides go through the resolver", () => {
    const src = read("services/conversion/index.ts");
    const start = src.indexOf("export async function resolveResultMeta(");
    const body = src.slice(start, start + src.slice(start).search(/\r?\n\}\r?\n/));
    assert.match(body, /runWithFallback\(\s*feaBakePlan\(sourceKey\)/);
    assert.match(body, /runOnWorker: ctx\.explicitWorker/);
    assert.match(read("components/storage/FieldPickerModal.tsx"), /resolveResultMeta\(/);
    // A server serializer is sent as the worker choice it is.
    assert.match(src, /return serverConvert\(resolved, plan\.browserPath\)/);
    assert.match(read("components/admin/adminStorage/useAdminStorage.ts"), /workerOptIn: conversionOptions !== undefined/);
  });

  it("the FEA viewer bakes through the resolver", () => {
    const src = read("utils/scene/fea/streaming/loadWithDefaults.ts");
    assert.match(src, /planExecution\("fea_bake"/);
    assert.match(src, /runWithFallback\(/);
    assert.doesNotMatch(src, /workerPreferred/);
  });

  it("the serializer default and plugin jobs consult the resolver", () => {
    assert.match(read("services/conversion/serializerMatrix.ts"), /workerPreferred\("convert", ext \|\| "\*"\)/);
    const router = read("services/compute/pluginJobRouter.ts");
    assert.match(router, /engineOrder\("plugin_job", params\.pluginId/);
    assert.doesNotMatch(read("plugins/context.ts"), /workerPreferred/);
  });

  it("nothing reads the retired binary engine setting", () => {
    for (const rel of [
      "services/compute/workerAccess.ts",
      "components/rest_mode/RestModeUI.tsx",
      "layout/optionCommands.ts",
      "state/AdaViewerContext.tsx",
    ]) {
      assert.doesNotMatch(read(rel), /conversionEngineStore|useConversionEngineStore/, rel);
    }
  });
});
