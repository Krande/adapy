// When a Pyodide worker job is taken for hung, and its worker killed.
//
// A browser job runs synchronously inside the worker, so the page cannot ask it how it is
// doing: all it hears is what the job posts -- progress reports (adapy's wasm_convert sends
// one per unit of work, and a heartbeat per source range it reads, see
// ada.cadit.wasm_progress), log lines, a manifest uploaded. A fixed wall-clock timer killed
// healthy jobs that simply had a lot to do (a multi-GB SIN bake is minutes of honest work),
// so the timer is one of INACTIVITY: every message from the worker while the job waits
// restarts it, and the job is killed only after ``JOB_INACTIVITY_MS`` of silence.
//
// Any message from the worker counts, not only the job's own: the worker runs one job at a
// time, so a job queued behind another is waiting on a worker that is demonstrably alive,
// and killing the worker for it would kill the job it waits for. A worker that is truly
// hung (a tight loop, a wasm trap that did not surface, memory thrashing) posts nothing.
//
// ``JOB_MAX_MS`` is an absolute cap on top, much larger: a backstop for a job that keeps
// reporting while making no headway (a loop that logs). Two hours is far past any job the
// browser is given -- a bake is now the mesh and one case, the rest on request -- and short
// enough that a runaway one does not hold a worker for the rest of the session.

/** Silence after which a job is taken for hung and its worker terminated. */
export const JOB_INACTIVITY_MS = 120_000;

/** The most a job may run however much it reports. */
export const JOB_MAX_MS = 2 * 60 * 60 * 1000;

export interface JobWatchdog {
    /** The job (or its worker) said something: restart the inactivity timer. */
    touch(): void;
    /** The job finished: no timer is left running. */
    clear(): void;
}

export interface JobWatchdogOptions {
    /** What the job is, for the message ("conversion", "plugin job", ...). */
    label: string;
    inactivityMs?: number;
    maxMs?: number;
    /** Timer injection (tests). */
    setTimer?: (fn: () => void, ms: number) => unknown;
    clearTimer?: (handle: unknown) => void;
}

/** Start watching a job; ``onExpire(message)`` fires once, when it has been silent for
 * ``inactivityMs`` or has run for ``maxMs``, and never after ``clear()``. */
export function startJobWatchdog(onExpire: (message: string) => void, opts: JobWatchdogOptions): JobWatchdog {
    const inactivityMs = opts.inactivityMs ?? JOB_INACTIVITY_MS;
    const maxMs = opts.maxMs ?? JOB_MAX_MS;
    const setTimer = opts.setTimer ?? ((fn: () => void, ms: number) => setTimeout(fn, ms));
    const clearTimer = opts.clearTimer ?? ((h: unknown) => clearTimeout(h as ReturnType<typeof setTimeout>));
    let done = false;
    const expire = (message: string) => {
        if (done) return;
        done = true;
        clearTimer(idle);
        clearTimer(cap);
        onExpire(message);
    };
    const idleMessage = `wasm ${opts.label} made no progress for ${Math.round(inactivityMs / 1000)}s; worker terminated`;
    let idle: unknown = setTimer(() => expire(idleMessage), inactivityMs);
    const cap: unknown = setTimer(
        () => expire(`wasm ${opts.label} exceeded ${Math.round(maxMs / 60_000)} min; worker terminated`),
        maxMs,
    );
    return {
        touch() {
            if (done) return;
            clearTimer(idle);
            idle = setTimer(() => expire(idleMessage), inactivityMs);
        },
        clear() {
            if (done) return;
            done = true;
            clearTimer(idle);
            clearTimer(cap);
        },
    };
}
