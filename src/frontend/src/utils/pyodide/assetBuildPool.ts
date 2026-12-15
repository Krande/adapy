// How many Pyodide workers asset builds may use at once (pyodide_converter.ts `buildLanes`, the
// main worker included). Kept apart from the converter so the Sources tab can size its look-ahead
// by it without pulling the Pyodide launcher into its bundle.
//
// Each worker is a whole Pyodide runtime with the builder's wheels installed, and is recycled at
// ~1.4 GB of wasm heap (RECYCLE_HEAP_BYTES), so the pool is bounded by memory as much as by cores:
// half the cores, one worker per ~2 GB the browser reports (`navigator.deviceMemory`, which
// browsers cap at 8), never more than MAX_ASSET_BUILD_WORKERS.

/** The most workers asset builds ever use, whatever the machine. */
export const MAX_ASSET_BUILD_WORKERS = 4;

interface NavigatorHints {
    hardwareConcurrency?: number;
    deviceMemory?: number;
}

/** Workers for asset builds on this machine: at least one, at most MAX_ASSET_BUILD_WORKERS. */
export function assetBuildPoolSize(nav: NavigatorHints | undefined = globalThis.navigator as NavigatorHints | undefined): number {
    const cores = Number(nav?.hardwareConcurrency) || 4;
    const memoryGb = Number(nav?.deviceMemory) || 8;
    const byCores = Math.floor(cores / 2);
    const byMemory = Math.floor(memoryGb / 2);
    return Math.max(1, Math.min(MAX_ASSET_BUILD_WORKERS, byCores, byMemory));
}
