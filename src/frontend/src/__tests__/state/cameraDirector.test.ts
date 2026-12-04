// The scene cameras in a viewport: stepping into a camera and out, its animation played through
// the view on the clock, navigation while looking through it (lock camera to view: the camera
// moves, is keyed, or the move is held; unlocked: the view steps out), recording the view into
// keys while the clock plays, the clock track and the timeline rows, and the undo of each edit.
// Against a fake viewport through the same interface both real ones implement.
import assert from "node:assert/strict";
import {beforeEach, test} from "node:test";

import {CameraDirector, CAMERA_CLOCK_TRACK, type DirectorViewport} from "@/state/animation/cameraDirector";
import {
    addCamera,
    cameraById,
    keyCamera,
    resetSceneCameras,
    selectCamera,
    setAutoKey,
    setLockToView,
    setLookThrough,
    setRecording,
    useSceneCameras,
} from "@/state/animation/sceneCameras";
import type {CameraShot} from "@/state/animation/cameraKeyframes";
import {timelineStore} from "@/state/animation/timelineStore";
import {PlaybackClock} from "@/state/playbackClock";
import {useViewerHistoryStore} from "@/state/viewerHistoryStore";

type V3 = [number, number, number];

/** A viewport with a camera, an overlay layer that counts what is drawn, and a camera-change channel. */
function fakeViewport() {
    const view = {eye: [0, -10, 0] as V3, target: [0, 0, 0] as V3, fovDeg: 50};
    const listeners = new Set<() => void>();
    const drawn = {lines: 0, cleared: 0};
    const viewport: DirectorViewport = {
        cameraPose: () => ({eye: [...view.eye] as V3, target: [...view.target] as V3, up: [0, 0, 1], fovDeg: view.fovDeg}),
        setCameraPose: (eye, target) => {
            view.eye = [...eye] as V3;
            view.target = [...target] as V3;
        },
        setCameraFov: (fov) => void (view.fovDeg = fov),
        onCameraChange: (l) => {
            listeners.add(l);
            return () => void listeners.delete(l);
        },
        overlays: () => ({
            addLines: () => ++drawn.lines,
            addPoints: () => 0,
            addMesh: () => 0,
            setPositions: () => {},
            setGeometry: () => {},
            setLook: () => {},
            remove: () => {},
            clear: () => void drawn.cleared++,
            dispose: () => {},
        }),
        projectToScreen: (world, count, out) => {
            // Straight down the y axis: x -> screen x, z -> screen y.
            for (let i = 0; i < count; i++) out.set([world[i * 3] * 10 + 100, -world[i * 3 + 2] * 10 + 100, 0.5], i * 3);
            return {width: 200, height: 200};
        },
    };
    /** The user navigates: the view moves and the viewport says so. */
    const navigate = (eye: V3, target: V3, fovDeg = view.fovDeg) => {
        view.eye = eye;
        view.target = target;
        view.fovDeg = fovDeg;
        for (const l of listeners) l();
    };
    return {viewport, view, navigate, drawn};
}

const shot = (x: number, fov = 40): CameraShot => ({position: [x, 0, 0], target: [x, 5, 0], fovDeg: fov});

let clock: PlaybackClock;
let fake: ReturnType<typeof fakeViewport>;
let director: CameraDirector;
let offset: V3 | null;
let uninstall: () => void;

beforeEach(() => {
    uninstall?.();
    resetSceneCameras();
    timelineStore.reset();
    useViewerHistoryStore.getState().reset();
    clock = new PlaybackClock();
    fake = fakeViewport();
    offset = null;
    director = new CameraDirector({
        clock,
        offset: () => offset,
        onOffsetChange: () => () => {},
        follow: (attach) => attach(fake.viewport),
    });
    uninstall = director.install();
});

/** Tick the clock on `seconds` in 50 ms frames. */
function play(seconds: number) {
    let now = 1000;
    clock.tick(now);
    for (let i = 0; i < Math.round(seconds / 0.05); i++) clock.tick((now += 50));
}

test("a camera puts a track on the clock and a row on the timeline; the last one gone takes them", () => {
    assert.equal(clock.state().tracks, 0);
    const id = addCamera(shot(0));
    assert.deepEqual(clock.trackList().map((t) => [t.id, t.duration]), [[CAMERA_CLOCK_TRACK, 10]], "the animation's length");
    assert.deepEqual(timelineStore.get().tracks.map((t) => t.label), ["Camera 1"]);
    keyCamera(id, 12, shot(1));
    assert.equal(clock.state().duration, 12, "a later key lengthens it");
    assert.deepEqual(timelineStore.get().tracks[0].keys.map((k) => k.t), [12]);
    useSceneCameras.setState({doc: {...useSceneCameras.getState().doc, cameras: []}});
    assert.equal(clock.state().tracks, 0);
    assert.equal(timelineStore.get().tracks.length, 0);
});

test("stepping into a camera puts its shot on the view (offset to the world); stepping out puts the free view back", () => {
    offset = [100, 0, 0];
    const id = addCamera(shot(1, 30));
    setLookThrough(id);
    assert.deepEqual(fake.view.eye, [101, 0, 0]);
    assert.deepEqual(fake.view.target, [101, 5, 0]);
    assert.equal(fake.view.fovDeg, 30);
    setLookThrough(null);
    assert.deepEqual(fake.view.eye, [0, -10, 0]);
    assert.equal(fake.view.fovDeg, 50);
});

test("looking through an animated camera, the clock plays its animation through the view", () => {
    const id = addCamera(shot(0));
    keyCamera(id, 0, shot(0));
    keyCamera(id, 2, shot(10));
    setLookThrough(id);
    clock.seek(1);
    assert.ok(Math.abs(fake.view.eye[0] - 5) < 1e-9, `${fake.view.eye[0]}: half way at 1 s (smooth keys, two of them)`);
    clock.play();
    play(5);
    assert.deepEqual(fake.view.eye, [10, 0, 0], "at the end");
});

test("locked to the view, navigating moves a camera without keys (one undo step per drag)", () => {
    const id = addCamera(shot(0));
    setLookThrough(id);
    fake.navigate([3, 0, 0], [3, 5, 0], 45);
    fake.navigate([4, 0, 0], [4, 5, 0], 45);
    assert.deepEqual(cameraById(id)!.shot, {position: [4, 0, 0], target: [4, 5, 0], fovDeg: 45});
    const past = useViewerHistoryStore.getState().past;
    assert.equal(past.length, 2, "add, then one coalesced move");
    useViewerHistoryStore.getState().undo();
    assert.deepEqual(cameraById(id)!.shot.position, [0, 0, 0]);
    useViewerHistoryStore.getState().redo();
    assert.deepEqual(cameraById(id)!.shot.position, [4, 0, 0]);
});

test("the view moving to where the director put it is not navigation", () => {
    const id = addCamera(shot(2));
    setLookThrough(id);
    fake.navigate([...fake.view.eye] as V3, [...fake.view.target] as V3);
    assert.equal(useViewerHistoryStore.getState().past.length, 1, "only the add");
});

test("an animated camera: a key at the playhead is updated, elsewhere the move is held until the time changes, auto-key keys it", () => {
    const id = addCamera(shot(0));
    keyCamera(id, 0, shot(0));
    keyCamera(id, 4, shot(8));
    setLookThrough(id);
    clock.seek(0);
    fake.navigate([1, 0, 0], [1, 5, 0]);
    assert.deepEqual(cameraById(id)!.keys[0].shot.position, [1, 0, 0], "the key at the playhead took it");
    clock.seek(2);
    fake.navigate([50, 0, 0], [50, 5, 0]);
    assert.equal(cameraById(id)!.keys.length, 2, "no key added");
    assert.equal(director.hasHeldMove(id), true);
    director.keyAt(id, clock.time());
    assert.equal(cameraById(id)!.keys.length, 3, "K keys the held move");
    assert.deepEqual(cameraById(id)!.keys[1].shot.position, [50, 0, 0]);
    setAutoKey(true);
    clock.seek(3);
    fake.navigate([60, 0, 0], [60, 5, 0]);
    assert.equal(cameraById(id)!.keys.length, 4, "auto-key");
    // Held and then the time moves on: the camera's own animation shows again.
    setAutoKey(false);
    clock.seek(1);
    fake.navigate([70, 0, 0], [70, 5, 0]);
    clock.seek(1.5);
    assert.notDeepEqual(fake.view.eye, [70, 0, 0]);
    assert.equal(director.hasHeldMove(id), false);
});

test("not locked to the view, navigating steps out of the camera and leaves the view where it was taken", () => {
    const id = addCamera(shot(0));
    setLockToView(false);
    setLookThrough(id);
    fake.navigate([9, 9, 9], [0, 0, 0]);
    assert.equal(useSceneCameras.getState().activeId, null);
    assert.deepEqual(fake.view.eye, [9, 9, 9], "not put back to the free view");
    assert.deepEqual(cameraById(id)!.shot.position, [0, 0, 0], "the camera did not move");
});

test("recording samples the view while the clock plays and thins it into keys when it stops", () => {
    const id = addCamera(shot(0));
    selectCamera(id);
    // Smoothing off: the corner is kept as it was flown (smoothing: cameraSmoothing.test.ts).
    useSceneCameras.setState({recordHz: 20, recordTolerance: 0.001, recordSmoothing: 0});
    setRecording(true);
    assert.equal(director.recordingCamera(), id);
    clock.seek(0);
    clock.play();
    let now = 1000;
    clock.tick(now);
    // The user flies along x at 1 unit a second, then turns along y.
    for (let i = 1; i <= 40; i++) {
        const t = i * 0.05;
        fake.view.eye = t <= 1 ? [t, 0, 0] : [1, t - 1, 0];
        fake.view.target = [fake.view.eye[0], fake.view.eye[1] + 5, 0];
        clock.tick((now += 50));
    }
    assert.ok(director.recordedSamples().length >= 20, `${director.recordedSamples().length} samples`);
    clock.pause();
    assert.equal(useSceneCameras.getState().recording, false, "the take ended with the clock");
    const keys = cameraById(id)!.keys;
    // The start, the corner and the end, and the few beside the corner the playback spline needs to
    // turn it within the tolerance: far fewer than the 40 samples.
    assert.ok(keys.length >= 3 && keys.length <= 12, `${keys.length} keys`);
    assert.ok(keys.some((k) => Math.abs(k.shot.position[0] - 1) < 0.06 && Math.abs(k.shot.position[1]) < 0.06), "the corner is kept");
    useViewerHistoryStore.getState().undo();
    assert.equal(cameraById(id)!.keys.length, 0, "a take is one undo step");
});

test("recording with no camera makes one from the view", () => {
    setRecording(true);
    const cams = useSceneCameras.getState().doc.cameras;
    assert.equal(cams.length, 1);
    assert.equal(director.recordingCamera(), cams[0].id);
    assert.deepEqual(cams[0].shot.position, [0, -10, 0]);
});

test("a click on a drawn camera selects it", () => {
    const a = addCamera(shot(0));
    const b = addCamera(shot(5));
    selectCamera(a);
    // shot(5) is at x = 5: screen x 150, y 100.
    assert.equal(director.cameraAtScreen(151, 101), b);
    assert.equal(director.cameraAtScreen(30, 30), null);
    setLookThrough(b);
    assert.equal(director.cameraAtScreen(151, 101), null, "the camera looked through is not drawn");
});

test("the timeline row edits the camera's keys", () => {
    const id = addCamera(shot(0));
    keyCamera(id, 1, shot(1));
    keyCamera(id, 2, shot(2));
    const row = timelineStore.track(`camera:${id}`)!;
    const [k1, k2] = cameraById(id)!.keys;
    row.moveKeys!(new Map([[k1.id, 3]]));
    assert.deepEqual(cameraById(id)!.keys.map((k) => k.t), [2, 3]);
    row.deleteKeys!([k2.id]);
    assert.deepEqual(cameraById(id)!.keys.map((k) => k.t), [3]);
    const copied = row.copyKeys!([k1.id]);
    row.pasteKeys!(copied, 5);
    assert.deepEqual(cameraById(id)!.keys.map((k) => k.t), [3, 5]);
    row.insertKey!(4);
    assert.deepEqual(cameraById(id)!.keys.map((k) => k.t), [3, 4, 5]);
});
