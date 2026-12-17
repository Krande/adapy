// Browser-first plugin job router with per-user / per-capability worker-pool gating.
//
// Interactive compute workloads default to browser Pyodide/WASM when the plugin
// has a baked wheel in `/wheels/plugin-wheels-manifest.json`. Users granted
// worker-pool access (globally or for the requested capability via GET /api/me)
// can opt into "Run on Worker" for long-duration jobs; only that explicit choice
// is judged by the server's policy. A plugin with no browser path runs on the
// worker pool for everyone.

import { runtime } from "@/runtime/config";
import type { WorkerAccessPolicy } from "@/services/api/auth";
import type { ScopeUrl } from "@/services/api/client";
import { pluginsApi } from "@/services/api/plugins";
import { getAccessToken } from "@/services/auth/oidc";
import { loadPluginWheelsManifest } from "@/utils/pyodide/pluginWheels";
import { runPluginJobViaPyodide } from "@/utils/pyodide/pyodide_converter";

import { BROWSER_HINT, browserJobProgress } from "@/services/conversion/browserProgress";
import { useConversionStore, type ConversionJob } from "@/state/conversionStore";

import {
  cancelBrowserJob,
  isUserCancel,
  markCancelled,
  registerBrowserJob,
  throwIfCancelled,
} from "./browserJobs";
import { engineOrder, type ExecEngine } from "./executionPolicy";
import { engineLabel } from "./executionPolicyModel";

let browserPluginRuns = 0;
import { localArtefactStore, type LocalArtefactStore } from "./localArtefactStore";
import { canUseWorker, refreshAccessIfStale } from "./workerAccess";

export type { PluginWheelEntry, PluginWheelsManifest } from "@/utils/pyodide/pluginWheels";

export type ExecutionDecision =
  | { target: "browser" }
  // explicit: the user chose the worker over the browser (sent as X-Ada-Run-On).
  | { target: "worker"; explicit?: boolean }
  | { target: "denied"; reason: string; capability?: string };

export interface BrowserPluginJobOutcome {
  execution: "browser";
  summary: Record<string, unknown>;
  derivedKey?: string;
  localKeys: string[];
}

export interface WorkerPluginJobOutcome {
  execution: "worker";
  job_id: string;
  derived_key: string;
  scope?: string;
}

export type DispatchPluginJobOutcome = BrowserPluginJobOutcome | WorkerPluginJobOutcome;

export { canUseWorker, loadPluginWheelsManifest };

/** Decide whether a workload should execute in the browser, on the server worker
 * pool, or be denied with an actionable message.
 *
 * ``order`` is the execution policy's order for this plugin ("plugin_job", see
 * executionPolicy.ts: the allowed engines, worker access applied, the user's
 * preference first); without one the browser comes first. ``preferWorker`` is an
 * explicit per-job "Run on worker". */
export function decideExecutionTarget(params: {
  wasmCapable: boolean;
  workerAccess?: WorkerAccessPolicy | null;
  capability?: string | null;
  preferWorker?: boolean;
  order?: readonly ExecEngine[];
}): ExecutionDecision {
  const { wasmCapable, workerAccess, capability, preferWorker } = params;
  const workerAllowed = canUseWorker(workerAccess, capability);
  const order = (params.order ?? (["pyodide", "worker"] as const)).filter(
    (e) => e !== "worker" || workerAllowed,
  );

  // No browser path: nothing to choose between, so the worker runs it for
  // everyone (the server's policies judge only an explicit worker choice).
  if (!wasmCapable) return { target: "worker" };

  // Choosing the worker is only a choice when the browser could run it.
  if (preferWorker) {
    if (workerAllowed && order.includes("worker")) return { target: "worker", explicit: true };
    if (!workerAllowed) {
      return {
        target: "denied",
        capability: capability ?? undefined,
        reason: capability
          ? `Worker pool access is required for capability '${capability}'. Ask an administrator to enable it in the Admin Panel.`
          : "Worker pool access is not enabled for your account. Ask an administrator to enable it in the Admin Panel.",
      };
    }
    return {
      target: "denied",
      capability: capability ?? undefined,
      reason:
        "The execution policy does not allow the server worker pool for this plugin. Ask an administrator to change it in the Admin Panel (Execution).",
    };
  }

  const first = order.find((e) => e === "pyodide" || e === "worker");
  if (first === "pyodide") return { target: "browser" };
  if (first === "worker") return { target: "worker", explicit: true };
  return {
    target: "denied",
    capability: capability ?? undefined,
    reason:
      "No execution engine is allowed for this plugin job. Ask an administrator to change the execution policy in the Admin Panel (Execution).",
  };
}

export async function isPluginWasmCapable(
  pluginId: string,
  fetchImpl: typeof fetch = fetch,
): Promise<boolean> {
  const manifest = await loadPluginWheelsManifest(fetchImpl);
  return Boolean(manifest.plugins[pluginId]?.wheel);
}

/** Dispatch a plugin job to browser Pyodide/WASM (default) or the server worker
 * pool (when explicitly requested and permitted by `workerAccess`). Browser
 * outputs are persisted into `localArtefactStore` for instant viewing and
 * optional explicit Publish to Scope. */
export async function dispatchPluginJob(params: {
  pluginId: string;
  scope: ScopeUrl;
  options: Record<string, unknown>;
  capability?: string;
  derivedKey?: string;
  derivedPrefix?: string;
  preferWorker?: boolean;
  workerAccess?: WorkerAccessPolicy | null;
  /** The execution policy's order (default: resolved for this plugin id). */
  order?: readonly ExecEngine[];
  store?: LocalArtefactStore;
  onLog?: (msg: string) => void;
  onProgress?: (message: string, fraction: number) => void;
  /** Stops the browser run (as Kill on its toast row does); a stopped job is not sent to the worker. */
  signal?: AbortSignal;
  /** Injectable for tests: the in-browser run and the worker submission. */
  runInBrowser?: typeof runPluginJobViaPyodide;
  submitToWorker?: typeof pluginsApi.pluginJob;
}): Promise<DispatchPluginJobOutcome> {
  // Route by the policy as it is now (an injected order is the caller's own).
  if (!params.order) await refreshAccessIfStale();
  const wasmCapable = await isPluginWasmCapable(params.pluginId);
  const order =
    params.order ??
    engineOrder("plugin_job", params.pluginId, {
      capability: params.capability ?? null,
      workerAccess: params.workerAccess ?? null,
    });
  const decision = decideExecutionTarget({
    wasmCapable,
    workerAccess: params.workerAccess,
    capability: params.capability,
    preferWorker: params.preferWorker,
    order,
  });

  if (decision.target === "denied") {
    throw new Error(decision.reason);
  }

  const toWorker = async (explicit: boolean): Promise<WorkerPluginJobOutcome> => {
    const submit = params.submitToWorker ?? pluginsApi.pluginJob;
    const queued = await submit(
      params.pluginId,
      {
        options: params.options,
        derived_key: params.derivedKey,
        derived_prefix: params.derivedPrefix,
        capability: params.capability,
      },
      { scope: params.scope, runOnWorker: explicit },
    );
    return { execution: "worker", ...queued };
  };

  if (decision.target === "worker") {
    // An OWN worker's order puts the worker first, but its installed Python runs only the plugins
    // it has imported, whatever a baked Pyodide wheel lets the browser run, and there is no cheap
    // way to ask up front. So when the ORDER chose the worker (never the user's own "Run on
    // Worker", whose failure is theirs to see), the browser could run it and the policy lists
    // Pyodide after the worker, a failed submission is retried once in the browser. A shared
    // pool's order is the admin's to set: its failures are not second-guessed.
    const workerScope = runtime.workerScope();
    const pyodideNext = order.slice(order.indexOf("worker") + 1).includes("pyodide");
    const retryInBrowser = workerScope === "own" && !params.preferWorker && wasmCapable && pyodideNext;
    if (!retryInBrowser) return toWorker(decision.explicit === true);
    try {
      return await toWorker(decision.explicit === true);
    } catch (err) {
      if ((err as { name?: string })?.name === "AbortError") throw err;
      const reason = err instanceof Error ? err.message : String(err);
      (params.onLog ?? ((m: string) => console.info(m)))(
        `[execution] plugin_job ${params.pluginId}: ${engineLabel("worker", { workerScope })} failed (${reason}); trying ${engineLabel("pyodide", { workerScope })}`,
      );
      // On to the browser run below, with its own cleanup; its failure goes no further (the
      // worker is not after Pyodide in this order).
    }
  }

  const token = getAccessToken();
  const authHeaders = token ? { Authorization: `Bearer ${token}` } : undefined;
  const runBrowser = params.runInBrowser ?? runPluginJobViaPyodide;
  // A toast row while it runs in this browser, with the Kill a worker job's row has
  // (browserJobs.ts); a caller's own signal stops it too.
  const storeKey = `browser-plugin:${params.pluginId}:${++browserPluginRuns}`;
  const row: ConversionJob = {
    sourceKey: params.derivedKey || params.pluginId,
    jobId: storeKey,
    derivedKey: params.derivedKey ?? "",
    status: "running",
    progress: 0,
    stage: `${params.pluginId}${BROWSER_HINT}`,
    error: null,
    startedAt: Date.now(),
  };
  useConversionStore.getState().setJob(storeKey, row);
  const kill = registerBrowserJob({ storeKey });
  const forward = () => cancelBrowserJob(storeKey);
  params.signal?.addEventListener("abort", forward, { once: true });
  const bar = browserJobProgress(storeKey, row);
  let res: Awaited<ReturnType<typeof runPluginJobViaPyodide>>;
  try {
    res = await runBrowser({
      pluginId: params.pluginId,
      scope: params.scope,
      options: params.options,
      derivedPrefix: params.derivedPrefix,
      apiBase: runtime.apiBase(),
      authHeaders,
      onLog: params.onLog,
      onProgress: (message, fraction) => {
        bar.convert(message, fraction);
        params.onProgress?.(message, fraction);
      },
      signal: kill.signal,
    });
    throwIfCancelled(kill.signal); // killed as it finished: its outputs are not stored
    useConversionStore.getState().clearJob(storeKey);
  } catch (err) {
    if (isUserCancel(err)) markCancelled(storeKey);
    else useConversionStore.getState().clearJob(storeKey);
    // The policy's next engine after the browser, when it lists the worker (and
    // the user may use it): an explicit worker choice, judged by the server. A Kill is final.
    const next = order.slice(order.indexOf("pyodide") + 1);
    if ((err as { name?: string })?.name === "AbortError" || !next.includes("worker")) throw err;
    if (!canUseWorker(params.workerAccess, params.capability)) throw err;
    const reason = err instanceof Error ? err.message : String(err);
    (params.onLog ?? ((m: string) => console.info(m)))(
      `[execution] plugin_job ${params.pluginId}: Pyodide failed (${reason}); trying ${engineLabel("worker", { workerScope: runtime.workerScope() })}`,
    );
    return toWorker(true);
  } finally {
    bar.dispose();
    kill.done();
    params.signal?.removeEventListener("abort", forward);
  }

  const targetStore = params.store ?? localArtefactStore;
  const storedMetas = await targetStore.putMany(params.scope, res.localArtefacts);
  if (params.derivedKey) {
    const summaryBytes = new TextEncoder().encode(JSON.stringify(res.summary));
    await targetStore.put(params.scope, params.derivedKey, summaryBytes, "application/json");
  }
  const localKeys = Array.from(
    new Set([
      ...storedMetas.map((m) => m.key),
      ...(params.derivedKey ? [params.derivedKey] : []),
    ]),
  );

  return {
    execution: "browser",
    summary: res.summary,
    derivedKey: params.derivedKey,
    localKeys,
  };
}
