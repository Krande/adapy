// The cameras a user puts in the scene and their animation: each camera has a name, a colour, a
// shot (where it stands, what it looks at, its field of view) and keyframes of that shot on the
// playback clock. Which camera is selected, which one the view looks through ("step into" a
// camera), whether navigating while looking through it moves the camera (lock camera to view),
// whether a move then keys it (auto-key), and the recording settings are kept beside them.
//
// Every edit of the cameras and their keys is one step of the viewer's undo history
// (state/viewerHistoryStore.ts): the cameras are a document (`doc`) whose before and after an
// entry puts back. A drag (a gizmo, a key dragged along the timeline) coalesces into one step.
//
// The document is kept in the browser's local storage (`ada.viewer.sceneCameras@1`), so the cameras
// and their paths outlive a reload; a camera path is also saved and opened as JSON
// (./cameraKeyframes.ts `cameraPathDoc` / `parseCameraPath`).
//
// What draws the cameras, steps into them and records them is ./cameraDirector.ts; this module has
// no viewport, no DOM and no three.js.

import {create} from "zustand";

import {useViewerHistoryStore} from "@/state/viewerHistoryStore";

import {
    cameraPathDoc,
    copyKeys,
    copyShot,
    keyAt,
    keysEnd,
    mergeRecording,
    parseCameraPath,
    pasteKeys,
    removeKeys,
    retimeKeys,
    sampleCameraKeys,
    setInterpolation,
    upsertKey,
    type CameraKeyframe,
    type CameraSample,
    type CameraShot,
    type CopiedKeys,
    type KeyInterpolation,
} from "./cameraKeyframes";
import {recordingToKeys} from "./cameraSmoothing";

export interface SceneCamera {
    id: string;
    name: string;
    /** CSS colour of its gizmo and its keys. */
    color: string;
    /** Whether its gizmo is drawn. */
    visible: boolean;
    /** Its shot where no key animates it (it has no keys). */
    shot: CameraShot;
    /** Time-ordered. */
    keys: CameraKeyframe[];
}

export interface SceneCamerasDoc {
    cameras: SceneCamera[];
    /** How long the camera animation is, seconds: the clock runs at least this long while there
     *  is a camera, so there is time to record into with nothing else timed on screen. */
    length: number;
}

export interface SceneCamerasState {
    doc: SceneCamerasDoc;
    selectedId: string | null;
    /** The camera the view looks through, or null for the free view. */
    activeId: string | null;
    /** Navigating while looking through a camera moves the camera. */
    lockToView: boolean;
    /** A move of a camera with keys keys it at the playhead (else it is held until the time changes). */
    autoKey: boolean;
    /** Recording: while the clock plays, the view's camera is sampled into the recording camera. */
    recording: boolean;
    /** Samples a second while recording. */
    recordHz: number;
    /** How far (scene units) a simplified recording may stray from what was recorded; 0 keeps every sample. */
    recordTolerance: number;
    /** How strongly a recording is smoothed before it is made into keys: the width (seconds) of the
     *  smoothing window (cameraSmoothing.ts); 0 keeps the motion as it was sampled. */
    recordSmoothing: number;
    /** The interpolation a new key gets. */
    defaultInterp: KeyInterpolation;
    /** The selected camera's move / turn gizmo is up. */
    editing: boolean;
    /** What Lock to view is when a sequence starts (recorded or played back): only where it starts,
     *  the user flips it as before. Saved with the recording settings. */
    lockToViewDefault: boolean;
}

/** The recording settings (and Lock to view's default), saved in the browser beside the cameras:
 *  `RECORD_SETTINGS_KEY`. Each one read back only when it is of the right kind. */
export const RECORD_SETTINGS_KEY = "ada.viewer.sceneCameras.recordSettings@1";

interface RecordSettings {
    recordHz: number;
    recordTolerance: number;
    recordSmoothing: number;
    lockToViewDefault: boolean;
}

const DEFAULT_RECORD_SETTINGS: RecordSettings = {recordHz: 30, recordTolerance: 0.01, recordSmoothing: 0.2, lockToViewDefault: true};

export function loadRecordSettings(): RecordSettings {
    try {
        const raw = typeof localStorage !== "undefined" ? localStorage.getItem(RECORD_SETTINGS_KEY) : null;
        const saved = raw ? (JSON.parse(raw) as Partial<RecordSettings>) : {};
        const num = (v: unknown, fallback: number) => (typeof v === "number" && Number.isFinite(v) && v >= 0 ? v : fallback);
        return {
            recordHz: Math.min(120, Math.max(1, num(saved.recordHz, DEFAULT_RECORD_SETTINGS.recordHz))),
            recordTolerance: num(saved.recordTolerance, DEFAULT_RECORD_SETTINGS.recordTolerance),
            recordSmoothing: Math.min(2, num(saved.recordSmoothing, DEFAULT_RECORD_SETTINGS.recordSmoothing)),
            lockToViewDefault: typeof saved.lockToViewDefault === "boolean" ? saved.lockToViewDefault : DEFAULT_RECORD_SETTINGS.lockToViewDefault,
        };
    } catch {
        return {...DEFAULT_RECORD_SETTINGS};
    }
}

function saveRecordSettings(s: RecordSettings): void {
    try {
        localStorage.setItem(RECORD_SETTINGS_KEY, JSON.stringify({recordHz: s.recordHz, recordTolerance: s.recordTolerance, recordSmoothing: s.recordSmoothing, lockToViewDefault: s.lockToViewDefault}));
    } catch {
        // No storage, or full: the settings still hold for this session.
    }
}

export const CAMERA_COLORS = ["#f472b6", "#38bdf8", "#facc15", "#4ade80", "#fb923c", "#a78bfa", "#f87171", "#2dd4bf"];
export const DEFAULT_LENGTH = 10;
export const STORAGE_KEY = "ada.viewer.sceneCameras@1";
/** The ids of the cameras animated sequences put in the scene. */
export const SEQUENCE_CAMERA_PREFIX = "sequence:";

const emptyDoc = (): SceneCamerasDoc => ({cameras: [], length: DEFAULT_LENGTH});

let counter = 0;
export const newId = (prefix: string): string => `${prefix}-${Date.now().toString(36)}-${(++counter).toString(36)}`;
const keyId = () => newId("k");

export const useSceneCameras = create<SceneCamerasState>()(() => {
    const settings = loadRecordSettings();
    return {
        doc: loadDoc(),
        selectedId: null,
        activeId: null,
        lockToView: settings.lockToViewDefault,
        autoKey: false,
        recording: false,
        ...settings,
        defaultInterp: "smooth",
        editing: false,
    };
});

// ── Persistence ──────────────────────────────────────────────────────────────

function storage(): Storage | null {
    try {
        return typeof localStorage !== "undefined" ? localStorage : null;
    } catch {
        return null;
    }
}

/** The document as saved, or an empty one; a saved document of the wrong shape is ignored. */
export function loadDoc(): SceneCamerasDoc {
    const raw = storage()?.getItem(STORAGE_KEY);
    if (!raw) return emptyDoc();
    try {
        const doc = JSON.parse(raw) as SceneCamerasDoc;
        if (!doc || !Array.isArray(doc.cameras)) return emptyDoc();
        const cameras = doc.cameras.filter((c) => c && typeof c.id === "string" && c.shot && Array.isArray(c.keys));
        return {cameras, length: Number.isFinite(doc.length) && doc.length > 0 ? doc.length : DEFAULT_LENGTH};
    } catch {
        return emptyDoc();
    }
}

let saved: SceneCamerasDoc | null = null;
useSceneCameras.subscribe((s) => {
    if (s.doc === saved) return;
    saved = s.doc;
    try {
        // An animated sequence's camera is the sequence's: it is saved with the sequence, not here.
        storage()?.setItem(STORAGE_KEY, JSON.stringify({...s.doc, cameras: s.doc.cameras.filter((c) => !c.id.startsWith(SEQUENCE_CAMERA_PREFIX))}));
    } catch {
        // Full or refused: the cameras still work for this session.
    }
});

// ── Undo ─────────────────────────────────────────────────────────────────────

const COALESCE_MS = 1500;
let lastStep: {key: string; at: number; entry: {after: SceneCamerasDoc}} | null = null;

/** Change the document as one undo step labelled `label`. Steps with the same `coalesce` key in
 *  quick succession are one (a drag). Returns the new document. */
export function commit(label: string, change: (doc: SceneCamerasDoc) => SceneCamerasDoc, coalesce?: string): SceneCamerasDoc {
    const before = useSceneCameras.getState().doc;
    const after = change(before);
    if (after === before) return before;
    useSceneCameras.setState({doc: after});
    const history = useViewerHistoryStore.getState();
    const now = Date.now();
    const top = history.past[history.past.length - 1] as unknown;
    if (coalesce && lastStep && lastStep.key === coalesce && now - lastStep.at < COALESCE_MS && top === lastStep.entry) {
        lastStep.entry.after = after;
        lastStep.at = now;
        return after;
    }
    const entry = {
        label,
        after,
        undo: () => restore(before),
        redo: () => restore(entry.after),
    };
    history.record(entry);
    lastStep = coalesce ? {key: coalesce, at: now, entry} : null;
    return after;
}

/** Put a document back (undo / redo): what it no longer has is no longer selected or looked through. */
function restore(doc: SceneCamerasDoc): void {
    const s = useSceneCameras.getState();
    const has = (id: string | null) => id !== null && doc.cameras.some((c) => c.id === id);
    useSceneCameras.setState({doc, selectedId: has(s.selectedId) ? s.selectedId : null, activeId: has(s.activeId) ? s.activeId : null});
}

const mapCamera = (id: string, fn: (c: SceneCamera) => SceneCamera) => (doc: SceneCamerasDoc): SceneCamerasDoc => {
    let changed = false;
    const cameras = doc.cameras.map((c) => {
        if (c.id !== id) return c;
        const next = fn(c);
        if (next !== c) changed = true;
        return next;
    });
    return changed ? {...doc, cameras} : doc;
};

// ── Reading ──────────────────────────────────────────────────────────────────

export const cameraById = (id: string | null | undefined): SceneCamera | null =>
    (id && useSceneCameras.getState().doc.cameras.find((c) => c.id === id)) || null;

/** The camera's shot at `t`: its keys' there, or its own without keys. Into `out` when given. */
export function cameraShotAt(camera: SceneCamera, t: number, out?: CameraShot): CameraShot {
    if (camera.keys.length) return sampleCameraKeys(camera.keys, t, out)!;
    if (!out) return copyShot(camera.shot);
    out.position[0] = camera.shot.position[0];
    out.position[1] = camera.shot.position[1];
    out.position[2] = camera.shot.position[2];
    out.target[0] = camera.shot.target[0];
    out.target[1] = camera.shot.target[1];
    out.target[2] = camera.shot.target[2];
    out.fovDeg = camera.shot.fovDeg;
    return out;
}

/** How long the camera animation runs: the set length, or longer when a key is later. */
export function animationLength(doc: SceneCamerasDoc = useSceneCameras.getState().doc): number {
    let end = doc.length;
    for (const c of doc.cameras) end = Math.max(end, keysEnd(c.keys));
    return end;
}

/** The camera keys and records would go to: the one looked through, else the selected one. */
export const workingCamera = (): SceneCamera | null => {
    const s = useSceneCameras.getState();
    return cameraById(s.activeId) ?? cameraById(s.selectedId);
};

// ── Edits ────────────────────────────────────────────────────────────────────

/** Add a camera with `shot` (usually the view's), select it, and return its id. */
export function addCamera(shot: CameraShot, name?: string): string {
    const doc = useSceneCameras.getState().doc;
    const id = newId("cam");
    const n = doc.cameras.length + 1;
    let label = name?.trim() || `Camera ${n}`;
    for (let i = n; doc.cameras.some((c) => c.name === label) && !name; i++) label = `Camera ${i + 1}`;
    const camera: SceneCamera = {id, name: label, color: CAMERA_COLORS[(n - 1) % CAMERA_COLORS.length], visible: true, shot: copyShot(shot), keys: []};
    commit(`add camera ${label}`, (d) => ({...d, cameras: [...d.cameras, camera]}));
    useSceneCameras.setState({selectedId: id});
    return id;
}

export function removeCamera(id: string): void {
    const camera = cameraById(id);
    if (!camera) return;
    commit(`delete camera ${camera.name}`, (d) => ({...d, cameras: d.cameras.filter((c) => c.id !== id)}));
    const s = useSceneCameras.getState();
    useSceneCameras.setState({
        selectedId: s.selectedId === id ? null : s.selectedId,
        activeId: s.activeId === id ? null : s.activeId,
        recording: s.activeId === id || s.selectedId === id ? false : s.recording,
    });
}

export function renameCamera(id: string, name: string): void {
    const clean = name.trim();
    if (!clean) return;
    commit(`rename camera to ${clean}`, mapCamera(id, (c) => (c.name === clean ? c : {...c, name: clean})));
}

export function setCameraVisible(id: string, visible: boolean): void {
    commit(visible ? "show camera" : "hide camera", mapCamera(id, (c) => (c.visible === visible ? c : {...c, visible})));
}

export function setCameraColor(id: string, color: string): void {
    commit("set camera colour", mapCamera(id, (c) => (c.color === color ? c : {...c, color})));
}

/** Set the camera's own shot (where it is when it has no keys). */
export function setCameraShot(id: string, shot: CameraShot, coalesce?: string): void {
    commit("move camera", mapCamera(id, (c) => ({...c, shot: copyShot(shot)})), coalesce);
}

export function setAnimationLength(seconds: number): void {
    if (!(Number.isFinite(seconds) && seconds > 0)) return;
    commit("set animation length", (d) => (d.length === seconds ? d : {...d, length: seconds}));
}

/** Key the camera at `t` with `shot` (its shot there when left out): the key at that moment is
 *  updated, else one is added with the default interpolation. */
export function keyCamera(id: string, t: number, shot?: CameraShot, coalesce?: string): void {
    const camera = cameraById(id);
    if (!camera) return;
    const at = shot ?? cameraShotAt(camera, t);
    const update = keyAt(camera.keys, t) !== null;
    const interp = useSceneCameras.getState().defaultInterp;
    commit(update ? `update key of ${camera.name}` : `add key to ${camera.name}`, mapCamera(id, (c) => ({
        ...c,
        // The first key also sets where the camera is without keys, so deleting every key leaves it there.
        shot: c.keys.length ? c.shot : copyShot(at),
        keys: upsertKey(c.keys, t, at, {id: keyId(), interp}),
    })), coalesce);
}

export function deleteCameraKeys(id: string, ids: readonly string[]): void {
    const camera = cameraById(id);
    if (!camera || !ids.length) return;
    commit(`delete ${ids.length === 1 ? "key" : `${ids.length} keys`} of ${camera.name}`, mapCamera(id, (c) => {
        const keys = removeKeys(c.keys, ids);
        return keys.length === c.keys.length ? c : {...c, keys};
    }));
}

export function moveCameraKeys(id: string, moves: ReadonlyMap<string, number>, coalesce?: string): void {
    const camera = cameraById(id);
    if (!camera || !moves.size) return;
    commit(`retime keys of ${camera.name}`, mapCamera(id, (c) => ({...c, keys: retimeKeys(c.keys, moves)})), coalesce);
}

export function setCameraKeyInterpolation(id: string, ids: readonly string[], interp: KeyInterpolation): void {
    commit(`set interpolation ${interp}`, mapCamera(id, (c) => {
        const keys = setInterpolation(c.keys, ids, interp);
        return keys.every((k, i) => k === c.keys[i]) ? c : {...c, keys};
    }));
}

export function copyCameraKeys(id: string, ids: readonly string[]): CopiedKeys | null {
    const camera = cameraById(id);
    return camera ? copyKeys(camera.keys, ids) : null;
}

export function pasteCameraKeys(id: string, copied: CopiedKeys, at: number): void {
    if (!copied?.keys?.length) return;
    commit("paste keys", mapCamera(id, (c) => ({...c, keys: pasteKeys(c.keys, copied, at, keyId)})));
}

/** Put a recording into the camera's keys: its span replaced by smooth keys fitted, within
 *  `tolerance`, to the samples smoothed over `smoothing` seconds (cameraSmoothing.ts). */
export function applyRecording(
    id: string,
    samples: readonly CameraSample[],
    tolerance = useSceneCameras.getState().recordTolerance,
    smoothing = useSceneCameras.getState().recordSmoothing,
): number {
    const camera = cameraById(id);
    if (!camera || !samples.length) return 0;
    let added = 0;
    commit(`record ${camera.name}`, mapCamera(id, (c) => {
        const keys = mergeRecording(c.keys, samples, tolerance, keyId, (sorted) => {
            const fitted = recordingToKeys(sorted, smoothing, tolerance, keyId);
            added = fitted.length;
            return fitted;
        });
        return {...c, keys, shot: c.keys.length ? c.shot : copyShot(samples[0].shot)};
    }));
    return added;
}

/** The camera's path as JSON text (./cameraKeyframes.ts `CameraPathDoc`). */
export function exportCameraPath(id: string): string | null {
    const camera = cameraById(id);
    return camera ? JSON.stringify(cameraPathDoc(camera.name, camera.shot, camera.keys), null, 2) : null;
}

/** A camera made from a camera path's JSON text; its id. Throws for text that is not one. */
export function importCameraPath(text: string): string {
    const path = parseCameraPath(text, keyId);
    const id = addCamera(path.shot, path.name);
    commit(`import camera path ${path.name}`, mapCamera(id, (c) => ({...c, keys: path.keys})));
    return id;
}

/** Put `camera` in the scene in place of the camera with its id, or take that camera away (null with
 *  `removeId`): not an edit of the user's, so not on the undo stack (an animated sequence's camera,
 *  which comes and goes with the sequence). */
export function putSceneCamera(camera: SceneCamera | null, removeId?: string): void {
    const id = camera?.id ?? removeId;
    if (!id) return;
    const s = useSceneCameras.getState();
    const others = s.doc.cameras.filter((c) => c.id !== id);
    const cameras = camera ? [...others, camera] : others;
    if (cameras.length === s.doc.cameras.length && !camera) return;
    useSceneCameras.setState({
        doc: {...s.doc, cameras},
        ...(camera ? {} : {selectedId: s.selectedId === id ? null : s.selectedId, activeId: s.activeId === id ? null : s.activeId}),
    });
}

// ── View state (not undone) ───────────────────────────────────────────────────

export const selectCamera = (id: string | null): void => useSceneCameras.setState((s) => ({selectedId: id, editing: id ? s.editing : false}));
export const setLookThrough = (id: string | null): void => useSceneCameras.setState({activeId: id, ...(id ? {selectedId: id} : {})});
export const setLockToView = (on: boolean): void => useSceneCameras.setState({lockToView: on});
export const setAutoKey = (on: boolean): void => useSceneCameras.setState({autoKey: on});
export const setRecording = (on: boolean): void => useSceneCameras.setState({recording: on});
export const setEditing = (on: boolean): void => useSceneCameras.setState({editing: on});
export const setDefaultInterp = (interp: KeyInterpolation): void => useSceneCameras.setState({defaultInterp: interp});
/** Change the recording settings (and Lock to view's default); they are saved (`RECORD_SETTINGS_KEY`). */
export const setRecordSettings = (change: {hz?: number; tolerance?: number; smoothing?: number; lockToViewDefault?: boolean}): void => {
    useSceneCameras.setState((s) => ({
        recordHz: change.hz !== undefined && change.hz > 0 ? Math.min(120, change.hz) : s.recordHz,
        recordTolerance: change.tolerance !== undefined && change.tolerance >= 0 ? change.tolerance : s.recordTolerance,
        recordSmoothing: change.smoothing !== undefined && change.smoothing >= 0 ? Math.min(2, change.smoothing) : s.recordSmoothing,
        lockToViewDefault: typeof change.lockToViewDefault === "boolean" ? change.lockToViewDefault : s.lockToViewDefault,
    }));
    saveRecordSettings(useSceneCameras.getState());
};

/** What Lock to view starts as for a sequence: put in place when one starts (recorded or played). */
export const setLockToViewDefault = (on: boolean): void => setRecordSettings({lockToViewDefault: on});
export const applyLockToViewDefault = (): void => setLockToView(useSceneCameras.getState().lockToViewDefault);

/** Back to no cameras (tests). */
export function resetSceneCameras(): void {
    lastStep = null;
    useSceneCameras.setState({
        doc: emptyDoc(), selectedId: null, activeId: null, lockToView: true, autoKey: false, recording: false,
        ...DEFAULT_RECORD_SETTINGS, defaultInterp: "smooth", editing: false,
    });
}
