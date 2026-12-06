// What the camera and timeline commands do (layout/coreCommands.ts, the Timeline panel's buttons and
// their shortcuts): add a camera where the view is, step into a camera and out, key the camera at
// the playhead, delete keys, record, go to the next or previous key, set the play range, and save
// or open a camera path. Each works on the camera the view looks through, else the selected one.

import {activeViewport} from "@/viewport/api/viewportApi";
import {playbackClock} from "@/state/playbackClock";
import {useSceneFrameStore} from "@/state/sceneFrameStore";

import {keyAt} from "./cameraKeyframes";
import {cameraDirector, viewShot} from "./cameraDirector";
import {
    addCamera,
    cameraById,
    deleteCameraKeys,
    exportCameraPath,
    importCameraPath,
    setLookThrough,
    setRecording,
    useSceneCameras,
    workingCamera,
} from "./sceneCameras";
import {timelineStore} from "./timelineStore";

const offset = () => useSceneFrameStore.getState().offset;

/** Start drawing the cameras when some were kept from an earlier session (a view has come up). */
export function installIfCameras(): void {
    if (useSceneCameras.getState().doc.cameras.length) cameraDirector();
}

/** Whether there is a 3D view to take a camera from. */
export const hasView = (): boolean => activeViewport()?.cameraPose() != null;

/** Add a camera where the view is, looking where it looks; its id, or null without a view. */
export function addCameraFromView(): string | null {
    cameraDirector();
    const viewport = activeViewport();
    const shot = viewport ? viewShot(viewport, offset()) : null;
    return shot ? addCamera(shot) : null;
}

/** Look through `id` (the selected camera when left out), or step out when already looking through it. */
export function toggleLookThrough(id?: string): void {
    cameraDirector();
    const s = useSceneCameras.getState();
    const target = id ?? s.selectedId ?? s.doc.cameras[0]?.id ?? null;
    if (s.activeId && (!id || s.activeId === id)) return setLookThrough(null);
    if (target) setLookThrough(target);
}

/** Look through `id` (null: the free view). */
export function setLookThroughFor(id: string | null): void {
    cameraDirector();
    setLookThrough(id && cameraById(id) ? id : null);
}

/** Key the working camera at the playhead; with no camera, a camera is made from the view first. */
export function insertCameraKey(): boolean {
    const director = cameraDirector();
    const camera = workingCamera() ?? cameraById(addCameraFromView());
    if (!camera) return false;
    director.keyAt(camera.id, playbackClock.time());
    return true;
}

/** Delete the selected keys in the timeline; with none selected, the working camera's key at the playhead. */
export function deleteKeys(): boolean {
    if (timelineStore.get().selection.size) return timelineStore.deleteSelected();
    const camera = workingCamera();
    const key = camera ? keyAt(camera.keys, playbackClock.time()) : null;
    if (!camera || !key) return false;
    deleteCameraKeys(camera.id, [key.id]);
    return true;
}

/** Start a take (the clock plays from the play range's start, or from the start) or end the one going. */
export function toggleRecord(): void {
    cameraDirector();
    const s = useSceneCameras.getState();
    if (s.recording) {
        playbackClock.pause();
        setRecording(false);
        return;
    }
    if (!workingCamera() && !addCameraFromView()) return;
    setRecording(true);
    if (!useSceneCameras.getState().recording) return;
    const range = playbackClock.range();
    playbackClock.setLoop(false);
    playbackClock.setFollowEnd(false);
    playbackClock.seek(range ? range.start : 0);
    playbackClock.play();
}

/** Go to the next (1) or previous (-1) key of any track. The time gone to, or null. */
export function seekKey(direction: 1 | -1): number | null {
    const t = timelineStore.nextKeyTime(playbackClock.time(), direction);
    if (t === null) return null;
    playbackClock.pause();
    playbackClock.seek(t);
    return t;
}

/** Set the play range's in (or out) point at the playhead. */
export function setRangePoint(which: "in" | "out"): void {
    const now = playbackClock.time();
    const range = playbackClock.range() ?? {start: 0, end: playbackClock.state().duration};
    playbackClock.setRange(which === "in" ? {start: now, end: Math.max(now, range.end)} : {start: Math.min(range.start, now), end: now});
}

export const clearRange = (): void => playbackClock.setRange(null);

/** Save the working camera's path as a JSON download. */
export function downloadCameraPath(id?: string): boolean {
    const camera = cameraById(id) ?? workingCamera();
    const text = camera ? exportCameraPath(camera.id) : null;
    if (!camera || !text || typeof document === "undefined") return false;
    const url = URL.createObjectURL(new Blob([text], {type: "application/json"}));
    const a = document.createElement("a");
    a.href = url;
    a.download = `${camera.name.replace(/[^A-Za-z0-9._-]+/g, "_") || "camera"}.camera.json`;
    a.click();
    setTimeout(() => URL.revokeObjectURL(url), 1000);
    return true;
}

/** Open a camera path (JSON) as a new camera; resolves to its id, rejects with what is wrong. */
export function openCameraPath(): Promise<string | null> {
    cameraDirector();
    if (typeof document === "undefined") return Promise.resolve(null);
    return new Promise((resolve, reject) => {
        const input = document.createElement("input");
        input.type = "file";
        input.accept = ".json,application/json";
        input.onchange = () => {
            const file = input.files?.[0];
            if (!file) return resolve(null);
            void file.text().then((text) => {
                try {
                    resolve(importCameraPath(text));
                } catch (err) {
                    reject(err);
                }
            }, reject);
        };
        input.click();
    });
}
