// The builder's sequence channels, on the real builder store: the model read as its document and put
// back from it without an undo step, a recorded step per edit, a browser-built result's key filled
// in when it was stored, and the view put back as its fields (no compile started).
import assert from "node:assert/strict";
import {beforeEach, test} from "node:test";

const {useCellBuilderStore} = await import("@/state/cellBuilderStore");
const {builderModelChannel, builderResultChannel, builderViewChannel, describeModelChange, SEQUENCE_MODEL_ID, captureBuilderSession, restoreBuilderSession} = await import("@/state/animation/builderChannels");
const {SequenceRecorder} = await import("@/state/animation/animatedSequence");

const space = (name: string, x: number) => ({NAME: name, X: x, Y: 0, Z: 0, DX: 6, DY: 5, DZ: 3.5, INCLUDE: true});
const doc = (...spaces: ReturnType<typeof space>[]) => ({spaces, equipments: [], openings: [], systems: [], blueprint: {}}) as never;

beforeEach(() => {
    useCellBuilderStore.getState().loadFromDoc(doc());
    useCellBuilderStore.setState({active: {modelId: "m", name: "Two-storey module", revision: 0}, past: [], future: []});
});

test("the model is read as its document and put back from it, with no undo step", () => {
    useCellBuilderStore.getState().loadFromDoc(doc(space("Workshop", 0), space("Store", 6)));
    useCellBuilderStore.setState({active: {modelId: "m", name: "Two-storey module", revision: 0}});
    const two = builderModelChannel.capture()!;
    assert.equal(two.name, "Two-storey module");
    assert.deepEqual((two.doc as unknown as {spaces: {NAME: string}[]}).spaces.map((s) => s.NAME).sort(), ["Store", "Workshop"]);
    builderModelChannel.apply(null);
    assert.equal(Object.keys(useCellBuilderStore.getState().cells).length, 0, "no model: no cells");
    builderModelChannel.apply(two);
    const names = Object.values(useCellBuilderStore.getState().cells).map((c) => c.name).sort();
    assert.deepEqual(names, ["Store", "Workshop"]);
    assert.equal(useCellBuilderStore.getState().past.length, 0, "not an edit: nothing to undo");
    // Shown as a session of its own (the builder draws a model only for one), not a stored model.
    assert.deepEqual(useCellBuilderStore.getState().active, {modelId: SEQUENCE_MODEL_ID, name: "Two-storey module", revision: 0});
    assert.equal(describeModelChange(two, {name: "x", doc: doc(space("Workshop", 0))}), "+1 space");
});

test("an edit through the store is a recorded step", () => {
    const rec = new SequenceRecorder(
        {now: () => 0, onFrame: () => () => {}, viewShot: () => null},
        {name: "t", hz: 30, smoothing: 0, tolerance: 0.01, camera: false},
        [builderModelChannel],
    );
    useCellBuilderStore.getState().loadFromDoc(doc(space("Workshop", 0)));
    const seq = rec.stop();
    assert.equal(seq.channels["builder-model"].steps.length, 1);
    assert.equal((seq.channels["builder-model"].initial as {doc: {spaces: unknown[]}}).doc.spaces.length, 0);
});

test("a result built in the browser takes the key it was stored under, from the step that showed it", () => {
    const steps = [
        {t: 1, value: {sim: "", detail: null}},
        {t: 1.4, value: {sim: "compiled/abc.glb", detail: null}},
        {t: 3, value: {sim: null, detail: null}},
    ];
    const out = builderResultChannel.finalize!({initial: {sim: null, detail: null}, steps});
    assert.deepEqual(out.steps.map((s) => [s.t, s.value.sim]), [[1, "compiled/abc.glb"], [3, null]]);
});

test("the view is put back as its fields: switching to a result view starts no compile", () => {
    let compiles = 0;
    useCellBuilderStore.setState({compilePreview: async () => void compiles++} as never);
    const before = builderViewChannel.capture();
    builderViewChannel.apply({...before, repMode: "simulation", cellsVisible: false});
    assert.equal(useCellBuilderStore.getState().repMode, "simulation");
    assert.equal(useCellBuilderStore.getState().cellsVisible, false);
    assert.equal(compiles, 0);
    builderViewChannel.apply(before);
    assert.equal(useCellBuilderStore.getState().repMode, before.repMode);
});

test("a replayed model takes no edit, no undo and no commit, and says why", async () => {
    const {SEQUENCE_REPLAY_REFUSAL} = await import("@/state/animation/sequenceModel");
    const {capabilities} = await import("@/services/capabilities");
    const {isReadOnly} = await import("@/components/viewer/cellbuilder/panel/chrome");
    useCellBuilderStore.setState({past: [{} as never]});
    builderModelChannel.apply({name: "Replayed", doc: doc(space("A", 0)), revision: 0, dirty: true});
    const s = useCellBuilderStore.getState();
    const id = Object.keys(s.cells)[0];
    s.renameCell(id, "Renamed");
    assert.equal(useCellBuilderStore.getState().cells[id].name, "A", "an edit is refused");
    useCellBuilderStore.getState().undo();
    assert.equal(useCellBuilderStore.getState().past.length, 1, "the user's own undo stack is left alone");
    const commitModel = capabilities.procedural.commitModel;
    let committed = 0;
    (capabilities.procedural as {commitModel: unknown}).commitModel = async () => {
        committed++;
        return {revision: 1};
    };
    try {
        assert.equal(await useCellBuilderStore.getState().commit(), false);
        assert.equal(committed, 0, "nothing goes to the server");
        assert.equal(useCellBuilderStore.getState().conflict, SEQUENCE_REPLAY_REFUSAL);
    } finally {
        (capabilities.procedural as {commitModel: unknown}).commitModel = commitModel;
    }
    assert.equal(isReadOnly(useCellBuilderStore.getState()), true, "the panel is read-only");
});

test("the selection and the hidden cells are put back by name: a model put back has new cell ids", () => {
    useCellBuilderStore.getState().loadFromDoc(doc(space("Workshop", 0), space("Store", 6)));
    const byName = (n: string) => Object.values(useCellBuilderStore.getState().cells).find((c) => c.name === n)!.id;
    useCellBuilderStore.setState({selectedCellIds: [byName("Store")], selection: {kind: "cell", cellId: byName("Store")}, hiddenCellIds: [byName("Workshop")]});
    const view = builderViewChannel.capture();
    assert.deepEqual([view.selectedCells, view.selectionCell, view.hiddenCells], [["Store"], "Store", ["Workshop"]]);
    const model = builderModelChannel.capture()!;
    // Put back from its document: new ids, the same cells still picked and hidden.
    builderModelChannel.apply({...model, name: "Replayed"});
    let s = useCellBuilderStore.getState();
    assert.notEqual(byName("Store"), view.selectedCellIds[0], "new ids");
    assert.deepEqual([s.selectedCellIds, s.selection?.cellId, s.hiddenCellIds], [[byName("Store")], byName("Store"), [byName("Workshop")]]);
    // The view's own step, recorded with the old ids, finds the cells by name.
    useCellBuilderStore.setState({selectedCellIds: [], selection: null, hiddenCellIds: []});
    builderViewChannel.apply(view);
    s = useCellBuilderStore.getState();
    assert.deepEqual([s.selectedCellIds, s.selection?.cellId, s.hiddenCellIds], [[byName("Store")], byName("Store"), [byName("Workshop")]]);
});

test("a model recorded with no session is shown with none, never under the user's own model", () => {
    useCellBuilderStore.setState({active: {modelId: "mine", name: "My model", revision: 3}});
    builderModelChannel.apply({name: null, doc: doc(space("A", 0))});
    assert.equal(useCellBuilderStore.getState().active, null);
    assert.deepEqual(Object.values(useCellBuilderStore.getState().cells).map((c) => c.name), ["A"]);
});

test("the user's own session is given back when a sequence is closed", () => {
    useCellBuilderStore.getState().loadFromDoc(doc(space("Mine", 0)));
    useCellBuilderStore.setState({active: {modelId: "mine", name: "My model", revision: 3}, dirty: true});
    const session = captureBuilderSession();
    builderModelChannel.apply({name: "Replayed", doc: doc(space("A", 0), space("B", 6)), revision: 0, dirty: false});
    assert.equal(useCellBuilderStore.getState().active?.name, "Replayed");
    restoreBuilderSession(session);
    const s = useCellBuilderStore.getState();
    assert.deepEqual(s.active, {modelId: "mine", name: "My model", revision: 3});
    assert.equal(s.dirty, true);
    assert.deepEqual(Object.values(s.cells).map((c) => c.name), ["Mine"]);
});