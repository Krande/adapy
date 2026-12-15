// The scheduling of a Sources-tab bulk load (loads.ts `loadSelection`): which nodes are prepared
// at once, and in which order their models go into the scene. Apart from loads.ts so it is
// testable without the scene and stores that module pulls in.

import { assetBuildPoolSize } from "@/utils/pyodide/assetBuildPool";

/** What the scheduler needs of a row's load control (loads.ts `AssetLoadControl`). */
export interface BulkLoadable<P, O extends BulkLoadOperation> {
    /** The network and build half of a load; touches nothing in the scene. */
    prepare: (op?: O) => Promise<P>;
    /** Put the prepared model into the scene; resolves when it is in, or the attempt failed. */
    load: (prepared?: Promise<P>, op?: O) => Promise<void>;
}

/** What the scheduler needs of the bulk load's operation: its cancel. */
export interface BulkLoadOperation {
    signal: AbortSignal;
}

/** How many nodes a bulk load prepares at once without asking (PREPARE_AHEAD + the one loading). */
const PREPARE_AHEAD = 3;

/** How many nodes of a bulk load are prepared at once: at least PREPARE_AHEAD + 1, and one more
 *  than the browser's asset-build workers, so none of them waits idle for the next node. */
export function prepareWindow(buildWorkers: number = assetBuildPoolSize()): number {
    return Math.max(PREPARE_AHEAD + 1, buildWorkers + 1);
}

/** THE NODES ARE PREPARED SIDE BY SIDE AND LOADED AS THEY ARE READY. Preparing a node is network
 *  and build work -- its delivery claim, and for a node not built yet a build that can take
 *  minutes, in the browser's asset-build workers or on the server's -- and nothing in it touches
 *  the scene, so up to `width` are prepared at once. The loads stay one at a time (several parsed
 *  at once held the main thread for all of them together), but take whichever prepared node
 *  finished first: one slow site no longer holds back the ones built after it. A failed prepare
 *  is loaded too -- its error surfaces in that node's own load. */
export async function loadAsPrepared<P, C extends BulkLoadable<P, O>, O extends BulkLoadOperation>(
    controls: readonly C[],
    op: O,
    width: number,
): Promise<void> {
    const inFlight = new Map<C, { prepared: Promise<P>; settled: Promise<C> }>();
    let next = 0;
    const fill = () => {
        while (next < controls.length && inFlight.size < width && !op.signal.aborted) {
            const control = controls[next++];
            const prepared = control.prepare(op);
            const settled = prepared.then(
                () => control,
                () => control,
            );
            inFlight.set(control, { prepared, settled });
        }
    };
    fill();
    while (inFlight.size) {
        // Cancelled from the toast: the rest of the batch is never asked for.
        if (op.signal.aborted) break;
        const ready = await Promise.race([...inFlight.values()].map((f) => f.settled));
        const { prepared } = inFlight.get(ready)!;
        inFlight.delete(ready);
        // The next node starts preparing while this one goes into the scene.
        fill();
        await ready.load(prepared, op);
    }
}
