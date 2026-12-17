// Where a model load's time goes, as User Timing measures: `ada-load:<phase>`, with the model's
// name as the detail. They show up in the browser's Performance panel (the "Timings" track) and
// are read back with `performance.getEntriesByType("measure")`, so a slow bulk load can be split
// into its waits (build, download) and its main-thread work (parse, upload, bookkeeping) without a
// rebuild. One `performance.measure` per phase: cheap enough to stay on.
//
// No three.js and no stores: the Sources tab and both viewports import it.

const canMeasure = typeof performance !== "undefined" && typeof performance.measure === "function";

/** The clock the phases are measured on. */
export function loadClock(): number {
    return typeof performance !== "undefined" ? performance.now() : Date.now();
}

/** Record that `phase` of loading `model` ran from `start` (a `loadClock()` reading) until now. */
export function loadPhase(phase: string, start: number, model?: string): void {
    if (!canMeasure) return;
    try {
        performance.measure(`ada-load:${phase}`, {start, end: performance.now(), ...(model ? {detail: model} : {})});
    } catch {
        // A clock that went backwards, or a browser without the options form: timings are optional.
    }
}

/** Run `work` as `phase` of loading `model`; the phase is recorded whether it resolves or throws. */
export async function timedPhase<T>(phase: string, model: string | undefined, work: () => Promise<T>): Promise<T> {
    const start = loadClock();
    try {
        return await work();
    } finally {
        loadPhase(phase, start, model);
    }
}
