// A sequence names the stored models it was recorded on, and the replay opens them: each read from
// storage before it plays, the recorded steps shown under that model's own id (read-only, nothing
// commits to it); one deleted or not readable here is said so and replays as recorded under the
// placeholder id; several models are each opened; a sequence without references replays as before;
// and closing it gives the user's own model back.
import assert from "node:assert/strict";
import {afterEach, beforeEach, test} from "node:test";

const {useCellBuilderStore} = await import("@/state/cellBuilderStore");
const {capabilities} = await import("@/services/capabilities");
const {builderModelChannel, SEQUENCE_MODEL_ID} = await import("@/state/animation/builderChannels");
const {SEQUENCE_FORMAT, SEQUENCE_FORMAT_V1, parseSequence, serialiseSequence} = await import("@/state/animation/animatedSequence");
const {isSequenceModel, setResolvedSequenceModels, sequenceModelsNotice, SEQUENCE_REPLAY_REFUSAL} = await import("@/state/animation/sequenceModel");
const S = await import("@/state/animation/sequences");
const {isReadOnly} = await import("@/components/viewer/cellbuilder/panel/chrome");

type Doc = import("@/state/animation/animatedSequence").AnimatedSequenceDoc;

const space = (name: string, x: number) => ({NAME: name, X: x, Y: 0, Z: 0, DX: 6, DY: 5, DZ: 3.5, INCLUDE: true});
const pdoc = (...spaces: ReturnType<typeof space>[]) => ({spaces, equipments: [], openings: [], systems: [], blueprint: {}}) as never;
const refA = {scope: "project:p1", modelId: "model-a", name: "Module A", revision: 3};
const refB = {scope: "project:p1", modelId: "model-b", name: "Module B", revision: 1};

function seqDoc(models?: (typeof refA)[]): Doc {
    const value = (ref: typeof refA, ...spaces: ReturnType<typeof space>[]) => ({name: ref.name, doc: pdoc(...spaces), revision: ref.revision, dirty: false, ref});
    return {
        format: SEQUENCE_FORMAT,
        name: "s",
        createdAt: "2026-01-01T00:00:00.000Z",
        duration: 10,
        range: null,
        camera: null,
        channels: {
            "builder-model": {
                label: "Model",
                initial: value(refA, space("Workshop", 0)),
                steps: [
                    {t: 2, value: value(refA, space("Workshop", 0), space("Store", 6))},
                    {t: 6, value: value(refB, space("Deck", 0))},
                ],
            },
        },
        ...(models ? {models} : {}),
    };
}

const fetchModel = capabilities.procedural.fetchModel;
let answers: Record<string, unknown> = {};
beforeEach(() => {
    answers = {};
    (capabilities.procedural as {fetchModel: unknown}).fetchModel = async ({modelId}: {modelId: string}) => answers[modelId] ?? {available: false};
    useCellBuilderStore.getState().loadFromDoc(pdoc(space("Mine", 0)));
    useCellBuilderStore.setState({active: {modelId: "mine", name: "My model", revision: 7}, dirty: true, past: [], future: []});
});
afterEach(() => {
    (capabilities.procedural as {fetchModel: unknown}).fetchModel = fetchModel;
    S.closeSequence();
    setResolvedSequenceModels([]);
});

test("a state of a stored model names it; a replay's own model is never named", () => {
    const v = builderModelChannel.capture()!;
    assert.equal(v.ref?.modelId, "mine");
    assert.equal(v.ref?.revision, 7);
    assert.equal(typeof v.ref?.scope, "string");
    useCellBuilderStore.setState({active: {modelId: "x", name: "x", revision: 1, replay: true}});
    assert.equal(builderModelChannel.capture()!.ref, undefined);
    useCellBuilderStore.setState({active: {modelId: SEQUENCE_MODEL_ID, name: "x", revision: 1}});
    assert.equal(builderModelChannel.capture()!.ref, undefined);
});

test("the models a sequence names: its own list and its model channel's, each once", () => {
    assert.deepEqual(S.sequenceModelRefs(seqDoc()).map((r) => r.modelId), ["model-a", "model-b"]);
    assert.deepEqual(S.sequenceModelRefs(seqDoc([refB])).map((r) => r.modelId), ["model-b", "model-a"]);
});

test("models survive a save and a parse; a file without them (or an @1 file) has none", () => {
    const back = parseSequence(serialiseSequence(seqDoc([refA, refB])));
    assert.deepEqual(back.models, [refA, refB]);
    assert.equal(parseSequence(serialiseSequence(seqDoc())).models, undefined);
    const old = parseSequence(JSON.stringify({...seqDoc(), format: SEQUENCE_FORMAT_V1}));
    assert.equal(old.models, undefined);
    // Malformed references are left out, not trusted.
    const bad = parseSequence(JSON.stringify({...seqDoc(), models: [{scope: 1, modelId: "x"}, "y", {scope: "s", modelId: "z", revision: "2"}]}));
    assert.deepEqual(bad.models, [{scope: "s", modelId: "z"}]);
});

test("opened models are read from storage: loaded, deleted, or not readable here", async () => {
    answers = {"model-a": {available: true, id: "model-a", name: "Module A (renamed)", revision: 5}, "model-b": {available: false, gone: true}};
    const resolved = await S.resolveSequenceModels(seqDoc());
    assert.deepEqual(resolved.map((m) => [m.ref.modelId, m.status, m.name, m.revision]), [
        ["model-a", "loaded", "Module A (renamed)", 5],
        ["model-b", "gone", undefined, undefined],
    ]);
    assert.match(sequenceModelsNotice(resolved)!, /"Module B" \(project:p1\) has been deleted: the replay shows it as recorded/);
    answers = {};
    const denied = await S.resolveSequenceModels(seqDoc());
    assert.ok(denied.every((m) => m.status === "unreadable"));
    assert.match(sequenceModelsNotice(denied)!, /cannot be read here/);
    (capabilities.procedural as {fetchModel: unknown}).fetchModel = async () => {
        throw new Error("offline");
    };
    assert.ok((await S.resolveSequenceModels(seqDoc())).every((m) => m.status === "unreadable"), "a failed read is not readable, not a crash");
});

test("replayed: each step under its opened model's own id, read-only, no commit; a missing one under the placeholder", async () => {
    answers = {"model-a": {available: true, name: "Module A", revision: 3}, "model-b": {available: false, gone: true}};
    const doc = seqDoc();
    S.loadSequence(doc, null, await S.resolveSequenceModels(doc));
    let s = useCellBuilderStore.getState();
    assert.deepEqual(s.active, {modelId: "model-a", name: "Module A", revision: 3, replay: true}, "the recorded model, opened");
    assert.ok(isSequenceModel(s.active) && isReadOnly(s), "read-only while it plays");
    let committed = 0;
    const commitModel = capabilities.procedural.commitModel;
    (capabilities.procedural as {commitModel: unknown}).commitModel = async () => {
        committed++;
        return {revision: 99};
    };
    try {
        assert.equal(await s.commit(), false);
        assert.equal(committed, 0, "nothing commits to the opened model");
        assert.equal(useCellBuilderStore.getState().conflict, SEQUENCE_REPLAY_REFUSAL);
        const id = Object.keys(s.cells)[0];
        s.renameCell(id, "Edited");
        assert.notEqual(useCellBuilderStore.getState().cells[id]?.name, "Edited", "no edit either");
    } finally {
        (capabilities.procedural as {commitModel: unknown}).commitModel = commitModel;
    }
    // The second model's step: it was deleted, so the recording is shown under the placeholder.
    S.sequencePlayer().show(7);
    await S.sequencePlayer().settled();
    s = useCellBuilderStore.getState();
    assert.equal(s.active?.modelId, SEQUENCE_MODEL_ID);
    assert.deepEqual(Object.values(s.cells).map((c) => c.name), ["Deck"]);
    assert.deepEqual(
        S.useSequences.getState().models.map((m) => m.status),
        ["loaded", "gone"],
    );
    assert.ok(S.useSequences.getState().modelsNotice);
    // Close: the user's own model back, editable.
    S.closeSequence();
    s = useCellBuilderStore.getState();
    assert.deepEqual(s.active, {modelId: "mine", name: "My model", revision: 7});
    assert.equal(isSequenceModel(s.active), false, "no longer a replay: the user's own, to edit and commit");
    assert.deepEqual(S.useSequences.getState().models, []);
});

test("several models are each opened and shown at their own steps", async () => {
    answers = {"model-a": {available: true, name: "Module A", revision: 3}, "model-b": {available: true, name: "Module B", revision: 1}};
    const doc = seqDoc();
    S.loadSequence(doc, null, await S.resolveSequenceModels(doc));
    assert.equal(useCellBuilderStore.getState().active?.modelId, "model-a");
    S.sequencePlayer().show(7);
    await S.sequencePlayer().settled();
    assert.deepEqual(useCellBuilderStore.getState().active, {modelId: "model-b", name: "Module B", revision: 1, replay: true});
});

test("loaded without its models resolved: read now, and shown again under them once they are", async () => {
    answers = {"model-a": {available: true, name: "Module A", revision: 3}};
    const doc = seqDoc();
    S.loadSequence(doc, null);
    assert.equal(useCellBuilderStore.getState().active?.modelId, SEQUENCE_MODEL_ID, "until they are read");
    await S.sequenceModelsReady();
    await S.sequencePlayer().settled();
    assert.equal(useCellBuilderStore.getState().active?.modelId, "model-a");
});

test("a sequence naming no model replays as before, under the placeholder", () => {
    const doc = seqDoc();
    const track = doc.channels["builder-model"];
    const strip = (v: unknown) => {
        const {ref: _ref, ...rest} = v as {ref?: unknown};
        return rest;
    };
    doc.channels["builder-model"] = {...track, initial: strip(track.initial), steps: track.steps.map((st) => ({...st, value: strip(st.value)}))};
    S.loadSequence(doc, null);
    assert.equal(useCellBuilderStore.getState().active?.modelId, SEQUENCE_MODEL_ID);
    assert.deepEqual(S.useSequences.getState().models, []);
});
