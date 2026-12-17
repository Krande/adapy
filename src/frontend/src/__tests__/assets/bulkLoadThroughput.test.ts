// A bulk load is a pipeline, not a queue: the models go into the scene one at a time, and the
// network half of the next ones (claim, build, download) runs meanwhile. With the window and the
// byte budget the Sources tab loads with (bulkLoad.ts), a load of many models must take about as
// long as putting them into the scene takes, not that plus every model's preparation in turn.
// Measured on a clock the test advances: no wall time.
import assert from "node:assert/strict";
import { test } from "node:test";

import {
    ByteBudget,
    DOWNLOAD_AHEAD_BYTES,
    downloadedAhead,
    loadAsPrepared,
    PREPARED_AHEAD_BYTES,
    PREPARED_PER_FILE_BYTE,
    preparedAhead,
    prepareWindow,
    UNKNOWN_MODEL_BYTES,
    type BulkLoadable,
    type BulkLoadOperation,
} from "@/components/asset_browser/assetsTab/bulkLoad";

const MiB = 1024 * 1024;

/** A clock that moves only when everything is waiting on it: `sleep` waits `units` of it, `run`
 *  advances it until `work` has ended and answers how long that took. */
function virtualClock() {
    let now = 0;
    let waiting: { at: number; wake: () => void }[] = [];
    const settled = () => new Promise((r) => setImmediate(r));
    return {
        sleep: (units: number) => new Promise<void>((wake) => waiting.push({ at: now + units, wake })),
        run: async (work: Promise<unknown>): Promise<number> => {
            let ended = false;
            void work.finally(() => (ended = true));
            for (await settled(); !ended; await settled()) {
                assert.ok(waiting.length, "the load waits on something that never comes");
                now = Math.min(...waiting.map((w) => w.at));
                const due = waiting.filter((w) => w.at <= now);
                waiting = waiting.filter((w) => w.at > now);
                for (const w of due) w.wake();
            }
            await work;
            return now;
        },
    };
}

type Prepared = { bytes?: number };
type Control = BulkLoadable<Prepared, BulkLoadOperation>;

/** What a model's steps take, in units of the clock: its claim and build, its download, and the
 *  main thread putting it into the scene. Preparing one is several times the insert. */
const PREPARE = 6;
const DOWNLOAD = 2;
const INSERT = 1;

/** Bulk-load `sizes.length` models of those sizes with the Sources tab's window and `budget`. */
async function bulkLoad(sizes: readonly (number | undefined)[], budget = new ByteBudget(DOWNLOAD_AHEAD_BYTES)) {
    const clock = virtualClock();
    const now = { preparing: 0, inserting: 0 };
    const peak = { preparing: 0, inserting: 0, held: 0 };
    let loaded = 0;
    const controls = sizes.map((bytes) =>
        downloadedAhead<Prepared, Control, BulkLoadOperation>(
            {
                prepare: async () => {
                    peak.preparing = Math.max(peak.preparing, ++now.preparing);
                    await clock.sleep(PREPARE);
                    return { bytes };
                },
                load: async (prepared) => {
                    await prepared;
                    peak.inserting = Math.max(peak.inserting, ++now.inserting);
                    await clock.sleep(INSERT);
                    now.inserting--;
                    loaded++;
                },
            },
            {
                budget,
                bytesOf: (p) => p.bytes,
                download: async () => {
                    peak.held = Math.max(peak.held, budget.inUse);
                    await clock.sleep(DOWNLOAD);
                    now.preparing--;
                },
            },
        ),
    );
    const op = { signal: new AbortController().signal };
    const took = await clock.run(loadAsPrepared<Prepared, Control, BulkLoadOperation>(controls, op, prepareWindow(1)));
    return { took, peak, loaded };
}

test("the window of models held ahead fits the byte budget, known sizes or not", () => {
    const window = prepareWindow(1);
    assert.ok(
        DOWNLOAD_AHEAD_BYTES >= window * UNKNOWN_MODEL_BYTES,
        `a window of ${window} models of unknown size (${UNKNOWN_MODEL_BYTES / MiB} MiB each) must not wait on the ${DOWNLOAD_AHEAD_BYTES / MiB} MiB budget`,
    );
});

test("a bulk load takes about as long as its inserts: the preparation runs beside them", async () => {
    // A few MB as a rule, tens of MB now and then, and some of unknown size.
    const sizes = Array.from({ length: 48 }, (_, i) => (i % 8 === 5 ? 40 * MiB : i % 8 === 2 ? undefined : 4 * MiB));
    const { took, peak, loaded } = await bulkLoad(sizes);
    assert.equal(loaded, sizes.length);
    assert.equal(peak.inserting, 1, "the scene takes one model at a time");
    assert.equal(peak.preparing, prepareWindow(1), "the whole window is prepared side by side");
    assert.ok(peak.held <= DOWNLOAD_AHEAD_BYTES, `held ${peak.held / MiB} MiB ahead`);
    // One after the other it is every model's preparation and insert in turn.
    const inTurn = sizes.length * (PREPARE + DOWNLOAD + INSERT);
    const fed = sizes.length * INSERT + 2 * (PREPARE + DOWNLOAD);
    assert.ok(took <= fed, `took ${took} units; the inserts alone are ${sizes.length * INSERT}, one model after the other is ${inTurn}`);
});

test("models heavier than the budget allows side by side still load, as many at once as fit", async () => {
    // Five fit the budget at once, not the window's eight: slower, but never one at a time.
    const each = Math.floor(DOWNLOAD_AHEAD_BYTES / 5);
    const sizes = Array.from({ length: 30 }, () => each);
    const { took, peak, loaded } = await bulkLoad(sizes);
    assert.equal(loaded, sizes.length);
    assert.ok(peak.held <= DOWNLOAD_AHEAD_BYTES);
    const inTurn = sizes.length * (PREPARE + DOWNLOAD + INSERT);
    assert.ok(took <= inTurn / 2, `took ${took} units of the ${inTurn} that one model after the other takes`);
});

// --- the WebGPU viewport: models prepared for the renderer in workers ---------------------------
//
// Reading a model (parse, feature edges, meshlets) is several times uploading it. Read on the main
// thread, as `loadGlb` does, the scene's one-at-a-time insert is the read AND the upload of every
// model in turn. Prepared in workers (`preparedAhead`), the reads run beside each other and beside
// the uploads, and the main thread's share is the uploads alone.

const READ = 4;
const UPLOAD = 1;
/** Cached builds: the network half of a node is short beside the read. */
const CLAIM = 2;
const FETCH = 1;

/** Bulk-load models of `sizes` into a scene that takes prepared models, `workers` workers reading
 *  them (0: every model is read on the main thread, as before). The scene has no frame until its
 *  first model is in, as an empty scene has none: a model cannot be prepared before that. */
async function nativeBulkLoad(sizes: readonly number[], workers: number, budget = new ByteBudget(PREPARED_AHEAD_BYTES)) {
    const clock = virtualClock();
    const now = { reading: 0, inserting: 0, mainBusy: 0 };
    const peak = { reading: 0, inserting: 0, held: 0 };
    const count = { direct: 0, uploaded: 0, uploadsBesideReads: 0, mainThread: 0 };
    let framed = false;
    // The pool: `workers` reads at once, in the order asked.
    const queue: (() => void)[] = [];
    const read = async () => {
        if (now.reading >= workers) await new Promise<void>((go) => queue.push(go));
        peak.reading = Math.max(peak.reading, ++now.reading);
        await clock.sleep(READ);
        now.reading--;
        queue.shift()?.();
    };
    const parked = new Map<number, () => void>();
    const controls = sizes.map((bytes, index) => {
        let blob: Promise<void> | null = null;
        const control: Control = {
            prepare: async () => {
                await clock.sleep(CLAIM + FETCH);
                return { bytes };
            },
            load: async (prepared) => {
                await prepared;
                peak.inserting = Math.max(peak.inserting, ++now.inserting);
                // A model whose turn comes before there is a frame is not prepared at all.
                parked.delete(index);
                // Its blob, when one is being made, is waited for off the main thread.
                if (blob) await blob;
                if (blob && now.reading) count.uploadsBesideReads++;
                const onMain = (blob ? 0 : READ) + UPLOAD;
                if (blob) count.uploaded++;
                else count.direct++;
                count.mainThread += onMain;
                await clock.sleep(onMain);
                now.inserting--;
                if (!framed) {
                    framed = true;
                    for (const start of parked.values()) start();
                    parked.clear();
                }
            },
        };
        if (!workers) return control;
        return preparedAhead<Prepared, Control, BulkLoadOperation>(control, {
            budget,
            bytesOf: (p) => (p.bytes ?? UNKNOWN_MODEL_BYTES) * PREPARED_PER_FILE_BYTE,
            prepare: async () => {
                peak.held = Math.max(peak.held, budget.inUse);
                // No frame yet: this model's turn must not wait for a blob (glbPrepare.ts).
                if (!framed) return void parked.set(index, () => (blob = read()));
                blob = read();
                await blob;
            },
        });
    });
    const op = { signal: new AbortController().signal };
    const took = await clock.run(loadAsPrepared<Prepared, Control, BulkLoadOperation>(controls, op, prepareWindow(1)));
    return { took, peak, count };
}

test("models prepared in workers: the reads run beside the uploads, and the main thread only uploads", async () => {
    const sizes = Array.from({ length: 48 }, (_, i) => (i % 8 === 5 ? 40 * MiB : 4 * MiB));
    const WORKERS = 4;
    const onMain = await nativeBulkLoad(sizes, 0);
    const inWorkers = await nativeBulkLoad(sizes, WORKERS);
    assert.equal(onMain.count.direct, sizes.length);
    // Only the model that establishes the scene's frame is read on the main thread.
    assert.equal(inWorkers.count.direct, 1, "models read on the main thread");
    assert.equal(inWorkers.count.uploaded, sizes.length - 1);
    assert.equal(inWorkers.peak.inserting, 1, "the scene takes one model at a time");
    assert.equal(inWorkers.peak.reading, WORKERS, "every worker reads at once");
    assert.ok(inWorkers.count.uploadsBesideReads > sizes.length / 2, `only ${inWorkers.count.uploadsBesideReads} models were uploaded while others were being read`);
    assert.equal(inWorkers.count.mainThread, READ + sizes.length * UPLOAD, "the main thread's share is the uploads, and the first model's read");
    assert.ok(inWorkers.peak.held <= PREPARED_AHEAD_BYTES);
    // As long as the reads take spread over the workers, plus the uploads: not every read in turn.
    const fed = sizes.length * (UPLOAD + READ / WORKERS) + 2 * (CLAIM + FETCH + READ);
    assert.ok(inWorkers.took <= fed, `took ${inWorkers.took} units; read on the main thread it is ${onMain.took}`);
    assert.ok(inWorkers.took <= onMain.took / 2, `took ${inWorkers.took} of the ${onMain.took} units that reading on the main thread takes`);
});

test("prepared models heavier than their budget allows side by side still load, without piling up", async () => {
    // A prepared model is counted at several times its file: three of these fit the budget at once.
    const each = Math.floor(PREPARED_AHEAD_BYTES / PREPARED_PER_FILE_BYTE / 3);
    const sizes = Array.from({ length: 24 }, () => each);
    const { took, peak, count } = await nativeBulkLoad(sizes, 4);
    assert.equal(count.direct + count.uploaded, sizes.length);
    assert.ok(peak.held <= PREPARED_AHEAD_BYTES, `held ${peak.held / MiB} MiB of prepared models`);
    assert.ok(peak.reading <= 3, `${peak.reading} models were being prepared at once: more than the budget holds`);
    assert.ok(took <= (sizes.length * (READ + UPLOAD)) / 2, `took ${took} units`);
});

test("a window of prepared models of unknown size fits their budget", () => {
    const window = prepareWindow(1);
    assert.ok(PREPARED_AHEAD_BYTES >= window * UNKNOWN_MODEL_BYTES * PREPARED_PER_FILE_BYTE, "a window of models of unknown size must not wait on the prepared budget");
});