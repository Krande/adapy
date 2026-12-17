// How the browser (Pyodide) compiles a procedural model for the selected engine,
// decided before anything runs -- pure, so the routing can be tested without Pyodide.
//
// The engines the builder lists come from the server: the built-in ones, engines
// registered in the database (resolved through /procedural-engines/{id}/resolve:
// a wheel the browser installs, or server-only), and engines a worker advertises
// (`origin: "worker"`, id `worker:<slug>`). A worker-advertised engine used to be
// server-only by definition. It is browser-capable when the viewer bakes a plugin
// wheel under the engine's slug in /wheels/plugin-wheels-manifest.json: installing
// that plugin and running its register hook announces the engine in the browser's
// own adapy, so the compile dispatches by slug there exactly as on the worker.

import type {PluginWheelsManifest} from "@/utils/pyodide/pluginWheels";

export type ProceduralLod = "sim" | "detail";

/** The engine as the builder lists it (a subset of ProceduralEngineSummary). */
export interface ListedEngine {
  id: string;
  slug: string;
  origin?: "builtin" | "db" | "local" | "worker";
}

export type BrowserEngineRoute =
  /** The built-in default engine (ada.topo_model.wasm_compile, engine null). */
  | {kind: "default"}
  /** Another built-in engine, dispatched by slug in the browser's adapy. */
  | {kind: "builtin"; engine: string}
  /** An engine a baked plugin wheel registers: install that plugin, then dispatch by slug. */
  | {kind: "baked"; engine: string}
  /** A database-registered engine: the server says whether its wheel runs in the browser. */
  | {kind: "resolve"; engineId: string}
  /** No browser path: the build goes to the server worker. */
  | {kind: "server-only"; reason: string};

export interface BrowserEngineInput {
  /** The builder's selected engine slug ("" / "adapy-default" = the default engine). */
  slug: string | null | undefined;
  /** The engines the builder lists. */
  engines: readonly ListedEngine[];
  /** /wheels/plugin-wheels-manifest.json ({plugins: {}} when nothing is baked). */
  manifest: PluginWheelsManifest;
  lod: ProceduralLod;
  /** The selected detailing engine ("none" / "" = none). */
  detailing?: string | null;
}

const isDefault = (slug: string | null | undefined): boolean => !slug || slug === "adapy-default";

/** Whether a baked plugin wheel registers the engine `slug`: its manifest entry is
 * keyed by the slug and has a register hook (the only way a wheel announces an
 * engine; an entry with just a job entrypoint is a plugin job, not an engine). */
export function bakedEngineWheel(manifest: PluginWheelsManifest, slug: string | null | undefined): boolean {
  if (isDefault(slug)) return false;
  const plugins = manifest?.plugins ?? {};
  if (!Object.prototype.hasOwnProperty.call(plugins, slug as string)) return false;
  return Boolean(plugins[slug as string]?.register);
}

/** Whether a LOCAL deployment's own worker (``local_jobs`` -- this same process's Python,
 * no queue, no remote capability pool) can run engine `slug` AT ALL.
 *
 * A "baked" `browserEngineRoute` says the BROWSER can run `slug` (a Pyodide wheel in this
 * bundle registers it) -- that is true whether or not the slug is listed here, and says
 * nothing about the server. The local worker, by contrast, only ever runs the default
 * engine, a built-in, or one THIS PROCESS registered itself at import time
 * (`origin: "local"`, see `ProceduralEngineSummary`): an engine listed with `origin: "db"`
 * (needs a database) or `"worker"` (a REMOTE capability pool's advertisement) cannot run on
 * a queue-less local server, and an engine not listed here at all is one only a baked
 * Pyodide wheel ever heard of. Used to decide whether the local-first execution-policy
 * default (procedural_compile / procedural_io / plugin_job) may actually try the worker, or
 * must skip straight to Pyodide -- see jobsSlice.ts's `routeBuild`.
 *
 * Cloud deployments never call this: a real worker pool there may well run a `"worker"` or
 * `"db"` origin engine, and the execution policy's cloud order is unaffected regardless. */
export function localWorkerSupportsEngine(slug: string | null | undefined, engines: readonly ListedEngine[]): boolean {
  if (isDefault(slug)) return true;
  const listed = engines.find((e) => e.slug === slug);
  return listed?.origin === "builtin" || listed?.origin === "local";
}

/** Where the browser compiles this engine, or why it cannot. */
export function browserEngineRoute(input: BrowserEngineInput): BrowserEngineRoute {
  const {slug, engines, manifest, lod} = input;
  const detailing = (input.detailing ?? "").trim();
  const listed = isDefault(slug) ? undefined : engines.find((e) => e.slug === slug);
  const baked = !isDefault(slug) && listed?.origin !== "builtin" && bakedEngineWheel(manifest, slug);

  if (lod === "detail") {
    // The detail LOD builds on the server's detailing stack, except for an engine a
    // baked wheel registers with no detailing engine selected: that engine's own
    // compile is the whole detail build, so it is the same call in the browser.
    if (detailing && detailing !== "none") return {kind: "server-only", reason: "a detailing engine is selected"};
    if (!baked) return {kind: "server-only", reason: "the detail level of detail runs on the server"};
    return {kind: "baked", engine: slug as string};
  }

  if (isDefault(slug)) return {kind: "default"};
  if (baked) return {kind: "baked", engine: slug as string};
  if (!listed || listed.origin === "builtin") return {kind: "builtin", engine: slug as string};
  if (listed.origin === "worker") {
    return {kind: "server-only", reason: "a worker-advertised engine with no baked browser wheel"};
  }
  return {kind: "resolve", engineId: listed.id};
}

/** Where the builder's Engine dropdown says an engine compiles (its simulation
 * build), for the label beside its name. The engine's `origin` says where it was
 * REGISTERED -- a worker advertising an engine says nothing about the browser -- so
 * showing that ("<name> (worker)") read as "runs on the worker only" for
 * an engine a baked wheel compiles in the browser. Which of the places the execution
 * policy then picks is the policy's business, not the label's. */
export function engineAvailability(engine: ListedEngine, manifest: PluginWheelsManifest): string {
  const route = browserEngineRoute({slug: engine.slug, engines: [engine], manifest, lod: "sim"});
  switch (route.kind) {
    case "default":
    case "builtin":
      return "built-in";
    case "baked":
      return engine.origin === "local" ? "browser or this server" : "browser or worker";
    case "resolve":
      // A database engine's wheel may run in the browser: only its resolve says.
      return engine.origin === "local" ? "this server" : "registered";
    case "server-only":
      return "worker only";
  }
}
