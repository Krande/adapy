// Many models into the scene as ONE bulk load: what the Sources tab's "Load all" and the Storage
// panel's share. The camera goes to the load's view (or frames the first model) and stays there; the
// models are downloaded and prepared side by side, and put into the scene one at a time in the order
// they are ready -- several parsed at once was the main thread held for all of them together. The
// scheduling and its bounds are bulkLoad.ts's.
import type { Operation } from "@/services/operationTracking";
import { noteBulkLoadStep } from "@/state/bulkLoadStore";
import { beginBulkLoad, endBulkLoad, type LoadingView } from "@/utils/scene/loadingView";
import { loadClock, loadPhase, timedPhase } from "@/utils/scene/loadTimeline";
import { dropPrefetchedModels, peekPrefetchedModel, prefetchModel } from "@/utils/scene/modelPrefetch";
import { downloadStoredModel } from "@/utils/scene/storedBlob";
import { beginGlbPreparing, dropPreparedGlbs, glbPreparingAvailable, prepareGlbAhead } from "@/viewport/native/glbPrepare";
import { isNativeViewportActive } from "@/viewport/native/nativeModel";
import {
    bulkLoadWidth,
    ByteBudget,
    claimedAhead,
    DOWNLOAD_AHEAD_BYTES,
    downloadedAhead,
    heldPlaces,
    loadAsPrepared,
    PREPARED_AHEAD_BYTES,
    PREPARED_PER_FILE_BYTE,
    preparedAhead,
    prepareWindow,
    UNKNOWN_MODEL_BYTES,
    type BulkLoadable,
} from "./bulkLoad";

/** Where a prepared model's bytes are. */
export interface BulkModel {
    /** Its address, and the name its bytes are kept under when they are downloaded ahead. */
    url: string;
    headers?: Record<string, string>;
    /** It lies in the viewer's own storage, and is downloaded by its key. */
    stored?: { readonly scope: string; readonly key: string };
    /** Its size in bytes, where it is known: what the models downloaded ahead are budgeted by. */
    glbSize?: number;
}

export interface BulkLoadOptions<P extends BulkModel, C extends BulkLoadable<P, Operation>> {
    scope: string;
    /** What the loading view is kept under. */
    project: string;
    /** What is loaded, on the loading screen. */
    label: string;
    controls: readonly C[];
    op: Operation;
    /** A model's name in the load's timings. */
    idOf: (control: C) => string;
    /** Whether the model is in the scene once its `load` has ended. */
    arrived: (control: C) => boolean;
    /** The camera, as `beginBulkLoad` takes it. */
    camera?: { view?: LoadingView | null; save?: boolean; hold?: boolean };
}

export async function runBulkLoad<P extends BulkModel, C extends BulkLoadable<P, Operation>>(
    { scope, project, label, controls, op, idOf, arrived, camera }: BulkLoadOptions<P, C>,
): Promise<void> {
    const session = beginBulkLoad(scope, project, {
        ...camera,
        progress: {total: controls.length, label, opKey: op.key},
    });
    const began = loadClock();
    // Each model is downloaded as part of preparing it (bulkLoad.ts `downloadedAhead`): the window
    // below bounds how many downloads run, the budget what the models held ahead weigh.
    const ahead = new Set<string>();
    const budget = new ByteBudget(DOWNLOAD_AHEAD_BYTES);
    // A model's claim and build are counted apart from the model it then holds (bulkLoad.ts
    // `claimedAhead`): a reply waited for does not take a place a model could be prepared in.
    const window = prepareWindow();
    const claims = new ByteBudget(window);
    const held = new ByteBudget(heldPlaces(window));
    // The WebGPU viewport takes a model prepared for its renderer in a worker (glbPrepare.ts): made
    // from the downloaded file while the models before it go in, so the main thread only uploads.
    const prepared = new ByteBudget(PREPARED_AHEAD_BYTES);
    const endPreparing = beginGlbPreparing();
    const preparesAhead = () => isNativeViewportActive() && glbPreparingAvailable();
    const downloaded = controls.map((control) => preparedAhead<P, C, Operation>(
        downloadedAhead<P, C, Operation>(
            claimedAhead<P, C, Operation>(
                {
                    ...control,
                    prepare: (o?: Operation) => timedPhase("prepare", idOf(control), () => control.prepare(o)),
                    load: async (p?: Promise<P>, o?: Operation) => {
                        await timedPhase("insert", idOf(control), () => control.load(p, o));
                        noteBulkLoadStep(arrived(control));
                    },
                },
                { claims, held },
            ),
            {
                budget,
                bytesOf: (p) => p.glbSize,
                download: async (p, o) => {
                    ahead.add(p.url);
                    const {stored} = p;
                    await timedPhase("download", idOf(control), () =>
                        prefetchModel(
                            p.url,
                            stored
                                ? {download: () => downloadStoredModel(stored.scope, stored.key, o?.signal)}
                                : {headers: p.headers, signal: o?.signal},
                        ),
                    );
                },
            },
        ),
        {
            budget: prepared,
            bytesOf: (p) => (preparesAhead() ? (p.glbSize ?? UNKNOWN_MODEL_BYTES) * PREPARED_PER_FILE_BYTE : undefined),
            prepare: async (p) => {
                const glb = await peekPrefetchedModel(p.url);
                if (glb) await prepareGlbAhead(p.url, glb, idOf(control));
            },
        },
    ));
    try {
        // Prepared side by side and put into the scene one at a time in the order they are ready
        // (bulkLoad.ts).
        await loadAsPrepared<P, C, Operation>(downloaded, op, bulkLoadWidth(window));
    } finally {
        // Cancelled part-way, or a model already in the scene: bytes nobody loaded are let go.
        dropPrefetchedModels(ahead);
        dropPreparedGlbs(ahead);
        endPreparing();
        endBulkLoad(session);
        loadPhase("bulk", began, `${label}`);
    }
}
