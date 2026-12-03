// The mass overlay's own store: the include ticks persist per browser in localStorage (never the
// doc), defaulting to "on" for a category never touched; `enabled` (the overlay itself) is
// session-only. Mirrors `kindVisibilityStore.test.ts`'s fake-localStorage setup.
import assert from "node:assert/strict";
import {beforeEach, test} from "node:test";

const memory = new Map<string, string>();
const fakeLocalStorage = {
    getItem: (k: string) => memory.get(k) ?? null,
    setItem: (k: string, v: string) => void memory.set(k, String(v)),
    removeItem: (k: string) => void memory.delete(k),
};
(globalThis as unknown as Record<string, unknown>).localStorage = fakeLocalStorage;
(globalThis as unknown as Record<string, unknown>).window = {localStorage: fakeLocalStorage};

const M = await import("@/state/massStore");
const store = () => M.useMassOverlayStore.getState();

beforeEach(() => {
    memory.clear();
    M.useMassOverlayStore.setState({enabled: false, included: {}});
});

test("massIncluded: on for a category never touched, off once explicitly unticked, back on once reticked", () => {
    assert.equal(M.massIncluded("plates"), true);
    store().setIncluded("plates", false);
    assert.equal(M.massIncluded("plates"), false);
    assert.equal(M.massIncluded("beams"), true, "a different category is untouched");
    store().setIncluded("plates", true);
    assert.equal(M.massIncluded("plates"), true);
});

test("setIncluded(key, true) drops the entry rather than storing it -- a category never touched and one reticked read the same", () => {
    store().setIncluded("equipment", false);
    assert.ok("equipment" in store().included);
    store().setIncluded("equipment", true);
    assert.ok(!("equipment" in store().included), "back to the untouched shape");
});

test("the include ticks persist under their own localStorage key, enabled does not", () => {
    store().setIncluded("designMasses", false);
    store().setEnabled(true);
    const raw = memory.get(M.MASS_OVERLAY_STORAGE_KEY);
    assert.ok(raw, "written to localStorage under its own key");
    assert.match(raw!, /"designMasses":false/);
    assert.doesNotMatch(raw!, /enabled/, "enabled is not part of the persisted shape");
});

test("toggle() flips enabled", () => {
    assert.equal(store().enabled, false);
    store().toggle();
    assert.equal(store().enabled, true);
    store().toggle();
    assert.equal(store().enabled, false);
});

test("a blocked/missing localStorage never throws", () => {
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
        assert.doesNotThrow(() => store().setIncluded("beams", false));
        assert.equal(M.massIncluded("beams"), false, "still works in memory for this page");
    } finally {
        (globalThis as unknown as Record<string, unknown>).localStorage = real;
    }
});
