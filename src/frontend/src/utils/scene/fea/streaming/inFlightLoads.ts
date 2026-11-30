// FEA streaming: the loads still running, so a scene emptied under them can stop them.
//
// Owns: the set of FEA loads (loadWithDefaults) that have not finished. A load registers how to
// stop itself; `abortFeaLoads` stops every one. Without it, a result unloaded while its load ran
// (a bake shipping the mesh first, then more manifests for minutes) came back: the next manifest
// opened the result again on the scene just emptied, and nothing unchecked it in Storage.
//
// No three.js in this module or in anything it imports.

const loads = new Set<() => void>();

/** Register a running load by how to stop it; the returned function unregisters it. */
export function trackFeaLoad(stop: () => void): () => void {
    loads.add(stop);
    return () => void loads.delete(stop);
}

/** Stop every FEA load still running (the scene they would draw into is gone). */
export function abortFeaLoads(): void {
    const running = [...loads];
    loads.clear();
    for (const stop of running) stop();
}

/** How many FEA loads are running (tests). */
export function feaLoadsInFlight(): number {
    return loads.size;
}
