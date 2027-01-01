// The viewer's animated sequences (./animatedSequence.ts): one recording at a time, one sequence on
// the clock at a time, and where they are kept -- the scope's storage under `animated-sequences/`
// (a file the Storage panel lists like any other), a download, or a file opened. What the Timeline
// panel's Sequence bar and the plugin API call.

import {create} from "zustand";

import {activeShellMode, setShellMode} from "@/layout/shellModes";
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
import {
    builderModelChannel,
    captureBuilderSession,
    clearReplayedModel,
    referencedModels,
    registerBuilderChannels,
    restoreBuilderSession,
    type BuilderModelValue,
    type BuilderSession,
} from "./builderChannels";
import {onSceneCleared} from "@/plugins/sceneCleared";
import {notifyPlaybackActionsChanged, registerPlaybackAction, SEQUENCE_STOP_ACTION_ID} from "@/layout/playbackActions";
import {
    sequenceModelKey,
    sequenceModelsNotice,
    setReplayCloser,
    setResolvedSequenceModels,
    type CloseReplayOptions,
    type ResolvedSequenceModel,
    type SequenceModelRef,
} from "./sequenceModel";
import {storeAskingName} from "@/services/anotherName";
import {capabilities} from "@/services/capabilities";
import {newModelSeed} from "@/state/cellbuilder/builderDefaults";
import {keptStarterReasons, mergeStarterSpaces, sequenceStarterSpaces, setSequenceStarterSpaces, starterSpacesOf, withoutStarterSpaces, type StarterSpace} from "./starterCells";
import {formInputChannel} from "./formInputChannel";
import {captureLayout, layoutChannel, restoreLayout, type LayoutValue} from "./layoutChannel";
import {registerSequenceChannel} from "./sequenceChannels";
import {cameraDirector, viewShot} from "./cameraDirector";
import {applyLockToViewDefault, putSceneCamera, SEQUENCE_CAMERA_PREFIX, setLookThrough, useSceneCameras} from "./sceneCameras";
import {registerTimelineTrack} from "./timelineStore";
import {useViewerHistoryStore} from "@/state/viewerHistoryStore";
import {useScopeStore} from "@/state/scopeStore";
import {deleteSteps, retimeSteps, sequenceSummary, type SequenceSummary} from "./sequenceEdits";
import { isAdminNow } from "@/state/role";

export interface SequencesState {
    /** Recording: since when, and what so far. */
    recording: {name: string; startedAt: number} | null;
    /** The sequence on the clock, or null. */
    loaded: {name: string; key: string | null; duration: number; edited?: boolean} | null;
    /** The sequences stored in the scope, as last listed. */
    stored: {key: string; name: string; size: number | null; lastModified: string | null}[];
    busy: string | null;
    error: string | null;
    /** The stored models the sequence on the clock was recorded on, and how each was found. */
    models: ResolvedSequenceModel[];
    /** What to say about the ones that could not be opened (deleted, not readable here), or null. */
    modelsNotice: string | null;
}

export const useSequences = create<SequencesState>()(() => ({recording: null, loaded: null, stored: [], busy: null, error: null, models: [], modelsNotice: null}));

const LOCAL_PREFIX = "ada.viewer.sequence:";

let recorder: SequenceRecorder | null = null;
let player: SequencePlayer | null = null;
let userLayout: LayoutValue | null = null;
let userMode: string | null = null;
let userBuilder: BuilderSession | null = null;

/** The player, made on first use: the builder's channels and the camera director come with it. */
export function sequencePlayer(): SequencePlayer {
    if (player) return player;
    registerBuilderChannels();
    registerSequenceChannel(layoutChannel);
    registerSequenceChannel(formInputChannel);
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
                    // Edited on the timeline as the cameras' keys are: one undo step each.
                    moveKeys: (moves) => retimeSequenceSteps(id, new Map([...moves].map(([k, t]) => [Number(k), t]))),
                    deleteKeys: (keys) => deleteSequenceSteps(id, keys.map(Number)),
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
    // Lock to view as the user set it to start (the Sequences tab's or the Timeline's settings).
    applyLockToViewDefault();
    // The shell's starter spaces, left out of what is recorded (./starterCells.ts).
    void refreshStarterSpaces();
}

/** The starter spaces of the new-model seeds known now (./starterCells.ts), from: the shell's own
 *  seed (`BuilderDefaults.newModelDoc`, a lookup, never a model made); the scope's engine "new model"
 *  templates (`<engine>:new`, the convention a shell finds its seed by), read here too so a UI with no
 *  shell installed -- or one not mounted yet -- knows them; and those a sequence recorded (`extra`).
 *  Each source may fail or have none; what the others give stands. */
export async function refreshStarterSpaces(extra: readonly StarterSpace[] = []): Promise<void> {
    const [seed, templates] = await Promise.all([
        newModelSeed().catch(() => null),
        Promise.resolve(capabilities.procedural.listTemplates?.(currentScopePart()) ?? []).catch(() => []),
    ]);
    const docs = [seed?.doc, ...templates.filter((t) => typeof t.id === "string" && t.id.endsWith(":new")).map((t) => t.doc)];
    setSequenceStarterSpaces(mergeStarterSpaces([...docs.flatMap((d) => starterSpacesOf(d)), ...extra]));
}

/** `doc` with the starter spaces left out of its model channel's states. */
export function withoutStarters(doc: AnimatedSequenceDoc): AnimatedSequenceDoc {
    const starters = sequenceStarterSpaces();
    const track = doc.channels[builderModelChannel.id];
    if (!starters.length || !track) return doc;
    const strip = (v: unknown) => {
        const m = v as BuilderModelValue | null;
        return m?.doc ? {...m, doc: withoutStarterSpaces(m.doc, starters)} : v;
    };
    return {
        ...doc,
        channels: {...doc.channels, [builderModelChannel.id]: {...track, initial: strip(track.initial), steps: track.steps.map((s) => ({...s, value: strip(s.value)}))}},
    };
}

/** Stop recording: the sequence goes on the clock (scrub it, play it, save it). */
export function stopSequenceRecording(): AnimatedSequenceDoc | null {
    const r = recorder;
    if (!r) return null;
    recorder = null;
    // The shell's starter spaces the user never built on are not the user's work: not recorded. Those
    // known are kept with the sequence, so it is replayed without one wherever it is opened.
    const stopped = withoutStarters(r.stop());
    const starters = sequenceStarterSpaces();
    const recorded: AnimatedSequenceDoc = starters.length ? {...stopped, starterSpaces: [...starters]} : stopped;
    useSequences.setState({recording: null});
    // The stored models it was recorded on: named in the sequence, and open already (just used).
    const models = sequenceModelRefs(recorded);
    const doc = models.length ? {...recorded, models} : recorded;
    loadSequence(doc, null, models.map((ref) => ({ref, status: "loaded" as const, name: ref.name, revision: ref.revision})));
    return doc;
}

/** The stored models `doc` was recorded on: its `models`, and any its model channel's states name. */
export function sequenceModelRefs(doc: AnimatedSequenceDoc): SequenceModelRef[] {
    const track = doc.channels[builderModelChannel.id];
    const values = track ? [track.initial, ...track.steps.map((s) => s.value)] : [];
    const out = new Map<string, SequenceModelRef>();
    for (const ref of [...(doc.models ?? []), ...referencedModels(values as (BuilderModelValue | null)[])]) {
        const key = sequenceModelKey(ref);
        if (!out.has(key)) out.set(key, ref);
    }
    return [...out.values()];
}

/** Open the stored models `doc` was recorded on: each read from storage, to be shown under its own id
 *  in the replay; one deleted, or not readable by this viewer, is said so (and replays as recorded). */
export async function resolveSequenceModels(doc: AnimatedSequenceDoc): Promise<ResolvedSequenceModel[]> {
    return Promise.all(
        sequenceModelRefs(doc).map(async (ref): Promise<ResolvedSequenceModel> => {
            try {
                const found = await capabilities.procedural.fetchModel({scope: ref.scope, modelId: ref.modelId});
                if (found.available) return {ref, status: "loaded", name: found.name ?? ref.name, revision: found.revision};
                return {ref, status: found.gone ? "gone" : "unreadable"};
            } catch {
                return {ref, status: "unreadable"};
            }
        }),
    );
}

function showResolved(models: ResolvedSequenceModel[]): void {
    setResolvedSequenceModels(models);
    useSequences.setState({models, modelsNotice: sequenceModelsNotice(models)});
}

export const recordingProgress = () => recorder?.progress() ?? null;

// ── Playing ──────────────────────────────────────────────────────────────────

// Resolves once the stored models of the sequence on the clock are opened (or found missing).
let modelsReady: Promise<void> = Promise.resolve();

/** Put `doc` on the clock: scrub to see the state at any time, play it to see it again. The stored
 *  models it was recorded on are opened first: `resolved` when the caller has them (an opened file
 *  of storage, a recording just made), else read now and the sequence shown again once they are. */
export function loadSequence(doc: AnimatedSequenceDoc, key: string | null, resolved?: ResolvedSequenceModel[]): void {
    // The user's own mode, panels and view, given back when the sequence is closed.
    if (userLayout === null) {
        userMode = activeShellMode();
        captureUserView();
        // Lock to view as the user set it to start (the Sequences tab's or the Timeline's settings).
        applyLockToViewDefault();
    }
    userLayout ??= captureLayout();
    userBuilder ??= captureBuilderSession();
    showResolved(resolved ?? []);
    if (resolved) noteKeptStarters(doc);
    sequencePlayer().load(doc);
    useSequences.setState({loaded: {name: doc.name, key, duration: doc.duration}});
    modelsReady = resolved
        ? Promise.resolve()
        : Promise.all([resolveSequenceModels(doc), refreshStarterSpaces(doc.starterSpaces)]).then(([models]) => {
              if (player?.sequence() !== doc) return;
              showResolved(models);
              noteKeptStarters(doc);
              player.update(doc); // every step put back again: under the opened models' ids, no starter
          });
}

const notedStarters = new Set<string>();

/** Say once in the console, per sequence, when its replay keeps a space that may be a shell's starter
 *  (./starterCells.ts), and why: none known here, or one moved, resized or built on. */
export function noteKeptStarters(doc: AnimatedSequenceDoc): string[] {
    const key = `${doc.name}|${doc.createdAt}`;
    if (notedStarters.has(key)) return [];
    const starters = sequenceStarterSpaces();
    const track = doc.channels[builderModelChannel.id];
    const values = (track ? [track.initial, ...track.steps.map((s) => s.value)] : []) as (BuilderModelValue | null)[];
    const reasons = new Set<string>();
    if (!starters.length && values.some((v) => ((v?.doc as {spaces?: unknown[]} | undefined)?.spaces?.length ?? 0) > 0)) {
        reasons.add("no new-model seed is known here (no shell seed, no `<engine>:new` template in this scope, none recorded with the sequence): a starter space cannot be told from the user's, and is shown");
    }
    for (const v of values) for (const r of keptStarterReasons(v?.doc, starters)) reasons.add(r);
    if (!reasons.size) return [];
    notedStarters.add(key);
    console.info(`[sequence] "${doc.name}" keeps what may be a starter space: ${[...reasons].join("; ")}`);
    return [...reasons];
}

/** Resolves once the sequence on the clock has its stored models opened. */
export const sequenceModelsReady = (): Promise<void> => modelsReady;

/** Take the sequence off the clock, and everything it brought into the scene with it: its camera
 *  (gizmo and path) and its timeline tracks, the camera looked through released (lock to view with
 *  it) and the user's own view, mode and panels given back -- and their own model, unless
 *  `restoreModel` is false (the scene is being emptied). The user's own cameras stay. Every way of
 *  leaving a sequence ends here: the Sequences tab's ✕, the Timeline's ✕, the builder's Close on
 *  the replayed model, Remove all and any other clear of the scene, opening another sequence
 *  (which replaces it on the clock). */
export function closeSequence(opts: CloseReplayOptions = {}): void {
    const wasOpen = useSequences.getState().loaded !== null || userLayout !== null;
    player?.close();
    // Whatever camera a sequence put in the scene, and looking through one.
    const cams = useSceneCameras.getState();
    if (cams.activeId?.startsWith(SEQUENCE_CAMERA_PREFIX)) setLookThrough(null);
    for (const c of cams.doc.cameras) if (c.id.startsWith(SEQUENCE_CAMERA_PREFIX)) putSceneCamera(null, c.id);
    // The mode first: the panels given back are that mode's.
    if (userLayout && userMode && userMode !== activeShellMode()) setShellMode(userMode);
    if (userLayout) restoreLayout(userLayout);
    userLayout = null;
    userMode = null;
    if (userBuilder && opts.restoreModel !== false) restoreBuilderSession(userBuilder);
    else if (wasOpen) clearReplayedModel();
    userBuilder = null;
    // The user's own view, where they were before the sequence took it.
    if (userView) {
        const viewport = activeViewport();
        viewport?.setCameraPose(userView.eye, userView.target, 0);
        if (userView.fovDeg !== undefined) viewport?.setCameraFov?.(userView.fovDeg);
    }
    userView = null;
    showResolved([]);
    modelsReady = Promise.resolve();
    useSequences.setState({loaded: null});
}

// The view's camera before the sequence took it, given back when it is closed.
let userView: {eye: [number, number, number]; target: [number, number, number]; fovDeg?: number} | null = null;

function captureUserView(): void {
    const pose = activeViewport()?.cameraPose();
    userView = pose ? {eye: [...pose.eye] as [number, number, number], target: [...pose.target] as [number, number, number], fovDeg: pose.fovDeg} : null;
}

// Clearing the scene (Remove all, a scope switch; not a load that replaces the scene) ends the
// sequence. A step being put back never clears the scene: its results load and unload by source.
onSceneCleared((cleared) => {
    if (cleared.replacing || !useSequences.getState().loaded) return;
    closeSequence({restoreModel: false});
});
setReplayCloser((opts) => closeSequence(opts));

// The transport's Stop (beside play, and its Ctrl+. key): the same exit as the Sequences tab's ✕,
// offered only while a sequence is on the transport. With only the user's own cameras on the clock
// there is no Stop (nothing to close; their pause is the transport's own).
registerPlaybackAction({
    id: SEQUENCE_STOP_ACTION_ID,
    label: "Stop",
    title: "Stop and close sequence (Ctrl+.)",
    icon: "stop",
    beside: "play",
    order: -100,
    when: () => useSequences.getState().loaded !== null,
    run: () => closeSequence(),
});
useSequences.subscribe((s, prev) => {
    if ((s.loaded === null) !== (prev.loaded === null)) notifyPlaybackActionsChanged();
});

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
    const saved = await busy("Saving…", () => storeDocument(named, inScope ?? currentScopePart()));
    if (!saved) return null;
    if (player?.sequence() === doc) player.update(saved.stored);
    useSequences.setState({loaded: {name: saved.stored.name, key: saved.key, duration: named.duration}});
    void listSequences();
    return saved.key;
}

/** Store `doc` in `scope` with copies of the results it shows; its key, or null when it failed. */
async function saveDocument(doc: AnimatedSequenceDoc, scope: string): Promise<string | null> {
    const saved = await busy("Saving…", () => storeDocument(doc, scope));
    void listSequences();
    return saved?.key ?? null;
}

/** Store `doc`, asking for another name where the scope holds somebody else's sequence of that name. */
function storeDocument(doc: AnimatedSequenceDoc, scope: string): Promise<{key: string; stored: AnimatedSequenceDoc}> {
    return storeAskingName(
        doc.name,
        (name) => storeNamed({...doc, name}, scope),
        (entered) => entered.replace(/[\\/]+/g, "-"),
    );
}

async function storeNamed(named: AnimatedSequenceDoc, scope: string): Promise<{key: string; stored: AnimatedSequenceDoc}> {
    const key = sequenceKey(named.name);
    if (!runtime.isRestMode()) {
        window.localStorage.setItem(LOCAL_PREFIX + scope + ":" + key, serialiseSequence(named));
        return {key, stored: named};
    }
    const {filesApi} = await import("@/services/api/files");
    // The compiled results it shows go with it: a copy of each beside it, so it plays the same
    // wherever it is opened, and after the scope it was recorded in has moved on.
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
    return {key, stored};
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
        // The models it was recorded on, opened before it goes on the clock; the shell's starter
        // spaces known, so a sequence that recorded one does not show it.
        const [models] = await Promise.all([resolveSequenceModels(doc), refreshStarterSpaces(doc.starterSpaces)]);
        loadSequence(doc, key, models);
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

// ── Editing the sequence on the clock ───────────────────────────────────────

/** Put an edited version of the loaded sequence on the clock as one undo step. */
function editLoaded(label: string, change: (doc: AnimatedSequenceDoc) => AnimatedSequenceDoc): void {
    const before = loadedSequence();
    if (!before || !player) return;
    const after = change(before);
    if (after === before) return;
    const put = (doc: AnimatedSequenceDoc) => {
        if (player?.sequence()) player.update(doc);
        useSequences.setState((s) => (s.loaded ? {loaded: {...s.loaded, duration: doc.duration, edited: true}} : {}));
    };
    put(after);
    useViewerHistoryStore.getState().record({label, undo: () => put(before), redo: () => put(after)});
}

/** Move steps of a channel of the loaded sequence (step index -> seconds). */
export function retimeSequenceSteps(channel: string, moves: ReadonlyMap<number, number>): void {
    editLoaded(`retime ${moves.size} step${moves.size === 1 ? "" : "s"}`, (doc) => retimeSteps(doc, channel, moves));
}

/** Delete steps of a channel of the loaded sequence. */
export function deleteSequenceSteps(channel: string, indices: readonly number[]): void {
    editLoaded(`delete ${indices.length} step${indices.length === 1 ? "" : "s"}`, (doc) => deleteSteps(doc, channel, indices));
}

// ── The stored sequences, row by row ────────────────────────────────────────

const summaries = new Map<string, {stamp: string; summary: SequenceSummary}>();

/** A stored sequence's duration and step and key counts (read once per version of the file). */
export async function storedSequenceSummary(key: string, lastModified: string | null): Promise<SequenceSummary | null> {
    const stamp = `${currentScopePart()}|${key}|${lastModified ?? ""}`;
    const held = summaries.get(key);
    if (held && held.stamp === stamp) return held.summary;
    const text = await readStored(key, currentScopePart()).catch(() => null);
    if (!text) return null;
    let summary: SequenceSummary;
    try {
        summary = sequenceSummary(parseSequence(text));
    } catch {
        return null; // not a sequence this viewer reads: listed, with no summary
    }
    summaries.set(key, {stamp, summary});
    return summary;
}

async function readStored(key: string, scope: string): Promise<string | null> {
    if (!runtime.isRestMode()) return window.localStorage.getItem(LOCAL_PREFIX + scope + ":" + key);
    const {filesApi} = await import("@/services/api/files");
    return new TextDecoder().decode(await filesApi.getBlob(scope as never, key));
}

/** Whether the sequence stored at `key` is the one on the clock and the clock is playing it. */
export const isPlayingStored = (key: string): boolean => useSequences.getState().loaded?.key === key && playbackClock.state().playing;

/** The row's play button: put the stored sequence on the clock (if it is not), back to its start
 *  -- the model as it was then -- and play it; pressed while it plays, pause it. One plays at a time. */
export async function togglePlayStored(key: string): Promise<void> {
    if (isPlayingStored(key)) return playbackClock.pause();
    if (useSequences.getState().loaded?.key !== key && !(await openStoredSequence(key))) return;
    await backToStart();
    playbackClock.play();
}

/** The clock back to the sequence's start, and the start on screen (the model as it was then). */
export async function backToStart(): Promise<void> {
    const doc = loadedSequence();
    if (!doc) return;
    await modelsReady;
    playbackClock.pause();
    playbackClock.seek(doc.range?.start ?? 0);
    await player?.settled();
}

/** Open the stored sequence and its tracks in the Timeline panel. */
export async function editStoredInTimeline(key: string): Promise<void> {
    if (useSequences.getState().loaded?.key !== key && !(await openStoredSequence(key))) return;
    const {reveal, CORE_PANEL_IDS} = await import("@/layout/panelActions");
    reveal(CORE_PANEL_IDS.timeline);
}

/** The files a stored sequence owns: itself and its copied results (`<name>.files/`). */
function ownedKeys(key: string, doc: AnimatedSequenceDoc | null): string[] {
    const folder = key.replace(/\.sequence\.json$/, ".files/");
    const assets = doc ? sequenceAssets(doc).filter((k) => k.startsWith(folder)) : [];
    return [key, ...assets];
}

/** Delete a stored sequence and its copied results from the scope; the open one is closed first
 *  (the user's own model given back). */
export async function deleteStoredSequence(key: string): Promise<boolean> {
    const done = await busy("Deleting…", async () => {
        const scope = currentScopePart();
        const text = await readStored(key, scope).catch(() => null);
        const doc = text ? parseSequence(text) : null;
        if (useSequences.getState().loaded?.key === key) closeSequence();
        if (!runtime.isRestMode()) {
            window.localStorage.removeItem(LOCAL_PREFIX + scope + ":" + key);
        } else {
            const {filesApi} = await import("@/services/api/files");
            for (const k of ownedKeys(key, doc)) await filesApi.deleteBlob(scope as never, k);
        }
        summaries.delete(key);
        return true;
    });
    void listSequences();
    return done === true;
}

/** Rename a stored sequence: stored again under the new name (with its results), the old one deleted. */
export async function renameStoredSequence(key: string, name: string): Promise<string | null> {
    const refusal = sequenceNameRefusal(name, key);
    if (refusal) {
        useSequences.setState({error: refusal});
        return null;
    }
    const clean = name.trim();
    const scope = currentScopePart();
    const text = await readStored(key, scope).catch(() => null);
    if (!text) return null;
    const old = parseSequence(text);
    // Stored again under the new name: the results it keeps are copied into its new folder and the
    // sequence points at the copies; then the old file and folder go.
    const saved = await busy("Renaming…", () => storeDocument({...old, name: clean}, scope));
    if (!saved) return null;
    await busy("Renaming…", async () => {
        if (!runtime.isRestMode()) return void window.localStorage.removeItem(LOCAL_PREFIX + scope + ":" + key);
        const {filesApi} = await import("@/services/api/files");
        for (const k of ownedKeys(key, old)) await filesApi.deleteBlob(scope as never, k);
    });
    summaries.delete(key);
    // The sequence on the clock follows its new name, where it is.
    if (useSequences.getState().loaded?.key === key) {
        const from = key.replace(/\.sequence\.json$/, ".files/");
        const to = saved.key.replace(/\.sequence\.json$/, ".files/");
        const onClock = player?.sequence();
        if (onClock) player!.update({...withSequenceAssets(onClock, (k) => (k.startsWith(from) ? to + k.slice(from.length) : k)), name: saved.stored.name});
        useSequences.setState((s) => (s.loaded ? {loaded: {...s.loaded, name: saved.stored.name, key: saved.key}} : {}));
    }
    void listSequences();
    return saved.key;
}

/** Why `name` cannot be a sequence's name in this scope, or null: it must say something, have no
 *  folder in it, and not be the name of another sequence here (`except`: the one being renamed). */
export function sequenceNameRefusal(name: string, except?: string): string | null {
    const clean = name.trim();
    if (!clean) return "A sequence needs a name";
    if (/[\\/]/.test(clean)) return "A sequence's name has no folder in it";
    const key = sequenceKey(clean);
    if (key === `${SEQUENCE_FOLDER}sequence.sequence.json` && !/[A-Za-z0-9]/.test(clean)) return "A sequence's name needs a letter or a digit";
    if (key !== except && useSequences.getState().stored.some((s) => s.key === key)) return `There is a sequence called "${clean}" here already`;
    return null;
}

/** Save the loaded sequence under another name in the current scope. */
export async function saveSequenceAs(name: string): Promise<string | null> {
    const refusal = sequenceNameRefusal(name);
    if (refusal) {
        useSequences.setState({error: refusal});
        return null;
    }
    return saveSequence(name);
}
/** Why the user cannot "add" a sequence to the current scope (save one), or "change" one that is there
 *  (rename or delete it), or null when they can. Whoever opens a personal, project or shared scope adds
 *  to it; what is there changes only in one's personal scope, else an administrator does it. Saving over
 *  a sequence is its uploader's or an administrator's: only the server knows whose it is, and where it
 *  refuses, the user is asked for another name (`storeDocument`). */
export function sequenceWriteRefusal(what: "add" | "change"): string | null {
    const scope = useScopeStore.getState().current;
    if (!scope || scope.kind === "user" || isAdminNow()) return null;
    if (what === "change") return `Only an administrator renames or deletes the files of ${scope.name}`;
    return scope.kind === "project" || scope.kind === "shared" ? null : `Only an administrator adds files to ${scope.name}`;
}

/** Save a stored sequence as a JSON download, without opening it. */
export async function downloadStored(key: string): Promise<boolean> {
    const text = await readStored(key, currentScopePart()).catch(() => null);
    if (!text || typeof document === "undefined") return false;
    const url = URL.createObjectURL(new Blob([text], {type: "application/json"}));
    const a = document.createElement("a");
    a.href = url;
    a.download = key.slice(key.lastIndexOf("/") + 1);
    a.click();
    setTimeout(() => URL.revokeObjectURL(url), 1000);
    return true;
}

/** List the scope's sequences again whenever the scope changes; returns the undo. */
export function watchScopeSequences(): () => void {
    void listSequences();
    return useScopeStore.subscribe((s, prev) => {
        if (s.current !== prev.current) void listSequences();
    });
}