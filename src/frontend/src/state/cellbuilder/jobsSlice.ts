/**
 * Cellbuilder COMPILE/PREVIEW JOBS slice.
 *
 * Owns: the in-flight build (job id, status, engine log) and the two loaded
 * result sources, simulation and detail; the committed compile, the ephemeral
 * preview of the uncommitted document, the in-browser compile, and loading or
 * unloading a result GLB into the scene. The polling loop itself lives in
 * ./compileJobRunner so compile and preview behave identically.
 */

import {capabilities} from "@/services/capabilities";
import {isSequenceModel, SEQUENCE_REPLAY_REFUSAL} from "@/state/animation/sequenceModel";
import type {CompileJobState} from "./types";
import type {CellBuilderSlice} from "./state";
import {currentScopePart, proceduralToastKey, setProceduralToast} from "./shared";
import {useConversionStore} from "@/state/conversionStore";
import {modelMaxX} from "./bounds";
import {placedCells} from "@/utils/cellbuilder/include";
import {makeStartCompileJob} from "./compileJobRunner";
import {NoAllowedEngineError, planExecution} from "@/services/compute/executionPolicy";
import {engineLabel} from "@/services/compute/executionPolicyModel";
import {refreshAccessIfStale} from "@/services/compute/workerAccess";
import {browserEngineRoute, localWorkerSupportsEngine} from "@/services/compute/proceduralBrowserEngine";
import {loadPluginWheelsManifest} from "@/utils/pyodide/pluginWheels";
import {isUserCancel, markCancelled, registerBrowserJob, throwIfCancelled} from "@/services/compute/browserJobs";
import {runtime} from "@/runtime/config";

export interface JobsSlice {
  autoCompile: boolean;
  compileJob: CompileJobState | null;
  /** Engine messages captured during the most recent compile/preview (logging +
   * stdout), fetched once the job reaches done/cached/error. null = no log yet
   * (nothing compiled this session); "" = compiled but the engine emitted nothing. */
  compileLog: string | null;
  // The compile RUN the shown log belongs to (the job id), and whether that run
  // is the one just triggered. A cache hit shows the log of the run that BUILT
  // the artifact — still a real run, but not this one, so the panel says so
  // instead of passing off an old failure as the current build's.
  compileLogRunId: string | null;
  compileLogIsCurrentRun: boolean;
  /** Source name of the compiled SIMULATION result currently loaded in the scene. */
  resultSourceName: string | null;
  /** Source name of the compiled DETAIL result currently loaded in the scene. */
  detailSourceName: string | null;
  /** The stored key of the simulation / detail result on screen ("" while one built in the browser
   *  is not stored yet), or null with none shown: what an animated sequence records to show the
   *  same result again (state/animation/builderChannels.ts). Also what `currentCompiledResult`
   *  (`./compiledResult.ts`) derives `storageKey`/`local` from -- a worker compile's own
   *  `derivedKey`, the key a Storage row / an Excel-run startup model handed straight to
   *  `viewResult`, or `""` for a browser build (never uploaded, so no key). Null exactly when
   *  `resultSourceName` is -- kept alongside it instead of folded into `CompileJobState` because
   *  it must survive a `compileJob` that moves on (a later `compile()` call, say) or goes back to
   *  null (nothing recompiled since). */
  resultKey: string | null;
  /** Same as `resultKey`, for the DETAIL result. */
  detailKey: string | null;
  setAutoCompile: (v: boolean) => void;
  /** Compile the active model. ``force`` recompiles even if the revision's GLB
   * is already cached — used when the compiler engine changed but the document
   * (the cache key) did not, so a plain Compile would return the stale blob. */
  compile: (force?: boolean, lod?: "sim" | "detail") => Promise<void>;
  /** Build the current (uncommitted) document as an ephemeral preview — no
   * commit, no revision bump; the interactive visualise-then-commit loop. */
  compilePreview: (force?: boolean, lod?: "sim" | "detail") => Promise<void>;
  /** Preview the LOD(s) selected by buildSim/buildDetail (the Compile button and
   * the ⇧↵ shortcut). Builds each so switching views is instant. */
  compilePreviewSelected: (force?: boolean) => Promise<void>;
  /** Which level(s) of detail a Compile produces: simulation, detail, or both. */
  buildSim: boolean;
  buildDetail: boolean;
  setBuildSim: (on: boolean) => void;
  setBuildDetail: (on: boolean) => void;
  /** Compile the CURRENT (uncommitted) doc entirely in the browser via the
   * built-in adapy engine (Pyodide/WASM), loading the result straight into the
   * scene — no server round-trip, no commit. Catalog/CAD equipment falls back to
   * archetypes/boxes (the browser has no DB). */
  compileInBrowser: () => Promise<void>;
  viewResult: (
    derivedKey: string,
    lod?: "sim" | "detail",
    /** Explicit scene source name.
     *
     * Without it the name is derived from whichever model is ACTIVE, which is
     * fine while the cellbuilder is the only caller but makes "is this model's
     * result in the scene?" unanswerable for any other one: the same model
     * loads under a different name depending on what was active at the time.
     * The storage panel passes a name derived from the model itself, so a row
     * can show whether its result is loaded — and for the active model the two
     * rules agree, because that name IS active.name. */
    sourceName?: string,
    /** The scope the result is stored in: the current one when left out (an animated sequence
     *  keeps its results in the scope it was saved to). */
    scope?: string,
  ) => Promise<void>;
  hideResult: () => void;
  hideDetail: () => void;
}

// The toast label of a browser build; the detail LOD gets its own toast.
const browserLabel = (name: string, lod: "sim" | "detail"): string =>
  lod === "detail" ? `${name} (detail, browser)` : `${name} (browser)`;

export const createJobsSlice: CellBuilderSlice<JobsSlice> = (set, get) => {
  const startCompileJob = makeStartCompileJob(set, get);

  // The in-flight COMMITTED build, if one is already running for this model/lod (commit()'s own
  // auto-compile landing back to back with another call to compile() for the same work, say):
  // joined instead of racing a second startCompileJob for it. Both would share one toast key
  // (the label is just the model's own name for the "sim" lod) and one compileJob slot, and
  // whichever's async enqueue() happens to settle LAST would win that slot and that toast --
  // which, ordered the wrong way round, could leave the toast stuck at its very first "queued"
  // write forever (the run that actually finishes is the one that got superseded). Keyed by
  // `${modelId}:${lod}`, not `force`: a forced recompile still joins a plain one already running
  // for the same model/lod rather than starting a second one underneath it -- a real recompile
  // can always be asked for again once this one settles.
  const inFlightCompiles = new Map<string, Promise<void>>();

  // Build the CURRENT document in the browser (Pyodide/WASM) and show it, then
  // store it on the server IN THE BACKGROUND as the model's one stored compile
  // (services/conversion/compiledUpload.ts) -- the object a server compile writes
  // and whatever needs "the compiled model" afterwards reads. The view never waits
  // on that upload, and it is skipped quietly where the user may not write. The
  // browser resolves no catalogs, so the server stamps no catalog fingerprint on
  // it: for a model that places catalog items a server compile still rebuilds it.
  // Drives compileJob like a server build so the toolbar, busy guards and failure
  // surface agree; once stored, compileJob.derivedKey names the stored key.
  // "server-only": the selected engine cannot run in a browser (at this lod). Which
  // engines can is decided by browserEngineRoute (services/compute/proceduralBrowserEngine).
  const runBrowserCompile = async (
    label: string,
    lod: "sim" | "detail" = "sim",
  ): Promise<"done" | "server-only" | "error" | "cancelled"> => {
    const active = get().active;
    if (!active) return "error";
    const doc = get().toDoc();
    set({
      compileJob: { jobId: null, derivedKey: "", status: "running" },
      compileLog: null,
      compileLogRunId: null,
      compileLogIsCurrentRun: false,
    });
    setProceduralToast(label, {
      status: "running",
      stage: "compiling in browser…",
      progress: 0,
      startedAt: Date.now(),
    });
    // Kill on the build's toast row stops it (services/compute/browserJobs.ts).
    const kill = registerBrowserJob({ storeKey: proceduralToastKey(label) });
    const signal = kill.signal;
    // Handing the build to the server: the server job shows its own toast, so
    // the browser's must go -- left "running", it never finishes and the build
    // looks stuck forever.
    const toServer = (): "server-only" => {
      kill.done();
      set({ compileJob: null });
      useConversionStore.getState().clearJob(proceduralToastKey(label));
      return "server-only";
    };
    try {
      // Resolve the engine for the browser: the default and built-in slugs
      // dispatch directly; an engine a baked plugin wheel registers (a
      // worker-advertised one too) installs that plugin and dispatches by slug; a
      // database engine asks the server, which answers with a wheel the browser
      // micropip-installs from its presigned URL, or server-only.
      const route = browserEngineRoute({
        slug: get().selectedEngine,
        engines: get().engines,
        manifest: await loadPluginWheelsManifest(),
        lod,
        detailing: get().selectedDetailing,
      });
      if (route.kind === "server-only") return toServer();
      // The stamp this build stores itself with, asked for NOW: the server orders compiles
      // of a model by when they were asked for, so one that finishes late never overwrites
      // a newer one. Null where there is no server store (the websocket transport).
      const ticket = capabilities.procedural.supports("storeCompiled")
        ? capabilities.procedural
            .compiledTicket(currentScopePart(), active.modelId, doc, { lod, engine: get().selectedEngine })
            .catch(() => null)
        : null;
      const onLog = (m: string) => setProceduralToast(label, { stage: m });
      const pyodide = await import("@/utils/pyodide/pyodide_converter");
      const { load_glb_from_bytes } = await import(
        "@/utils/scene/handlers/view_file_object_from_server"
      );
      let bytes: Uint8Array;
      if (route.kind === "baked") {
        bytes = await pyodide.runProceduralEngineViaPyodide(route.engine, doc, { onLog, lod, signal });
      } else {
        let engineArg: string | null = route.kind === "builtin" ? route.engine : null;
        let wheel: { entrypoint: string; deps: string[]; url: string } | null = null;
        if (route.kind === "resolve") {
          const resolved = await capabilities.procedural.resolveEngine(currentScopePart(), route.engineId);
          if (resolved.kind === "wheel") {
            if (!resolved.ready || !resolved.wheel_url || !resolved.entrypoint)
              throw new Error("engine wheel is not built yet — try again shortly");
            wheel = {
              entrypoint: resolved.entrypoint,
              deps: resolved.pyodide_deps ?? [],
              url: resolved.wheel_url,
            };
          } else if (resolved.kind === "server") {
            return toServer();
          } else if (resolved.entrypoint) {
            engineArg = resolved.entrypoint;
          } else {
            engineArg = get().selectedEngine;
          }
        }
        bytes = await pyodide.compileProceduralViaPyodide(doc, { onLog, engine: engineArg, wheel, signal });
      }
      throwIfCancelled(signal); // killed as it finished: nothing is shown
      const sourceName = lod === "detail" ? `procedural-detail:${active.name}` : `procedural:${active.name}`;
      // never move the camera; only this result's own prior load is replaced
      await load_glb_from_bytes(bytes, sourceName, false, "replaceSource");
      // Built in THIS browser: never uploaded, so there is no storage key -- see
      // `currentCompiledResult` (K1: upload-on-demand is a later batch; for now a browser
      // build just stays unmeshable, with a clear reason, rather than pretending to a key).
      set({
        ...(lod === "detail" ? { detailSourceName: sourceName, detailKey: "" } : { resultSourceName: sourceName, resultKey: "" }),
        compileJob: { jobId: null, derivedKey: "", status: "done" },
      });
      void import("@/utils/cellbuilder/groupView").then(({ reapplyGroupViewToResult }) =>
        reapplyGroupViewToResult(),
      );
      // See the matching call in viewResult() above.
      void import("@/utils/scene/topologyTransparentView").then(({ reapplyTopologyTransparentView }) =>
        reapplyTopologyTransparentView(),
      );
      if (get().sideBySide) {
        const { applySideBySideOffset } = await import("@/utils/scene/handlers/side_by_side");
        applySideBySideOffset(
          sourceName,
          true,
          modelMaxX(placedCells(get().cells, get().groups, get().loftMembers)),
        );
      }
      setProceduralToast(label, {
        status: "done",
        progress: 1,
        stage: ticket ? "rendered in browser" : "rendered in browser (not saved)",
      });
      if (ticket) {
        // In the background, after the model is shown: never awaited here.
        const shown = get().compileJob;
        const scope = currentScopePart();
        void import("@/services/conversion/compiledUpload")
          .then(({ scheduleCompiledUpload }) =>
            scheduleCompiledUpload(
              { scope, modelId: active.modelId, label: active.name, bytes, ticket },
              { api: capabilities.procedural },
            ),
          )
          .then((stored) => {
            // Still this build's result on screen: it now has a stored key, like a server build's.
            if (stored.outcome !== "uploaded" || get().compileJob !== shown || !shown) return;
            const stillShown = lod === "detail" ? get().detailSourceName === sourceName : get().resultSourceName === sourceName;
            set({
              compileJob: { ...shown, derivedKey: stored.key },
              ...(stillShown ? (lod === "detail" ? { detailKey: stored.key } : { resultKey: stored.key }) : {}),
            });
            setProceduralToast(label, {
              status: "done",
              progress: 1,
              stage: "rendered in browser, stored on the server",
              derivedKey: stored.key,
            });
          })
          .catch(() => undefined);
      }
      return "done";
    } catch (e) {
      if (isUserCancel(e)) {
        // The user's Kill: final -- the row says "Cancelled" and no other engine builds it.
        set({ compileJob: null });
        markCancelled(proceduralToastKey(label));
        return "cancelled";
      }
      const error = e instanceof Error ? e.message : String(e);
      set({ compileJob: { jobId: null, derivedKey: "", status: "error", error } });
      setProceduralToast(label, { status: "error", error, stage: "browser compile failed" });
      return "error";
    } finally {
      kill.done();
    }
  };

  // Where a build runs: the execution policy's "procedural_compile" order for the
  // selected engine (services/compute/executionPolicy). Pyodide is runBrowserCompile;
  // a browser build that fails falls back to the worker when the policy lists it
  // next. The detail LOD runs the server's detailing stack (except for an engine a
  // baked plugin wheel registers, with no detailing engine selected: see
  // browserEngineRoute), and an engine that cannot run in a browser ("server-only")
  // has no browser path either: those go to the worker unjudged, for everyone.
  //
  // A LOCAL deployment's default order puts "worker" first (execution_policy.py's
  // LOCAL_FIRST_OPERATIONS) because reaching it costs nothing -- no queue, no network
  // hop, this same process's own Python. But that worker is ALSO only this process's
  // own Python: unlike a real capability worker, it cannot run an engine's package it
  // never imported, even when a baked Pyodide wheel lets the BROWSER run that same
  // engine. So in local mode only, "worker" is skipped for an engine this process has
  // not registered itself (localWorkerSupportsEngine), falling through to the next
  // engine in the order instead -- and if the worker is tried anyway and the job still
  // fails, compile()/compilePreview() retry it on Pyodide once (see `pyodideFallback`
  // below and their own comments). Neither applies to a cloud deployment: its default
  // order never puts the worker first for this operation, and an admin who overrides
  // that deliberately is not second-guessed -- a real worker pool may well run an
  // engine this check would call unsupported.
  //
  // Returns "done" (built in the browser), the server build to start (`runOnWorker`:
  // an explicit worker choice; `pyodideFallback`: Pyodide is also in the order, so a
  // worker failure is worth retrying there), or null (nothing the policy allows could
  // build it; the error is shown).
  const routeBuild = async (
    lod: "sim" | "detail",
    label: string,
  ): Promise<"done" | { runOnWorker: boolean; pyodideFallback: boolean } | null> => {
    if (lod === "detail") {
      const route = browserEngineRoute({
        slug: get().selectedEngine,
        engines: get().engines,
        manifest: await loadPluginWheelsManifest(),
        lod,
        detailing: get().selectedDetailing,
      });
      if (route.kind === "server-only") return { runOnWorker: false, pyodideFallback: false };
    }
    await refreshAccessIfStale();
    const plan = planExecution("procedural_compile", get().selectedEngine || "*", (e) => e === "pyodide");
    const localJobs = runtime.localJobs();
    const pyodideFallback = plan.engines.includes("pyodide");
    let attempted = false;
    for (const engine of plan.engines) {
      if (engine === "worker") {
        if (localJobs && !localWorkerSupportsEngine(get().selectedEngine, get().engines)) {
          continue; // this process never registered the engine itself: try the next one (Pyodide)
        }
        attempted = true;
        console.info(`[execution] procedural compile (${label}): running on ${engineLabel("worker", { localJobs })}`);
        return { runOnWorker: plan.browserPath, pyodideFallback };
      }
      if (engine !== "pyodide") continue;
      attempted = true;
      const outcome = await runBrowserCompile(label, lod);
      if (outcome === "done") {
        console.info(`[execution] procedural compile (${label}): ran on ${engineLabel("pyodide", { localJobs })}`);
        return "done";
      }
      if (outcome === "cancelled") return null; // killed by the user: never the next engine
      if (outcome === "server-only") return { runOnWorker: false, pyodideFallback: false };
      // "error": the next engine in the order, if any (the failure toast stays).
    }
    // Either the policy named no engine at all, or (local mode only) every "worker" entry was
    // skipped as unsupported and nothing else in the order was runnable either -- same answer
    // either way: nothing this deployment allows could build it.
    if (plan.engines.length === 0 || !attempted) {
      const error = new NoAllowedEngineError(plan).message;
      set({ compileJob: { jobId: null, derivedKey: "", status: "error", error } });
      setProceduralToast(label, { status: "error", error, stage: "no execution engine allowed" });
    }
    return null;
  };

  // After a LOCAL worker build fails (routeBuild chose the worker because it is this
  // process's own Python and `localWorkerSupportsEngine` said yes -- supported in
  // principle, but the actual compile still failed, e.g. the package imports but the
  // engine's own run blows up): retry once on Pyodide before leaving the worker's
  // error on screen. Never fires for a cloud deployment (gated on `runtime.localJobs()`)
  // and never when there is no Pyodide leg to retry with (`pyodideFallback`).
  const retryOnPyodideAfterLocalWorkerFailure = async (
    lod: "sim" | "detail",
    label: string,
    route: { runOnWorker: boolean; pyodideFallback: boolean },
  ): Promise<void> => {
    if (!route.runOnWorker || !route.pyodideFallback || !runtime.localJobs()) return;
    const failed = get().compileJob;
    if (!failed || failed.status !== "error") return;
    console.info(
      `[execution] procedural compile (${label}): ${engineLabel("worker", { localJobs: true })} failed (${failed.error ?? "error"}); trying ${engineLabel("pyodide", { localJobs: true })}`,
    );
    const outcome = await runBrowserCompile(label, lod);
    // "error": runBrowserCompile already left its OWN (fresher, Pyodide-side) failure in
    // `compileJob` and its toast row -- a better answer than the worker's than silently
    // reverting to it. "server-only": the rare case where Pyodide, on a second look, finds
    // no route at all; its own cleanup (`toServer`) clears `compileJob` to null without
    // writing an error, which would make the whole build look like it never ran rather than
    // like it failed -- put the worker's own failure back instead.
    if (outcome === "server-only") set({ compileJob: failed });
    // "done": runBrowserCompile already set the success state. "cancelled": the user's own
    // Kill of the retry is final, as it is everywhere else.
  };

  return {
    autoCompile: true,
    compileJob: null,
    compileLog: null,
    compileLogRunId: null,
    compileLogIsCurrentRun: false,
    resultSourceName: null,
    detailSourceName: null,
    resultKey: null,
    detailKey: null,
    buildSim: true,
    buildDetail: false,
    setAutoCompile: (autoCompile) => set({ autoCompile }),

    compile: async (force = false, lod = "sim") => {
      // A COMMITTED build: persists the revision (if dirty) then builds the
      // revision-keyed GLB. This is what commit()'s auto-compile and the detail
      // view use; interactive previewing is compilePreview() (no commit).
      const s = get();
      if (!s.active) return;
      // A sequence's replayed model has no stored revision to build (state/animation/sequenceModel.ts).
      if (isSequenceModel(s.active)) {
        set({ conflict: SEQUENCE_REPLAY_REFUSAL });
        return;
      }
      if (s.dirty) {
        const ok = await get().commit();
        // commit() auto-compiles on success when enabled; avoid double-run.
        // A forced recompile still proceeds — the auto-compile after commit is a
        // normal (cache-honouring) run, so we fall through to re-run with force.
        // The auto-compile only covers the SIMULATION lod, so a detail request
        // must still proceed after a commit to build its own artifact.
        if (ok && get().autoCompile && !force && lod === "sim") return;
        if (!ok) return;
      }
      const active = get().active;
      if (!active) return;
      // A build for this exact model/lod is already running: join it rather than starting a
      // second one underneath it (see `inFlightCompiles`' own comment). Checked and reserved in
      // the SAME synchronous tick (no `await` between the check and the `.set` below), so a
      // second `compile()` call arriving anywhere from here on — however soon — sees the
      // reservation already in place, closing the exact race `commit()`'s own fire-and-forget
      // auto-compile (documentSlice.ts) opened against a call landing right behind it.
      const key = `${active.modelId}:${lod}`;
      const existing = inFlightCompiles.get(key);
      if (existing) return existing;
      const label = lod === "detail" ? `${active.name} (detail)` : active.name;
      const run = (async () => {
        const route = await routeBuild(lod, browserLabel(active.name, lod));
        if (route === "done" || route === null) return;
        await startCompileJob(label, lod, () =>
          capabilities.procedural.compileModel(currentScopePart(), active.modelId, {
            force,
            lod,
            engine: get().selectedEngine,
            detailing: get().selectedDetailing,
            detailingOptions: get().detailingOptionsPayload(),
            runOnWorker: route.runOnWorker,
          }),
        );
        await retryOnPyodideAfterLocalWorkerFailure(lod, browserLabel(active.name, lod), route);
      })();
      inFlightCompiles.set(key, run);
      try {
        await run;
      } finally {
        if (inFlightCompiles.get(key) === run) inFlightCompiles.delete(key);
      }
    },

    compilePreview: async (force = false, lod = "sim") => {
      // Build the CURRENT (uncommitted) document as an ephemeral preview — no
      // commit, no revision bump. The server keys the GLB on the doc's content
      // hash, so re-previewing an unchanged doc is free; committing later
      // promotes this exact blob to the revision. This is the interactive
      // visualise-then-commit loop (and the ⇧↵ shortcut / side-by-side driver).
      const active = get().active;
      if (!active) return;
      const route = await routeBuild(lod, browserLabel(active.name, lod));
      if (route === "done" || route === null) return;
      const doc = get().toDoc();
      const label = `${active.name} (preview)`;
      await startCompileJob(label, lod, () =>
        capabilities.procedural.previewModel(
          currentScopePart(),
          active.modelId,
          doc,
          {
            engine: get().selectedEngine,
            lod,
            force,
            detailing: get().selectedDetailing,
            detailingOptions: get().detailingOptionsPayload(),
            runOnWorker: route.runOnWorker,
          },
        ),
      );
      await retryOnPyodideAfterLocalWorkerFailure(lod, browserLabel(active.name, lod), route);
    },

    compilePreviewSelected: async (force = false) => {
      // Build whichever LOD(s) the user selected (defaulting to simulation if
      // somehow neither is on). Sequential so the two jobs don't contend; each
      // shows in its own view (autoShow renders only the active view's LOD).
      const { buildSim, buildDetail } = get();
      const sim = buildSim || !buildDetail;
      if (sim) await get().compilePreview(force, "sim");
      if (buildDetail) await get().compilePreview(force, "detail");
    },

    setBuildSim: (on) => set({ buildSim: on }),
    setBuildDetail: (on) => set({ buildDetail: on }),

    viewResult: async (derivedKey: string, lod = "sim", explicitSourceName?: string, scope?: string) => {
      const active = get().active;
      const base = active ? active.name : derivedKey;
      // Simulation and detail are distinct scene sources so they never collide.
      const sourceName =
        explicitSourceName ??
        (lod === "detail" ? `procedural-detail:${base}` : `procedural:${base}`);
      const { load_glb_by_url_rest } = await import(
        "@/utils/scene/handlers/view_file_object_from_server"
      );
      // autoFit=false: a compile/recompile must never move the camera. translate=true: reuse
      // the scene's current translation instead of recentring on this result's own box, so the
      // cells don't shift under that still camera (a fresh scene with no translation yet still
      // recentres as before — loadModel/placeModel fall back to that when there is none to reuse).
      // placement: a result this slice names itself (the compile path) only ever replaces its
      // own prior result, leaving another model, a streamed result and the other LOD's result
      // loaded; a caller-named result (the storage panel opening a result as "the" model) keeps
      // the plain "replace" it had.
      await load_glb_by_url_rest(
        scope ?? currentScopePart(),
        derivedKey,
        sourceName,
        false,
        true,
        explicitSourceName ? "replace" : "replaceSource",
      );
      // Server-stored, whichever job wrote it: a worker compile's own `derivedKey`, or (no
      // compile at all this session) a Storage row / an Excel-run startup model handing this
      // key straight to `viewResult` -- the one caller today is `useProceduralModels.ts`'s
      // `latestGlbKey`. Either way `currentCompiledResult` reads this, not `compileJob`, so it
      // answers "what did Output just load" even when nothing compiled in this viewer at all.
      set(
        lod === "detail"
          ? { detailSourceName: sourceName, detailKey: derivedKey }
          : { resultSourceName: sourceName, resultKey: derivedKey },
      );
      // A (re)loaded result arrives fully shown and in its own colours: put the
      // Groups section's hidden groups and colour-by-group back on it.
      void import("@/utils/cellbuilder/groupView").then(({ reapplyGroupViewToResult }) =>
        reapplyGroupViewToResult(),
      );
      // And the View toolbar's current Default/Transparent pick -- a freshly loaded mesh
      // starts with nothing of its own even while Transparent view is already on.
      void import("@/utils/scene/topologyTransparentView").then(({ reapplyTopologyTransparentView }) =>
        reapplyTopologyTransparentView(),
      );
      // Side-by-side: nudge the freshly-loaded result beside the topology. The
      // loader replaces the group (position resets to the model translation), so
      // re-apply on every load.
      if (get().sideBySide) {
        const topoMaxX = modelMaxX(placedCells(get().cells, get().groups, get().loftMembers));
        void import("@/utils/scene/handlers/side_by_side").then(
          ({ applySideBySideOffset }) =>
            applySideBySideOffset(sourceName, true, topoMaxX),
        );
      }
    },

    compileInBrowser: async () => {
      const active = get().active;
      if (!active) return;
      const label = `${active.name} (browser)`;
      if ((await runBrowserCompile(label)) === "server-only") {
        setProceduralToast(label, {
          status: "error",
          error: "this engine runs server-side only — it needs the server worker pool",
          stage: "browser compile failed",
        });
      }
    },

    hideResult: () => {
      const sourceName = get().resultSourceName;
      if (!sourceName) return;
      void import("@/utils/scene/handlers/unload_any_source").then(({ unload_any_source }) => unload_any_source(sourceName));
      set({ resultSourceName: null, resultKey: null });
    },

    hideDetail: () => {
      const sourceName = get().detailSourceName;
      if (!sourceName) return;
      void import("@/utils/scene/handlers/unload_any_source").then(({ unload_any_source }) => unload_any_source(sourceName));
      set({ detailSourceName: null, detailKey: null });
    },
  };
};
