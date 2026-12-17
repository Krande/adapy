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
