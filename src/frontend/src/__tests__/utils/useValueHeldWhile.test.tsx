// A value held back while a batch is running (utils/react/useValueHeldWhile.ts): the Scene tree
// takes its rows a few times during a bulk load instead of once per model, and always ends on the
// latest. Mounted for real with react-dom/client over a minimal DOM (fixtures/miniDom).
import assert from "node:assert/strict";
import { test } from "node:test";

const dom = await import("../fixtures/miniDom");
await import("../fixtures/panelRealm");

const React = (await import("react")).default;
const { act } = await import("react");
const { createRoot } = await import("react-dom/client");
const { holdDelay, useValueHeldWhile } = await import("@/utils/react/useValueHeldWhile");
const { setBulkLoadActive, useBulkLoadStore } = await import("@/state/bulkLoadStore");

const sleep = (ms: number) => new Promise((r) => setTimeout(r, ms));
/** Long enough that a burst of renders on a slow machine still falls inside one interval. */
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

test("without a hold the value passes straight through; held, it arrives a few times and ends on the latest", async () => {
    const seen: number[] = [];
    const Probe = ({ value, hold }: { value: number; hold: boolean }) => {
        const shown = useValueHeldWhile(value, hold, HOLD_MS);
        if (seen[seen.length - 1] !== shown) seen.push(shown);
        return null;
    };
    const el = dom.miniDocument.createElement("div");
    const root = createRoot(el as unknown as Element);
    const show = (value: number, hold: boolean) => act(async () => root.render(React.createElement(Probe, { value, hold })));

    await show(1, false);
    await show(2, false);
    assert.deepEqual(seen, [1, 2], "not held: each value at once");

    // Held: a burst of changes inside one interval is not drawn one by one.
    await show(3, true);
    await act(async () => sleep(HOLD_MS * 1.5));
    assert.deepEqual(seen, [1, 2, 3], "the first held change goes through once the interval allows");
    for (const v of [4, 5, 6, 7]) await show(v, true);
    assert.deepEqual(seen, [1, 2, 3], "changes inside the interval wait");
    await act(async () => sleep(HOLD_MS * 2));
    assert.deepEqual(seen, [1, 2, 3, 7], "one update for the burst, and it is the latest value");

    // The hold ends: whatever is latest is shown in that same render.
    await show(8, true);
    await show(9, false);
    assert.equal(seen[seen.length - 1], 9);
    await act(async () => sleep(HOLD_MS * 1.5));
    assert.equal(seen[seen.length - 1], 9, "no stale value arrives after the hold ended");
    await act(async () => root.unmount());
});
