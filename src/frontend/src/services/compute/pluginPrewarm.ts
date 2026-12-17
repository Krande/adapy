// Install the browser wheels (and baked dependency files) of the plugins a user
// can run here, in the background, before their first job.
//
// Which plugins: those in /wheels/plugin-wheels-manifest.json that are enabled
// where the user is -- a registered plugin of that id must be on (not disabled,
// its access gate open for the open scope); an entry with its own `gate` needs
// that gate open; an entry nothing gates is on -- and whose plugin-job execution
// order runs Pyodide before (or without) the worker. Plugins they depend on come
// with them. When: at idle after the page settles, and again whenever the scope's
// plugin access or the execution policy changes; each plugin is sent once per
// worker, and a job that starts first shares the same install. Not before the
// execution policy has arrived from the server (/api/me): until then the order in
// hand is the shared default, which on the user's own worker would install Pyodide
// plugins that the installed Python runs first.

import { getPlugin } from "@/plugins/registry";
import { isGateOpen, subscribePluginAccess } from "@/plugins/pluginAccess";
import { useExecutionPolicyStore, useExecutionPreferenceStore } from "@/state/executionPolicyStore";
import { loadPluginWheelsManifest, selectPrewarmPlugins, type PluginWheelEntry, type PluginWheelsManifest } from "@/utils/pyodide/pluginWheels";
import { prewarmPyodide } from "@/utils/pyodide/pyodide_converter";

import { engineOrder, type ExecEngine, type ExecOperation } from "./executionPolicy";

/** Is a manifest plugin enabled where the user is now? */
export function isManifestPluginEnabled(id: string, entry: PluginWheelEntry): boolean {
  const registered = getPlugin(id);
  if (registered) return !registered.disabled && isGateOpen(registered.accessGate ?? null);
  if (entry.gate) return isGateOpen(entry.gate);
  return true;
}

/** Does this engine order run in the browser's Pyodide before (or without) the worker? */
export function pyodideFirst(order: readonly ExecEngine[]): boolean {
  const p = order.indexOf("pyodide");
  const w = order.indexOf("worker");
  return p >= 0 && (w < 0 || p < w);
}

/** The worker's core stacks (pyodide_worker.js PREWARM_STACKS), each with the operation whose
 * policy decides whether it runs in the browser first. The order is the prewarm's. */
export const PREWARM_STACK_OPERATIONS: ReadonlyArray<readonly [string, ExecOperation]> = [
  ["procedural", "procedural_compile"],
  ["sat", "read"],
  ["fem", "fea_bake"],
];

/** The core stacks to prewarm: those whose operation this user's policy and preference run in
 * Pyodide first. The rest install on first use (an FEA stack nobody bakes in the browser is
 * never downloaded ahead of time). `orderOf` is the engine order for an operation. */
export function selectPrewarmStacks(orderOf: (op: ExecOperation) => readonly ExecEngine[]): string[] {
  return PREWARM_STACK_OPERATIONS.filter(([, op]) => pyodideFirst(orderOf(op))).map(([stack]) => stack);
}

/** The manifest plugins to pre-install now. */
export function prewarmCandidates(manifest: PluginWheelsManifest): string[] {
  return selectPrewarmPlugins(manifest, {
    isEnabled: isManifestPluginEnabled,
    order: (id) => engineOrder("plugin_job", id),
  });
}

type Idle = (cb: () => void) => void;

const defaultIdle: Idle = (cb) => {
  const ric = (globalThis as { requestIdleCallback?: (cb: () => void, o?: { timeout: number }) => number })
    .requestIdleCallback;
  if (ric) ric(cb, { timeout: 15_000 });
  else setTimeout(cb, 3_000);
};

/** Start the background plugin prewarm; returns the stop. */
export function startPluginPrewarm(opts: { idle?: Idle; onLog?: (msg: string) => void } = {}): () => void {
  const idle = opts.idle ?? defaultIdle;
  let stopped = false;
  let pending = false;
  const schedule = () => {
    if (stopped || pending) return;
    pending = true;
    idle(() => {
      pending = false;
      if (stopped) return;
      // Re-scheduled by the policy store's update when /api/me answers.
      if (!useExecutionPolicyStore.getState().loaded) return;
      void loadPluginWheelsManifest().then((manifest) => {
        if (stopped) return;
        const ids = prewarmCandidates(manifest);
        if (ids.length > 0) prewarmPyodide(opts.onLog, { plugins: ids });
      });
    });
  };
  const unsubs = [
    subscribePluginAccess(schedule),
    useExecutionPolicyStore.subscribe(schedule),
    useExecutionPreferenceStore.subscribe(schedule),
  ];
  schedule();
  return () => {
    stopped = true;
    for (const u of unsubs) u();
  };
}
