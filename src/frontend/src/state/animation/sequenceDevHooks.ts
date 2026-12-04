// In a development build only: the animated sequences as `window.__adaSequences`, for an automated
// scenario (an end-to-end demo) to record what it does as a sequence, save it, and open it again to
// compare its replay with a recording of the run -- without a panel on screen that the run did not
// have. As `window.__adaSpaceMouse` is for the 3D mouse (utils/spacemouse/spaceMouseDevice.ts).

import {playbackClock} from "@/state/playbackClock";
import {settlePlayback} from "@/state/playbackSettle";

import {useCellBuilderStore} from "@/state/cellBuilderStore";
import {activeViewport} from "@/viewport/api/viewportApi";

import {SEQUENCE_CLOCK_TRACK} from "./animatedSequence";
import {cameraDirector} from "./cameraDirector";
import {setRecordSettings, useSceneCameras} from "./sceneCameras";
import {sequenceStarterSpaces} from "./starterCells";
import * as sequences from "./sequences";

export interface SequenceDevHooks {
    /** Start recording; `camera` settings override the Timeline panel's for this take. Returns the
     *  time it started (ms since the epoch), so a scenario places the sequence's 0 in its video. */
    start(name: string, camera?: {hz?: number; smoothing?: number; tolerance?: number}): number;
    /** Stop: a summary of the sequence now on the clock -- each channel's step count and the steps'
     *  times (seconds), which line two recordings of the same run up step by step. */
    stop(): {duration: number; steps: Record<string, number>; times: Record<string, number[]>; cameraKeys: number} | null;
    /** Store the sequence on the clock in the scope (another one: `scope`, e.g. "user:me"); its key. */
    save(name?: string, scope?: string): Promise<string | null>;
    /** Put a stored sequence on the clock. */
    open(key: string, scope?: string): Promise<boolean>;
    list(): Promise<string[]>;
    /** Go to `t` seconds, paused, and resolve once the state there is on screen. */
    seek(t: number): Promise<void>;
    close(): void;
    /** What the last save, open or list said went wrong, or null. */
    error(): string | null;
    /** What is on screen now, for a scenario to check: the model's spaces, the session, the camera looked through and the view's camera, the clock. */
    state(): Record<string, unknown>;
}

export function installSequenceDevHooks(): void {
    if (typeof window === "undefined") return;
    const hooks: SequenceDevHooks = {
        start: (name, camera) => {
            if (camera) setRecordSettings(camera);
            const at = Date.now();
            sequences.startSequenceRecording(name);
            return at;
        },
        stop: () => {
            const doc = sequences.stopSequenceRecording();
            if (!doc) return null;
            const steps: Record<string, number> = {};
            const times: Record<string, number[]> = {};
            for (const [id, c] of Object.entries(doc.channels)) {
                steps[id] = c.steps.length;
                times[id] = c.steps.map((s) => Math.round(s.t * 1000) / 1000);
            }
            return {duration: doc.duration, steps, times, cameraKeys: doc.camera?.keys.length ?? 0};
        },
        save: (name, scope) => sequences.saveSequence(name, scope),
        open: async (key, scope) => (await sequences.openStoredSequence(key, scope)) !== null,
        list: async () => (await sequences.listSequences()).map((s) => s.key),
        seek: async (t) => {
            playbackClock.pause();
            playbackClock.seek(t);
            await settlePlayback();
        },
        close: () => sequences.closeSequence(),
        error: () => sequences.useSequences.getState().error,
        state: () => {
            const b = useCellBuilderStore.getState();
            return {
                cells: Object.keys(b.cells).length,
                active: b.active,
                repMode: b.repMode,
                sideBySide: b.sideBySide,
                result: b.resultSourceName,
                lookingThrough: useSceneCameras.getState().activeId,
                view: activeViewport()?.cameraPose() ?? null,
                time: playbackClock.time(),
                loaded: sequences.useSequences.getState().loaded,
                models: sequences.useSequences.getState().models,
                modelsNotice: sequences.useSequences.getState().modelsNotice,
                // What a sequence leaves behind, if anything: the scene's cameras, what the director
                // draws of them, the clock's tracks.
                cameras: useSceneCameras.getState().doc.cameras.map((c) => ({id: c.id, name: c.name, keys: c.keys.length})),
                drawing: cameraDirector().drawing(),
                clockTracks: playbackClock.state().tracks,
                sequenceTrack: playbackClock.hasTrack(SEQUENCE_CLOCK_TRACK),
                cellNames: Object.values(b.cells).map((c) => c.name),
                // The shell's starter spaces a replay leaves out, as last asked (./starterCells.ts).
                starters: sequenceStarterSpaces(),
                lockToView: useSceneCameras.getState().lockToView,
                lockToViewDefault: useSceneCameras.getState().lockToViewDefault,
            };
        },
    };
    (window as unknown as {__adaSequences: SequenceDevHooks}).__adaSequences = hooks;
}
