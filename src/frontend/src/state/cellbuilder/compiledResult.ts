/**
 * The compiled procedural result Topology Output is actually showing -- ONE source, covering
 * every way it got there, so a plugin (Mesh, Sesam FEM, the generated grid, a report) has one
 * seam to ask instead of three.
 *
 * WHY THIS EXISTS. `compileJob` (./jobsSlice.ts) is the last IN-VIEWER compile -- and only that:
 * after an automated run opens a model whose GLB was already built server-side, nothing compiled
 * in this viewer, so `compileJob` stays null even though a real, meshable result is on screen
 * (loaded by `viewResult`, from the Storage row / startup-model path). A browser build, the
 * opposite problem, DOES set `compileJob` -- to a `derivedKey` of `""`, which looks like "no
 * result" to a consumer keying off it rather than like the local-only build it is. Plugins that
 * used `compileJob.derivedKey` as "the current result's storage key" (Mesh, Sesam FEM, the
 * generated grid's `getAssetExtras` read) therefore worked for an in-viewer worker compile and
 * silently didn't for the other two.
 *
 * `resultOrigin` / `detailResultOrigin` (./jobsSlice.ts) are written at the one place each LOD's
 * result is actually loaded into the scene (`viewResult`, `runBrowserCompile`), not at "a compile
 * job finished" -- so they track what Output is SHOWING, independent of whether anything
 * compiled in this session. This module reads them; it owns no state of its own.
 */

import { useCellBuilderStore } from "./store";

/** What `currentCompiledResult` answers: the scene source name Output loaded, its server storage
 *  key (null for a browser build), and whether it is one (`local`). */
export interface CurrentCompiledResult {
    sourceName: string;
    storageKey: string | null;
    local: boolean;
}

/** The compiled procedural result Topology Output shows right now, or null while no result is
 *  loaded for the active model (e.g. a brand-new model, or after `hideResult`/`hideDetail`).
 *  `storageKey` is the GLB's server storage key -- a worker compile's own `derivedKey`, or the
 *  key a Storage row / an Excel-run startup model handed straight to `viewResult` -- null for a
 *  browser build (`local: true`), which was never uploaded and so has none. Prefers the
 *  SIMULATION result (what Mesh, Sesam FEM and the generated grid key off); falls back to the
 *  DETAIL result only while no simulation result is loaded. */
export function currentCompiledResult(): CurrentCompiledResult | null {
    const s = useCellBuilderStore.getState();
    if (s.resultSourceName && s.resultOrigin) {
        return { sourceName: s.resultSourceName, storageKey: s.resultOrigin.storageKey, local: s.resultOrigin.local };
    }
    if (s.detailSourceName && s.detailResultOrigin) {
        return { sourceName: s.detailSourceName, storageKey: s.detailResultOrigin.storageKey, local: s.detailResultOrigin.local };
    }
    return null;
}

/** Notified whenever `currentCompiledResult()` might answer differently -- a result loaded,
 *  hidden, or the active model changed (closing one clears both LODs' origins). Returns the
 *  unsubscribe. Skipped for a store update that touched neither LOD's source name or origin --
 *  the common case (a cell edit, a selection change, ...) -- so a subscriber is not re-asked to
 *  recompute an answer that could not have moved. */
export function subscribeCompiledResult(cb: (result: CurrentCompiledResult | null) => void): () => void {
    return useCellBuilderStore.subscribe((s, prev) => {
        if (
            s.resultSourceName === prev.resultSourceName &&
            s.resultOrigin === prev.resultOrigin &&
            s.detailSourceName === prev.detailSourceName &&
            s.detailResultOrigin === prev.detailResultOrigin
        ) {
            return;
        }
        cb(currentCompiledResult());
    });
}
