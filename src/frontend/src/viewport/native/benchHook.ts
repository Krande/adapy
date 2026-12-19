// A hook for benchmark scripts (scripts/profiling/native_camera_bench.cjs), on `window.__adaBench` in the dev
// server only: replay a recorded camera path under the settings given and hand back the new recording, so a
// change to the renderer or the viewport is measured on exactly the movement a person made. No three.js here.
import {usePerfStore} from "@/state/perfStore";
import {useBulkLoadStore} from "@/state/bulkLoadStore";
import {cameraAt, cameraPath, FrameRecorder, type Recording, type Settings} from "./frameRecorder";
import {currentSettings, recordedSettings} from "./recordedSettings";
import type {NativeScene} from "./nativeScene";

export interface BenchStatus {
    models: number;
    bulkLoading: boolean;
    canvas: [number, number];
    settings: Settings;
}

export interface BenchReplayOptions {
    /** Idle stretches of the path (no frame for longer than this, ms) are cut to this: no frame is drawn
     *  while the camera stands still, so they only cost wall time. 0 keeps them. */
    squeezeGapsMs?: number;
}

export interface AdaBench {
    status(): BenchStatus;
    /** Performance settings to apply (any `usePerfStore` field); returns them as they are now. */
    set(settings: Record<string, unknown>): Settings;
    /** Play `recording`'s camera path back at its own timing while recording; resolves with the recording. */
    replay(recording: Pick<Recording, "frames">, opts?: BenchReplayOptions): Promise<Recording>;
}

declare global {
    interface Window {
        __adaBench?: AdaBench;
    }
}

const wait = (ms: number) => new Promise<void>((r) => setTimeout(r, ms));

/** Puts the hook on `window` for `scene`; returns its removal. Nothing outside the dev server. */
export function bindBenchHook(scene: NativeScene): () => void {
    if (typeof window === "undefined" || !import.meta.env?.DEV) return () => {};
    const bench: AdaBench = {
        status: () => ({
            models: Number(scene.environment().models ?? 0),
            bulkLoading: useBulkLoadStore.getState().active,
            canvas: String(scene.environment().canvas ?? "0x0").split("x").map(Number) as [number, number],
            settings: currentSettings(),
        }),
        set(settings) {
            usePerfStore.setState(settings as Partial<ReturnType<typeof usePerfStore.getState>>);
            scene.invalidate();
            return currentSettings();
        },
        async replay(recording, opts = {}) {
            const squeeze = opts.squeezeGapsMs ?? 250;
            let path = cameraPath(recording.frames ?? []);
            if (path.length < 2) throw new Error("no camera path in that recording");
            if (squeeze > 0) {
                let cut = 0;
                path = path.map((p, i) => {
                    if (i > 0) {
                        const gap = p.t - path[i - 1].t;
                        if (gap > squeeze) cut += gap - squeeze;
                    }
                    return {t: p.t - cut, camera: p.camera};
                });
            }
            scene.recorder?.stop();
            scene.applyCameraSample(path[0].camera);
            // A moment at the start pose: its first frames (pipelines, culling's first pass) are not the path's.
            await wait(500);
            const recorder = new FrameRecorder(scene, recordedSettings);
            scene.recorder = recorder;
            const end = path[path.length - 1].t;
            await new Promise<void>((resolve) => {
                let begin = 0;
                const step = (now: number) => {
                    if (!begin) begin = now;
                    const t = now - begin;
                    const c = cameraAt(path, t);
                    if (c) scene.applyCameraSample(c);
                    if (t >= end) resolve();
                    else requestAnimationFrame(step);
                };
                requestAnimationFrame(step);
            });
            scene.recorder = null;
            // The last frames' GPU times.
            await wait(400);
            return recorder.stop();
        },
    };
    window.__adaBench = bench;
    return () => {
        if (window.__adaBench === bench) delete window.__adaBench;
    };
}
