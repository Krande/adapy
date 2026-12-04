// The scene cameras as a document: added, renamed, deleted, keyed, saved as a camera path and
// opened again, each edit one undo step, and the document kept in the browser's storage.
import assert from "node:assert/strict";
import {beforeEach, test} from "node:test";

// A storage of the page's, before the store reads it.
const stored = new Map<string, string>();
(globalThis as {localStorage?: unknown}).localStorage = {
    getItem: (k: string) => stored.get(k) ?? null,
    setItem: (k: string, v: string) => void stored.set(k, v),
    removeItem: (k: string) => void stored.delete(k),
};

const S = await import("@/state/animation/sceneCameras");
const {useViewerHistoryStore} = await import("@/state/viewerHistoryStore");

const shot = (x: number) => ({position: [x, 0, 0] as [number, number, number], target: [x, 1, 0] as [number, number, number], fovDeg: 50});

beforeEach(() => {
    S.resetSceneCameras();
    useViewerHistoryStore.getState().reset();
});

test("cameras get names and colours of their own, and every edit is an undo step", () => {
    const a = S.addCamera(shot(0));
    const b = S.addCamera(shot(1));
    const cams = S.useSceneCameras.getState().doc.cameras;
    assert.deepEqual(cams.map((c) => c.name), ["Camera 1", "Camera 2"]);
    assert.notEqual(cams[0].color, cams[1].color);
    assert.equal(S.useSceneCameras.getState().selectedId, b, "a new camera is selected");
    S.renameCamera(a, "  Overview ");
    assert.equal(S.cameraById(a)!.name, "Overview");
    S.renameCamera(a, "   ");
    assert.equal(S.cameraById(a)!.name, "Overview", "no empty names");
    S.setLookThrough(b);
    S.removeCamera(b);
    assert.equal(S.useSceneCameras.getState().activeId, null, "no longer looked through");
    assert.deepEqual(useViewerHistoryStore.getState().past.map((e) => e.label), ["add camera Camera 1", "add camera Camera 2", "rename camera to Overview", "delete camera Camera 2"]);
    useViewerHistoryStore.getState().undo();
    assert.ok(S.cameraById(b), "back");
});

test("keys: added with the default interpolation, the first one sets the camera's own shot", () => {
    const id = S.addCamera(shot(0));
    S.setDefaultInterp("ease");
    S.keyCamera(id, 2, shot(5));
    const cam = S.cameraById(id)!;
    assert.equal(cam.keys[0].interp, "ease");
    assert.deepEqual(cam.shot.position, [5, 0, 0]);
    S.keyCamera(id, 4, shot(9));
    assert.ok(Math.abs(S.cameraShotAt(S.cameraById(id)!, 3).position[0] - 7) < 1e-9, "half way, eased");
    assert.equal(S.animationLength(), 10, "the length, not shorter than it");
    S.setAnimationLength(3);
    assert.equal(S.animationLength(), 4, "a later key lengthens it");
    S.setCameraKeyInterpolation(id, [S.cameraById(id)!.keys[0].id], "constant");
    assert.deepEqual(S.cameraShotAt(S.cameraById(id)!, 3.9).position, [5, 0, 0], "a cut holds");
    S.deleteCameraKeys(id, S.cameraById(id)!.keys.map((k) => k.id));
    assert.deepEqual(S.cameraById(id)!.shot.position, [5, 0, 0], "keys gone: the camera's own shot");
});

test("a camera path saved as JSON opens as a new camera", () => {
    const id = S.addCamera(shot(0), "Fly");
    S.keyCamera(id, 0, shot(0));
    S.keyCamera(id, 1, shot(3));
    const text = S.exportCameraPath(id)!;
    const copy = S.importCameraPath(text);
    assert.notEqual(copy, id);
    assert.equal(S.cameraById(copy)!.name, "Fly");
    assert.deepEqual(S.cameraById(copy)!.keys.map((k) => k.t), [0, 1]);
    assert.throws(() => S.importCameraPath("[]"), /Not a camera path/);
});

test("the cameras are kept in the browser's storage and read back", () => {
    const id = S.addCamera(shot(2), "Kept");
    S.keyCamera(id, 1);
    const raw = stored.get(S.STORAGE_KEY);
    assert.ok(raw && raw.includes("Kept"));
    const doc = S.loadDoc();
    assert.equal(doc.cameras[0].name, "Kept");
    assert.equal(doc.cameras[0].keys.length, 1);
    stored.set(S.STORAGE_KEY, "{not json");
    assert.deepEqual(S.loadDoc().cameras, [], "a broken document is ignored");
});

test("the recording settings stay sane", () => {
    S.setRecordSettings({hz: 1000, tolerance: -1});
    assert.equal(S.useSceneCameras.getState().recordHz, 120);
    assert.equal(S.useSceneCameras.getState().recordTolerance, 0.01);
});
