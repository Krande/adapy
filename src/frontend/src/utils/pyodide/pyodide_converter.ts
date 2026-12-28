// Lazy launcher + RPC wrapper for the Pyodide conversion worker.
//
// The worker is heavy (~10MB Pyodide runtime + ~30MB IFC wheel), so we
// spawn it on first use only — never on page load. Subsequent calls
// reuse the warm worker. Each request gets a unique reqId so
// concurrent calls don't cross-talk.

import {runtime} from "@/runtime/config";
import {
    bakedPyodidePackages,
    bakedRuntimeWheels,
    checkStagedPyodide,
    loadPluginWheelsManifest,
    patchPyodideLock,
    planPluginInstall,
    planPluginsInstall,
    pluginsForCapability,
    PLUGIN_WHEELS_DIR,
    PYODIDE_VERSION,
    resolvePyodideSource,
    type BootRuntimeWheel,
    type PluginInstallPlan,
    type PyodideLock,
} from "./pluginWheels";
import {startJobWatchdog, type JobPhase, type JobWatchdog, type JobWatchdogOptions} from "./jobWatchdog";
import {JobCancelledError} from "@/services/compute/browserJobs";

import {assetBuildPoolSize} from "./assetBuildPool";

// A LANE is one Pyodide worker and everything kept about it: the worker, its interrupt buffer,
// the heap it last reported, the plugins it was asked to prewarm, and its job slot. Every job
// runs on ONE lane, one job at a time per lane (acquireJobSlot). The MAIN lane is the worker
// every conversion, bake, compile and plugin job has always used; asset builds (the Sources
// tab's loads) may also run on extra lanes of their own -- see runAssetBuildViaPyodide.
class PyodideLane {
    workerPromise: Promise<Worker> | null = null;
    // The live worker's Pyodide interrupt buffer (`pyodide.setInterruptBuffer`), when the page is
    // cross-origin isolated and can share memory with it: writing 2 (SIGINT) raises
    // KeyboardInterrupt in Python between two bytecodes, so a Kill stops a job without losing the
    // warm worker.
    interruptView: Int32Array | null = null;
    // Peak wasm linear-memory the live worker last reported. Pyodide never frees heap back to the
    // OS, so once a worker has grown near the wasm32 ceiling it is recycled (terminate + respawn)
    // before the NEXT job rather than risk an OOM abort mid-conversion.
    lastHeapBytes = 0;
    // Plugins whose install the live worker was already asked to prewarm.
    prewarmedPlugins = new Set<string>();
    slotBusy = false;
    readonly slotWaiters: Array<() => void> = [];
    // The signal of the job in its turn on this lane (inJobSlot).
    currentSignal: AbortSignal | undefined;
    // An extra build lane's retirement, armed while it sits idle (retireWhenIdle).
    idleTimer: ReturnType<typeof setTimeout> | null = null;

    constructor(readonly name: string) {}

    /** Jobs running or waiting their turn on this lane. */
    get load(): number {
        return (this.slotBusy ? 1 : 0) + this.slotWaiters.length;
    }
}

const MAIN = new PyodideLane("main");

// KILL (services/compute/browserJobs.ts). A job given an AbortSignal stops when it aborts:
//   1. Python is interrupted (the interrupt buffer, where there is one) and the worker is told
//      `{type: "cancel", reqId}` (a job still at an await -- an install, a fetch -- stops there);
//   2. a job that has not stopped after the grace below is stopped HARD: the worker is terminated
//      (the "subprocess", never the page), as a hung or out-of-memory one is, and the next job
//      gets a fresh worker whose stacks install again on first use.
// Either way the job's promise rejects with JobCancelledError and whatever it answers late is
// dropped. ONE JOB AT A TIME runs on a lane's worker (acquireJobSlot): a job waits its turn before
// anything is posted, so a hard kill takes down only the job that was killed, and the jobs
// queued behind it run on the fresh worker.
const CANCEL_GRACE_INTERRUPT_MS = 3000;
const CANCEL_GRACE_NO_INTERRUPT_MS = 750;

/** Wait for this job's turn on the lane's worker (FIFO). Resolves with the release, called once
 *  the job is over; rejects with JobCancelledError when `signal` aborts while the job still waits
 *  (it then never reaches the worker). */
async function acquireJobSlot(lane: PyodideLane, signal?: AbortSignal): Promise<() => void> {
    if (signal?.aborted) throw new JobCancelledError();
    if (lane.slotBusy) {
        await new Promise<void>((resolve, reject) => {
            const onAbort = () => {
                const i = lane.slotWaiters.indexOf(go);
                if (i >= 0) lane.slotWaiters.splice(i, 1);
                reject(new JobCancelledError());
            };
            const go = () => {
                signal?.removeEventListener("abort", onAbort);
                resolve();
            };
            lane.slotWaiters.push(go);
            signal?.addEventListener("abort", onAbort, {once: true});
        });
    } else {
        lane.slotBusy = true;
    }
    let released = false;
    return () => {
        if (released) return;
        released = true;
        const next = lane.slotWaiters.shift();
        if (next) next();
        else lane.slotBusy = false;
    };
}

/** Run `body` in this job's turn on the lane's worker (see acquireJobSlot). */
async function inJobSlot<T>(lane: PyodideLane, signal: AbortSignal | undefined, body: () => Promise<T>): Promise<T> {
    const release = await acquireJobSlot(lane, signal);
    try {
        if (signal?.aborted) throw new JobCancelledError();
        clearInterrupt(lane);
        // One job at a time per lane, so the job in its turn is THE job: its await loop reads its
        // signal here.
        lane.currentSignal = signal;
        return await body();
    } finally {
        lane.currentSignal = undefined;
        release();
    }
}

function clearInterrupt(lane: PyodideLane): void {
    if (lane.interruptView) Atomics.store(lane.interruptView, 0, 0);
}

/** Ask Python to stop (SIGINT through the interrupt buffer). False when there is no buffer. */
function requestInterrupt(lane: PyodideLane): boolean {
    if (!lane.interruptView) return false;
    Atomics.store(lane.interruptView, 0, 2);
    return true;
}

/** Recycle the lane's worker before the next job when its heap has grown past `limit`. */
function recycleIfLarge(lane: PyodideLane, limit: number = RECYCLE_HEAP_BYTES): void {
    if (lane.workerPromise && lane.lastHeapBytes > limit) killWorker(lane);
}

/** An interrupt buffer to share with a new worker, when the page may share memory with it. */
function newInterruptBuffer(): SharedArrayBuffer | null {
    const g = globalThis as {crossOriginIsolated?: boolean; SharedArrayBuffer?: typeof SharedArrayBuffer};
    if (!g.crossOriginIsolated || typeof g.SharedArrayBuffer !== "function") return null;
    try {
        return new SharedArrayBuffer(4);
    } catch {
        return null;
    }
}

/** Wire one job's AbortSignal to the worker: on abort, interrupt and tell it, then call
 *  `stopHard` if the job has not settled within the grace. `cancelling()` says whether the job is
 *  being killed (its late answer is then dropped). `dispose()` once the job has settled. */
function watchCancel(
    lane: PyodideLane,
    worker: Worker,
    reqId: number,
    signal: AbortSignal | undefined,
    stopHard: () => void,
): {cancelling(): boolean; dispose(): void} {
    let cancelling = false;
    let timer: ReturnType<typeof setTimeout> | null = null;
    const onAbort = () => {
        if (cancelling) return;
        cancelling = true;
        const interrupted = requestInterrupt(lane);
        try {
            worker.postMessage({type: "cancel", reqId});
        } catch {
            /* a dead worker hears nothing; the hard stop below ends the job */
        }
        timer = setTimeout(stopHard, interrupted ? CANCEL_GRACE_INTERRUPT_MS : CANCEL_GRACE_NO_INTERRUPT_MS);
    };
    if (signal?.aborted) onAbort();
    else signal?.addEventListener("abort", onAbort, {once: true});
    return {
        cancelling: () => cancelling,
        dispose() {
            signal?.removeEventListener("abort", onAbort);
            if (timer !== null) clearTimeout(timer);
            if (cancelling) clearInterrupt(lane);
        },
    };
}

/** Test hooks: the Worker the converter spawns, and its state. */
type WorkerFactory = () => Worker;
let workerFactory: WorkerFactory | null = null;
export const __pyodideTesting = {
    setWorkerFactory(f: WorkerFactory | null): void {
        workerFactory = f;
    },
    reset(): void {
        for (const lane of [MAIN, ...buildLanes]) {
            if (lane.idleTimer !== null) clearTimeout(lane.idleTimer);
            lane.idleTimer = null;
            killWorker(lane);
            lane.slotBusy = false;
            lane.slotWaiters.length = 0;
        }
        buildLanes.length = 0;
        buildPoolSizeOverride = null;
        buildLaneIdleMsOverride = null;
    },
    setBuildPoolSize(n: number | null): void {
        buildPoolSizeOverride = n;
    },
    setBuildLaneIdleMs(ms: number | null): void {
        buildLaneIdleMsOverride = ms;
    },
    get interruptView(): Int32Array | null {
        return MAIN.interruptView;
    },
    /** Workers the asset-build pool has (the main lane included). */
    get buildLaneCount(): number {
        return 1 + buildLanes.length;
    },
};
// Who hears the boot's log lines (loading Pyodide, numpy, ...): every caller waiting on the
// worker while it boots, not just the one that spawned it -- a conversion that finds a
// prewarm's boot under way still shows the boot's stages instead of a frozen bar.
const bootLogListeners = new Set<(msg: string) => void>();
let nextReqId = 1;

// A job that says nothing for JOB_INACTIVITY_MS (or runs past JOB_MAX_MS however much
// it reports) is treated as hung, or thrashing against the memory limit, and its worker
// is killed. See jobWatchdog.ts for why it is inactivity and not a wall clock.
// Recycle the worker once its heap crosses this (~1.4 GB) — comfortably under
// the ~2 GB emscripten/wasm32 ceiling, leaving room for one more conversion's
// working set before a fresh worker is spawned.
const RECYCLE_HEAP_BYTES = 1_400_000_000;

export interface LocalArtefactOutput {
    key: string;
    bytes: Uint8Array;
    contentType: string;
    contentEncoding?: string | null;
}

export interface PluginJobResult {
    summary: Record<string, unknown>;
    localArtefacts: LocalArtefactOutput[];
    heap?: number;
}

type WorkerMessage =
    | {type: "log"; message: string}
    | {type: "ready"}
    /** The long step the worker is in now (pyodide_worker.js inPhase), and its heartbeat. */
    | {type: "phase"; phase: JobPhase | null}
    | {type: "heartbeat"; phase: JobPhase; elapsedMs: number}
    | {type: "progress"; reqId: number; message: string; fraction: number}
    /** A FEA bake uploaded a manifest (preliminary or final): its bytes. */
    | {type: "fea-manifest"; reqId: number; bytes: Uint8Array}
    | {type: "result"; reqId: number; bytes: Uint8Array; heap?: number; warnings?: string[]}
    | {
          type: "plugin-result";
          reqId: number;
          summary: Record<string, unknown>;
          localArtefacts: LocalArtefactOutput[];
          heap?: number;
      }
    | {
          type: "core-result";
          reqId: number;
          status: string;
          outputs: Array<{name: string; bytes: Uint8Array}>;
          heap?: number;
      }
    | {type: "error"; reqId?: number; message: string};

// The long step each worker is in now (pyodide_worker.js inPhase), heard whether or not a job
// is watching: a job posted while the worker is inside a step the prewarm began is watched with
// that step's window from the start (jobWatchdog.ts initialPhase).
const workerPhases = new WeakMap<Worker, JobPhase | null>();

function trackWorkerPhase(worker: Worker): void {
    worker.addEventListener("message", (e: MessageEvent<WorkerMessage>) => {
        const data = e.data;
        if (data && data.type === "phase") workerPhases.set(worker, data.phase ?? null);
        else if (data && data.type === "heartbeat") workerPhases.set(worker, data.phase);
    });
}

/** The job watchdog for a job on `worker`, starting from the phase the worker is in. */
function watchJob(worker: Worker, onExpire: (message: string) => void, opts: JobWatchdogOptions): JobWatchdog {
    return startJobWatchdog(onExpire, {...opts, initialPhase: workerPhases.get(worker) ?? null});
}

/** Terminate the live worker (the "subprocess") and reset state so the next
 * call spawns a fresh one. Never touches the page/main thread. */
function killWorker(lane: PyodideLane): void {
    const p = lane.workerPromise;
    lane.workerPromise = null;
    lane.interruptView = null;
    lane.lastHeapBytes = 0;
    lane.prewarmedPlugins = new Set();
    if (p) p.then((w) => w.terminate()).catch(() => {});
}

/** What the worker boots with: where Pyodide loads from and, when the build baked
 * Pyodide packages next to the plugin wheels, a lock file pointing at them. */
export interface PyodideBootConfig {
    version: string;
    indexURL: string;
    lockFileContents?: unknown;
    /** Baked wheels for the worker's pure-Python stacks (trimesh, pyquaternion), by name. */
    runtimeWheels?: Record<string, BootRuntimeWheel>;
}

// The page's URL, to resolve origin-relative Pyodide and wheel URLs against.
function pageUrl(): string {
    return (globalThis as {location?: {href?: string}}).location?.href ?? "http://localhost/";
}

async function resolveBootConfig(onLog?: (msg: string) => void): Promise<PyodideBootConfig> {
    const here = pageUrl();
    const manifest = await loadPluginWheelsManifest();
    const readLock = async (indexURL: string): Promise<PyodideLock> => {
        const resp = await fetch(`${indexURL}pyodide-lock.json`);
        if (!resp.ok) throw new Error(`${resp.status} ${resp.statusText}`);
        return (await resp.json()) as PyodideLock;
    };
    const {source, lock} = await checkStagedPyodide(
        resolvePyodideSource(runtime.pyodideIndexUrl(), manifest, here, (m) => onLog?.(m)),
        readLock,
        (m) => onLog?.(m),
    );
    const config: PyodideBootConfig = {version: PYODIDE_VERSION, indexURL: source.indexURL};
    const runtimeWheels = bakedRuntimeWheels(manifest);
    if (Object.keys(runtimeWheels).length > 0) config.runtimeWheels = runtimeWheels;
    const baked = bakedPyodidePackages(manifest);
    if (baked.length === 0) return config;
    try {
        const patch = patchPyodideLock(lock ?? (await readLock(source.indexURL)), baked, new URL(PLUGIN_WHEELS_DIR, here).href);
        for (const s of patch.skipped) onLog?.(`baked ${s.name} not used: ${s.reason}`);
        if (patch.redirected.length > 0) config.lockFileContents = patch.lock;
    } catch (err) {
        // The packages then load from the index by name, as without baking.
        onLog?.(`Pyodide lock file not read (${err instanceof Error ? err.message : String(err)}); baked packages unused`);
    }
    return config;
}

function spawnWorker(lane: PyodideLane): Promise<Worker> {
    const onLog = (msg: string) => {
        for (const listener of bootLogListeners) {
            try {
                listener(msg);
            } catch {
                /* a listener's failure is its own */
            }
        }
    };
    return new Promise((resolve, reject) => {
        // new URL(..., import.meta.url) lets Vite bundle the worker
        // file as an asset and rewrite the URL at build time.
        const worker = workerFactory
            ? workerFactory()
            : new Worker(
                  new URL("./pyodide_worker.js", import.meta.url),
              );
        trackWorkerPhase(worker);
        const interruptBuffer = newInterruptBuffer();
        lane.interruptView = interruptBuffer ? new Int32Array(interruptBuffer) : null;
        const onMessage = (e: MessageEvent<WorkerMessage>) => {
            const data = e.data;
            if (data.type === "log") {
                onLog(data.message);
            } else if (data.type === "ready") {
                worker.removeEventListener("message", onMessage);
                resolve(worker);
            } else if (data.type === "error" && data.reqId === undefined) {
                // Pre-ready bootstrap error — the worker won't recover.
                worker.removeEventListener("message", onMessage);
                worker.terminate();
                lane.workerPromise = null;
                reject(new Error(data.message));
            }
        };
        worker.addEventListener("message", onMessage);
        worker.addEventListener("error", (e) => {
            lane.workerPromise = null;
            reject(new Error(e.message || "worker spawn error"));
        });
        // Boot is implicit on the first message, which must carry the boot config
        // (the worker cannot load Pyodide before it knows where from). Every
        // other message waits for "ready", so this one is always first.
        resolveBootConfig(onLog)
            .catch((): PyodideBootConfig => {
                const source = resolvePyodideSource(runtime.pyodideIndexUrl(), {plugins: {}}, pageUrl());
                return {version: PYODIDE_VERSION, indexURL: source.indexURL};
            })
            .then((pyodide) => worker.postMessage({type: "boot", pyodide, interruptBuffer}));
    });
}

/** The install plans for one plugin, or none when the manifest does not list it. */
async function pluginPlans(pluginId: string): Promise<PluginInstallPlan[] | null> {
    const manifest = await loadPluginWheelsManifest();
    if (!manifest.plugins[pluginId]) return null;
    return planPluginInstall(manifest, pluginId);
}

export function isPyodideWorkerReady(): boolean {
    return MAIN.workerPromise !== null;
}

export async function ensurePyodideWorker(onLog?: (msg: string) => void): Promise<Worker> {
    return ensureLaneWorker(MAIN, onLog);
}

async function ensureLaneWorker(lane: PyodideLane, onLog?: (msg: string) => void): Promise<Worker> {
    if (onLog) bootLogListeners.add(onLog);
    if (!lane.workerPromise) {
        lane.workerPromise = spawnWorker(lane);
    }
    try {
        return await lane.workerPromise;
    } finally {
        if (onLog) bootLogListeners.delete(onLog);
    }
}

/** Boot the worker and pre-load the CAD stack in the background. Call when the
 * WASM engine is enabled so the first conversion doesn't pay the cold
 * pyodide-boot + kernel-load cost when the user opens a file. Fire-and-forget.
 *
 * `plugins`: manifest plugin ids to install too, after the core stack, one at a
 * time (their dependency files included). Each id is sent once per worker; a job
 * for a plugin still installing waits for that same install.
 *
 * `stacks`: the core stacks to ready first (pluginPrewarm.ts selectPrewarmStacks: those this
 * user's execution policy runs in the browser first). A call without them readies none, so a
 * plugins prewarm installs only what its plugins need. */
export function prewarmPyodide(
    onLog?: (msg: string) => void,
    opts?: {plugins?: readonly string[]; stacks?: readonly string[]},
): void {
    void (async () => {
        let ids: string[] = [];
        let plans: PluginInstallPlan[] = [];
        const stacks = [...(opts?.stacks ?? [])];
        if (opts?.plugins) {
            // A plugins-only call with nothing new to install does not boot the worker.
            const manifest = await loadPluginWheelsManifest();
            ids = opts.plugins.filter((id) => !MAIN.prewarmedPlugins.has(id) && id in manifest.plugins);
            plans = planPluginsInstall(manifest, ids);
        }
        if (ids.length === 0 && stacks.length === 0) return;
        const w = await ensurePyodideWorker(onLog);
        for (const id of ids) MAIN.prewarmedPlugins.add(id);
        w.postMessage({type: "prewarm", plugins: plans, stacks});
    })().catch((err) => {
        onLog?.(`prewarm not started: ${err instanceof Error ? err.message : String(err)}`);
        /* best-effort warm-up; a real conversion will surface any error */
    });
}

export type PyodideSourceFormat = "ifc" | "step" | "mesh" | "sat" | "fea" | "fea_glb" | "fem" | "genie";

/** Run a single conversion via the Pyodide worker. Format selects which
 * pyodide stack handles the bytes — ifc → ifcopenshell+trimesh; step →
 * adacpp.cad (OCCT-cross-compiled wasm); mesh → trimesh (the ``ext``
 * tells trimesh which loader to use: obj/stl/ply/gltf/dae/off); sat →
 * adapy ACIS parser + adacpp backend (returns GLB); fea → adapy FEA bake
 * (returns a zip of the streaming-viewer artefact tree, ``ext`` =
 * rmed/med/sif/sin); fea_glb → SIF/SIN result → single tessellated GLB
 * (FEAResult.to_gltf, the registry's lone target for those sources). */
// Jobs in flight on the worker, and who wants to hear when that changes: the FEA background
// bake (services/fea/feaBackgroundBake.ts) does not start its next case while another job runs.
let activeJobs = 0;
const jobListeners = new Set<() => void>();

function jobsChanged(delta: number): void {
    activeJobs = Math.max(0, activeJobs + delta);
    for (const l of [...jobListeners]) {
        try {
            l();
        } catch {
            /* a listener's failure is its own */
        }
    }
}

function trackJob<T>(p: Promise<T>): Promise<T> {
    jobsChanged(1);
    return p.finally(() => jobsChanged(-1));
}

/** Jobs in flight on the Pyodide worker. */
export function pyodideActiveJobs(): number {
    return activeJobs;
}

/** Be told when the number of jobs in flight changes. */
export function onPyodideJobsChange(listener: () => void): () => void {
    jobListeners.add(listener);
    return () => {
        jobListeners.delete(listener);
    };
}

// Shared result/error/timeout plumbing for one worker job. Attaches its
// listeners synchronously (so they're live before the caller posts), and
// resolves with the result bytes / rejects on handled error, crash, or
// inactivity (jobWatchdog.ts: every message from the worker restarts the timer).
// Caller posts the request message after calling this. ``onManifest``: each FEA
// manifest the job uploads (a bake's preliminary ones, then the final one).
function awaitWorkerResult(
    lane: PyodideLane,
    worker: Worker,
    reqId: number,
    onLog?: (msg: string) => void,
    onProgress?: (stage: string, fraction: number) => void,
    onManifest?: (bytes: Uint8Array) => void,
    onWarnings?: (lines: string[]) => void,
): Promise<Uint8Array> {
    const signal = lane.currentSignal;
    return trackJob(new Promise<Uint8Array>((resolve, reject) => {
        let settled = false;
        const cleanup = () => {
            worker.removeEventListener("message", onMessage);
            worker.removeEventListener("error", onError);
            watchdog.clear();
            cancel.dispose();
        };
        // kill=true tears down the worker (used when it's crashed/hung/OOM);
        // a handled conversion error keeps the warm worker for the next job.
        // A job being killed ends cancelled, whatever it answers (a late result is dropped).
        const fail = (message: string, kill: boolean) => {
            if (settled) return;
            settled = true;
            const cancelled = cancel.cancelling();
            cleanup();
            if (kill) killWorker(lane);
            reject(cancelled ? new JobCancelledError() : new Error(message));
        };
        const cancel = watchCancel(lane, worker, reqId, signal, () => fail("cancelled", true));
        const onMessage = (e: MessageEvent<WorkerMessage>) => {
            const data = e.data;
            // Anything the worker says while this job waits shows it is alive (a heartbeat:
            // within its phase's budget, see jobWatchdog.ts).
            watchdog.hear(data);
            if (data.type === "log") {
                onLog?.(data.message);
                return;
            }
            if (data.type === "progress") {
                if (data.reqId === reqId && !settled) onProgress?.(data.message, data.fraction);
                return;
            }
            if (data.type === "fea-manifest") {
                if (data.reqId === reqId && !settled) {
                    try {
                        onManifest?.(data.bytes);
                    } catch (err) {
                        console.warn("[pyodide] manifest listener failed", err);
                    }
                }
                return;
            }
            if ((data.type === "result" || data.type === "error") && data.reqId !== reqId) {
                return;
            }
            if (settled) return;
            if (data.type === "result" && cancel.cancelling()) {
                fail("cancelled", false); // finished just as it was killed: the result is dropped
            } else if (data.type === "result") {
                settled = true;
                cleanup();
                if (typeof data.heap === "number") lane.lastHeapBytes = data.heap;
                if (data.warnings?.length) onWarnings?.(data.warnings);
                resolve(data.bytes);
            } else if (data.type === "error") {
                // Handled Python-side failure (incl. MemoryError) — worker is
                // still healthy, keep it warm.
                fail(data.message, false);
            }
        };
        // The worker thread itself died — a fatal wasm abort/OOM. Kill + respawn;
        // the page is unaffected (this is the "kill the subprocess, not the
        // page" guarantee).
        const onError = () => fail("wasm worker crashed (likely out-of-memory); it was restarted", true);
        // Hung or thrashing against the memory limit: terminate the worker so it
        // can't wedge the engine; the next conversion gets a fresh one.
        const watchdog = watchJob(worker, (message) => fail(message, true), {label: "conversion"});
        worker.addEventListener("message", onMessage);
        worker.addEventListener("error", onError);
    }));
}

export async function convertViaPyodide(
    format: PyodideSourceFormat,
    bytes: ArrayBuffer,
    /** ``srcKey``: the source's storage key; an FEA bake records it as its manifest's ``src``.
     * ``onProgress``: adapy's ``(stage, fraction)`` reports as the conversion runs. */
    opts?: {
        onLog?: (msg: string) => void;
        onProgress?: (stage: string, fraction: number) => void;
        ext?: string;
        target?: string;
        srcKey?: string;
        /** Told what the result lacks of its source, a line each, just before it resolves. */
        onWarnings?: (lines: string[]) => void;
    } & Cancellable,
): Promise<Uint8Array> {
    return inJobSlot(MAIN, opts?.signal, async () => {
    // Proactively recycle a worker whose heap has grown near the ceiling, so
    // this job starts with reclaimed memory instead of risking an OOM abort.
    recycleIfLarge(MAIN);
    const worker = await ensurePyodideWorker(opts?.onLog);
    const reqId = nextReqId++;
    const result = awaitWorkerResult(MAIN, worker, reqId, opts?.onLog, opts?.onProgress, undefined, opts?.onWarnings);
    worker.postMessage(
        {type: "convert", reqId, format, ext: opts?.ext, target: opts?.target ?? "glb", srcKey: opts?.srcKey, bytes},
        [bytes],
    );
    return result;
    });
}

/** What every job takes: Kill (services/compute/browserJobs.ts) aborts it. */
export interface Cancellable {
    signal?: AbortSignal;
}

/** Compile a procedural cell-model document to GLB bytes entirely in-browser via
 * the built-in adapy engine (ada.topo_model.wasm_compile.compile_doc). `doc` is
 * the cellbuilder commit document; it is JSON-stringified and handed to the
 * warm Pyodide worker. No server round-trip. */
/** A kind:wheel engine descriptor: micropip-install the wheel (+ deps) then
 * dispatch to its module:callable entrypoint. */
export interface PyodideEngineWheel {
    entrypoint: string;
    deps: string[];
    url: string;
}

export async function compileProceduralViaPyodide(
    doc: unknown,
    opts?: {
        onLog?: (msg: string) => void;
        engine?: string | null;
        wheel?: PyodideEngineWheel | null;
    } & Cancellable,
): Promise<Uint8Array> {
    return inJobSlot(MAIN, opts?.signal, async () => {
    recycleIfLarge(MAIN);
    const worker = await ensurePyodideWorker(opts?.onLog);
    const reqId = nextReqId++;
    const result = awaitWorkerResult(MAIN, worker, reqId, opts?.onLog);
    // engine = a non-default slug dispatched directly; wheel = an external
    // engine the worker micropip-installs, then dispatches via its entrypoint.
    const engine = opts?.engine && opts.engine !== "adapy-default" ? opts.engine : null;
    const wheel = opts?.wheel ?? null;
    worker.postMessage({type: "procedural-compile", reqId, doc: JSON.stringify(doc), engine, wheel});
    return result;
    });
}

/** Stream a conversion from a range-capable URL instead of uploading the whole
 * source — for sources too large to stage in wasm memory (a multi-GB SIN
 * exceeds the wasm32 ceiling and the 2 GiB ArrayBuffer cap). The worker reads
 * the source on demand via synchronous-XHR Range requests against `url` (a
 * presigned / Range-capable URL), so only the touched pages cross into wasm.
 * Currently supports `fea_glb` (Sesam `.sin` → single-step GLB). */
export async function convertViaPyodideStream(
    format: PyodideSourceFormat,
    url: string,
    opts?: {
        onLog?: (msg: string) => void;
        onProgress?: (stage: string, fraction: number) => void;
        ext?: string;
        target?: string;
        size?: number;
        headers?: Record<string, string>;
    } & Cancellable,
): Promise<Uint8Array> {
    return inJobSlot(MAIN, opts?.signal, async () => {
    recycleIfLarge(MAIN);
    const worker = await ensurePyodideWorker(opts?.onLog);
    const reqId = nextReqId++;
    const result = awaitWorkerResult(MAIN, worker, reqId, opts?.onLog, opts?.onProgress);
    worker.postMessage({
        type: "convert",
        reqId,
        stream: true,
        url,
        size: opts?.size,
        headers: opts?.headers,
        format,
        ext: opts?.ext,
        target: opts?.target ?? "glb",
    });
    return result;
    });
}

/** The source of a browser FEA bake that ships file by file: a range-capable URL
 * (streamed: the source is never held whole) or the source's bytes (buffered). */
export type FeaBakeSource = {url: string; size?: number; headers?: Record<string, string>} | {bytes: ArrayBuffer};

export interface FeaUploadBakeOptions {
    onLog?: (msg: string) => void;
    onProgress?: (stage: string, fraction: number) => void;
    /** Each manifest the bake uploads: the preliminary ones (mesh first, then a
     * field at a time), then the final one. The bytes are the manifest JSON. */
    onManifest?: (bytes: Uint8Array) => void;
    ext?: string;
    uploadHeaders?: Record<string, string>;
    /** The source's storage key, recorded as the manifest's ``src``. */
    srcKey?: string;
    /** A one-case bake: the source's persisted record index (the manifest's
     *  ``source_index``), read by the worker so the SIN opens without a scan. */
    index?: {url: string; size?: number; headers?: Record<string, string>};
    /** Keep the source's reader open in the worker after this bake, and bake from the one
     *  kept for this source (the cases baked after a base bake skip opening it). */
    session?: boolean;
    /** The source's storage key: its pages are kept in an OPFS copy and read from there
     *  on the next pass (pyodide_worker.js openSourceCache). */
    cacheKey?: string;
    /** Where the pass read the source from, once it is done. */
    onSourceCache?: (stats: SourceCacheStats) => void;
    /** A base bake: the source's record index the server keeps (``GET /fea/source-index``).
     *  The worker opens the source from it and downloads only the ranges the bake reads. */
    sourceIndex?: {url: string; size?: number; headers?: Record<string, string>};
    /** The source object's version (the store's ETag): its OPFS copy is checked against it. */
    etag?: string | null;
    /** The presigned source URL's lifetime, from when it was minted: the worker renews it
     *  shortly before it expires. */
    urlExpiresInSeconds?: number;
    /** A fresh presigned source URL, asked of the page (which holds a current login). */
    renewSourceUrl?: () => Promise<{url: string; expiresInSeconds?: number}>;
    /** The ``POST /download-url`` the worker sends itself to renew the URL from a synchronous
     *  read, which cannot wait for the page. */
    urlRenewal?: {url: string; body: Record<string, unknown>; headers: Record<string, string>};
    /** Kill: the bake stops, and uploads nothing more. */
    signal?: AbortSignal;
}

/** Where a pass read its source from (pyodide_worker.js openSourceCache). `filledBytes`: what
 *  was downloaded into the OPFS copy before the pass read anything, in `fillMs`. */
export interface SourceCacheStats {
    networkBytes: number;
    cacheBytes: number;
    writable: boolean;
    filledBytes: number;
    fillMs: number;
}

// A worker that keeps a FEA source open for the next bake (`session`) is not recycled at
// RECYCLE_HEAP_BYTES -- that would throw away the open source -- but only past this.
const SESSION_RECYCLE_HEAP_BYTES = 3_200_000_000;

/** Tell the worker to close the FEA source it keeps open (the scene moved on). */
export function closePyodideFeaSession(): void {
    if (!MAIN.workerPromise) return;
    MAIN.workerPromise.then((w) => w.postMessage({type: "fea-close-session"})).catch(() => {});
}

async function runFeaUploadJob(
    source: FeaBakeSource,
    uploadUrl: string,
    opts: FeaUploadBakeOptions,
    job: {format: "fea" | "fea_case"; manifest?: string; caseN?: number},
): Promise<unknown> {
    return inJobSlot(MAIN, opts.signal, () => runFeaUploadJobInSlot(source, uploadUrl, opts, job));
}

async function runFeaUploadJobInSlot(
    source: FeaBakeSource,
    uploadUrl: string,
    opts: FeaUploadBakeOptions,
    job: {format: "fea" | "fea_case"; manifest?: string; caseN?: number},
): Promise<unknown> {
    recycleIfLarge(MAIN, opts.session ? SESSION_RECYCLE_HEAP_BYTES : RECYCLE_HEAP_BYTES);
    const worker = await ensurePyodideWorker(opts.onLog);
    const reqId = nextReqId++;
    const result = awaitWorkerResult(MAIN, worker, reqId, opts.onLog, opts.onProgress, opts.onManifest);
    if (opts.onSourceCache) {
        const onCache = (e: MessageEvent<WorkerMessage>) => {
            const d = e.data as unknown as {type?: string; reqId?: number} & Partial<SourceCacheStats>;
            if (d.type !== "fea-source-cache" || d.reqId !== reqId) return;
            worker.removeEventListener("message", onCache);
            opts.onSourceCache?.({
                networkBytes: d.networkBytes ?? 0,
                cacheBytes: d.cacheBytes ?? 0,
                writable: !!d.writable,
                filledBytes: d.filledBytes ?? 0,
                fillMs: d.fillMs ?? 0,
            });
        };
        worker.addEventListener("message", onCache);
        void result.finally(() => worker.removeEventListener("message", onCache)).catch(() => {});
    }
    if (opts.renewSourceUrl) {
        // The worker asks for a fresh source URL when the one it reads from is about to expire
        // (or was refused): answered from here, where the login is current.
        const renew = opts.renewSourceUrl;
        const onRenew = (e: MessageEvent<WorkerMessage>) => {
            const d = e.data as unknown as {type?: string; reqId?: number; renewId?: number};
            if (d.type !== "renew-source-url" || d.reqId !== reqId) return;
            renew().then(
                (fresh) => worker.postMessage({type: "source-url", renewId: d.renewId, ...fresh}),
                (err) => worker.postMessage({type: "source-url", renewId: d.renewId, error: String(err?.message ?? err)}),
            );
        };
        worker.addEventListener("message", onRenew);
        void result.finally(() => worker.removeEventListener("message", onRenew)).catch(() => {});
    }
    const common = {
        type: "convert",
        reqId,
        uploadUrl,
        uploadHeaders: opts.uploadHeaders,
        format: job.format,
        ext: opts.ext,
        target: "glb",
        srcKey: opts.srcKey,
        manifest: job.manifest,
        caseN: job.caseN,
        indexUrl: opts.index?.url,
        indexSize: opts.index?.size,
        indexHeaders: opts.index?.headers,
        session: opts.session,
        cacheKey: opts.cacheKey,
        sourceIndex: opts.sourceIndex,
        etag: opts.etag ?? undefined,
        urlExpiresInSeconds: opts.urlExpiresInSeconds,
        renewViaPage: !!opts.renewSourceUrl,
        urlRenewal: opts.urlRenewal,
    };
    if ("bytes" in source) {
        worker.postMessage({...common, stream: false, bytes: source.bytes}, [source.bytes]);
    } else {
        worker.postMessage({...common, stream: true, url: source.url, size: source.size, headers: source.headers});
    }
    return JSON.parse(new TextDecoder().decode(await result));
}

/** Stream a FEA bake from a range-capable source URL AND have the worker ship
 * each baked artefact file straight to the server (`uploadUrl`, one POST per
 * file) as it lands — so neither the multi-GB source nor the whole output tree
 * (nor a zip of it) is ever held in wasm memory. Resolves to the bake summary
 * (`{count, files, manifest}`); the artefacts are already uploaded under
 * `_derived/<source>.fea/`. `uploadUrl` must already carry `?source=…`.
 * ``opts.bytes`` instead of a URL: the source buffered, the output still shipped
 * file by file (so the model still draws before the bake ends). */
export async function convertViaPyodideFeaBakeStream(
    url: string | null,
    uploadUrl: string,
    opts?: FeaUploadBakeOptions & {size?: number; headers?: Record<string, string>; bytes?: ArrayBuffer},
): Promise<{count: number; files: string[]; manifest: string; bytes: number}> {
    const source: FeaBakeSource = opts?.bytes
        ? {bytes: opts.bytes}
        : {url: url ?? "", size: opts?.size, headers: opts?.headers};
    return (await runFeaUploadJob(source, uploadUrl, opts ?? {}, {format: "fea"})) as {
        count: number;
        files: string[];
        manifest: string;
        bytes: number;
    };
}

/** What a browser bake of one lazy case answers (ada.cadit.wasm_convert._bake_case). */
export interface FeaCaseBakeSummary {
    overlay: unknown;
    case_dir: string;
    files: string[];
    bytes: number;
    /** The server held the case already (first writer wins): read its copy. */
    already_cached: boolean;
}

/** Bake ONE lazy case of a base bake in the browser -- a stored case the bake left out,
 * or a combination that needs the raw records -- from the source records, and ship its
 * single-step blobs and ``fea.case.json`` (last) under ``cases/<n>-<hash8>/`` through
 * ``uploadUrl``. ``manifest``: the base manifest's JSON. */
export async function convertViaPyodideFeaCase(
    source: FeaBakeSource,
    uploadUrl: string,
    manifest: string,
    caseN: number,
    opts: FeaUploadBakeOptions = {},
): Promise<FeaCaseBakeSummary> {
    return (await runFeaUploadJob(source, uploadUrl, opts, {format: "fea_case", manifest, caseN})) as FeaCaseBakeSummary;
}

/** Run a plugin job_entrypoint in the browser Pyodide worker against
 * BrowserStorageFacade. Outputs are returned as in-memory Uint8Arrays for local
 * OPFS/memory persistence and optional explicit Publish to Scope. */
export interface PluginJobRunOptions extends Cancellable {
    pluginId: string;
    scope: string;
    options: Record<string, unknown>;
    derivedPrefix?: string;
    entrypoint?: string;
    apiBase?: string;
    authHeaders?: Record<string, string>;
    onLog?: (msg: string) => void;
    onProgress?: (message: string, fraction: number) => void;
}

export async function runPluginJobViaPyodide(opts: PluginJobRunOptions): Promise<PluginJobResult> {
    return inJobSlot(MAIN, opts.signal, () => runPluginJobInSlot(MAIN, opts));
}

// THE ASSET-BUILD POOL. A Sources-tab bulk load asks for several node builds at once (a site, or
// any element inside one: a build is per node either way), and on the main lane alone they would
// run one after another. Asset builds instead take whichever lane is free: the main lane first --
// it is the one the plugin prewarm (pluginPrewarm.ts) has warmed -- then extra workers, spawned
// only when every lane is busy and the pool has room (assetBuildPoolSize). An extra lane boots
// Pyodide and installs the builder's wheels on its first job and stays warm for the next.
// Nothing but asset builds ever runs on an extra lane.
const buildLanes: PyodideLane[] = [];
/** Tests only: the pool size, instead of this machine's (assetBuildPoolSize). */
let buildPoolSizeOverride: number | null = null;

/** How long an extra build lane may sit idle before its worker is terminated and the lane removed:
 *  long enough to stay warm between the batches of one session's loads, short enough that a whole
 *  Pyodide runtime is not held for the rest of the session after a bulk load. The main lane is
 *  never retired. */
export const BUILD_LANE_IDLE_MS = 120_000;
/** Tests only: the idle time, instead of BUILD_LANE_IDLE_MS. */
let buildLaneIdleMsOverride: number | null = null;

/** The lane an asset build should wait on: an idle lane that already has a worker (warm), else an
 *  idle cold one, else a new lane while the pool has room, else the shortest queue. */
function pickBuildLane(): PyodideLane {
    const lanes = [MAIN, ...buildLanes];
    const idle = lanes.filter((l) => l.load === 0);
    const warm = idle.find((l) => l.workerPromise !== null);
    let lane: PyodideLane;
    if (warm) lane = warm;
    else if (idle.length) lane = idle[0];
    else if (lanes.length < (buildPoolSizeOverride ?? assetBuildPoolSize())) {
        lane = new PyodideLane(`build-${buildLanes.length + 1}`);
        buildLanes.push(lane);
    } else lane = lanes.reduce((best, l) => (l.load < best.load ? l : best));
    if (lane.idleTimer !== null) {
        clearTimeout(lane.idleTimer);
        lane.idleTimer = null;
    }
    return lane;
}

/** Arm an idle extra lane's retirement (BUILD_LANE_IDLE_MS). */
function retireWhenIdle(lane: PyodideLane): void {
    if (lane === MAIN || lane.load > 0 || lane.idleTimer !== null) return;
    lane.idleTimer = setTimeout(() => {
        lane.idleTimer = null;
        if (lane.load > 0) return;
        const i = buildLanes.indexOf(lane);
        if (i >= 0) buildLanes.splice(i, 1);
        killWorker(lane);
    }, buildLaneIdleMsOverride ?? BUILD_LANE_IDLE_MS);
    // Node (tests): an armed retirement must not keep the process alive.
    (lane.idleTimer as {unref?: () => void}).unref?.();
}

/** An asset node build (entrypoint `ada.assets.wasm_build:run_job`) on the asset-build pool:
 *  `runPluginJobViaPyodide`, but several of them run side by side (see `buildLanes`). */
export async function runAssetBuildViaPyodide(opts: PluginJobRunOptions): Promise<PluginJobResult> {
    const lane = pickBuildLane();
    try {
        return await inJobSlot(lane, opts.signal, () => runPluginJobInSlot(lane, opts));
    } finally {
        retireWhenIdle(lane);
    }
}

async function runPluginJobInSlot(lane: PyodideLane, opts: PluginJobRunOptions): Promise<PluginJobResult> {
    recycleIfLarge(lane);
    const plans = await pluginPlans(opts.pluginId);
    if (!plans) throw new Error(`No browser wheel registered in plugin-wheels-manifest.json for "${opts.pluginId}"`);
    const worker = await ensureLaneWorker(lane, opts.onLog);
    const reqId = nextReqId++;
    const signal = lane.currentSignal;
    const resultPromise = trackJob(new Promise<PluginJobResult>((resolve, reject) => {
        let settled = false;
        const cleanup = () => {
            worker.removeEventListener("message", onMessage);
            worker.removeEventListener("error", onError);
            watchdog.clear();
            cancel.dispose();
        };
        const fail = (message: string, kill: boolean) => {
            if (settled) return;
            settled = true;
            const cancelled = cancel.cancelling();
            cleanup();
            if (kill) killWorker(lane);
            reject(cancelled ? new JobCancelledError() : new Error(message));
        };
        const cancel = watchCancel(lane, worker, reqId, signal, () => fail("cancelled", true));
        const onMessage = (e: MessageEvent<WorkerMessage>) => {
            const data = e.data;
            watchdog.hear(data);
            if (data.type === "log") {
                opts.onLog?.(data.message);
                return;
            }
            if (data.type === "progress" && data.reqId === reqId) {
                opts.onProgress?.(data.message, data.fraction);
                return;
            }
            if ((data.type === "plugin-result" || data.type === "error") && data.reqId !== reqId) {
                return;
            }
            if (settled) return;
            if (data.type === "plugin-result" && cancel.cancelling()) {
                fail("cancelled", false); // its outputs are never stored
            } else if (data.type === "plugin-result") {
                settled = true;
                cleanup();
                if (typeof data.heap === "number") lane.lastHeapBytes = data.heap;
                resolve({
                    summary: data.summary,
                    localArtefacts: data.localArtefacts,
                    heap: data.heap,
                });
            } else if (data.type === "error") {
                fail(data.message, false);
            }
        };
        const onError = () => fail("wasm worker crashed (likely out-of-memory); it was restarted", true);
        const watchdog = watchJob(worker, (message) => fail(message, true), {label: "plugin job"});
        worker.addEventListener("message", onMessage);
        worker.addEventListener("error", onError);
    }));
    worker.postMessage({
        type: "run-plugin-job",
        reqId,
        pluginId: opts.pluginId,
        plans,
        scope: opts.scope,
        options: opts.options,
        derivedPrefix: opts.derivedPrefix ?? "",
        entrypoint: opts.entrypoint,
        apiBase: opts.apiBase ?? "/api",
        authHeaders: opts.authHeaders,
    });
    return resultPromise;
}

/** A claimed core job (services/compute/coreJobs.ts) as the worker gets it. */
export interface CoreJobClaimMessage {
    id: string;
    kind: string;
    source_key: string;
    derived_key: string;
    conversion_options: Record<string, unknown>;
    target_capability: string | null;
    scope: string;
}

/** Run a claimed core job (a clash check, a detail, a component build, a selection export, an
 * equipment bbox, a scene utility) in the browser Pyodide worker: ada.comms.rest.wasm_jobs.run,
 * the worker handler's own work, reading the scope's blobs through a synchronous facade. The
 * plugin wheels that serve the job's pool (manifest `capabilities`) are installed first, so a
 * checker or spec they register is there. Resolves to the run's status and its outputs by name. */
export interface CoreJobRunOptions extends Cancellable {
    apiBase?: string;
    authHeaders?: Record<string, string>;
    onLog?: (msg: string) => void;
    onProgress?: (stage: string, fraction: number) => void;
}

export type CoreJobRunResult = {status: "done" | "error"; error: string | null; traceback?: string | null; outputs: Record<string, Uint8Array>};

export async function runCoreJobViaPyodide(claim: CoreJobClaimMessage, opts: CoreJobRunOptions = {}): Promise<CoreJobRunResult> {
    return inJobSlot(MAIN, opts.signal, () => runCoreJobInSlot(claim, opts));
}

async function runCoreJobInSlot(claim: CoreJobClaimMessage, opts: CoreJobRunOptions): Promise<CoreJobRunResult> {
    const lane = MAIN;
    recycleIfLarge(lane);
    const manifest = await loadPluginWheelsManifest();
    const plugins = pluginsForCapability(manifest, claim.target_capability);
    const plans = plugins.length ? planPluginsInstall(manifest, plugins) : [];
    const worker = await ensureLaneWorker(lane, opts.onLog);
    const reqId = nextReqId++;
    const signal = lane.currentSignal;
    const result = trackJob(new Promise<{status: string; outputs: Array<{name: string; bytes: Uint8Array}>}>((resolve, reject) => {
        let settled = false;
        const cleanup = () => {
            worker.removeEventListener("message", onMessage);
            worker.removeEventListener("error", onError);
            watchdog.clear();
            cancel.dispose();
        };
        const fail = (message: string, kill: boolean) => {
            if (settled) return;
            settled = true;
            const cancelled = cancel.cancelling();
            cleanup();
            if (kill) killWorker(lane);
            reject(cancelled ? new JobCancelledError() : new Error(message));
        };
        const cancel = watchCancel(lane, worker, reqId, signal, () => fail("cancelled", true));
        const onMessage = (e: MessageEvent<WorkerMessage>) => {
            const data = e.data;
            watchdog.hear(data);
            if (data.type === "log") {
                opts.onLog?.(data.message);
                return;
            }
            if (data.type === "progress" && data.reqId === reqId) {
                opts.onProgress?.(data.message, data.fraction);
                return;
            }
            if ((data.type === "core-result" || data.type === "error") && data.reqId !== reqId) return;
            if (settled) return;
            if (data.type === "core-result" && cancel.cancelling()) {
                fail("cancelled", false); // its outputs are never stored
            } else if (data.type === "core-result") {
                settled = true;
                cleanup();
                if (typeof data.heap === "number") lane.lastHeapBytes = data.heap;
                resolve({status: data.status, outputs: data.outputs});
            } else if (data.type === "error") {
                fail(data.message, false);
            }
        };
        const onError = () => fail("wasm worker crashed (likely out-of-memory); it was restarted", true);
        const watchdog = watchJob(worker, (message) => fail(message, true), {label: "core job"});
        worker.addEventListener("message", onMessage);
        worker.addEventListener("error", onError);
    }));
    worker.postMessage({
        type: "run-core-job",
        reqId,
        claim: JSON.stringify(claim),
        plans,
        apiBase: opts.apiBase ?? "/api",
        authHeaders: opts.authHeaders,
    });
    const {status, outputs} = await result;
    const doc = JSON.parse(status) as {status: "done" | "error"; error: string | null; traceback?: string | null};
    return {...doc, outputs: Object.fromEntries(outputs.map((o) => [o.name, o.bytes]))};
}

/** Run a procedural engine registered in /wheels/plugin-wheels-manifest.json
 * (a baked plugin wheel keyed by the engine's slug, whose register hook announces
 * the engine) in the browser Pyodide worker. Dispatches by slug, as the worker does. */
export async function runProceduralEngineViaPyodide(
    engineId: string,
    doc: unknown,
    opts?: {onLog?: (msg: string) => void; lod?: "sim" | "detail"} & Cancellable,
): Promise<Uint8Array> {
    return inJobSlot(MAIN, opts?.signal, async () => {
    recycleIfLarge(MAIN);
    const plans = await pluginPlans(engineId);
    const worker = await ensurePyodideWorker(opts?.onLog);
    const reqId = nextReqId++;
    const result = awaitWorkerResult(MAIN, worker, reqId, opts?.onLog);
    worker.postMessage({
        type: "run-procedural-engine",
        reqId,
        engineId,
        plans,
        doc: JSON.stringify(doc),
        lod: opts?.lod ?? "sim",
    });
    return result;
    });
}

/** What `runProceduralIoViaPyodide` runs (ada.topo_model.wasm_io.run's actions). */
export type ProceduralIoAction = "export_xlsx" | "import_xlsx" | "propose_relocations" | "export_model" | "bind_dexpi";

/** A procedural model's Excel export / import, relocation proposals or IFC/Genie
 * export in the browser Pyodide worker (ada.topo_model.wasm_io.run), the same engine
 * calls the server's jobs make. `engineId` names an engine a baked plugin wheel
 * registers (its install plans are installed first, as for a compile); null is a
 * built-in engine. Resolves to the file bytes (export_xlsx / export_model) or the
 * UTF-8 JSON answer (import_xlsx: the document; propose_relocations: the proposals). */
export async function runProceduralIoViaPyodide(
    action: ProceduralIoAction,
    payload: Record<string, unknown>,
    opts?: {onLog?: (msg: string) => void; engineId?: string | null; data?: Uint8Array | null} & Cancellable,
): Promise<Uint8Array> {
    return inJobSlot(MAIN, opts?.signal, async () => {
    recycleIfLarge(MAIN);
    const engineId = opts?.engineId ?? null;
    const plans = engineId ? await pluginPlans(engineId) : null;
    if (engineId && !plans) throw new Error(`No browser wheel registered in plugin-wheels-manifest.json for "${engineId}"`);
    const worker = await ensurePyodideWorker(opts?.onLog);
    const reqId = nextReqId++;
    const result = awaitWorkerResult(MAIN, worker, reqId, opts?.onLog);
    const data = opts?.data ?? null;
    worker.postMessage(
        {type: "run-procedural-io", reqId, action, payload: JSON.stringify(payload), engineId, plans, data},
        data ? [data.buffer] : [],
    );
    return result;
    });
}

/** Backwards-compatible IFC entry point — keeps existing callers working. */
export async function convertIfcViaPyodide(
    bytes: ArrayBuffer,
    opts?: {onLog?: (msg: string) => void},
): Promise<Uint8Array> {
    return convertViaPyodide("ifc", bytes, opts);
}

/** Tear down the worker. Useful for hot-reload during development. */
export function shutdownPyodideWorker(): void {
    for (const lane of [MAIN, ...buildLanes]) {
        if (!lane.workerPromise) continue;
        lane.workerPromise.then((w) => w.terminate()).catch(() => {});
        lane.workerPromise = null;
        lane.interruptView = null;
    }
}
