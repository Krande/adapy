// The stats panel of the three.js-free viewport (Options > Performance > Show Stats): the frame rate
// and frame times of what was drawn, CPU and GPU time per frame, the renderer's counters, and a
// sparkline of recent frames. Frames are recorded as they are drawn; the text is redrawn four times a
// second, not per frame.
//
// Copy stats puts what the panel shows, and where it runs, on the clipboard. Record keeps every frame
// until Stop (frameRecorder.ts): each phase's time, the GPU's, the input and what else held the main
// thread -- then names the likeliest cause of each slow frame; the report is copied or downloaded.
import React from "react";
import {useOptionsStore} from "@/state/optionsStore";
import type {PanelCounters} from "./cullCounts";
import type {NativeScene} from "./nativeScene";
import {createFrameRing, intervalsInOrder, recordFrame, summarize, type FrameSummary} from "./frameStats";
import {cameraAt, cameraPath, FrameRecorder, recordingSummary, type Recording} from "./frameRecorder";
import {Knobs} from "./NativeStatsKnobs";
import {recordedSettings} from "./recordedSettings";
import {count, ms, samplesText, statsText, type FrameRates} from "./statsText";

async function copyText(text: string): Promise<boolean> {
    try {
        await navigator.clipboard.writeText(text);
        return true;
    } catch {
        // No clipboard permission (an insecure origin, a denied prompt): the old way.
        const area = document.createElement("textarea");
        area.value = text;
        area.style.position = "fixed";
        area.style.opacity = "0";
        document.body.appendChild(area);
        area.select();
        const ok = document.execCommand("copy");
        area.remove();
        return ok;
    }
}

function download(name: string, text: string): void {
    const url = URL.createObjectURL(new Blob([text], {type: "application/json"}));
    const a = document.createElement("a");
    a.href = url;
    a.download = name;
    a.click();
    setTimeout(() => URL.revokeObjectURL(url), 1000);
}

const btn = "rounded-sm bg-gray-700/90 px-1.5 py-0.5 hover:bg-gray-600 disabled:opacity-50";

const REFRESH_MS = 250;
const SPARK_W = 200;
const SPARK_H = 36;
/** The sparkline's top, in ms: a frame slower than this is drawn at the top. */
const SPARK_MAX_MS = 50;

interface Heap {
    usedJSHeapSize: number;
}

function drawSpark(canvas: HTMLCanvasElement, intervals: number[]): void {
    const ctx = canvas.getContext("2d");
    if (!ctx) return;
    const ratio = globalThis.devicePixelRatio || 1;
    canvas.width = SPARK_W * ratio;
    canvas.height = SPARK_H * ratio;
    ctx.scale(ratio, ratio);
    ctx.clearRect(0, 0, SPARK_W, SPARK_H);
    const y = (v: number) => SPARK_H - (Math.min(v, SPARK_MAX_MS) / SPARK_MAX_MS) * SPARK_H;
    // 60 and 30 frames per second.
    ctx.strokeStyle = "rgba(255,255,255,0.15)";
    for (const guide of [1000 / 60, 1000 / 30]) {
        ctx.beginPath();
        ctx.moveTo(0, y(guide));
        ctx.lineTo(SPARK_W, y(guide));
        ctx.stroke();
    }
    const step = SPARK_W / Math.max(1, intervals.length - 1);
    ctx.strokeStyle = "#7dd3fc";
    ctx.beginPath();
    let open = false;
    intervals.forEach((v, i) => {
        if (Number.isNaN(v)) {
            open = false; // a run starts here: the idle gap before it is not drawn
            return;
        }
        if (open) ctx.lineTo(i * step, y(v));
        else ctx.moveTo(i * step, y(v));
        open = true;
    });
    ctx.stroke();
}

const KNOBS_OPEN_KEY = "ada.nativeStats.knobsOpen";

function readKnobsOpen(): boolean {
    try {
        return globalThis.localStorage?.getItem(KNOBS_OPEN_KEY) === "1";
    } catch {
        return false;
    }
}

function writeKnobsOpen(open: boolean): void {
    try {
        globalThis.localStorage?.setItem(KNOBS_OPEN_KEY, open ? "1" : "0");
    } catch {
        // A convenience only.
    }
}

export const NativeStats: React.FC<{scene: NativeScene}> = ({scene}) => {
    const [knobsOpen, setKnobsOpen] = React.useState(readKnobsOpen);
    const show = useOptionsStore((s) => s.showPerf);
    const sparkRef = React.useRef<HTMLCanvasElement>(null);
    const [summary, setSummary] = React.useState<FrameSummary | null>(null);
    const [counters, setCounters] = React.useState<PanelCounters | null>(null);
    const [samples, setSamples] = React.useState(scene.frameSamples);
    const [heap, setHeap] = React.useState<number | null>(null);
    const [rates, setRates] = React.useState<FrameRates | null>(null);
    const [recording, setRecording] = React.useState<FrameRecorder | null>(null);
    const [recorded, setRecorded] = React.useState<number>(0);
    const [report, setReport] = React.useState<Recording | null>(null);
    const [flash, setFlash] = React.useState<string | null>(null);

    const say = (text: string) => {
        setFlash(text);
        setTimeout(() => setFlash((f) => (f === text ? null : f)), 1800);
    };

    // A recording ends with the panel (or the scene): nothing keeps observing after it.
    React.useEffect(() => () => {
        if (scene.recorder) {
            scene.recorder.stop();
            scene.recorder = null;
        }
    }, [scene]);

    const startRecording = () => {
        scene.recorder?.stop();
        const r = new FrameRecorder(scene, recordedSettings);
        scene.recorder = r;
        setReport(null);
        setRecorded(0);
        setRecording(r);
        scene.invalidate();
    };

    const stopRecording = (replayOf?: string) => {
        cancelReplay();
        const r = scene.recorder;
        scene.recorder = null;
        setRecording(null);
        if (!r) return;
        // A moment for the last frames' GPU times to arrive.
        setTimeout(() => {
            const rep = r.stop();
            if (replayOf) rep.environment.replayOf = replayOf;
            setReport(rep);
        }, 300);
    };

    // Replay: a recording's camera path played back frame by frame at the time it was recorded, while a new
    // recording runs -- the same movement under other settings, to compare. The view draws as it does under a
    // drag: a frame whenever the GPU is free, with the camera where the path is by then.
    const replayRaf = React.useRef(0);
    const [replaying, setReplaying] = React.useState<string | null>(null);
    const fileRef = React.useRef<HTMLInputElement>(null);
    const cancelReplay = () => {
        if (replayRaf.current) cancelAnimationFrame(replayRaf.current);
        replayRaf.current = 0;
        setReplaying(null);
    };
    React.useEffect(() => () => {
        if (replayRaf.current) cancelAnimationFrame(replayRaf.current);
    }, []);

    const replay = (source: Pick<Recording, "frames" | "startedAt">, name: string) => {
        const path = cameraPath(source.frames ?? []);
        if (path.length < 2) {
            say("no camera path in that recording");
            return;
        }
        cancelReplay();
        scene.applyCameraSample(path[0].camera);
        startRecording();
        setReplaying(name);
        const end = path[path.length - 1].t;
        let begin = 0;
        const step = (now: number) => {
            if (!begin) begin = now;
            const t = now - begin;
            const c = cameraAt(path, t);
            if (c) scene.applyCameraSample(c);
            if (t >= end) {
                replayRaf.current = 0;
                stopRecording(name);
                return;
            }
            replayRaf.current = requestAnimationFrame(step);
        };
        replayRaf.current = requestAnimationFrame(step);
    };

    const replayFile = async (file: File) => {
        try {
            const parsed = JSON.parse(await file.text()) as Recording;
            replay(parsed, file.name);
        } catch {
            say("not a recording");
        }
    };

    React.useEffect(() => {
        if (!show) return;
        const ring = createFrameRing();
        const t = scene.frameTiming;
        const onFrame = () => recordFrame(ring, t.at, t.cpuMs, t.gpuMs);
        scene.measureFrames = true;
        scene.onFrame.add(onFrame);
        // One frame now, so the counters show without waiting for the camera to move.
        scene.invalidate();
        // Rates of the scene's running counts: animation-frame callbacks the browser ran, frames drawn,
        // and pointer moves. Callbacks below the display rate while the camera moves: the browser made
        // fewer frames (compositor or GPU back-pressure); callbacks at the display rate but fewer frames
        // drawn: the scene's own scheduling skipped them; few moves: the pointer reports that slowly.
        const c = scene.frameCounters;
        let mark = {at: performance.now(), callbacks: c.callbacks, drawn: c.drawn, moves: c.pointerMoves};
        const refresh = () => {
            const at = performance.now();
            const span = (at - mark.at) / 1000;
            if (span > 0) setRates({callbacks: (c.callbacks - mark.callbacks) / span, drawn: (c.drawn - mark.drawn) / span, moves: (c.pointerMoves - mark.moves) / span});
            mark = {at, callbacks: c.callbacks, drawn: c.drawn, moves: c.pointerMoves};
            setSummary(summarize(ring, performance.now()));
            setCounters(scene.panelStats());
            setSamples(scene.frameSamples);
            const memory = (performance as unknown as {memory?: Heap}).memory;
            setHeap(memory ? memory.usedJSHeapSize : null);
            if (sparkRef.current) drawSpark(sparkRef.current, intervalsInOrder(ring));
            if (scene.recorder) setRecorded(scene.recorder.frameCount);
        };
        refresh();
        const timer = setInterval(refresh, REFRESH_MS);
        return () => {
            clearInterval(timer);
            scene.onFrame.delete(onFrame);
            scene.measureFrames = false;
            scene.panelClosed();
        };
    }, [scene, show]);

    if (!show) return null;
    const s = summary;
    return (
        <div
            className={`absolute right-2 top-2 z-[1] ${knobsOpen ? "w-[264px]" : "w-[216px]"} max-h-[calc(100%-1rem)] overflow-y-auto rounded-sm bg-gray-900/85 p-2 font-mono text-[11px] leading-tight text-gray-200 pointer-events-none`}
            data-testid="native-stats"
        >
            <div className="flex items-baseline justify-between">
                <span className="text-base text-sky-300">{s?.idle ? "idle" : s?.fps ? `${s.fps.toFixed(0)} fps` : "–"}</span>
                <span className="text-gray-400">WebGPU</span>
            </div>
            <canvas ref={sparkRef} style={{width: SPARK_W, height: SPARK_H}} className="my-1 block"/>
            <div>frame p50 {ms(s?.p50 ?? null)} · p95 {ms(s?.p95 ?? null)} · max {ms(s?.max ?? null)} ms</div>
            <div>cpu {ms(s?.cpuMs ?? null)} ms · gpu {ms(s?.gpuMs ?? null)} ms</div>
            {rates && <div title="per second: animation-frame callbacks the browser ran / frames drawn / pointer moves">raf {rates.callbacks.toFixed(0)} · drawn {rates.drawn.toFixed(0)} · moves {rates.moves.toFixed(0)} /s</div>}
            {counters && (
                <>
                    <div>tris {count(counters.trianglesDrawn)} / {count(counters.trianglesTotal)}</div>
                    <div>clusters {count(counters.clustersDrawn)} / {count(counters.clustersTotal)}</div>
                    {counters.gpuCulled && <div>occluded {count(counters.clustersOccluded)} clusters</div>}
                    <div>draws {counters.drawCalls} · cull {counters.cullMs.toFixed(2)} ms</div>
                </>
            )}
            <div data-testid="native-stats-samples">{samplesText(samples)}</div>
            {heap !== null && <div>js heap {(heap / 1048576).toFixed(0)} MB</div>}
            <div className="pointer-events-auto mt-1.5 flex flex-wrap gap-1">
                <button type="button" className={btn} data-testid="native-stats-copy"
                        onClick={async () => say((await copyText(statsText({summary, rates, counters, heap, samples: scene.frameSamples, environment: scene.environment()}))) ? "stats copied" : "copy failed")}>Copy stats</button>
                {recording ? (
                    <button type="button" className={`${btn} text-red-300`} data-testid="native-stats-stop" onClick={() => stopRecording()}>
                        ■ Stop ({recorded}){replaying ? " replay" : ""}
                    </button>
                ) : (
                    <>
                        <button type="button" className={btn} data-testid="native-stats-record" onClick={startRecording}
                                title="Record every frame until Stop, then name the likeliest cause of each slow one">● Record</button>
                        <button type="button" className={btn} data-testid="native-stats-replay-file" onClick={() => fileRef.current?.click()}
                                title="Play a downloaded recording's camera path back exactly, recording again: the same movement under the settings now">▶ Replay file…</button>
                        <input ref={fileRef} type="file" accept=".json,application/json" className="hidden"
                               onChange={(e) => {
                                   const f = e.target.files?.[0];
                                   e.target.value = "";
                                   if (f) void replayFile(f);
                               }}/>
                    </>
                )}
            </div>
            {replaying && <div className="text-amber-300">replaying {replaying}</div>}
            {report && !recording && (
                <div className="pointer-events-auto mt-1 border-t border-gray-700 pt-1">
                    <div>
                        {report.analysis.frames} frames · {report.analysis.fps?.toFixed(0) ?? "–"} fps · slow{" "}
                        {report.analysis.slow.length} ({(report.analysis.slowShare * 100).toFixed(1)}%)
                    </div>
                    <div className="text-gray-400">
                        {Object.entries(report.analysis.causes).sort((a, b) => (b[1] ?? 0) - (a[1] ?? 0)).map(([k, v]) => `${k} ${v}`).join(" · ") || "no slow frames"}
                    </div>
                    <div className="mt-1 flex gap-1">
                        <button type="button" className={btn} data-testid="native-stats-copy-report"
                                onClick={async () => say((await copyText(recordingSummary(report))) ? "report copied" : "copy failed")}>Copy report</button>
                        <button type="button" className={btn} data-testid="native-stats-download"
                                onClick={() => download(`ada-frames-${report.startedAt.replace(/[:.]/g, "-")}.json`, JSON.stringify(report))}>Download</button>
                        <button type="button" className={btn} data-testid="native-stats-replay"
                                title="Play this recording's camera path back exactly, recording again"
                                onClick={() => replay(report, `recording ${report.startedAt.slice(11, 19)}`)}>▶ Replay</button>
                    </div>
                </div>
            )}
            {flash && <div className="mt-1 text-emerald-300">{flash}</div>}
            <div className="pointer-events-auto mt-1.5 border-t border-gray-700 pt-1">
                <button
                    type="button"
                    className="flex w-full items-center justify-between text-gray-300 hover:text-white"
                    aria-expanded={knobsOpen}
                    data-testid="native-stats-knobs-toggle"
                    onClick={() => {
                        writeKnobsOpen(!knobsOpen);
                        setKnobsOpen(!knobsOpen);
                    }}
                >
                    <span>Knobs</span>
                    <span>{knobsOpen ? "▾" : "▸"}</span>
                </button>
                {knobsOpen && <div className="mt-1"><Knobs/></div>}
            </div>
        </div>
    );
};
