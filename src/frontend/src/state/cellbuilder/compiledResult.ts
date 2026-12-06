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
 * `resultKey` / `detailKey` (./jobsSlice.ts) are written at the one place each LOD's result is
 * actually loaded into the scene (`viewResult`, `runBrowserCompile`), not at "a compile job
 * finished" -- so they track what Output is SHOWING, independent of whether anything compiled in
 * this session. They are also what an animated sequence records to show the same result again
 * (state/animation/builderChannels.ts) -- this module derives `storageKey`/`local` from the same
 * two fields rather than keeping a second, parallel pair that could drift out of step with them.
 * It reads them; it owns no state of its own.
 */

import { useCellBuilderStore } from "./store";

/** What `currentCompiledResult` answers: the scene source name Output loaded, its server storage
 *  key (null for a browser build), and whether it is one (`local`). */
export interface CurrentCompiledResult {
    sourceName: string;
    storageKey: string | null;
    local: boolean;
}

/** `resultKey`/`detailKey` (./jobsSlice.ts) fold "no result", "a browser build" and "a server
 *  key" into one `string | null` (`null` / `""` / the key); this expands that back out to the
 *  `{storageKey, local}` shape `CurrentCompiledResult` carries. */
function originOfKey(key: string | null): { storageKey: string | null; local: boolean } | null {
    if (key === null) return null;
    return key === "" ? { storageKey: null, local: true } : { storageKey: key, local: false };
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
    const resultOrigin = originOfKey(s.resultKey);
    if (s.resultSourceName && resultOrigin) {
        return { sourceName: s.resultSourceName, storageKey: resultOrigin.storageKey, local: resultOrigin.local };
    }
    const detailOrigin = originOfKey(s.detailKey);
    if (s.detailSourceName && detailOrigin) {
        return { sourceName: s.detailSourceName, storageKey: detailOrigin.storageKey, local: detailOrigin.local };
    }
    return null;
}

/** Notified whenever `currentCompiledResult()` might answer differently -- a result loaded,
 *  hidden, or the active model changed (closing one clears both LODs' keys). Returns the
 *  unsubscribe. Skipped for a store update that touched neither LOD's source name or key --
 *  the common case (a cell edit, a selection change, ...) -- so a subscriber is not re-asked to
 *  recompute an answer that could not have moved. */
export function subscribeCompiledResult(cb: (result: CurrentCompiledResult | null) => void): () => void {
    return useCellBuilderStore.subscribe((s, prev) => {
        if (
            s.resultSourceName === prev.resultSourceName &&
            s.resultKey === prev.resultKey &&
            s.detailSourceName === prev.detailSourceName &&
            s.detailKey === prev.detailKey
        ) {
            return;
        }
        cb(currentCompiledResult());
    });
}
