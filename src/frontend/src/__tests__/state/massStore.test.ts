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
const {useSelectedObjectStore} = await import("@/state/useSelectedObjectStore");
const {useLineageStore} = await import("@/state/lineageStore");
const store = () => M.useMassOverlayStore.getState();

/** A minimal lineage CAD entry -- just enough of `LoadedCad` for `massTakeoffNow` to read. */
function fakeCadEntry(assemblyGuid: string, fileName: string, metadataByName: Map<string, unknown>) {
    return {
        assemblyGuid,
        cad: {fileName, root: null, nameToGuid: new Map(), guidToName: new Map(), metadataByName},
        fea: [],
    };
}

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

test("massTakeoffNow: a selection that resolves to no names is scoped (not the whole model), not treated as no selection", () => {
    // A selection exists (`hasActiveSelection` true -- something is in `selectedObjects`) but
    // nothing in the scene can resolve it to a name (no matching lineage entry/loaded group is
    // set up here at all, so `selectedObjectNames()` comes back empty). The bug this guards:
    // `massTakeoffNow` used to treat an empty NAME set the same as "nothing selected" and fell
    // back to the whole model's take-off -- `scoped` came back false.
    useSelectedObjectStore.setState({selectedObjects: new Map([[{} as never, new Set(["range-1"])]])});
    try {
        const t = M.massTakeoffNow();
        assert.equal(t.scoped, true, "a selection the scene could not name is still a selection");
        assert.equal(t.totalMass, 0);
        for (const c of t.categories) assert.equal(c.count, 0);
    } finally {
        useSelectedObjectStore.setState({selectedObjects: new Map()});
    }
});

test("massTakeoffNow: no selection at all falls back to the whole model (scoped: false)", () => {
    useSelectedObjectStore.setState({selectedObjects: new Map()});
    const t = M.massTakeoffNow();
    assert.equal(t.scoped, false);
});

test("massTakeoffNow: a companion/compare copy of the same model is not summed on top of the primary", () => {
    // Two lineage entries (two different assembly guids, two different file names -- exactly
    // what a compare/side-by-side companion load produces) carrying the SAME object name and
    // mass: the model loaded twice. Without de-duping by name, the overlay's total doubled.
    const meta = {mass: 1000, cog: [1, 2, 3], type: "Shape"};
    const primary = fakeCadEntry("guid-primary", "modelA.glb", new Map([["pump1", meta]]));
    const companion = fakeCadEntry("guid-companion", "modelA-companion.glb", new Map([["pump1", {...meta}]]));
    useLineageStore.setState({
        entries: new Map([
            ["guid-primary", primary],
            ["guid-companion", companion],
        ]),
    } as never);
    try {
        const t = M.massTakeoffNow();
        assert.equal(t.totalMass, 1000); // once, in kg -- not 2000 (the companion summed on top)
    } finally {
        useLineageStore.setState({entries: new Map()} as never);
    }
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
