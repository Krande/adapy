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

/** How many nodes a bulk load prepares at once without asking (PREPARE_AHEAD + the one loading).
 *
 *  SEVEN, NOT THREE, BECAUSE THE MAIN THREAD IS THE BOTTLENECK. Putting a model into the scene
 *  holds the main thread for a few hundred ms, and every step of a node's preparation (its claim,
 *  its build, the summary, the download) continues only when the thread is free -- so one node's
 *  chain of four or five requests advances about one step per model loaded, however fast the
 *  server answers. With four chains the scene took models faster than they arrived: measured on a
 *  144-model load of cached builds, the time lost outside the scene's own work was about 8 s with
 *  four and 6 s with eight. What bounds memory is not this count but the bytes held (`ByteBudget`
 *  below). */
const PREPARE_AHEAD = 7;

/** How many nodes of a bulk load are prepared at once: at least PREPARE_AHEAD + 1, and one more
 *  than the browser's asset-build workers, so none of them waits idle for the next node. */
export function prepareWindow(buildWorkers: number = assetBuildPoolSize()): number {
    return Math.max(PREPARE_AHEAD + 1, buildWorkers + 1);
}

/** The bytes a bulk load may hold downloaded ahead of the scene. A model is a few MB as a rule and
 *  tens of MB now and then: a window of nodes bounds the count, this bounds what they weigh. */
export const DOWNLOAD_AHEAD_BYTES = 256 * 1024 * 1024;

/** What a model of unknown size is counted as (a `mesh` claim has no build summary to say). */
export const UNKNOWN_MODEL_BYTES = 16 * 1024 * 1024;

/** A budget of bytes held at once, taken in the order asked. `take` resolves with the release
 *  once the bytes fit -- or at once when nothing is held, so a model larger than the whole budget
 *  still loads, alone. A release is good once; later calls do nothing. */
export class ByteBudget {
    private held = 0;
    private readonly waiting: { bytes: number; grant: () => void }[] = [];

    constructor(readonly limit: number) {}

    /** Bytes held now. */
    get inUse(): number {
        return this.held;
    }

    /** `signal` aborted: the wait ends at once (nothing is counted, the release does nothing) --
     *  whoever was waiting goes on to find its own work cancelled. */
    take(bytes: number, signal?: AbortSignal): Promise<() => void> {
        const size = Math.max(0, bytes);
        if (signal?.aborted) return Promise.resolve(() => undefined);
        return new Promise((resolve) => {
            let granted = false;
            const entry = {
                bytes: size,
                grant: () => {
                    granted = true;
                    signal?.removeEventListener("abort", onAbort);
                    this.held += size;
                    let released = false;
                    resolve(() => {
                        if (released) return;
                        released = true;
                        this.held -= size;
                        this.drain();
                    });
                },
            };
            const onAbort = () => {
                if (granted) return;
                const at = this.waiting.indexOf(entry);
                if (at >= 0) this.waiting.splice(at, 1);
                resolve(() => undefined);
                this.drain();
            };
            signal?.addEventListener("abort", onAbort, { once: true });
            this.waiting.push(entry);
            this.drain();
        });
    }

    /** Grant from the front for as long as the next one fits: in order, so a large model is not
     *  overtaken for ever by small ones. */
    private drain(): void {
        while (this.waiting.length && (this.held === 0 || this.held + this.waiting[0].bytes <= this.limit)) {
            this.waiting.shift()!.grant();
        }
    }
}

/** How many nodes of a bulk load hold a model at once (downloading, downloaded, prepared for the
 *  renderer, waiting for their turn into the scene): twice the window.
 *
 *  A COUNT ONLY SO THAT SMALL MODELS DO NOT ALL DOWNLOAD AT ONCE; what the models held may weigh
 *  is bounded in bytes (`DOWNLOAD_AHEAD_BYTES`, `PREPARED_AHEAD_BYTES`). With one window of them
 *  the workers that prepare models were out of work for a third of a 144-model load: of eight
 *  places three were downloading, three being prepared and two waiting for their turn. */
export function heldPlaces(window: number = prepareWindow()): number {
    return 2 * window;
}

/** How many nodes a bulk load has in hand at once: `window` being claimed and built,
 *  `heldPlaces` holding a model, and `window` claimed and waiting for a place among those. */
export function bulkLoadWidth(window: number = prepareWindow()): number {
    return 2 * window + heldPlaces(window);
}

/** `control`, with its claim and build counted apart from the model it then holds.
 *
 *  A NODE'S CLAIM MUST NOT OCCUPY A PLACE THAT COULD HOLD A MODEL. The claim, the build request
 *  and the build's summary are three round trips that hold nothing; the download and the
 *  renderer's preparation are what the memory bounds are for. While one window counted both, about
 *  two places in five were waiting for a reply from the server (measured on a 144-model load of
 *  cached builds), and the workers that prepare models stood idle for half the load.
 *
 *  `claims`: how many nodes are claimed and built at once -- what bounds the builds asked for, as
 *  the window did. `held`: how many nodes hold a model, from before its download until its load
 *  has ended. Both are counted in nodes (`take(1)`). */
export function claimedAhead<P, C extends BulkLoadable<P, O>, O extends BulkLoadOperation>(
    control: C,
    opts: { claims: ByteBudget; held: ByteBudget },
): C {
    let release: (() => void) | null = null;
    return {
        ...control,
        prepare: async (op?: O) => {
            const claimed = await opts.claims.take(1, op?.signal);
            let prepared: P;
            try {
                prepared = await control.prepare(op);
            } finally {
                claimed();
            }
            release = await opts.held.take(1, op?.signal);
            return prepared;
        },
        load: async (prepared?: Promise<P>, op?: O) => {
            try {
                await control.load(prepared, op);
            } finally {
                release?.();
            }
        },
    };
}

/** `control`, with its model downloaded as part of preparing it. A NODE IS "PREPARED" ONCE ITS
 *  MODEL'S BYTES ARE HERE, not once its URL is known: the models go into the scene one at a time,
 *  and a download that only started at a model's turn left the network idle while the model before
 *  it was parsed. The bytes are counted against `budget` from before the download starts until the
 *  model's load has ended (in the scene, failed or cancelled), so the window of nodes prepared at
 *  once bounds how many downloads run and the budget bounds what is held.
 *
 *  `bytesOf`: the model's size where it is known. `download` must not reject for a failed
 *  download (the load then fetches the model itself and reports the failure). */
export function downloadedAhead<P, C extends BulkLoadable<P, O>, O extends BulkLoadOperation>(
    control: C,
    opts: { budget: ByteBudget; bytesOf: (prepared: P) => number | undefined; download: (prepared: P, op?: O) => Promise<void> },
): C {
    let release: (() => void) | null = null;
    return {
        ...control,
        prepare: async (op?: O) => {
            const prepared = await control.prepare(op);
            release = await opts.budget.take(opts.bytesOf(prepared) ?? UNKNOWN_MODEL_BYTES, op?.signal);
            try {
                await opts.download(prepared, op);
            } catch (err) {
                release();
                throw err;
            }
            return prepared;
        },
        load: async (prepared?: Promise<P>, op?: O) => {
            try {
                await control.load(prepared, op);
            } finally {
                release?.();
            }
        },
    };
}

/** The bytes a bulk load may hold as models PREPARED for the renderer ahead of the scene (the
 *  WebGPU viewport: viewport/native/glbPrepare.ts), counted apart from the files they were made
 *  from. A prepared model is about four times its file. */
export const PREPARED_AHEAD_BYTES = 512 * 1024 * 1024;

/** What a prepared model is counted as, in sizes of its file: its size is known only once it is
 *  made, and by then it is held. */
export const PREPARED_PER_FILE_BYTE = 4;

/** `control`, with its model prepared for the renderer as part of preparing it: work on another
 *  thread, which like the download runs while the models before it go into the scene. What is
 *  prepared is counted against `budget` from before the work starts until the model's load has
 *  ended, so models waiting for their turn cannot pile up.
 *
 *  `bytesOf`: what the prepared model is counted as; undefined when this model is not prepared
 *  ahead at all (another viewport, a module that cannot). `prepare` must not reject, and may
 *  resolve before the model is prepared when the load must not wait for it. */
export function preparedAhead<P, C extends BulkLoadable<P, O>, O extends BulkLoadOperation>(
    control: C,
    opts: { budget: ByteBudget; bytesOf: (prepared: P) => number | undefined; prepare: (prepared: P, op?: O) => Promise<void> },
): C {
    let release: (() => void) | null = null;
    return {
        ...control,
        prepare: async (op?: O) => {
            const prepared = await control.prepare(op);
            const bytes = opts.bytesOf(prepared);
            if (bytes === undefined) return prepared;
            release = await opts.budget.take(bytes, op?.signal);
            if (op?.signal.aborted) return prepared;
            try {
                await opts.prepare(prepared, op);
            } catch {
                // Not prepared: the load reads the file itself.
            }
            return prepared;
        },
        load: async (prepared?: Promise<P>, op?: O) => {
            try {
                await control.load(prepared, op);
            } finally {
                release?.();
            }
        },
    };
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
