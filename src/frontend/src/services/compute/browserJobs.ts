// Kill for jobs that run in THIS browser (Pyodide conversions, FEA bakes, plugin and core jobs,
// procedural compiles, the native wasm modules) -- the same Kill a worker job has on its toast.
//
// A browser job registers itself under the conversion-store key its toast row reads (and, for a
// claimed core job, the server job id the row may carry instead). Kill on that row aborts the
// job's AbortSignal: the engine it runs on stops it (pyodide_converter.ts interrupts Python, and
// terminates and recycles the worker when Python does not stop in time; a native module's worker
// is terminated), the job's promise rejects with JobCancelledError, and the row says "Cancelled".
//
// A user's cancel is FINAL. JobCancelledError is an AbortError: the execution policy's fallback
// (executionPolicy.runWithFallback) does not hand a cancelled job to the next engine, and every
// pipeline skips its upload when it sees one. Kept free of the Pyodide worker and of React.

import {useConversionStore} from "@/state/conversionStore";

/** What a killed job says, on its toast row and in its audit row. */
export const CANCELLED_BY_USER = "cancelled by user";

/** How long a killed job's row stays on the toast, saying "Cancelled", before it goes. */
export const CANCELLED_LINGER_MS = 4000;

/** A job the user killed. An AbortError, so a fallback chain stops at it. */
export class JobCancelledError extends Error {
    readonly cancelledByUser = true;
    constructor(message: string = CANCELLED_BY_USER) {
        super(message);
        this.name = "AbortError";
    }
}

/** Was `err` the user's Kill (not a failure to fall back from)? */
export function isUserCancel(err: unknown): boolean {
    return !!err && typeof err === "object" && (err as {cancelledByUser?: unknown}).cancelledByUser === true;
}

/** Throw JobCancelledError when `signal` was aborted. */
export function throwIfCancelled(signal: AbortSignal | null | undefined): void {
    if (signal?.aborted) throw new JobCancelledError();
}

/** `p`, or JobCancelledError as soon as `signal` aborts (the work itself is not stopped by this:
 *  the caller stops it, or drops its result). */
export function abortable<T>(p: Promise<T>, signal: AbortSignal | null | undefined): Promise<T> {
    if (!signal) return p;
    if (signal.aborted) return Promise.reject(new JobCancelledError());
    return new Promise<T>((resolve, reject) => {
        const onAbort = () => reject(new JobCancelledError());
        signal.addEventListener("abort", onAbort, {once: true});
        p.then(
            (v) => {
                signal.removeEventListener("abort", onAbort);
                resolve(v);
            },
            (e) => {
                signal.removeEventListener("abort", onAbort);
                reject(e);
            },
        );
    });
}

interface Entry {
    controller: AbortController;
    storeKey: string | null;
    jobId: string | null;
}

const byKey = new Map<string, Entry>();

export interface BrowserJobHandle {
    readonly signal: AbortSignal;
    /** The job ended (done, failed or cancelled): its row's Kill no longer reaches it. */
    done(): void;
    /** A claimed core job learned its server job id: Kill by that id reaches it too. */
    alsoKnownAs(jobId: string): void;
}

/** Register a browser job under its toast row's store key (and/or the server job id its row
 *  carries). A key registered again replaces the older registration. */
export function registerBrowserJob(ids: {storeKey?: string | null; jobId?: string | null}): BrowserJobHandle {
    const entry: Entry = {controller: new AbortController(), storeKey: ids.storeKey ?? null, jobId: ids.jobId ?? null};
    const keys = new Set<string>();
    const add = (k: string | null | undefined) => {
        if (!k) return;
        keys.add(k);
        byKey.set(k, entry);
    };
    add(entry.storeKey);
    add(entry.jobId);
    return {
        signal: entry.controller.signal,
        done() {
            for (const k of keys) if (byKey.get(k) === entry) byKey.delete(k);
        },
        alsoKnownAs(jobId: string) {
            entry.jobId = jobId;
            add(jobId);
        },
    };
}

/** Is a live browser job registered under this store key or job id? */
export function isBrowserJob(key: string | null | undefined): boolean {
    return !!key && byKey.has(key);
}

/** Kill the browser job registered under `key` (a store key or a job id): abort its signal and
 *  mark its row "Cancelled" (cleared after CANCELLED_LINGER_MS). False when no live browser job
 *  is registered there -- the caller then cancels it as a server job. */
export function cancelBrowserJob(
    key: string | null | undefined,
    opts: {linger?: number; setTimer?: (fn: () => void, ms: number) => unknown} = {},
): boolean {
    if (!key) return false;
    const entry = byKey.get(key);
    if (!entry) return false;
    for (const [k, e] of [...byKey]) if (e === entry) byKey.delete(k);
    if (entry.storeKey) markCancelled(entry.storeKey, opts);
    entry.controller.abort(new JobCancelledError());
    return true;
}

/** Set the row of `storeKey` to "Cancelled" and take it off the toast a moment later. */
export function markCancelled(
    storeKey: string,
    opts: {linger?: number; setTimer?: (fn: () => void, ms: number) => unknown} = {},
): void {
    const store = useConversionStore.getState();
    const job = store.jobs[storeKey];
    if (!job || job.status === "cancelled") return;
    store.setJob(storeKey, {...job, status: "cancelled", stage: CANCELLED_BY_USER, error: null});
    const setTimer = opts.setTimer ?? ((fn, ms) => setTimeout(fn, ms));
    setTimer(() => {
        const s = useConversionStore.getState();
        if (s.jobs[storeKey]?.status === "cancelled") s.clearJob(storeKey);
    }, opts.linger ?? CANCELLED_LINGER_MS);
}

/** Test hook: forget every registration. */
export function resetBrowserJobsForTests(): void {
    byKey.clear();
}
