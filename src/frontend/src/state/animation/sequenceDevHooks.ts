// In a development build only: the animated sequences as `window.__adaSequences`, for an automated
// scenario (an end-to-end demo) to record what it does as a sequence, save it, and open it again to
// compare its replay with a recording of the run -- without a panel on screen that the run did not
// have. As `window.__adaSpaceMouse` is for the 3D mouse (utils/spacemouse/spaceMouseDevice.ts).

import {playbackClock} from "@/state/playbackClock";
import {settlePlayback} from "@/state/playbackSettle";

import {useCellBuilderStore} from "@/state/cellBuilderStore";
import {activeViewport} from "@/viewport/api/viewportApi";

import {setRecordSettings, useSceneCameras} from "./sceneCameras";
import * as sequences from "./sequences";

export interface SequenceDevHooks {
    /** Start recording; `camera` settings override the Timeline panel's for this take. */
    start(name: string, camera?: {hz?: number; smoothing?: number; tolerance?: number}): void;
    /** Stop: a summary of the sequence now on the clock. */
    stop(): {duration: number; steps: Record<string, number>; cameraKeys: number} | null;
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
            sequences.startSequenceRecording(name);
        },
        stop: () => {
            const doc = sequences.stopSequenceRecording();
            if (!doc) return null;
            const steps: Record<string, number> = {};
            for (const [id, c] of Object.entries(doc.channels)) steps[id] = c.steps.length;
            return {duration: doc.duration, steps, cameraKeys: doc.camera?.keys.length ?? 0};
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
            };
        },
    };
    (window as unknown as {__adaSequences: SequenceDevHooks}).__adaSequences = hooks;
}
