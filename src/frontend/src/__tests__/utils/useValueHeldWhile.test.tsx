// A value held back while a batch is running (utils/react/useValueHeldWhile.ts): the Scene tree
// takes its rows a few times during a bulk load instead of once per model, and always ends on the
// latest. Mounted for real with react-dom/client over a minimal DOM (fixtures/miniDom).
import assert from "node:assert/strict";
import { mock, test } from "node:test";

const dom = await import("../fixtures/miniDom");
await import("../fixtures/panelRealm");

const React = (await import("react")).default;
const { act } = await import("react");
const { createRoot } = await import("react-dom/client");
const { holdDelay, useValueHeldWhile } = await import("@/utils/react/useValueHeldWhile");
const { setBulkLoadActive, useBulkLoadStore } = await import("@/state/bulkLoadStore");

const HOLD_MS = 400;

test("a held value is let through at the end of its interval, or at once when that has passed", () => {
    assert.equal(holdDelay(1000, 0, 1500), 500, "shown at 0: the next goes through at 1500");
    assert.equal(holdDelay(5000, 0, 1500), 0, "long since: at once");
    assert.equal(holdDelay(1000, 1000, 1500), 1500);
    // A clock that jumped back never holds a value longer than one interval.
    assert.equal(holdDelay(10, 5000, 1500), 1500);
});

test("the bulk-load flag is a store a panel can subscribe to, and only changes when it changes", () => {
    let changes = 0;
    const off = useBulkLoadStore.subscribe(() => changes++);
    setBulkLoadActive(true);
    setBulkLoadActive(true);
    assert.equal(useBulkLoadStore.getState().active, true);
    setBulkLoadActive(false);
    assert.equal(changes, 2);
    off();
});

test("without a hold the value passes straight through; held, it arrives a few times and ends on the latest", async (t) => {
    // Time is the test's own: the hook reads `clock`, and its timers fire only in `advance`. On the
    // real clock the hook's first interval is measured from the start of the process, so where the
    // burst below fell in an interval depended on how long the process took to get here.
    let clock = 10_000;
    const now = () => clock;
    mock.timers.enable({ apis: ["setTimeout"] });
    t.after(() => mock.timers.reset());
    const advance = (ms: number) =>
        act(async () => {
            clock += ms;
            mock.timers.tick(ms);
        });

    const seen: number[] = [];
    const Probe = ({ value, hold }: { value: number; hold: boolean }) => {
        const shown = useValueHeldWhile(value, hold, HOLD_MS, now);
        if (seen[seen.length - 1] !== shown) seen.push(shown);
        return null;
    };
    const el = dom.miniDocument.createElement("div");
    const root = createRoot(el as unknown as Element);
    const show = (value: number, hold: boolean) => act(async () => root.render(React.createElement(Probe, { value, hold })));

    await show(1, false);
    await show(2, false);
    assert.deepEqual(seen, [1, 2], "not held: each value at once");

    // Held, and nothing was let through for longer than the interval: no wait.
    await show(3, true);
    await advance(0);
    assert.deepEqual(seen, [1, 2, 3], "the first held change goes through once the interval allows");

    // A burst of changes right after a value was let through is not drawn one by one.
    for (const v of [4, 5, 6, 7]) {
        await advance(HOLD_MS / 10);
        await show(v, true);
    }
    assert.deepEqual(seen, [1, 2, 3], "changes inside the interval wait");
    await advance(HOLD_MS - 4 * (HOLD_MS / 10) - 1);
    assert.deepEqual(seen, [1, 2, 3], "until the interval since the last one let through has passed");
    await advance(1);
    assert.deepEqual(seen, [1, 2, 3, 7], "one update for the burst, and it is the latest value");
    await advance(HOLD_MS * 2);
    assert.deepEqual(seen, [1, 2, 3, 7], "and nothing more follows it");

    // The hold ends: whatever is latest is shown in that same render.
    await show(8, true);
    await show(9, false);
    assert.equal(seen[seen.length - 1], 9);
    await advance(HOLD_MS * 2);
    assert.deepEqual(seen, [1, 2, 3, 7, 9], "no stale value arrives after the hold ended");
    await act(async () => root.unmount());
});
