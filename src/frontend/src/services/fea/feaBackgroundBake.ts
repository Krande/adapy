// The stored cases a base bake left out, baked in the background after it.
//
// The browser's base bake holds the mesh and the first stored case; the others are listed in
// ``combination_steps`` (``stored``) to be baked on request (feaRawEngine.ts). Baking one the
// moment it is chosen costs that case's decode -- seconds on a large deck. So once the model
// is on screen the remaining stored cases are baked here, one after another, through the
// very same request a choice in the step picker makes (``resolveCase``): the same engine,
// the same per-case overlay under ``cases/<n>-<hash8>/``, the same caches. Nothing above the
// resolver can tell a case baked here from one baked on request.
//
// * In the browser each case is one job on the Pyodide worker, baked from the source reader
//   the base bake kept open there (``session``) and the source's pages kept in OPFS: a case
//   costs its own decode, no open and no network. Without an OPFS copy every case would read
//   most of the source again over the network, so the browser pass does not run then: the
//   cases stay on request.
// * When the execution policy's "fea_bake" order puts the worker first, every remaining case
//   is enqueued on the server at once (``GET .../fea/case`` without waiting for it), so the
//   worker bakes them whether or not this tab stays open.
//
// PRIORITY. A case someone chooses is a foreground request: while any is in flight the pass
// holds back (it never starts its next case), so the chosen one is the worker's next job --
// at most the case already under way stands before it. A case the pass is baking when it is
// chosen is the same request (resolveCase shares it), and one already resolved is skipped:
// no case is baked or uploaded twice (and the server's case cache keeps the first writer).
//
// PAUSE / CANCEL. ``pause()`` / ``resume()``; ``cancel()`` stops after the case under way.
// The pass stops when the scene moves on (the case cache is cleared) or the tab closes; what
// it did not get to stays on request.

import type {FeaCombinationStep, FeaManifest, ScopeUrl} from "../viewerApi";

export interface BackgroundBakeStatus {
    sourceKey: string;
    /** Stored cases left to the pass when it started. */
    total: number;
    /** Done (baked here, or found baked already). */
    done: number;
    failed: number;
    state: "running" | "paused" | "done" | "cancelled" | "queued-on-worker";
    /** The case being baked now. */
    current?: number;
    engine: "browser" | "worker";
}

export interface BackgroundBakeDeps {
    /** Bake (or find) one case: ``resolveCase(..., {background: true})``. */
    resolve(manifest: FeaManifest, source: {scope: ScopeUrl; sourceKey: string}, n: number): Promise<unknown>;
    /** Resolved, or being resolved, in this page already. */
    known(sourceKey: string, step: FeaCombinationStep): boolean;
    /** Foreground case requests in flight, and a subscription to changes of that count. */
    foreground(): number;
    onForeground(listener: () => void): () => void;
    /** Where the "fea_bake" policy puts this source first. */
    engine(sourceKey: string): "pyodide" | "worker" | null;
    /** The browser can keep an OPFS copy of the source (else the pass does not run there). */
    opfs(): boolean;
    /** Enqueue one case on the server without waiting for it. */
    enqueueOnServer(source: {scope: ScopeUrl; sourceKey: string}, step: FeaCombinationStep): Promise<void>;
}

export interface BackgroundBakeHandle {
    pause(): void;
    resume(): void;
    cancel(): void;
    status(): BackgroundBakeStatus;
    /** Resolves when the pass ends (done, cancelled, or every case enqueued on the worker). */
    finished: Promise<BackgroundBakeStatus>;
}

const RUNNING = new Map<string, BackgroundBakeHandle>();
const STATUS = new Map<string, BackgroundBakeStatus>();
const LISTENERS = new Set<() => void>();
let version = 0;

function publish(status: BackgroundBakeStatus): void {
    STATUS.set(status.sourceKey, {...status});
    version++;
    for (const l of [...LISTENERS]) {
        try {
            l();
        } catch (err) {
            console.warn("[fea] background bake listener failed", err);
        }
    }
}

/** The background pass's status for ``sourceKey``, if one ran in this page. */
export function backgroundBakeStatus(sourceKey: string): BackgroundBakeStatus | undefined {
    return STATUS.get(sourceKey.replace(/^\/+/, ""));
}

export function subscribeBackgroundBake(listener: () => void): () => void {
    LISTENERS.add(listener);
    return () => {
        LISTENERS.delete(listener);
    };
}

export function backgroundBakeVersion(): number {
    return version;
}

/** The line the FEA panel shows while the pass runs, or null. */
export function backgroundBakeText(status: BackgroundBakeStatus | undefined): string | null {
    if (!status) return null;
    if (status.state === "queued-on-worker") return `remaining ${status.total} cases baking on the worker`;
    if (status.state !== "running" && status.state !== "paused") return null;
    const n = Math.min(status.done + status.failed + 1, status.total);
    return `baking remaining cases ${n}/${status.total}${status.state === "paused" ? " (paused)" : ""}`;
}

/** The pass running for ``sourceKey``, if any. */
export function backgroundBake(sourceKey: string): BackgroundBakeHandle | undefined {
    return RUNNING.get(sourceKey.replace(/^\/+/, ""));
}

/** Stop every pass (the scene moved on). */
export function cancelBackgroundBakes(): void {
    for (const h of [...RUNNING.values()]) h.cancel();
}

/**
 * Bake the stored cases ``manifest`` left out, in the background (see the module comment).
 * One pass per source: a second call while one runs returns that one. Null when there is
 * nothing to bake, or nowhere to bake it without costing the network a pass per case.
 */
export function startBackgroundBake(
    manifest: FeaManifest,
    source: {scope: ScopeUrl; sourceKey: string},
    deps: BackgroundBakeDeps,
): BackgroundBakeHandle | null {
    const key = source.sourceKey.replace(/^\/+/, "");
    const existing = RUNNING.get(key);
    if (existing) return existing;
    const stored = (manifest.combination_steps ?? [])
        .filter((c) => c.stored)
        .sort((a, b) => a.n - b.n)
        .filter((c) => !deps.known(key, c));
    if (!stored.length) return null;
    const first = deps.engine(source.sourceKey);
    if (first === null) return null;
    if (first === "pyodide" && !deps.opfs()) return null;

    let paused = false;
    let cancelled = false;
    let wake: (() => void) | null = null;
    const nudge = () => {
        const w = wake;
        wake = null;
        w?.();
    };
    const status: BackgroundBakeStatus = {
        sourceKey: key,
        total: stored.length,
        done: 0,
        failed: 0,
        state: first === "worker" ? "queued-on-worker" : "running",
        engine: first === "worker" ? "worker" : "browser",
    };
    publish(status);
    const unsubscribe = deps.onForeground(nudge);

    const waitTurn = async () => {
        // Hold back while paused, or while a case someone chose is being baked.
        while (!cancelled && (paused || deps.foreground() > 0)) {
            await new Promise<void>((resolve) => {
                wake = resolve;
            });
        }
    };

    const run = async (): Promise<BackgroundBakeStatus> => {
        try {
            if (first === "worker") {
                for (const step of stored) {
                    if (cancelled) break;
                    try {
                        await deps.enqueueOnServer(source, step);
                        status.done++;
                    } catch (err) {
                        status.failed++;
                        console.warn(`[fea] case ${step.n} not enqueued on the worker`, err);
                    }
                }
                status.current = undefined;
                if (cancelled) status.state = "cancelled";
                publish(status);
                return {...status};
            }
            for (const step of stored) {
                await waitTurn();
                if (cancelled) break;
                if (!deps.known(key, step)) {
                    status.current = step.n;
                    status.state = "running";
                    publish(status);
                    try {
                        await deps.resolve(manifest, source, step.n);
                        status.done++;
                    } catch (err) {
                        status.failed++;
                        console.warn(`[fea] background bake of case ${step.n} failed; it stays on request`, err);
                    }
                } else {
                    status.done++;
                }
                publish(status);
            }
            status.current = undefined;
            status.state = cancelled ? "cancelled" : "done";
            publish(status);
            return {...status};
        } finally {
            unsubscribe();
            RUNNING.delete(key);
        }
    };

    const handle: BackgroundBakeHandle = {
        pause() {
            if (status.state !== "running") return;
            paused = true;
            status.state = "paused";
            publish(status);
        },
        resume() {
            if (!paused) return;
            paused = false;
            status.state = "running";
            publish(status);
            nudge();
        },
        cancel() {
            cancelled = true;
            nudge();
        },
        status: () => ({...status}),
        finished: Promise.resolve().then(run),
    };
    RUNNING.set(key, handle);
    return handle;
}

/** The real wiring: resolveCase, the execution policy, OPFS, the server's case route. */
export async function defaultBackgroundBakeDeps(): Promise<BackgroundBakeDeps> {
    const [resolver, {planExecution}, {sourceQualifier}, {isWasmFeaSource}, pyodide] = await Promise.all([
        import("./feaCaseResolver"),
        import("@/services/compute/executionPolicy"),
        import("@/services/compute/executionPolicyModel"),
        import("@/services/conversion/wasmSupport"),
        import("@/utils/pyodide/pyodide_converter"),
    ]);
    return {
        resolve: (manifest, source, n) => resolver.resolveCase(manifest, source, n, {background: true}),
        known: (sourceKey, step) => resolver.caseKnown(sourceKey, step),
        // A case someone chose, or any other job on the Pyodide worker (a conversion): the
        // pass is between cases whenever it asks, so every job counted is someone else's.
        foreground: () => resolver.foregroundCaseRequests() + pyodide.pyodideActiveJobs(),
        onForeground: (l) => {
            const a = resolver.onForegroundChange(l);
            const b = pyodide.onPyodideJobsChange(l);
            return () => {
                a();
                b();
            };
        },
        engine: (sourceKey) => {
            const plan = planExecution("fea_bake", sourceQualifier(sourceKey), (engine) =>
                engine === "pyodide" ? isWasmFeaSource(sourceKey) && /\.sin$/i.test(sourceKey) : engine === "worker",
            );
            const first = plan.engines[0];
            return first === "pyodide" || first === "worker" ? first : null;
        },
        opfs: () => {
            const storage = (globalThis.navigator as Navigator | undefined)?.storage as
                | (StorageManager & {getDirectory?: unknown})
                | undefined;
            return typeof storage?.getDirectory === "function";
        },
        async enqueueOnServer(source, step) {
            const [{authedFetch, withRunOnWorker}, {runtime}] = await Promise.all([
                import("../api/client"),
                import("@/runtime/config"),
            ]);
            const url =
                `${runtime.apiBase()}/scopes/${encodeURIComponent(source.scope)}/fea/case` +
                `?key=${encodeURIComponent(source.sourceKey)}&case=${encodeURIComponent(String(step.n))}`;
            // 200: cached already; 202: queued on the worker. Neither is waited for.
            const r = await withRunOnWorker(authedFetch)(url);
            if (r.status !== 200 && r.status !== 202) throw new Error(`GET fea/case ${step.n}: ${r.status}`);
        },
    };
}

/** Start the pass for a loaded result with its real wiring; stops when the scene moves on. */
export async function startBackgroundBakeFor(
    manifest: FeaManifest,
    source: {scope: ScopeUrl; sourceKey: string},
): Promise<BackgroundBakeHandle | null> {
    if (!(manifest.combination_steps ?? []).some((c) => c.stored)) return null;
    const deps = await defaultBackgroundBakeDeps();
    const handle = startBackgroundBake(manifest, source, deps);
    if (handle) {
        const {onCaseCacheCleared} = await import("./feaCaseResolver");
        const off = onCaseCacheCleared(() => {
            handle.cancel();
            off();
            // And the source the Pyodide worker keeps open for these cases.
            void import("@/utils/pyodide/pyodide_converter")
                .then(({closePyodideFeaSession}) => closePyodideFeaSession())
                .catch(() => {});
        });
        void handle.finished.finally(off);
    }
    return handle;
}
