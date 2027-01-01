// The switch "smooth edges while moving" became one of three choices: what was stored is carried over.
import assert from "node:assert/strict";
import {test} from "node:test";

const memory = new Map<string, string>();
(globalThis as unknown as {localStorage: unknown}).localStorage = {
    getItem: (k: string) => memory.get(k) ?? null,
    setItem: (k: string, v: string) => void memory.set(k, v),
    removeItem: (k: string) => void memory.delete(k),
};

const {migratePerfState, usePerfStore} = await import("@/state/perfStore");

async function reloadedWith(version: number, state: Record<string, unknown>) {
    memory.set("ada-perf", JSON.stringify({version, state}));
    usePerfStore.setState({nativeMsaa: "off"});
    // (a page that loads starts from the defaults)
    usePerfStore.setState(usePerfStore.getInitialState(), true);
    memory.set("ada-perf", JSON.stringify({version, state}));
    await usePerfStore.persist.rehydrate();
    return usePerfStore.getState() as unknown as Record<string, unknown>;
}

test("on becomes always, everything else when still, and the old key goes", async () => {
    for (const [old, now] of [[true, "always"], [false, "still"], ["yes", "still"], [null, "still"]] as const) {
        const state = migratePerfState({nativeMsaaWhileMoving: old, antialias: false}, 3);
        assert.deepEqual(state, {nativeMsaa: now, antialias: false}, String(old));
        const page = await reloadedWith(3, {nativeMsaaWhileMoving: old});
        assert.equal(page.nativeMsaa, now, String(old));
        assert.ok(!("nativeMsaaWhileMoving" in page));
        assert.ok(!memory.get("ada-perf")!.includes("nativeMsaaWhileMoving"));
    }
    assert.equal((await reloadedWith(3, {})).nativeMsaa, "still", "nothing stored");
    assert.equal((await reloadedWith(1, {nativeMsaaWhileMoving: true})).nativeMsaa, "always", "from an older version");
});

test("a choice is kept over a reload; a stored value that is none is the default", async () => {
    for (const v of ["off", "still", "always"]) assert.equal((await reloadedWith(4, {nativeMsaa: v})).nativeMsaa, v);
    for (const v of ["8x", 4, null, true]) assert.equal((await reloadedWith(4, {nativeMsaa: v})).nativeMsaa, "still", String(v));
});
