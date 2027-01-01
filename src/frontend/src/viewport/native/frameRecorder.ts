// A recording of the three.js-free viewport's frames, for finding what makes the camera stutter: every
// frame drawn while it runs, with the time each phase of the frame took on this thread, when the GPU
// finished it, the renderer's counters, the pointer input that arrived, the heap -- and what else ran
// on the main thread between frames: long animation frames (with the scripts that ran in them, where
// the browser tells), long tasks, and the viewer's own load phases (`ada-load:*` measures). On stop,
// each slow frame is given the likeliest cause, and the whole of it is a report to copy or download.
//
// Plain numbers, browser APIs and the settings' names only; nothing here draws.

import {nativeMsaaChoice} from "@/state/perfStore";
import type {AdacppStats} from "@/viewport/adacpp/types";

/** Why a frame changed the samples a pixel, for which the renderer makes its targets again: the camera started
 *  to move, it came to rest, or the setting was changed. */
export type TargetsRemade = "move" | "rest" | "setting";

/** One frame's own phases, in ms on the main thread, as the scene measured them. */
export interface FramePhases {
    /** The animation-frame callback's timestamp (the browser's frame time). */
    rafTime: number;
    /** performance.now() when the scene started preparing the frame. */
    start: number;
    /** Camera update, drag smoothing, `beforeFrame` and `onBeforeDraw` listeners. */
    prepareMs: number;
    /** Deferred segment states pushed to the renderer. */
    flushMs: number;
    /** Lights, emitters and ramps advanced. */
    effectsMs: number;
    /** `renderer.render()`: culling, encoding and submitting the frame. */
    renderMs: number;
    /** The `onFrame` listeners (stats, linked panes, overlays). */
    listenersMs: number;
    /** The camera is moving by itself (a glide, a move to a view) or by a drag being smoothed. */
    moving: boolean;
    dragHeld: boolean;
    width: number;
    height: number;
    /** The camera this frame was drawn with (`CameraSample`): what a replay puts back, frame by frame. */
    camera?: CameraSample;
    /** Samples a pixel it was drawn with, and set when they are not those of the frame before. The targets are
     *  made again within this frame, so it is the frames after it that come late. Absent in older recordings. */
    samples?: number;
    targetsRemade?: TargetsRemade;
    /** performance.now() of the newest camera input when the frame was drawn, and when it was submitted: their
     *  difference is the input's age at submit; the frame's GPU done-signal then adds the rest of the lag. */
    inputAt?: number;
    submitAt?: number;
}

/** A camera as recorded: eye xyz, target xyz, up xyz, vertical fov (degrees), ortho height (0: perspective). */
export type CameraSample = number[];

/** One point of a recorded camera path: ms from the recording's first frame, and the camera then. */
export interface PathPoint {
    t: number;
    camera: CameraSample;
}

/** The camera path of a recording (frames without a camera -- recordings made before cameras were recorded --
 *  are left out). Empty when it has none. */
export function cameraPath(frames: readonly Pick<RecordedFrame, "start" | "camera">[]): PathPoint[] {
    const withCamera = frames.filter((f) => Array.isArray(f.camera) && f.camera.length >= 11);
    if (!withCamera.length) return [];
    const t0 = withCamera[0].start;
    return withCamera.map((f) => ({t: f.start - t0, camera: f.camera as CameraSample}));
}

/** The camera at `t` ms along `path`: between two recorded frames, the straight blend of the two (the replay
 *  runs at its own frame rate, which is not the recording's); before the start the first, after the end the
 *  last. The ortho height jumps, it is not blended across a switch. */
export function cameraAt(path: readonly PathPoint[], t: number): CameraSample | null {
    if (!path.length) return null;
    if (t <= path[0].t) return path[0].camera.slice();
    const last = path[path.length - 1];
    if (t >= last.t) return last.camera.slice();
    let lo = 0;
    let hi = path.length - 1;
    while (hi - lo > 1) {
        const mid = (lo + hi) >> 1;
        if (path[mid].t <= t) lo = mid;
        else hi = mid;
    }
    const a = path[lo];
    const b = path[hi];
    const k = b.t > a.t ? (t - a.t) / (b.t - a.t) : 1;
    const out = a.camera.map((v, i) => v + (b.camera[i] - v) * k);
    out[10] = (k < 0.5 ? a : b).camera[10];
    return out;
}

export interface RecordedFrame extends FramePhases {
    index: number;
    /** From the previous recorded frame's start; NaN for the first or after an idle gap. */
    intervalMs: number;
    /** Queue completion after submit: the GPU's work for this frame (and anything queued before it). */
    gpuMs: number | null;
    /** Newest input's age at submit, and its age when the GPU finished the frame (input to done). */
    inputAgeMs?: number;
    latencyMs?: number | null;
    /** Animation-frame callbacks the browser ran since the previous drawn frame (1 = none skipped). */
    callbacks: number;
    pointerMoves: number;
    stats: Pick<AdacppStats, "trianglesDrawn" | "trianglesTotal" | "clustersDrawn" | "clustersTotal" | "clustersOccluded" | "drawCalls" | "cullMs" | "gpuCulled" | "instances" | "geometries" | "lineVerticesDrawn"> | null;
    /** GPU pass times (timestamp queries) that landed since the previous recorded frame: of the renderer's frame
     *  `frame`, a few frames before this one. Each GPU frame is recorded once; null when none landed. */
    gpuPass?: {frame: number; ms: Record<string, number>; spanMs: number} | null;
    heapMB: number | null;
}

/** Main-thread work the browser or the viewer reported during the recording. */
export interface MainThreadEntry {
    kind: "loaf" | "longtask" | "load";
    name: string;
    start: number;
    durationMs: number;
    /** Long animation frames: how long input or rendering was held up. */
    blockingMs?: number;
    /** Long animation frames: the scripts that ran longest in it. */
    scripts?: {source: string; durationMs: number; invoker: string}[];
}

export type SettingValue = string | number | boolean | null;
export type Settings = Record<string, SettingValue>;

/** A setting changed during the recording: from the next frame drawn (`frame`) on, it was `to`. */
export interface SettingChange {
    /** performance.now() of the change. */
    at: number;
    /** Index of the first frame drawn after the change (= the frame count then). */
    frame: number;
    key: string;
    from: SettingValue;
    to: SettingValue;
}

/** Where the recorder reads the viewer's settings (the knobs) from, and learns of their changes. */
export interface SettingsSource {
    read(): Settings;
    subscribe(onChange: () => void): () => void;
}

/** The frames between two setting changes, measured apart: the A/B of toggling a knob while recording. */
export interface SettingSegment {
    /** Frame indices [from, to). */
    from: number;
    to: number;
    /** What changed at its start ("start" for the first). */
    change: string;
    frames: number;
    fps: number | null;
    intervalP50: number | null;
    intervalP95: number | null;
    gpuP50: number | null;
    cpuMean: number | null;
    trianglesDrawn: number | null;
    drawCalls: number | null;
    /** Frames by the samples a pixel they were drawn with; absent in recordings made before those were kept. */
    samples?: SampleCounts;
}

export interface SampleCounts {
    one: number;
    four: number;
}

export interface Recording {
    startedAt: string;
    durationMs: number;
    environment: Record<string, string | number | boolean | null>;
    /** The settings when the recording started; absent in recordings made before they were kept. */
    settings?: Settings;
    settingChanges?: SettingChange[];
    segments?: SettingSegment[];
    frames: RecordedFrame[];
    mainThread: MainThreadEntry[];
    analysis: Analysis;
}

export type Cause = "gpu" | "render-cpu" | "prepare-cpu" | "listeners" | "main-thread" | "load" | "gc" | "browser" | "input" | "targets made again" | "rest";

export interface SlowFrame {
    index: number;
    at: number;
    intervalMs: number;
    cause: Cause;
    detail: string;
}

export interface Analysis {
    frames: number;
    runs: number;
    fps: number | null;
    intervalP50: number | null;
    intervalP95: number | null;
    intervalP99: number | null;
    intervalMax: number | null;
    /** Share of frames in runs that came later than 1.5x the median interval. */
    slowShare: number;
    slow: SlowFrame[];
    causes: Partial<Record<Cause, number>>;
    phaseMeans: Record<"prepareMs" | "flushMs" | "effectsMs" | "renderMs" | "listenersMs" | "gpuMs" | "cullMs", number | null>;
    topScripts: {source: string; durationMs: number; count: number}[];
    loads: {name: string; durationMs: number; count: number}[];
}

/** A gap longer than this is idle, not a slow frame (as in frameStats). */
export const RECORD_RUN_GAP_MS = 250;
/** Frames kept at most: about four minutes at 60 fps. */
export const RECORD_MAX_FRAMES = 15_000;

export interface RecorderHost {
    readonly frameCounters: {callbacks: number; pointerMoves: number};
    renderStats(): AdacppStats;
    /** Resolves when the GPU has finished what was submitted so far. */
    submittedWorkDone(): Promise<void> | null;
    environment(): Record<string, string | number | boolean | null>;
}

interface Heap {
    usedJSHeapSize: number;
}

const heapMB = (): number | null => {
    const memory = (performance as unknown as {memory?: Heap}).memory;
    return memory ? memory.usedJSHeapSize / 1048576 : null;
};

const round = (v: number, d = 2) => Math.round(v * 10 ** d) / 10 ** d;

/** Records frames from the moment it is made until `stop()`. The scene hands it each frame's phases. */
export class FrameRecorder {
    private readonly frames: RecordedFrame[] = [];
    private readonly mainThread: MainThreadEntry[] = [];
    private readonly observers: PerformanceObserver[] = [];
    private readonly startedAt = new Date();
    private readonly t0 = performance.now();
    private lastCallbacks: number;
    private lastMoves: number;
    private lastStart = NaN;
    private lastTimingFrame = 0;
    private stopped = false;
    private readonly initialSettings: Settings | null;
    private lastSettings: Settings | null;
    private readonly changes: SettingChange[] = [];
    private unsubscribeSettings: (() => void) | null = null;
    dropped = 0;

    constructor(private readonly host: RecorderHost, settings?: SettingsSource) {
        this.lastCallbacks = host.frameCounters.callbacks;
        this.lastMoves = host.frameCounters.pointerMoves;
        this.initialSettings = settings ? {...settings.read()} : null;
        this.lastSettings = this.initialSettings;
        if (settings) {
            this.unsubscribeSettings = settings.subscribe(() => {
                if (this.stopped || !this.lastSettings) return;
                const now = settings.read();
                for (const key of new Set([...Object.keys(this.lastSettings), ...Object.keys(now)])) {
                    const from = this.lastSettings[key] ?? null;
                    const to = now[key] ?? null;
                    if (from !== to) this.changes.push({at: round(performance.now()), frame: this.frames.length, key, from, to});
                }
                this.lastSettings = {...now};
            });
        }
        this.observe("long-animation-frame", (e) => this.mainThread.push(loafEntry(e)));
        this.observe("longtask", (e) => this.mainThread.push({kind: "longtask", name: e.name, start: e.startTime, durationMs: round(e.duration)}));
        this.observe("measure", (e) => {
            if (e.name.startsWith("ada-load:")) {
                const detail = (e as PerformanceMeasure).detail;
                this.mainThread.push({kind: "load", name: e.name.slice(9) + (typeof detail === "string" ? ` ${detail}` : ""), start: e.startTime, durationMs: round(e.duration)});
            }
        });
    }

    get frameCount(): number {
        return this.frames.length;
    }

    private observe(type: string, on: (e: PerformanceEntry) => void): void {
        if (!PerformanceObserver.supportedEntryTypes?.includes(type)) return;
        try {
            const o = new PerformanceObserver((list) => {
                if (!this.stopped) for (const e of list.getEntries()) on(e);
            });
            o.observe({type, buffered: false});
            this.observers.push(o);
        } catch {
            // An entry type this browser lists but will not observe: recorded without it.
        }
    }

    /** One drawn frame. Called by the scene right after it submitted the frame. */
    frame(p: FramePhases): void {
        if (this.stopped) return;
        if (this.frames.length >= RECORD_MAX_FRAMES) {
            this.dropped++;
            return;
        }
        const c = this.host.frameCounters;
        const gap = p.start - this.lastStart;
        let stats: RecordedFrame["stats"] = null;
        let gpuPass: RecordedFrame["gpuPass"] = null;
        try {
            const s = this.host.renderStats();
            stats = {
                trianglesDrawn: s.trianglesDrawn, trianglesTotal: s.trianglesTotal, clustersDrawn: s.clustersDrawn,
                clustersTotal: s.clustersTotal, clustersOccluded: s.clustersOccluded, drawCalls: s.drawCalls,
                cullMs: round(s.cullMs, 3), gpuCulled: s.gpuCulled, instances: s.instances, geometries: s.geometries,
                lineVerticesDrawn: s.lineVerticesDrawn,
            };
            if (s.gpuTimingFrame && s.gpuTimingFrame !== this.lastTimingFrame && s.gpuPassMs) {
                this.lastTimingFrame = s.gpuTimingFrame;
                const ms: Record<string, number> = {};
                for (const [k, v] of Object.entries(s.gpuPassMs)) ms[k] = round(v, 4);
                gpuPass = {frame: s.gpuTimingFrame, ms, spanMs: round(s.gpuSpanMs ?? 0, 4)};
            }
        } catch {
            // no counters this frame
        }
        const f: RecordedFrame = {
            ...p,
            prepareMs: round(p.prepareMs, 3), flushMs: round(p.flushMs, 3), effectsMs: round(p.effectsMs, 3),
            renderMs: round(p.renderMs, 3), listenersMs: round(p.listenersMs, 3),
            ...(p.camera ? {camera: p.camera.map((v) => round(v, 5))} : {}),
            index: this.frames.length,
            intervalMs: gap > 0 && gap <= RECORD_RUN_GAP_MS ? round(gap) : NaN,
            gpuMs: null,
            ...(p.inputAt !== undefined && p.submitAt !== undefined ? {inputAgeMs: round(p.submitAt - p.inputAt), latencyMs: null} : {}),
            callbacks: c.callbacks - this.lastCallbacks,
            pointerMoves: c.pointerMoves - this.lastMoves,
            stats,
            gpuPass,
            heapMB: heapMB(),
        };
        this.lastCallbacks = c.callbacks;
        this.lastMoves = c.pointerMoves;
        this.lastStart = p.start;
        this.frames.push(f);
        const submitted = performance.now();
        void this.host.submittedWorkDone()?.then(() => {
            const done = performance.now();
            f.gpuMs = round(done - submitted);
            if (p.inputAt !== undefined) f.latencyMs = round(done - p.inputAt);
        });
    }

    /** End the recording: observers off, the report built. */
    stop(): Recording {
        this.stopped = true;
        for (const o of this.observers) o.disconnect();
        this.unsubscribeSettings?.();
        this.unsubscribeSettings = null;
        const env = {...this.host.environment(), droppedFrames: this.dropped};
        return {
            startedAt: this.startedAt.toISOString(),
            durationMs: round(performance.now() - this.t0),
            environment: env,
            ...(this.initialSettings
                ? {settings: this.initialSettings, settingChanges: this.changes, segments: settingSegments(this.frames, this.changes)}
                : {}),
            frames: this.frames,
            mainThread: this.mainThread,
            analysis: analyze(this.frames, this.mainThread),
        };
    }
}

function loafEntry(e: PerformanceEntry): MainThreadEntry {
    const loaf = e as PerformanceEntry & {
        blockingDuration?: number;
        scripts?: {duration: number; invoker?: string; sourceURL?: string; sourceFunctionName?: string; sourceCharPosition?: number}[];
    };
    const scripts = (loaf.scripts ?? [])
        .map((s) => ({
            source: `${s.sourceFunctionName || "(anonymous)"} ${shortUrl(s.sourceURL)}${s.sourceCharPosition && s.sourceCharPosition > 0 ? `:${s.sourceCharPosition}` : ""}`.trim(),
            durationMs: round(s.duration),
            invoker: s.invoker ?? "",
        }))
        .sort((a, b) => b.durationMs - a.durationMs)
        .slice(0, 5);
    return {kind: "loaf", name: "long-animation-frame", start: e.startTime, durationMs: round(e.duration), blockingMs: round(loaf.blockingDuration ?? 0), scripts};
}

function shortUrl(url?: string): string {
    if (!url) return "";
    try {
        const u = new URL(url);
        return u.pathname.split("/").slice(-2).join("/");
    } catch {
        return url;
    }
}

function quantile(sorted: number[], q: number): number | null {
    return sorted.length ? sorted[Math.min(sorted.length - 1, Math.floor(q * sorted.length))] : null;
}

function mean(values: number[]): number | null {
    return values.length ? round(values.reduce((a, b) => a + b, 0) / values.length, 3) : null;
}

/** How many of `frames` had 1 and 4 samples a pixel; null when none says. */
function sampleCounts(frames: readonly RecordedFrame[]): SampleCounts | null {
    const known = frames.filter((f) => f.samples !== undefined);
    if (!known.length) return null;
    const one = known.filter((f) => f.samples === 1).length;
    return {one, four: known.length - one};
}

/** What a frame that came late has to do with the renderer making its targets again, where `cause` is what its
 *  neighbours alone say. An interval is measured from the frame before, so frame `i` shows what the frame before
 *  it cost; and with two frames queued on the GPU, what the GPU still had to do for the one before that. */
function targetsCause(frames: readonly RecordedFrame[], i: number, cause: Cause, cpu: (f: RecordedFrame) => number): {cause: Cause; detail: string} | null {
    const prev = frames[i - 1];
    if (!prev) return null;
    const blame = (f: RecordedFrame) => ({
        cause: "targets made again" as const,
        detail: `frame #${f.index} went to ${f.samples} sample${f.samples === 1 ? "" : "s"}: render ${f.renderMs.toFixed(1)}ms, GPU ${f.gpuMs === null ? "–" : `${f.gpuMs.toFixed(1)}ms`}`,
    });
    if (prev.targetsRemade && (cause === "gpu" || cause === "render-cpu" || cause === "browser")) return blame(prev);
    const older = Number.isNaN(prev.intervalMs) ? undefined : frames[i - 2];
    if (older?.targetsRemade && older.gpuMs !== null && (cause === "gpu" || cause === "browser") && older.start + cpu(older) + older.gpuMs > prev.start + cpu(prev)) return blame(older);
    // The frame that follows a rest, or ends one, comes late because nothing was to be drawn, not for its own work.
    const why = frames[i].targetsRemade;
    if ((why === "move" || why === "rest") && (cause === "browser" || cause === "input")) {
        return {cause: "rest", detail: why === "rest" ? "the view waited for the camera to rest, then was drawn smoothed" : "the camera was at rest before this frame"};
    }
    return null;
}

/** Each slow frame's likeliest cause, and what the recording adds up to. Exported for tests. */
export function analyze(frames: RecordedFrame[], mainThread: MainThreadEntry[]): Analysis {
    const inRun = frames.filter((f) => !Number.isNaN(f.intervalMs));
    const sorted = inRun.map((f) => f.intervalMs).sort((a, b) => a - b);
    const p50 = quantile(sorted, 0.5);
    const runs = frames.length - inRun.length;
    const gpuSorted = frames.map((f) => f.gpuMs).filter((v): v is number => v !== null).sort((a, b) => a - b);
    const gpuP50 = quantile(gpuSorted, 0.5) ?? 0;
    const cpu = (f: RecordedFrame) => f.prepareMs + f.flushMs + f.effectsMs + f.renderMs + f.listenersMs;
    const cpuP50 = quantile(frames.map(cpu).sort((a, b) => a - b), 0.5) ?? 0;

    const slow: SlowFrame[] = [];
    const causes: Partial<Record<Cause, number>> = {};
    const threshold = p50 === null ? Infinity : Math.max(1.5 * p50, p50 + 4);
    for (let i = 0; i < frames.length; i++) {
        const f = frames[i];
        if (Number.isNaN(f.intervalMs) || f.intervalMs <= threshold) continue;
        const prev = frames[i - 1];
        const from = prev ? prev.start : f.start - f.intervalMs;
        const overlapping = mainThread.filter((m) => m.start < f.start && m.start + m.durationMs > from);
        const blocked = overlapping.filter((m) => m.kind !== "load").reduce((a, m) => Math.max(a, m.durationMs), 0);
        const loads = overlapping.filter((m) => m.kind === "load");
        const heapDrop = prev && prev.heapMB !== null && f.heapMB !== null ? prev.heapMB - f.heapMB : 0;
        const ownCpu = prev ? cpu(prev) : 0;
        let cause: Cause;
        let detail: string;
        if (loads.length) {
            cause = "load";
            detail = loads.map((l) => `${l.name} ${l.durationMs.toFixed(1)}ms`).join(", ");
        } else if (heapDrop > 8) {
            cause = "gc";
            detail = `heap fell ${heapDrop.toFixed(0)} MB`;
        } else if (prev && prev.gpuMs !== null && prev.gpuMs > Math.max(2 * gpuP50, f.intervalMs * 0.6)) {
            cause = "gpu";
            detail = `previous frame's GPU ${prev.gpuMs.toFixed(1)}ms (median ${gpuP50.toFixed(1)})`;
        } else if (prev && ownCpu > Math.max(2 * cpuP50, f.intervalMs * 0.5)) {
            const phases = (["prepareMs", "flushMs", "effectsMs", "renderMs", "listenersMs"] as const).map((k) => [k, prev[k]] as const);
            const [worst, ms] = phases.reduce((a, b) => (b[1] > a[1] ? b : a));
            cause = worst === "renderMs" ? "render-cpu" : worst === "listenersMs" ? "listeners" : "prepare-cpu";
            detail = `${worst.replace("Ms", "")} ${ms.toFixed(1)}ms of ${ownCpu.toFixed(1)}ms frame CPU`;
        } else if (blocked > f.intervalMs * 0.4) {
            cause = "main-thread";
            const top = overlapping.flatMap((m) => m.scripts ?? []).sort((a, b) => b.durationMs - a.durationMs)[0];
            detail = `main thread busy ${blocked.toFixed(0)}ms` + (top ? ` (${top.source} ${top.durationMs.toFixed(0)}ms via ${top.invoker})` : "");
        } else if (f.callbacks <= 1 && f.dragHeld && f.pointerMoves === 0) {
            cause = "input";
            detail = "no pointer move arrived for this frame";
        } else {
            cause = "browser";
            detail = f.callbacks <= 1
                ? "no animation-frame callback in the gap: the browser produced no frame (compositor / GPU back-pressure / vsync miss)"
                : `${f.callbacks - 1} callback(s) drew nothing in the gap`;
        }
        const targets = targetsCause(frames, i, cause, cpu);
        if (targets) ({cause, detail} = targets);
        causes[cause] = (causes[cause] ?? 0) + 1;
        slow.push({index: f.index, at: round(f.start), intervalMs: f.intervalMs, cause, detail});
    }

    const scripts = new Map<string, {durationMs: number; count: number}>();
    const loadTotals = new Map<string, {durationMs: number; count: number}>();
    for (const m of mainThread) {
        for (const s of m.scripts ?? []) {
            const e = scripts.get(s.source) ?? {durationMs: 0, count: 0};
            e.durationMs += s.durationMs;
            e.count++;
            scripts.set(s.source, e);
        }
        if (m.kind === "load") {
            const key = m.name.split(" ")[0];
            const e = loadTotals.get(key) ?? {durationMs: 0, count: 0};
            e.durationMs += m.durationMs;
            e.count++;
            loadTotals.set(key, e);
        }
    }
    const span = inRun.reduce((a, f) => a + f.intervalMs, 0);
    const pick = (k: keyof RecordedFrame) => frames.map((f) => f[k]).filter((v): v is number => typeof v === "number" && !Number.isNaN(v));
    return {
        frames: frames.length,
        runs,
        fps: span > 0 ? round((1000 * inRun.length) / span, 1) : null,
        intervalP50: p50,
        intervalP95: quantile(sorted, 0.95),
        intervalP99: quantile(sorted, 0.99),
        intervalMax: sorted.length ? sorted[sorted.length - 1] : null,
        slowShare: inRun.length ? round(slow.length / inRun.length, 4) : 0,
        slow,
        causes,
        phaseMeans: {
            prepareMs: mean(pick("prepareMs")), flushMs: mean(pick("flushMs")), effectsMs: mean(pick("effectsMs")),
            renderMs: mean(pick("renderMs")), listenersMs: mean(pick("listenersMs")), gpuMs: mean(pick("gpuMs")),
            cullMs: mean(frames.map((f) => f.stats?.cullMs).filter((v): v is number => typeof v === "number")),
        },
        topScripts: [...scripts].map(([source, v]) => ({source, durationMs: round(v.durationMs), count: v.count}))
            .sort((a, b) => b.durationMs - a.durationMs).slice(0, 10),
        loads: [...loadTotals].map(([name, v]) => ({name, durationMs: round(v.durationMs), count: v.count}))
            .sort((a, b) => b.durationMs - a.durationMs),
    };
}

/** The frames cut at each setting change, each stretch measured on its own. Changes that land on the same
 *  frame (a knob that sets two values, or two clicks before a frame was drawn) start one segment together.
 *  Exported for tests. */
export function settingSegments(frames: readonly RecordedFrame[], changes: readonly SettingChange[]): SettingSegment[] {
    const cuts = new Map<number, string[]>();
    for (const c of changes) {
        const at = Math.min(Math.max(0, c.frame), frames.length);
        cuts.set(at, [...(cuts.get(at) ?? []), `${c.key} ${c.from} → ${c.to}`]);
    }
    const starts = [0, ...[...cuts.keys()].filter((k) => k > 0).sort((a, b) => a - b)];
    const out: SettingSegment[] = [];
    for (let i = 0; i < starts.length; i++) {
        const from = starts[i];
        const to = i + 1 < starts.length ? starts[i + 1] : frames.length;
        const fs = frames.slice(from, to);
        // The first frame of a segment measures the gap from before the change: left out of its timing.
        const inRun = fs.slice(1).filter((f) => !Number.isNaN(f.intervalMs));
        const intervals = inRun.map((f) => f.intervalMs).sort((a, b) => a - b);
        const span = intervals.reduce((a, b) => a + b, 0);
        const gpu = fs.map((f) => f.gpuMs).filter((v): v is number => v !== null).sort((a, b) => a - b);
        const tris = fs.map((f) => f.stats?.trianglesDrawn).filter((v): v is number => typeof v === "number");
        const draws = fs.map((f) => f.stats?.drawCalls).filter((v): v is number => typeof v === "number");
        const samples = sampleCounts(fs);
        out.push({
            from,
            to,
            change: from === 0 ? ["start", ...(cuts.get(0) ?? [])].join("; ") : (cuts.get(from) ?? []).join("; "),
            frames: fs.length,
            fps: span > 0 ? round((1000 * intervals.length) / span, 1) : null,
            intervalP50: quantile(intervals, 0.5),
            intervalP95: quantile(intervals, 0.95),
            gpuP50: quantile(gpu, 0.5),
            cpuMean: mean(fs.map((f) => f.prepareMs + f.flushMs + f.effectsMs + f.renderMs + f.listenersMs)),
            trianglesDrawn: tris.length ? Math.round(tris.reduce((a, b) => a + b, 0) / tris.length) : null,
            drawCalls: draws.length ? Math.round(draws.reduce((a, b) => a + b, 0) / draws.length) : null,
            ...(samples ? {samples} : {}),
        });
    }
    return out;
}

const framesBySamples = (s: SampleCounts) => `${s.one} with 1 sample, ${s.four} with 4`;

/** The choice of edge smoothing the recording ran with (and each it was changed to), and what it came to. */
function smoothingLine(r: Recording): string[] {
    const samples = sampleCounts(r.frames);
    if (!samples) return [];
    const changes = (r.settingChanges ?? []).filter((c) => c.key === "nativeMsaa").map((c) => c.to);
    const chosen = r.settings && "nativeMsaa" in r.settings ? [r.settings.nativeMsaa, ...changes] : [];
    const names = chosen.map((v) => nativeMsaaChoice(v).label).join(" → ");
    return [`edge smoothing (MSAA)${names ? ` ${names}` : ""} · frames: ${framesBySamples(samples)}`];
}

const fmt = (v: number | null, d = 1) => (v === null ? "–" : v.toFixed(d));

/** The recording as text short enough to paste into a chat: the numbers, the causes, the worst frames. */
export function recordingSummary(r: Recording): string {
    const a = r.analysis;
    const lines = [
        `ada viewer frame recording, ${r.startedAt}, ${(r.durationMs / 1000).toFixed(1)} s`,
        `env: ${Object.entries(r.environment).map(([k, v]) => `${k}=${v}`).join(", ")}`,
        `frames ${a.frames} in ${a.runs} run(s) · ${fmt(a.fps)} fps while drawing`,
        `interval p50 ${fmt(a.intervalP50)} · p95 ${fmt(a.intervalP95)} · p99 ${fmt(a.intervalP99)} · max ${fmt(a.intervalMax)} ms`,
        `slow frames (>1.5x median) ${a.slow.length} = ${(a.slowShare * 100).toFixed(1)}% · causes: ${Object.entries(a.causes).sort((x, y) => (y[1] ?? 0) - (x[1] ?? 0)).map(([k, v]) => `${k} ${v}`).join(", ") || "none"}`,
        `mean ms/frame: prepare ${fmt(a.phaseMeans.prepareMs, 2)} · flush ${fmt(a.phaseMeans.flushMs, 2)} · effects ${fmt(a.phaseMeans.effectsMs, 2)} · render ${fmt(a.phaseMeans.renderMs, 2)} (cull ${fmt(a.phaseMeans.cullMs, 2)}) · listeners ${fmt(a.phaseMeans.listenersMs, 2)} · gpu ${fmt(a.phaseMeans.gpuMs, 2)}`,
    ];
    lines.push(...smoothingLine(r));
    if (r.settings) lines.push(`settings at start: ${Object.entries(r.settings).map(([k, v]) => `${k}=${v}`).join(", ")}`);
    if (r.segments && r.segments.length > 1) {
        lines.push("by setting (frames between changes; the first frame after a change is left out of its timing):");
        for (const s of r.segments) {
            lines.push(`  #${s.from}-${s.to - 1} ${s.change}: ${s.frames} frames · ${fmt(s.fps)} fps · p50 ${fmt(s.intervalP50)} p95 ${fmt(s.intervalP95)} ms · gpu p50 ${fmt(s.gpuP50)} ms · cpu ${fmt(s.cpuMean, 2)} ms · tris ${s.trianglesDrawn ?? "–"} · draws ${s.drawCalls ?? "–"}${s.samples ? ` · ${framesBySamples(s.samples)}` : ""}`);
        }
    }
    const last = r.frames[r.frames.length - 1]?.stats;
    if (last) lines.push(`scene: ${last.instances} instances, ${last.geometries} geometries, tris ${last.trianglesDrawn}/${last.trianglesTotal}, clusters ${last.clustersDrawn}/${last.clustersTotal} (occluded ${last.clustersOccluded}), draws ${last.drawCalls}, gpu-culled ${last.gpuCulled}`);
    if (a.loads.length) lines.push(`loads during recording: ${a.loads.map((l) => `${l.name} x${l.count} ${l.durationMs.toFixed(0)}ms`).join(", ")}`);
    if (a.topScripts.length) {
        lines.push("top scripts in long animation frames:");
        for (const s of a.topScripts.slice(0, 6)) lines.push(`  ${s.durationMs.toFixed(0)}ms x${s.count}  ${s.source}`);
    }
    const worst = [...a.slow].sort((x, y) => y.intervalMs - x.intervalMs).slice(0, 15);
    if (worst.length) {
        lines.push("worst frames (index, interval, cause, detail | phases of the frame before):");
        for (const s of worst) {
            const p = r.frames[s.index - 1];
            const ph = p ? ` | prep ${p.prepareMs} flush ${p.flushMs} fx ${p.effectsMs} render ${p.renderMs} lst ${p.listenersMs} gpu ${p.gpuMs ?? "–"} cb ${r.frames[s.index].callbacks} mv ${r.frames[s.index].pointerMoves}` : "";
            lines.push(`  #${s.index} ${s.intervalMs.toFixed(1)}ms ${s.cause}: ${s.detail}${ph}`);
        }
    }
    return lines.join("\n");
}
