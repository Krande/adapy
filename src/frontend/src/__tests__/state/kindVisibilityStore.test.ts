// Topology Input's per-kind "Show" toggles: remembered in localStorage per browser, never in the
// doc, and defaulting to "on" for a key that was never touched (or did not exist yet the last
// time this browser saved).
import assert from "node:assert/strict";
import {beforeEach, test} from "node:test";

const memory = new Map<string, string>();
const fakeLocalStorage = {
    getItem: (k: string) => memory.get(k) ?? null,
    setItem: (k: string, v: string) => void memory.set(k, String(v)),
    removeItem: (k: string) => void memory.delete(k),
};
(globalThis as unknown as Record<string, unknown>).localStorage = fakeLocalStorage;
// `legacyAwareStorage` (the store's own, same as groundGridStore.ts) reads `window.localStorage`,
// not the bare global -- a plain Node test has no `window` at all, so it needs one too.
(globalThis as unknown as Record<string, unknown>).window = {localStorage: fakeLocalStorage};

const K = await import("@/state/kindVisibilityStore");
const store = () => K.useKindVisibilityStore.getState();

beforeEach(() => {
    memory.clear();
    K.useKindVisibilityStore.setState({kindVisibility: {}});
});

test("kindVisible: on for a key never touched, off once explicitly turned off, back on once turned back on", () => {
    assert.equal(K.kindVisible("equipment"), true);
    store().setKindVisible("equipment", false);
    assert.equal(K.kindVisible("equipment"), false);
    assert.equal(K.kindVisible("opening"), true, "a different key is untouched");
    store().setKindVisible("equipment", true);
    assert.equal(K.kindVisible("equipment"), true);
});

test("setKindVisible(key, true) drops the entry rather than storing it -- a kind never touched and one turned back on read the same", () => {
    store().setKindVisible("equipment", false);
    assert.ok("equipment" in store().kindVisibility);
    store().setKindVisible("equipment", true);
    assert.ok(!("equipment" in store().kindVisibility), "back to the untouched shape, so a NEW kind added later still defaults to on");
});

test("persisted under its own key, in this browser's localStorage, never the doc", () => {
    store().setKindVisible("loads", false);
    const raw = memory.get(K.KIND_VISIBILITY_STORAGE_KEY);
    assert.ok(raw, "written to localStorage under its own key");
    assert.match(raw!, /"loads":false/);
});

test("a blocked/missing localStorage never throws -- the choice just lasts this page", () => {
    const real = (globalThis as unknown as {localStorage: Storage}).localStorage;
    (globalThis as unknown as Record<string, unknown>).localStorage = {
        getItem: () => {
            throw new Error("blocked");
        },
        setItem: () => {
            throw new Error("blocked");
        },
        removeItem: () => {
            throw new Error("blocked");
        },
    };
    try {
        assert.doesNotThrow(() => store().setKindVisible("equipment", false));
        assert.equal(K.kindVisible("equipment"), false, "still works in memory for this page");
    } finally {
        (globalThis as unknown as Record<string, unknown>).localStorage = real;
    }
});
