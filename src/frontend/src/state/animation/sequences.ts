// The viewer's animated sequences (./animatedSequence.ts): one recording at a time, one sequence on
// the clock at a time, and where they are kept -- the scope's storage under `animated-sequences/`
// (a file the Storage panel lists like any other), a download, or a file opened. What the Timeline
// panel's Sequence bar and the plugin API call.

import {create} from "zustand";

import {runtime} from "@/runtime/config";
import {currentScopePart} from "@/state/cellbuilder/shared";
import {playbackClock} from "@/state/playbackClock";
import {registerPlaybackSettler} from "@/state/playbackSettle";
import {useSceneFrameStore} from "@/state/sceneFrameStore";
import {activeViewport} from "@/viewport/api/viewportApi";

import {
    parseSequence,
    SEQUENCE_FOLDER,
    SEQUENCE_TRACK_GROUP,
    SequencePlayer,
    SequenceRecorder,
    sequenceAssetKey,
    sequenceAssets,
    sequenceKey,
    serialiseSequence,
    withSequenceAssets,
    type AnimatedSequenceDoc,
} from "./animatedSequence";
import {captureBuilderSession, registerBuilderChannels, restoreBuilderSession, type BuilderSession} from "./builderChannels";
import {captureLayout, layoutChannel, restoreLayout, type LayoutValue} from "./layoutChannel";
import {registerSequenceChannel} from "./sequenceChannels";
import {cameraDirector, viewShot} from "./cameraDirector";
import {putSceneCamera, SEQUENCE_CAMERA_PREFIX, setLookThrough, useSceneCameras} from "./sceneCameras";
import {registerTimelineTrack} from "./timelineStore";

export interface SequencesState {
    /** Recording: since when, and what so far. */
    recording: {name: string; startedAt: number} | null;
    /** The sequence on the clock, or null. */
    loaded: {name: string; key: string | null; duration: number} | null;
    /** The sequences stored in the scope, as last listed. */
    stored: {key: string; name: string; size: number | null; lastModified: string | null}[];
    busy: string | null;
    error: string | null;
}

export const useSequences = create<SequencesState>()(() => ({recording: null, loaded: null, stored: [], busy: null, error: null}));

const LOCAL_PREFIX = "ada.viewer.sequence:";

let recorder: SequenceRecorder | null = null;
let player: SequencePlayer | null = null;
let userLayout: LayoutValue | null = null;
let userBuilder: BuilderSession | null = null;

/** The player, made on first use: the builder's channels and the camera director come with it. */
export function sequencePlayer(): SequencePlayer {
    if (player) return player;
    registerBuilderChannels();
    registerSequenceChannel(layoutChannel);
    cameraDirector();
    player = new SequencePlayer({
        clock: playbackClock,
        putCamera: (camera) => {
            const id = `${SEQUENCE_CAMERA_PREFIX}camera`;
            if (!camera) {
                putSceneCamera(null, id);
                return null;
            }
            putSceneCamera({id, name: camera.name, color: "#a3e635", visible: true, shot: camera.shot, keys: camera.keys});
            return id;
        },
        lookThrough: (id) => setLookThrough(id),
        showTracks: (doc, seek) => {
            const handles = Object.entries(doc.channels).map(([id, track], i) =>
                registerTimelineTrack({
                    id: `sequence:${id}`,
                    label: track.label,
                    group: SEQUENCE_TRACK_GROUP,
                    color: "#a3e635",
                    order: -2000 + i,
                    clockTrack: "core:animated-sequence",
                    keys: track.steps.map((s, k) => ({id: String(k), t: s.t, label: s.label ?? track.label})),
                    activateKey: (key) => seek(track.steps[Number(key)]?.t ?? 0),
                }),
            );
            return () => handles.forEach((h) => h.remove());
        },
        onMissing: (ids) => useSequences.setState({error: `This sequence records ${ids.join(", ")}, which nothing here shows: those parts stay as they are`}),
    });
    registerPlaybackSettler(() => player!.settled());
    return player;
}

// ── Recording ────────────────────────────────────────────────────────────────

/** Start recording a sequence called `name`: from now on every change of a channel is a step, and
 *  the view's camera is sampled. */
export function startSequenceRecording(name: string): void {
    if (recorder) return;
    sequencePlayer();
    const s = useSceneCameras.getState();
    // The free view is what is recorded: a camera looked through would be filmed by itself.
    if (s.activeId) setLookThrough(null);
    recorder = new SequenceRecorder(
        {
            now: () => performance.now(),
            onFrame: (frame) => {
                const id = requestAnimationFrame(() => frame());
                return () => cancelAnimationFrame(id);
            },
            viewShot: () => {
                const viewport = activeViewport();
                return viewport ? viewShot(viewport, useSceneFrameStore.getState().offset) : null;
            },
            viewSize: () => {
                const el = typeof document !== "undefined" ? (document.querySelector("[data-viewport-input]") as HTMLElement | null) : null;
                return el ? {width: el.clientWidth, height: el.clientHeight} : null;
            },
        },
        {name: name.trim() || "Animated sequence", scope: currentScopePart(), hz: s.recordHz, smoothing: s.recordSmoothing, tolerance: s.recordTolerance},
    );
    useSequences.setState({recording: {name, startedAt: Date.now()}, error: null});
}

/** Stop recording: the sequence goes on the clock (scrub it, play it, save it). */
export function stopSequenceRecording(): AnimatedSequenceDoc | null {
    const r = recorder;
    if (!r) return null;
    recorder = null;
    const doc = r.stop();
    useSequences.setState({recording: null});
    loadSequence(doc, null);
    return doc;
}

export const recordingProgress = () => recorder?.progress() ?? null;

// ── Playing ──────────────────────────────────────────────────────────────────

/** Put `doc` on the clock: scrub to see the state at any time, play it to see it again. */
export function loadSequence(doc: AnimatedSequenceDoc, key: string | null): void {
    // The user's own panels, given back when the sequence is closed.
    userLayout ??= captureLayout();
    userBuilder ??= captureBuilderSession();
    sequencePlayer().load(doc);
    useSequences.setState({loaded: {name: doc.name, key, duration: doc.duration}});
}

export function closeSequence(): void {
    player?.close();
    if (userLayout) restoreLayout(userLayout);
    userLayout = null;
    if (userBuilder) restoreBuilderSession(userBuilder);
    userBuilder = null;
    useSequences.setState({loaded: null});
}

export const loadedSequence = (): AnimatedSequenceDoc | null => player?.sequence() ?? null;

// ── Storage ──────────────────────────────────────────────────────────────────

async function busy<T>(what: string, fn: () => Promise<T>): Promise<T | null> {
    useSequences.setState({busy: what, error: null});
    try {
        return await fn();
    } catch (err) {
        useSequences.setState({error: err instanceof Error ? err.message : String(err)});
        return null;
    } finally {
        useSequences.setState({busy: null});
    }
}

/** Store the loaded sequence in the scope (`animated-sequences/<name>.sequence.json`); its key. */
export async function saveSequence(name?: string, inScope?: string): Promise<string | null> {
    const doc = loadedSequence();
    if (!doc) return null;
    const named = name?.trim() ? {...doc, name: name.trim()} : doc;
    const key = sequenceKey(named.name);
    return busy("Saving…", async () => {
        const scope = inScope ?? currentScopePart();
        if (!runtime.isRestMode()) {
            window.localStorage.setItem(LOCAL_PREFIX + scope + ":" + key, serialiseSequence(named));
        } else {
            const {filesApi} = await import("@/services/api/files");
            // The compiled results it shows go with it: a copy of each beside it, so it plays the
            // same wherever it is opened, and after the scope it was recorded in has moved on.
            const from = named.scope ?? currentScopePart();
            const copies = new Map<string, string>();
            for (const asset of sequenceAssets(named)) {
                const target = sequenceAssetKey(named.name, asset);
                if (asset === target && from === scope) continue;
                const bytes = await filesApi.getBlob(from as never, asset);
                await filesApi.putBlob(scope as never, target, new Blob([bytes], {type: "model/gltf-binary"}));
                copies.set(asset, target);
            }
            const stored = {...withSequenceAssets(named, (k) => copies.get(k) ?? k), scope};
            await filesApi.putBlob(scope as never, key, new Blob([serialiseSequence(stored)], {type: "application/json"}));
            if (player?.sequence() === doc) player.load(stored);
        }
        useSequences.setState({loaded: {name: named.name, key, duration: named.duration}});
        void listSequences();
        return key;
    });
}

/** The sequences stored in the scope. */
export async function listSequences(): Promise<SequencesState["stored"]> {
    return (
        (await busy("Listing…", async () => {
            const scope = currentScopePart();
            let stored: SequencesState["stored"];
            if (!runtime.isRestMode()) {
                const prefix = LOCAL_PREFIX + scope + ":";
                stored = Object.keys(window.localStorage)
                    .filter((k) => k.startsWith(prefix))
                    .map((k) => ({key: k.slice(prefix.length), name: nameOf(k.slice(prefix.length)), size: null, lastModified: null}));
            } else {
                const {filesApi} = await import("@/services/api/files");
                const files = await filesApi.listFiles(scope as never);
                stored = files
                    .filter((f) => f.key.startsWith(SEQUENCE_FOLDER) && f.key.endsWith(".sequence.json"))
                    .map((f) => ({key: f.key, name: nameOf(f.key), size: (f as {size?: number}).size ?? null, lastModified: (f as {last_modified?: string}).last_modified ?? null}));
            }
            stored.sort((a, b) => a.name.localeCompare(b.name));
            useSequences.setState({stored});
            return stored;
        })) ?? []
    );
}

const nameOf = (key: string): string => key.slice(key.lastIndexOf("/") + 1).replace(/\.sequence\.json$/, "");

/** Open a stored sequence onto the clock. */
export async function openStoredSequence(key: string, inScope?: string): Promise<AnimatedSequenceDoc | null> {
    return busy("Opening…", async () => {
        const scope = inScope ?? currentScopePart();
        let text: string | null;
        if (!runtime.isRestMode()) {
            text = window.localStorage.getItem(LOCAL_PREFIX + scope + ":" + key);
        } else {
            const {filesApi} = await import("@/services/api/files");
            text = new TextDecoder().decode(await filesApi.getBlob(scope as never, key));
        }
        if (!text) throw new Error(`No sequence at ${key}`);
        const doc = parseSequence(text);
        loadSequence(doc, key);
        return doc;
    });
}

/** Save the loaded sequence as a JSON download. */
export function downloadSequence(): boolean {
    const doc = loadedSequence();
    if (!doc || typeof document === "undefined") return false;
    const url = URL.createObjectURL(new Blob([serialiseSequence(doc)], {type: "application/json"}));
    const a = document.createElement("a");
    a.href = url;
    a.download = sequenceKey(doc.name).slice(SEQUENCE_FOLDER.length);
    a.click();
    setTimeout(() => URL.revokeObjectURL(url), 1000);
    return true;
}

/** Open a sequence from JSON text (a file the user picked). */
export function openSequenceText(text: string): AnimatedSequenceDoc {
    const doc = parseSequence(text);
    loadSequence(doc, null);
    return doc;
}

/** Ask the user for a sequence file and open it. */
export function pickSequenceFile(): Promise<AnimatedSequenceDoc | null> {
    if (typeof document === "undefined") return Promise.resolve(null);
    return new Promise((resolve) => {
        const input = document.createElement("input");
        input.type = "file";
        input.accept = ".json,application/json";
        input.onchange = () => {
            const file = input.files?.[0];
            if (!file) return resolve(null);
            void file.text().then((text) => {
                try {
                    resolve(openSequenceText(text));
                } catch (err) {
                    useSequences.setState({error: err instanceof Error ? err.message : String(err)});
                    resolve(null);
                }
            });
        };
        input.click();
    });
}
