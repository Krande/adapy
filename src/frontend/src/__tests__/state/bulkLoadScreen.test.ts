// The loading screen's state (state/bulkLoadStore): when it is up, and its progress counts.
import test from "node:test";
import assert from "node:assert/strict";

const {
    LOADING_SCREEN_MIN_MODELS,
    dismissBulkLoadScreen,
    loadingScreenShown,
    noteBulkLoadStep,
    setBulkLoadActive,
    useBulkLoadStore,
} = await import("@/state/bulkLoadStore");

const info = (total: number) => ({total, label: `${total} models · demo`, opKey: "op:1"});

test("up for large loads by default, every bulk load or none by choice, never for a load that cannot say its size", () => {
    const large = {active: true, total: LOADING_SCREEN_MIN_MODELS, dismissed: false};
    const small = {active: true, total: 3, dismissed: false};
    assert.equal(loadingScreenShown(large, "large"), true);
    assert.equal(loadingScreenShown(small, "large"), false);
    assert.equal(loadingScreenShown(small, "always"), true);
    assert.equal(loadingScreenShown(large, "never"), false);
    assert.equal(loadingScreenShown({...large, total: 0}, "always"), false, "no count: no screen");
    assert.equal(loadingScreenShown({...large, dismissed: true}, "always"), false);
    assert.equal(loadingScreenShown({...large, active: false}, "always"), false);
});

test("counts each model in or failed, and is reset by the load's end", () => {
    setBulkLoadActive(true, info(144));
    noteBulkLoadStep(true);
    noteBulkLoadStep(true);
    noteBulkLoadStep(false);
    let s = useBulkLoadStore.getState();
    assert.deepEqual([s.total, s.done, s.failed, s.opKey], [144, 2, 1, "op:1"]);
    dismissBulkLoadScreen();
    assert.equal(useBulkLoadStore.getState().dismissed, true);
    setBulkLoadActive(false);
    s = useBulkLoadStore.getState();
    assert.deepEqual([s.active, s.total, s.done, s.dismissed], [false, 0, 0, false]);
    noteBulkLoadStep(true);
    assert.equal(useBulkLoadStore.getState().done, 0, "no load running: nothing counted");
});

test("a load taking the session over with its own size starts the counts again; one without keeps them", () => {
    setBulkLoadActive(true, info(30));
    noteBulkLoadStep(true);
    setBulkLoadActive(true);
    assert.deepEqual([useBulkLoadStore.getState().total, useBulkLoadStore.getState().done], [30, 1]);
    setBulkLoadActive(true, info(50));
    assert.deepEqual([useBulkLoadStore.getState().total, useBulkLoadStore.getState().done], [50, 0]);
    setBulkLoadActive(false);
});
