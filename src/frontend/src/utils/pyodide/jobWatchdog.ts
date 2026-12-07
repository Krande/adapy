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
// A job still waiting for its turn (pyodide_converter.ts acquireJobSlot) is not watched at
// all: its watchdog starts once it has the worker.
//
// PHASES. Some steps are long and say nothing while they run: one Pyodide loadPackage of
// pandas + scipy posts a line when it starts and one when it ends, and a cold one on a busy CI
// runner went past 120 s in between -- the worker was healthy, and was killed. So the worker
// (pyodide_worker.js inPhase) names its long steps:
//   - {type: "phase", phase: {kind, label} | null}: the step it is in now (null: none);
//   - {type: "heartbeat", phase, elapsedMs}: posted by a timer while a phase is open. The timer
//     runs on the worker's event loop, so it beats only while the step is at an await (a
//     download, a wasm compile) and falls silent when the loop is blocked -- a hang.
// A heartbeat counts as life for ``heartbeatMs`` of its phase (``PHASE_BUDGETS``): past
// that, a download that never ends is stuck, and only real progress keeps the job alive. An
// "import" phase is one synchronous Python call that cannot beat at all, so it gets a longer
// window of silence instead. Everything else (the compute itself) keeps JOB_INACTIVITY_MS.
//
// ``JOB_MAX_MS`` is an absolute cap on top, much larger: a backstop for a job that keeps
// reporting while making no headway (a loop that logs). Two hours is far past any job the
// browser is given -- a bake is now the mesh and one case, the rest on request -- and short
// enough that a runaway one does not hold a worker for the rest of the session.

/** Silence after which a job is taken for hung and its worker terminated. */
export const JOB_INACTIVITY_MS = 120_000;

/** The most a job may run however much it reports. */
export const JOB_MAX_MS = 2 * 60 * 60 * 1000;

/** What the worker is doing in a long step: installing (awaits: it can beat) or importing
 *  (one synchronous Python call: it cannot). */
export type JobPhaseKind = "install" | "import";

export interface JobPhase {
    kind: JobPhaseKind;
    label: string;
}

export interface PhaseBudget {
    /** Silence after which a job in this phase is taken for hung. */
    inactivityMs: number;
    /** How long into the phase its heartbeats count as life; after that only progress does. */
    heartbeatMs: number;
}

export const PHASE_BUDGETS: Readonly<Record<JobPhaseKind, PhaseBudget>> = {
    // The heartbeat speaks for an install, so silence keeps the usual window (silence there
    // means the worker's event loop is blocked). Fifteen minutes of beats is room for a cold
    // install on a slow link; a download stalled for longer is stuck.
    install: {inactivityMs: JOB_INACTIVITY_MS, heartbeatMs: 15 * 60 * 1000},
    // A first import cannot beat (it holds the event loop), so it gets a longer window.
    import: {inactivityMs: 5 * 60 * 1000, heartbeatMs: 15 * 60 * 1000},
};

export interface JobWatchdog {
    /** The job (or its worker) said something: restart the inactivity timer. */
    touch(): void;
    /** The worker entered a phase (or left the last one: null). Counts as progress. */
    phase(phase: JobPhase | null): void;
    /** The worker's heartbeat, ``elapsedMs`` into ``phase``: life while within its budget. */
    heartbeat(phase: JobPhase, elapsedMs: number): void;
    /** Any message from the worker: a heartbeat, a phase change, or progress (touch). */
    hear(message: unknown): void;
    /** The job finished: no timer is left running. */
    clear(): void;
}

export interface JobWatchdogOptions {
    /** What the job is, for the message ("conversion", "plugin job", ...). */
    label: string;
    inactivityMs?: number;
    maxMs?: number;
    phaseBudgets?: Partial<Record<JobPhaseKind, PhaseBudget>>;
    /** The phase the worker is already in when the job is posted (pyodide_converter.ts tracks
     *  it): a job queued behind a background step is watched with that step's window from the
     *  start. Without it, a job posted while the prewarm is inside a long synchronous import (an
     *  "import" phase: no heartbeat, and the worker cannot even read the job's message yet) got
     *  the default window, never heard the phase message sent before it, and was killed after
     *  JOB_INACTIVITY_MS of a healthy import. */
    initialPhase?: JobPhase | null;
    /** Timer injection (tests). */
    setTimer?: (fn: () => void, ms: number) => unknown;
    clearTimer?: (handle: unknown) => void;
}

function isPhase(v: unknown): v is JobPhase {
    const p = v as JobPhase | null;
    return !!p && typeof p === "object" && (p.kind === "install" || p.kind === "import") && typeof p.label === "string";
}

function duration(ms: number): string {
    return ms >= 60_000 && ms % 60_000 === 0 ? `${ms / 60_000} min` : `${Math.round(ms / 1000)}s`;
}

/** Start watching a job; ``onExpire(message)`` fires once, when it has been silent for its
 * window (``inactivityMs``, or its phase's) or has run for ``maxMs``, and never after
 * ``clear()``. The message names the phase the job was in. */
export function startJobWatchdog(onExpire: (message: string) => void, opts: JobWatchdogOptions): JobWatchdog {
    const inactivityMs = opts.inactivityMs ?? JOB_INACTIVITY_MS;
    const maxMs = opts.maxMs ?? JOB_MAX_MS;
    const budgets: Record<JobPhaseKind, PhaseBudget> = {...PHASE_BUDGETS, ...opts.phaseBudgets};
    const setTimer = opts.setTimer ?? ((fn: () => void, ms: number) => setTimeout(fn, ms));
    const clearTimer = opts.clearTimer ?? ((h: unknown) => clearTimeout(h as ReturnType<typeof setTimeout>));
    let done = false;
    let current: JobPhase | null = isPhase(opts.initialPhase) ? {kind: opts.initialPhase.kind, label: opts.initialPhase.label} : null;
    // The phase whose heartbeats ran past their budget (and so no longer count), if any.
    let overran: JobPhase | null = null;
    let lastLine = "";
    // The last line heard since the current phase began ("" when none).
    let lineInPhase = "";
    const windowMs = () => (current ? budgets[current.kind].inactivityMs : inactivityMs);
    const expire = (message: string) => {
        if (done) return;
        done = true;
        clearTimer(idle);
        clearTimer(cap);
        onExpire(message);
    };
    const idleMessage = (ms: number) => {
        let where = "";
        if (overran) {
            where = ` in "${overran.label}" (still running after ${duration(budgets[overran.kind].heartbeatMs)})`;
        } else if (current) {
            where = ` in "${current.label}"`;
            // What the phase said last (a finished download and what is still downloading,
            // a failed one): the difference between a blocked link and a stuck install.
            if (lineInPhase && lineInPhase !== current.label) where += ` (last: "${lineInPhase}")`;
        } else if (lastLine) {
            where = ` after "${lastLine}"`;
        }
        return `wasm ${opts.label} made no progress for ${Math.round(ms / 1000)}s${where}; worker terminated`;
    };
    const arm = () => {
        const ms = windowMs();
        return setTimer(() => expire(idleMessage(ms)), ms);
    };
    let idle: unknown = arm();
    const cap: unknown = setTimer(
        () => expire(`wasm ${opts.label} exceeded ${Math.round(maxMs / 60_000)} min; worker terminated`),
        maxMs,
    );
    const touch = () => {
        if (done) return;
        clearTimer(idle);
        idle = arm();
    };
    const sameAs = (a: JobPhase | null, b: JobPhase | null) => !!a && !!b && a.kind === b.kind && a.label === b.label;
    const phase = (p: JobPhase | null) => {
        if (done) return;
        if (!sameAs(p, current)) {
            overran = null;
            lineInPhase = "";
        }
        current = p;
        touch();
    };
    const heartbeat = (p: JobPhase, elapsedMs: number) => {
        if (done) return;
        if (!sameAs(p, current)) {
            // A phase begun before this job was watched (a prewarm's install it waits behind).
            current = p;
            overran = null;
        }
        if (elapsedMs < budgets[p.kind].heartbeatMs) {
            touch();
        } else if (!overran) {
            // Beating, but for longer than any healthy step: from here only progress counts.
            overran = p;
        }
    };
    return {
        touch,
        phase,
        heartbeat,
        hear(message: unknown) {
            const m = message as {type?: unknown; phase?: unknown; elapsedMs?: unknown; message?: unknown} | null;
            if (m && m.type === "heartbeat" && isPhase(m.phase)) {
                heartbeat(m.phase, typeof m.elapsedMs === "number" ? m.elapsedMs : 0);
                return;
            }
            if (m && m.type === "phase") {
                phase(isPhase(m.phase) ? m.phase : null);
                return;
            }
            if (m && (m.type === "log" || m.type === "progress") && typeof m.message === "string" && m.message) {
                lastLine = m.message.length > 160 ? `${m.message.slice(0, 157)}...` : m.message;
                lineInPhase = lastLine;
            }
            touch();
        },
        clear() {
            if (done) return;
            done = true;
            clearTimer(idle);
            clearTimer(cap);
        },
    };
}
