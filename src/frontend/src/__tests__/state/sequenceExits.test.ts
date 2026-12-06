// A sequence leaves nothing behind, whichever way it is left: the Sequences tab's or the Timeline's
// ✕ (closeSequence), the builder's Close on the replayed model, a clear of the scene (Remove all),
// opening another sequence -- its camera (gizmo and path), its clock track (the transport bar) and
// looking through its camera go; the user's own camera stays. And a shell's starter space the user
// never built on is neither recorded nor shown on replay.
import assert from "node:assert/strict";
import {afterEach, beforeEach, test} from "node:test";

const {useCellBuilderStore} = await import("@/state/cellBuilderStore");
const {playbackClock} = await import("@/state/playbackClock");
const {useSceneCameras, addCamera, setLookThrough, SEQUENCE_CAMERA_PREFIX} = await import("@/state/animation/sceneCameras");
const {SEQUENCE_FORMAT, SEQUENCE_CLOCK_TRACK} = await import("@/state/animation/animatedSequence");
const {notifySceneCleared} = await import("@/plugins/sceneCleared");
const {setBuilderDefaults} = await import("@/state/cellbuilder/builderDefaults");
const ST = await import("@/state/animation/starterCells");
const S = await import("@/state/animation/sequences");

type Doc = import("@/state/animation/animatedSequence").AnimatedSequenceDoc;

const shot = (x: number) => ({position: [x, -10, 5] as [number, number, number], target: [0, 0, 0] as [number, number, number], fovDeg: 45});
const space = (name: string, x: number, extra: Record<string, unknown> = {}) => ({NAME: name, X: x, Y: 0, Z: 0, DX: 6, DY: 5, DZ: 3.5, INCLUDE: true, ...extra});
const STARTER = {NAME: "Space1", X: 0, Y: 0, Z: 0, DX: 10, DY: 10, DZ: 3, STRUCTURE_NAME: "Structure1"};
const pdoc = (spaces: unknown[], more: Record<string, unknown> = {}) => ({spaces, equipments: [], openings: [], systems: [], blueprint: {}, ...more}) as never;

function seq(name = "s"): Doc {
    const model = (spaces: unknown[]) => ({name: "Module", doc: pdoc(spaces), revision: 1, dirty: false});
    return {
        format: SEQUENCE_FORMAT,
        name,
        createdAt: "2026-01-01T00:00:00.000Z",
        duration: 10,
        range: null,
        camera: {name: `${name} camera`, shot: shot(0), keys: [{id: "k1", t: 0, shot: shot(0), interp: "smooth"}, {id: "k2", t: 10, shot: shot(20), interp: "smooth"}] as never},
        channels: {
            "builder-model": {label: "Model", initial: model([{...STARTER, INCLUDE: true}]), steps: [{t: 2, value: model([{...STARTER, INCLUDE: true}, space("Workshop", 0)])}]},
        },
    };
}

const sequenceCameras = () => useSceneCameras.getState().doc.cameras.filter((c) => c.id.startsWith(SEQUENCE_CAMERA_PREFIX));
let userCamera = "";

beforeEach(() => {
    useSceneCameras.setState({doc: {cameras: [], length: 10}, activeId: null, selectedId: null});
    userCamera = addCamera(shot(5), "My camera");
    useCellBuilderStore.getState().loadFromDoc(pdoc([space("Mine", 0)]));
    useCellBuilderStore.setState({active: {modelId: "mine", name: "My model", revision: 2}, past: [], future: []});
    ST.setSequenceStarterSpaces([]);
});
afterEach(() => {
    S.closeSequence();
    setBuilderDefaults(null);
});

function assertCleared(label: string): void {
    assert.deepEqual(sequenceCameras(), [], `${label}: no sequence camera (gizmo, path)`);
    assert.equal(playbackClock.hasTrack(SEQUENCE_CLOCK_TRACK), false, `${label}: the sequence's clock track is gone`);
    assert.equal(playbackClock.state().duration <= 10 + 1e-9, true, `${label}: what is left on the clock is the user's camera's, not the sequence's length`);
    assert.equal(S.useSequences.getState().loaded, null, `${label}: nothing on the clock`);
    assert.ok(useSceneCameras.getState().doc.cameras.some((c) => c.id === userCamera), `${label}: the user's own camera stays`);
    assert.ok(!useSceneCameras.getState().activeId?.startsWith(SEQUENCE_CAMERA_PREFIX), `${label}: not looking through it`);
}

function open(name = "s"): void {
    S.loadSequence(seq(name), null, []);
    assert.equal(sequenceCameras().length, 1, "the sequence put its camera in");
    assert.ok(playbackClock.state().tracks > 0, "and its track on the clock");
    // Lock to view on the sequence camera, as playing it does.
    setLookThrough(sequenceCameras()[0].id);
}

test("the Sequences tab's / the Timeline's ✕ (closeSequence)", () => {
    open();
    S.closeSequence();
    assertCleared("✕");
    assert.equal(useCellBuilderStore.getState().active?.modelId, "mine", "the user's own model back");
});

test("the builder's Close on the replayed model ends the sequence, and the user's model comes back", () => {
    open();
    assert.equal(useCellBuilderStore.getState().active?.modelId, "sequence:model");
    useCellBuilderStore.getState().close();
    assertCleared("Close");
    assert.equal(useCellBuilderStore.getState().active?.modelId, "mine");
});

test("a clear of the scene (Remove all) ends it, and does not put the user's model back", () => {
    open();
    notifySceneCleared({reason: "remove all", replacing: false, overlaysRemoved: true});
    assertCleared("Remove all");
    assert.equal(useCellBuilderStore.getState().active, null, "Remove all means empty");
    assert.deepEqual(Object.keys(useCellBuilderStore.getState().cells), []);
});

test("a load that replaces the scene, or a clear while a step is put back, does not end it", () => {
    open();
    notifySceneCleared({reason: "replace", replacing: true, overlaysRemoved: false});
    assert.notEqual(S.useSequences.getState().loaded, null);
});

test("opening another sequence replaces the first: one sequence camera, then none", () => {
    open("first");
    S.loadSequence(seq("second"), null, []);
    assert.equal(sequenceCameras().length, 1);
    assert.equal(sequenceCameras()[0].name, "second camera");
    S.closeSequence();
    assertCleared("another sequence, then ✕");
});

test("with no camera of the user's, nothing is left on the clock: the transport bar hides", () => {
    useSceneCameras.setState({doc: {cameras: [], length: 10}, activeId: null, selectedId: null});
    S.loadSequence(seq(), null, []);
    assert.ok(playbackClock.state().tracks > 0);
    S.closeSequence();
    assert.equal(playbackClock.state().tracks, 0);
    assert.deepEqual(useSceneCameras.getState().doc.cameras, []);
    userCamera = addCamera(shot(5), "My camera"); // for afterEach's own close
});

test("a sequence camera left in the scene some other way is removed on close too", () => {
    open();
    useSceneCameras.setState((s) => ({doc: {...s.doc, cameras: [...s.doc.cameras, {...s.doc.cameras[0], id: `${SEQUENCE_CAMERA_PREFIX}stray`}]}}));
    S.closeSequence();
    assertCleared("stray");
});

// ── The shell's starter space ────────────────────────────────────────────────

test("a starter space is the seed's own, untouched and unused; one built on or moved is the user's", () => {
    const starters = ST.starterSpacesOf(pdoc([STARTER]));
    assert.equal(starters.length, 1);
    assert.ok(ST.isStarterSpace({...STARTER, FB0: false, AREA: "NoArea"}, starters), "extra fields the builder writes do not matter");
    assert.ok(!ST.isStarterSpace({...STARTER, X: 1}, starters), "moved: the user's");
    assert.ok(!ST.isStarterSpace(space("Space1", 0), starters), "resized: the user's");
    const plain = pdoc([STARTER, space("Workshop", 0)]);
    assert.deepEqual((ST.withoutStarterSpaces(plain, starters) as {spaces: {NAME: string}[]}).spaces.map((s) => s.NAME), ["Workshop"]);
    const used = pdoc([STARTER], {equipments: [{NAME: "Pump", SPACE: "Space1"}]});
    assert.equal(ST.withoutStarterSpaces(used, starters), used, "equipment placed in it: kept");
    assert.equal(ST.withoutStarterSpaces(plain, []), plain, "no seed: nothing left out");
    assert.deepEqual(ST.starterSpacesOf(null), []);
});

test("replayed: a starter space is not shown, at the first step or later", async () => {
    setBuilderDefaults({newModelDoc: () => ({engine: "e", doc: pdoc([STARTER])})});
    await S.refreshStarterSpaces();
    S.loadSequence(seq(), null, []);
    const names = () => Object.values(useCellBuilderStore.getState().cells).map((c) => c.name).sort();
    assert.deepEqual(names(), [], "the first state: the starter alone, left out");
    S.sequencePlayer().show(5);
    await S.sequencePlayer().settled();
    assert.deepEqual(names(), ["Workshop"]);
});

test("recorded: the starter space is left out of what a recording keeps", async () => {
    setBuilderDefaults({newModelDoc: async () => ({engine: "e", doc: pdoc([STARTER])})});
    await S.refreshStarterSpaces();
    const out = S.withoutStarters(seq());
    const model = out.channels["builder-model"];
    const spaces = (v: unknown) => ((v as {doc: {spaces: {NAME: string}[]}}).doc.spaces).map((s) => s.NAME);
    assert.deepEqual(spaces(model.initial), []);
    assert.deepEqual(spaces(model.steps[0].value), ["Workshop"]);
    // A shell whose lookup fails: nothing is left out, and nothing breaks.
    setBuilderDefaults({newModelDoc: async () => {
        throw new Error("offline");
    }});
    await S.refreshStarterSpaces();
    assert.deepEqual(ST.sequenceStarterSpaces(), []);
    const d = seq();
    assert.equal(S.withoutStarters(d), d, "no starters known: the doc as it is");
});
