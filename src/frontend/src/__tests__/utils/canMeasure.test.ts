// When both viewports may be measured: with a model open, all of it loaded, and nothing unsaved that loading the
// model again could lose.
import assert from "node:assert/strict";
import {test} from "node:test";

await import("../fixtures/panelRealm");
const {whyNotMeasure} = await import("@/utils/viewCost/canMeasure");
const {useBulkLoadStore} = await import("@/state/bulkLoadStore");
const {useCellBuilderStore} = await import("@/state/cellBuilderStore");
const {useFeaSetupStore} = await import("@/state/feaSetup/feaSetupStore");
const {useModelState} = await import("@/state/modelState");
const {usePartitionStore} = await import("@/state/partition/partitionStore");
const {setActiveViewport} = await import("@/viewport/api/viewportApi");

test("each thing in the way is named, and with none the measurement may start", () => {
    assert.match(whyNotMeasure()!, /no 3D view/);
    const off = setActiveViewport({kind: "three", measurer: async () => ({})} as never);
    assert.match(whyNotMeasure()!, /Open a model first/);
    useModelState.getState().registerLoadedSourceName("a.glb");
    assert.equal(whyNotMeasure(), null);
    useBulkLoadStore.setState({active: true} as never);
    assert.match(whyNotMeasure()!, /Wait until everything is loaded/);
    useBulkLoadStore.setState({active: false} as never);
    type Settable = {setState(patch: object): void};
    for (const [store, unsaved, saved, said] of [
        [useCellBuilderStore, {active: true, dirty: true}, {active: false, dirty: false}, /in the builder first/],
        [usePartitionStore, {dirty: true}, {dirty: false}, /the partition first/],
        [useFeaSetupStore, {dirty: true}, {dirty: false}, /the analysis setup first/],
    ] as [Settable, object, object, RegExp][]) {
        store.setState(unsaved);
        assert.match(whyNotMeasure()!, said);
        store.setState(saved);
        assert.equal(whyNotMeasure(), null);
    }
    off();
});
