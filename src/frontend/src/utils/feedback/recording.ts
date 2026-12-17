// "Record" in the Feedback panel: wires a `TraceBuilder` (./traceBuilder) to the viewer while the
// user does the steps again, and optionally records the screen (`./screenRecorder`, only when the
// user ticked it and the browser's own picker was answered).
//
// The recording state is a tiny external store (`useRecording`) so the floating "Recording… Stop"
// indicator and the panel both follow it. Stopping hands the finished trace (and any video) to the
// feedback draft (`./draftStore`) and reopens the panel.

import {useConsoleLogStore} from "@/state/consoleLogStore";
import {useModelSessionStore} from "@/state/modelSession";
import {useViewerHistoryStore} from "@/state/viewerHistoryStore";

import {captureEnv, captureModel} from "../issueReport/collectReport";
import {RECORDING_MAX_MS, TraceBuilder, type CameraPose, type TraceDoc} from "./traceBuilder";
import {setRecordingState as set} from "./recordingState";
import type {ScreenRecording} from "./screenRecorder";

export {recordingState, useRecording, type RecordingState} from "./recordingState";

/** What the device says about itself: what the load metrics record too (cores, memory, GPU). */
export function deviceInfo(): Record<string, unknown> {
    const out: Record<string, unknown> = {};
    if (typeof navigator !== "undefined") {
        out.cores = navigator.hardwareConcurrency || 0;
        const dm = (navigator as unknown as {deviceMemory?: number}).deviceMemory;
        if (typeof dm === "number") out.memory_gb = dm;
        out.user_agent = navigator.userAgent;
    }
    if (typeof window !== "undefined") {
        out.viewport = {width: window.innerWidth, height: window.innerHeight, dpr: window.devicePixelRatio || 1};
    }
    try {
        const canvas = typeof document !== "undefined" ? (document.querySelector("canvas") as HTMLCanvasElement | null) : null;
        const gl = (canvas?.getContext("webgl2") ?? null) as WebGL2RenderingContext | null;
        const dbg = gl?.getExtension("WEBGL_debug_renderer_info");
        if (gl && dbg) out.gpu_renderer = String(gl.getParameter(dbg.UNMASKED_RENDERER_WEBGL) || "").slice(0, 200);
    } catch {
        // no GPU facts
    }
    return out;
}

let builder: TraceBuilder | null = null;
let stops: (() => void)[] = [];
let screen: ScreenRecording | null = null;
let onDone: ((trace: TraceDoc, video: Blob | null, note: string | null) => void) | null = null;

async function cameraPose(): Promise<CameraPose | null> {
    try {
        const {captureLoadingView} = await import("@/utils/scene/loadingView");
        const v = captureLoadingView();
        return v ? {position: v.position, target: v.target, up: v.up} : null;
    } catch {
        return null;
    }
}

/** Start recording. `withScreen`: also record the screen (the browser asks which screen first; a
 *  refusal records the trace alone). `done` gets the trace when it stops. */
export async function startRecording(
    withScreen: boolean,
    done: (trace: TraceDoc, video: Blob | null, note: string | null) => void,
    videoMaxBytes?: number,
): Promise<void> {
    if (builder) return;
    const b = new TraceBuilder();
    builder = b;
    onDone = done;
    stops = [];

    if (withScreen) {
        try {
            const {startScreenRecording} = await import("./screenRecorder");
            screen = await startScreenRecording(videoMaxBytes, () => void stopRecording());
        } catch (err) {
            screen = null;
            b.note(`screen recording not started: ${err instanceof Error ? err.name : "refused"}`);
        }
    }

    stops.push(
        useViewerHistoryStore.subscribe((s, prev) => {
            if (s.lastApplied && s.lastApplied !== prev.lastApplied) {
                b.action(`${s.lastApplied.direction}: ${s.lastApplied.label}`, s.lastApplied.direction === "undo" ? "undone" : "done");
            } else if (!s.applying && s.past !== prev.past && s.past.length && s.past[s.past.length - 1] !== prev.past[prev.past.length - 1]) {
                b.action(s.past[s.past.length - 1].label);
            }
            set({events: b.events.length});
        }),
    );
    let lastConsole = useConsoleLogStore.getState().entries.at(-1)?.id ?? 0;
    stops.push(
        useConsoleLogStore.subscribe((s) => {
            for (const e of s.entries) {
                if (e.id <= lastConsole || e.level === "debug") continue;
                b.console(e.level, e.stack && !e.text.includes(e.stack) ? `${e.text}\n${e.stack}` : e.text);
            }
            lastConsole = s.entries.at(-1)?.id ?? lastConsole;
            set({events: b.events.length});
        }),
    );
    stops.push(
        useModelSessionStore.subscribe((s, prev) => {
            if (s.session !== prev.session) b.model(s.session ? [...s.session.groups.keys()] : []);
        }),
    );
    const sample = window.setInterval(() => {
        void cameraPose().then((pose) => b.camera(pose));
        void import("@/viewport/api/viewportApi")
            .then(({activeViewport}) => b.selection(activeViewport()?.selectionCount() ?? 0))
            .catch(() => undefined);
        set({events: b.events.length});
        if (b.elapsed() > RECORDING_MAX_MS) void stopRecording("stopped after the 10 minute limit");
    }, 500);
    stops.push(() => window.clearInterval(sample));

    b.model(useModelSessionStore.getState().session ? [...useModelSessionStore.getState().session!.groups.keys()] : []);
    b.camera(await cameraPose());
    set({active: true, startedAt: Date.now(), screen: !!screen, events: b.events.length});
}

/** Stop recording and hand the trace over. */
export async function stopRecording(why?: string): Promise<void> {
    const b = builder;
    if (!b) return;
    builder = null;
    for (const s of stops) s();
    stops = [];
    if (why) b.note(why);
    let video: Blob | null = null;
    let note: string | null = why ?? null;
    if (screen) {
        const r = screen;
        screen = null;
        const out = await r.stop();
        video = out.blob;
        if (out.truncated) note = "The screen recording reached its size limit and stopped early.";
    }
    const trace = b.finish({scene: captureModel(), env: captureEnv(), device: deviceInfo()});
    set({active: false, startedAt: null, screen: false, events: 0});
    const cb = onDone;
    onDone = null;
    cb?.(trace, video, note);
}
