// The transport's Stop for an animated sequence (offered only while one is on the transport; it ends
// as the Sequences tab's ✕ does; Ctrl+. presses it), Lock to view's default when a sequence starts
// (applied, saved, read back), and the starter spaces known without a shell: from the scope's
// "<engine>:new" templates, from a sequence's own list, with a tolerance, and noted when one is kept.
import assert from "node:assert/strict";
import {afterEach, beforeEach, test} from "node:test";

// A recording samples the view each display frame: none here.
(globalThis as {requestAnimationFrame?: unknown}).requestAnimationFrame ??= () => 0;
(globalThis as {cancelAnimationFrame?: unknown}).cancelAnimationFrame ??= () => undefined;

// A browser's storage, for the settings' own save.
const mem = new Map<string, string>();
(globalThis as {localStorage?: unknown}).localStorage = {
    getItem: (k: string) => mem.get(k) ?? null,
    setItem: (k: string, v: string) => void mem.set(k, String(v)),
    removeItem: (k: string) => void mem.delete(k),
    clear: () => mem.clear(),
};

const {useCellBuilderStore} = await import("@/state/cellBuilderStore");
const {playbackClock} = await import("@/state/playbackClock");
const SC = await import("@/state/animation/sceneCameras");
const {SEQUENCE_FORMAT, SEQUENCE_CLOCK_TRACK, parseSequence, serialiseSequence} = await import("@/state/animation/animatedSequence");
const {listPlaybackActions, playbackActionState, SEQUENCE_STOP_ACTION_ID} = await import("@/layout/playbackActions");
const {playbackKeyAction} = await import("@/components/playback/playbackKeys");
const {runPlaybackKey} = await import("@/components/playback/PlaybackTransport");
const ST = await import("@/state/animation/starterCells");
const S = await import("@/state/animation/sequences");

type Doc = import("@/state/animation/animatedSequence").AnimatedSequenceDoc;

const shot = (x: number) => ({position: [x, -10, 5] as [number, number, number], target: [0, 0, 0] as [number, number, number], fovDeg: 45});
const STARTER = {NAME: "Space1", X: 0, Y: 0, Z: 0, DX: 10, DY: 10, DZ: 3, STRUCTURE_NAME: "Structure1"};
const pdoc = (spaces: unknown[]) => ({spaces, equipments: [], openings: [], systems: [], blueprint: {}}) as never;

function seq(extra: Partial<Doc> = {}): Doc {
    const model = (spaces: unknown[]) => ({name: "Module", doc: pdoc(spaces), revision: 1, dirty: false});
    return {
        format: SEQUENCE_FORMAT,
        name: "s",
        createdAt: new Date().toISOString(),
        duration: 10,
        range: null,
        camera: {name: "s camera", shot: shot(0), keys: [{id: "k1", t: 0, shot: shot(0), interp: "smooth"}, {id: "k2", t: 10, shot: shot(9), interp: "smooth"}] as never},
        channels: {"builder-model": {label: "Model", initial: model([STARTER]), steps: [{t: 2, value: model([STARTER, {NAME: "Workshop", X: 0, Y: 0, Z: 0, DX: 6, DY: 5, DZ: 3.5}])}]}},
        ...extra,
    };
}

const stopAction = () => listPlaybackActions().find((a) => a.id === SEQUENCE_STOP_ACTION_ID)!;

beforeEach(() => {
    SC.resetSceneCameras();
    ST.setSequenceStarterSpaces([]);
    useCellBuilderStore.getState().loadFromDoc(pdoc([{NAME: "Mine", X: 0, Y: 0, Z: 0, DX: 1, DY: 1, DZ: 1}]));
    useCellBuilderStore.setState({active: {modelId: "mine", name: "My model", revision: 2}});
});
afterEach(() => S.closeSequence());

// ── Stop ─────────────────────────────────────────────────────────────────────

test("Stop is on the transport only while a sequence is: beside play, a stop square, its tooltip", () => {
    const spec = stopAction();
    assert.ok(spec, "registered");
    assert.equal(spec.icon, "stop");
    assert.equal(spec.beside, "play");
    assert.match(spec.title!, /^Stop and close sequence/);
    assert.equal(playbackActionState(spec), null, "no sequence: not offered");
    SC.addCamera(shot(3), "My camera");
    assert.equal(playbackActionState(spec), null, "only the user's camera on the clock: no Stop");
    S.loadSequence(seq(), null, []);
    assert.notEqual(playbackActionState(spec), null, "a sequence: offered");
});

test("Stop ends in the same state as the Sequences tab's ✕", () => {
    const user = SC.addCamera(shot(3), "My camera");
    const run = (leave: () => void) => {
        S.loadSequence(seq(), null, []);
        SC.setLookThrough(SC.useSceneCameras.getState().doc.cameras.find((c) => c.id.startsWith(SC.SEQUENCE_CAMERA_PREFIX))!.id);
        leave();
        const c = SC.useSceneCameras.getState();
        return {
            loaded: S.useSequences.getState().loaded,
            cameras: c.doc.cameras.map((x) => x.id),
            looking: c.activeId,
            track: playbackClock.hasTrack(SEQUENCE_CLOCK_TRACK),
            active: useCellBuilderStore.getState().active,
        };
    };
    const byX = run(() => S.closeSequence());
    const byStop = run(() => stopAction().run());
    assert.deepEqual(byStop, byX);
    assert.deepEqual(byStop.cameras, [user]);
    assert.equal(byStop.track, false);
    assert.equal(byStop.looking, null);
    assert.equal(byStop.active?.modelId, "mine");
});

test("Ctrl+. (⌘.) is the transport's stop key: it presses Stop while a sequence is on the transport", () => {
    assert.deepEqual(playbackKeyAction({key: ".", ctrlKey: true} as never), {kind: "stop"});
    assert.deepEqual(playbackKeyAction({key: ".", metaKey: true} as never), {kind: "stop"});
    assert.equal(playbackKeyAction({key: ".", ctrlKey: true, shiftKey: true} as never), null);
    assert.equal(playbackKeyAction({key: "."} as never), null, "a bare . stays a decimal point");
    S.loadSequence(seq(), null, []);
    runPlaybackKey({kind: "stop"});
    assert.equal(S.useSequences.getState().loaded, null);
    runPlaybackKey({kind: "stop"}); // nothing on the transport: nothing happens
});

// ── Lock to view's default ───────────────────────────────────────────────────

test("Lock to view starts as its default when a sequence starts, and the user still flips it", () => {
    SC.setLockToViewDefault(false);
    SC.setLockToView(true);
    S.loadSequence(seq(), null, []);
    assert.equal(SC.useSceneCameras.getState().lockToView, false, "the default applied");
    SC.setLockToView(true);
    assert.equal(SC.useSceneCameras.getState().lockToView, true, "flipped during the session");
    S.closeSequence();
    SC.setLockToViewDefault(true);
    SC.setLockToView(false);
    S.startSequenceRecording("r");
    assert.equal(SC.useSceneCameras.getState().lockToView, true, "a recording starts with it too");
    S.stopSequenceRecording();
});

test("the recording settings and Lock to view's default are saved, and read back", () => {
    SC.setRecordSettings({hz: 48, smoothing: 0.5, tolerance: 0.02, lockToViewDefault: false});
    const saved = JSON.parse(mem.get(SC.RECORD_SETTINGS_KEY)!);
    assert.deepEqual(saved, {recordHz: 48, recordTolerance: 0.02, recordSmoothing: 0.5, lockToViewDefault: false});
    assert.deepEqual(SC.loadRecordSettings(), {recordHz: 48, recordTolerance: 0.02, recordSmoothing: 0.5, lockToViewDefault: false});
    mem.set(SC.RECORD_SETTINGS_KEY, JSON.stringify({recordHz: "x", lockToViewDefault: "yes"}));
    assert.deepEqual(SC.loadRecordSettings(), {recordHz: 30, recordTolerance: 0.01, recordSmoothing: 0.2, lockToViewDefault: true}, "a wrong kind: the default");
});

// ── Starter spaces without a shell ───────────────────────────────────────────

test("a sequence's own starters are left out with no shell or template known", async () => {
    const doc = seq({starterSpaces: [STARTER as never]});
    const back = parseSequence(serialiseSequence(doc));
    assert.deepEqual(back.starterSpaces, [STARTER], "kept with the file");
    await S.refreshStarterSpaces(back.starterSpaces);
    S.loadSequence(back, null, []);
    S.sequencePlayer().show(5);
    await S.sequencePlayer().settled();
    assert.deepEqual(Object.values(useCellBuilderStore.getState().cells).map((c) => c.name), ["Workshop"]);
});

test("with no shell hook, the starters come from the scope's `<engine>:new` templates", async () => {
    const {capabilities} = await import("@/services/capabilities");
    const proc = capabilities.procedural as {listTemplates?: unknown};
    const was = proc.listTemplates;
    proc.listTemplates = async () => [
        {id: "pm-engine:new", engine: "pm-engine", doc: pdoc([STARTER])},
        {id: "some-example", engine: "pm-engine", doc: pdoc([{NAME: "NotAStarter", X: 0, Y: 0, Z: 0, DX: 1, DY: 1, DZ: 1}])},
    ];
    try {
        await S.refreshStarterSpaces();
        assert.deepEqual(ST.sequenceStarterSpaces().map((s) => s.NAME), ["Space1"], "only a `:new` template's");
        proc.listTemplates = async () => {
            throw new Error("offline");
        };
        await S.refreshStarterSpaces([STARTER as never]);
        assert.deepEqual(ST.sequenceStarterSpaces().map((s) => s.NAME), ["Space1"], "a failed list: the sequence's own still count");
    } finally {
        proc.listTemplates = was;
    }
});

test("the starter matches within a tolerance, and numbers written as text", () => {
    const starters = ST.starterSpacesOf(pdoc([STARTER]));
    assert.ok(ST.isStarterSpace({...STARTER, DX: 10 + 1e-9, Z: "0"}, starters));
    assert.ok(!ST.isStarterSpace({...STARTER, DX: 10.01}, starters));
    assert.equal(ST.mergeStarterSpaces([STARTER as never, {...STARTER, X: 1e-9} as never]).length, 1);
});

test("a replay that keeps what may be a starter says why, once", () => {
    const logs: string[] = [];
    const info = console.info;
    console.info = (...a: unknown[]) => void logs.push(a.join(" "));
    try {
        const none = seq({name: "nothing known"});
        assert.match(S.noteKeptStarters(none)[0], /no new-model seed is known here/);
        assert.deepEqual(S.noteKeptStarters(none), [], "once");
        ST.setSequenceStarterSpaces([STARTER as never]);
        const moved = seq({name: "moved"});
        (moved.channels["builder-model"].initial as {doc: {spaces: {X: number}[]}}).doc.spaces[0] = {...STARTER, X: 2} as never;
        assert.match(S.noteKeptStarters(moved)[0], /"Space1" differs from the seed's: X 2 \(seed 0\)/);
        assert.equal(logs.length, 2);
    } finally {
        console.info = info;
    }
});
