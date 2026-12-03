// Export the active FEA animation, or the playback clock's animation (the Timeline panel: a
// replay, timed layers, the scene cameras), as an MP4 or a GIF. Either is filmed through a scene
// camera the view looks through, along its path (./sceneCameraShot.ts).
//
// Deterministic, not a screen recording: every frame of the plan is applied (a
// step fetch for a time history, a deformation factor otherwise, a moment of the
// playback clock) and drawn once at the EXPORT resolution by whichever viewport is
// on screen, through its frame capture (viewport/api/frameCapture.ts; the loop is
// ./frameLoop.ts): the three.js viewport renders its scene with a camera copy at
// the export's aspect, the three.js-free one its WebGPU renderer with the drawing
// buffer held at the export's size. The legend (field, unit, time/case, colour
// bar) and the orientation gizmo are burned in when asked for. No three.js here.
//
// The encoders are imported on demand, so they cost nothing until an export.

import {useColorStore} from "@/state/colorLegendStore";
import {useFeaAnimationStore} from "@/state/feaAnimationStore";
import {activeViewport} from "@/viewport/api/viewportApi";
import {hasResultTarget, setResultInfluence} from "@/utils/scene/fea/resultInfluence";
import {getColormap} from "@/utils/scene/fea/colormaps";
import {selectedResultUnit} from "@/utils/scene/fea/resultUnits";
import {formatStepTime} from "@/utils/scene/fea/timeHistory";
import {mergeCaseSteps} from "@/utils/scene/fea/caseSteps";

import {
    exportFileName,
    normaliseExportSettings,
    planExportFrames,
    planTimelineFrames,
    type ExportFormat,
    type ExportFrame,
    type ExportSettings,
} from "./framePlan";
import type {FrameSink} from "./frameSink";
import {runFrameLoop, type ExportOptions, type FrameSource} from "./frameLoop";

export type {ExportOptions, ExportProgress} from "./frameLoop";
export type AnimationFormat = ExportFormat;

async function createGifSink(canvas: HTMLCanvasElement, fps: number): Promise<FrameSink> {
    const {GIFEncoder, quantize, applyPalette} = await import("gifenc");
    const ctx = canvas.getContext("2d", {willReadFrequently: true})!;
    const gif = GIFEncoder();
    const delay = Math.round(1000 / fps);
    return {
        add: async (index) => {
            const {data} = ctx.getImageData(0, 0, canvas.width, canvas.height);
            const palette = quantize(data, 256);
            gif.writeFrame(applyPalette(data, palette), canvas.width, canvas.height, {
                palette,
                delay,
                // Loop forever; only the first frame carries the application extension.
                repeat: index === 0 ? 0 : undefined,
            });
        },
        finish: async () => {
            gif.finish();
            return new Blob([gif.bytes()], {type: "image/gif"});
        },
        cancel: async () => {},
    };
}

interface LegendInfo {
    title: string;
    subtitle: string;
    min: number;
    max: number;
    colormap: string;
    showBar: boolean;
    timeHistory: boolean;
}

function fmt(value: number): string {
    if (!Number.isFinite(value)) return "—";
    const m = Math.abs(value);
    if ((m !== 0 && m < 1e-3) || m >= 1e6) return value.toExponential(3);
    return value.toLocaleString(undefined, {maximumSignificantDigits: 4});
}

/** Field, unit, time and colour bar in the bottom-left corner. */
function drawOverlay(ctx: CanvasRenderingContext2D, w: number, h: number, info: LegendInfo, frame: ExportFrame) {
    const scale = Math.max(0.6, Math.min(w, h) / 720);
    const pad = Math.round(12 * scale);
    const font = Math.round(14 * scale);
    const barW = Math.round(220 * scale);
    const barH = Math.round(12 * scale);
    const lines = [info.title, info.subtitle, info.timeHistory ? `t = ${frame.label} s` : `Case: ${frame.label}`].filter(
        (l) => l.length > 0,
    );
    ctx.font = `600 ${font}px system-ui, sans-serif`;
    const textW = Math.max(barW, ...lines.map((l) => ctx.measureText(l).width));
    const boxW = textW + 2 * pad;
    const boxH = pad + lines.length * (font + 4) + (info.showBar ? barH + font + 10 : 0) + pad;
    const x0 = pad;
    const y0 = h - boxH - pad;

    ctx.fillStyle = "rgba(255, 255, 255, 0.82)";
    ctx.fillRect(x0, y0, boxW, boxH);
    ctx.fillStyle = "#111";
    ctx.textBaseline = "top";
    let y = y0 + pad;
    lines.forEach((line, i) => {
        ctx.font = `${i === 0 ? 600 : 400} ${font}px system-ui, sans-serif`;
        ctx.fillText(line, x0 + pad, y);
        y += font + 4;
    });
    if (info.showBar) {
        const map = getColormap(info.colormap);
        const rgb = new Float32Array(3);
        const grad = ctx.createLinearGradient(x0 + pad, 0, x0 + pad + barW, 0);
        for (let i = 0; i <= 10; i++) {
            map(i / 10, rgb);
            grad.addColorStop(i / 10, `rgb(${Math.round(rgb[0] * 255)}, ${Math.round(rgb[1] * 255)}, ${Math.round(rgb[2] * 255)})`);
        }
        y += 4;
        ctx.fillStyle = grad;
        ctx.fillRect(x0 + pad, y, barW, barH);
        ctx.fillStyle = "#111";
        ctx.font = `400 ${font}px ui-monospace, monospace`;
        y += barH + 4;
        ctx.textAlign = "left";
        ctx.fillText(fmt(info.min), x0 + pad, y);
        ctx.textAlign = "right";
        ctx.fillText(fmt(info.max), x0 + pad + barW, y);
        ctx.textAlign = "left";
    }
}

function legendInfo(): LegendInfo {
    const anim = useFeaAnimationStore.getState();
    const colors = useColorStore.getState();
    const field = anim.manifest?.fields.find((f) => f.name_canonical === anim.fieldName) ?? null;
    const unit = selectedResultUnit(field, anim.reduction);
    return {
        title: field?.group_path?.join(" / ") ?? field?.name_canonical ?? anim.fieldName ?? "",
        subtitle: `${anim.reduction}${unit ? ` [${unit}]` : ""}`,
        min: colors.min,
        max: colors.max,
        colormap: anim.colormap,
        showBar: anim.resultColorsVisible && !field?.value_labels,
        timeHistory: anim.timeHistory,
    };
}

function download(blob: Blob, name: string) {
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url;
    a.download = name;
    document.body.appendChild(a);
    a.click();
    a.remove();
    setTimeout(() => URL.revokeObjectURL(url), 60_000);
}

/** The orientation gizmo's own canvas (an <orientation-gizmo> element), if mounted. */
function gizmoCanvas(): HTMLCanvasElement | null {
    return document.querySelector<HTMLCanvasElement>("orientation-gizmo canvas");
}

/** Copy the gizmo into the bottom-right corner, sized relative to the frame. */
function drawGizmo(ctx: CanvasRenderingContext2D, w: number, h: number, gizmo: HTMLCanvasElement) {
    if (gizmo.width === 0 || gizmo.height === 0) return;
    const size = Math.round(Math.min(w, h) * 0.16);
    const pad = Math.round(Math.min(w, h) * 0.02);
    ctx.drawImage(gizmo, w - size - pad, h - size - pad, size, size);
}

/** The orientation gizmo, when asked for and on screen, in the bottom-right corner of a frame. */
function gizmoDecoration(settings: ExportSettings): ((ctx: CanvasRenderingContext2D, w: number, h: number) => void) | undefined {
    const gizmo = settings.gizmo ? gizmoCanvas() : null;
    return gizmo ? (ctx, w, h) => drawGizmo(ctx, w, h, gizmo) : undefined;
}

/** Render `source`'s frames through the viewport on screen (either one), encode and download them. */
async function renderFrames(source: FrameSource, settings: ExportSettings, options: ExportOptions): Promise<void> {
    // A scene camera the view looks through films the export along its path (state/animation).
    const {lookedThroughPose} = await import("./sceneCameraShot");
    await runFrameLoop(source, settings, options, {
        viewport: activeViewport(),
        canvas: (w, h) => {
            const canvas = document.createElement("canvas");
            canvas.width = w;
            canvas.height = h;
            const ctx = canvas.getContext("2d", {willReadFrequently: settings.format === "gif"})!;
            ctx.imageSmoothingQuality = "high";
            return {canvas, ctx};
        },
        sink: async (canvas, fps) =>
            settings.format === "mp4" ? (await import("./mp4Sink")).createMp4Sink(canvas, fps) : createGifSink(canvas, fps),
        pose: lookedThroughPose,
        decorate: gizmoDecoration(settings),
        save: download,
    });
}
/** Render the planned frames of the active FEA session and download the result. A scene camera the
 *  view looks through moves along its path, frame i at i / fps seconds of the playback clock. */
export async function exportFeaAnimation(options: ExportOptions): Promise<void> {
    const settings = normaliseExportSettings(options.settings);
    const anim = useFeaAnimationStore.getState();
    // The three.js viewport draws the result on its mesh, the three.js-free one on its result layer.
    if (!anim.sessionActive || !hasResultTarget(anim)) throw new Error("no FEA result is loaded");

    const field = anim.manifest?.fields.find((f) => f.name_canonical === anim.fieldName) ?? null;
    const plan = planExportFrames({
        timeHistory: anim.timeHistory,
        nSteps: anim.nSteps,
        stepIndex: anim.stepIndex,
        range: anim.range,
        period: anim.period,
        stepLabels: anim.timeHistory
            ? (field?.steps ?? []).map((s) => formatStepTime(s.value, field!.steps.map((x) => x.value)))
            // Slots, so a load combination's frame is labelled too (fea/caseSteps.ts).
            : mergeCaseSteps(anim.manifest, field).map((s) => s.name ?? s.label),
        fps: settings.fps,
    });
    if (plan.stepsChange && !anim.applyStep) throw new Error("the result cannot change step");

    const original = {stepIndex: anim.stepIndex, factor: anim.factor, isPlaying: anim.isPlaying};
    anim.setIsPlaying(false);
    const legend = settings.legend ? legendInfo() : null;
    try {
        await renderFrames(
            {
                count: plan.frames.length,
                fps: plan.fps,
                prepare: async (i) => {
                    const frame = plan.frames[i];
                    const state = useFeaAnimationStore.getState();
                    if (plan.stepsChange) {
                        state.setFactor(frame.factor);
                        state.setStepIndex(frame.stepIndex);
                        await state.applyStep!(frame.stepIndex);
                    }
                    const now = useFeaAnimationStore.getState();
                    setResultInfluence(now, frame.factor * now.scaleFactor);
                },
                overlay: (ctx, w, h, i) => legend && drawOverlay(ctx, w, h, legend, plan.frames[i]),
                clockTime: (i) => i / plan.fps,
                fileName: exportFileName(anim.sourceName, anim.fieldName, settings.format),
            },
            settings,
            options,
        );
    } finally {
        const state = useFeaAnimationStore.getState();
        state.setFactor(original.factor);
        if (plan.stepsChange && state.stepIndex !== original.stepIndex) {
            state.setStepIndex(original.stepIndex);
            await state.applyStep?.(original.stepIndex);
        }
        const now = useFeaAnimationStore.getState();
        setResultInfluence(now, original.factor * now.scaleFactor);
        state.setIsPlaying(original.isPlaying);
    }
}

/** The time in the corner of a timeline export's frame. */
function drawTimeOverlay(ctx: CanvasRenderingContext2D, w: number, h: number, t: number) {
    const scale = Math.max(0.6, Math.min(w, h) / 720);
    const pad = Math.round(12 * scale);
    const font = Math.round(14 * scale);
    const text = `t = ${t.toFixed(3)} s`;
    ctx.font = `600 ${font}px ui-monospace, monospace`;
    const tw = ctx.measureText(text).width;
    ctx.fillStyle = "rgba(255, 255, 255, 0.82)";
    ctx.fillRect(pad, h - font - 3 * pad, tw + 2 * pad, font + 2 * pad);
    ctx.fillStyle = "#111";
    ctx.textBaseline = "top";
    ctx.fillText(text, 2 * pad, h - font - 2 * pad);
}

/** Render the playback clock's animation (its play range, else all of it) at the settings' frame
 *  rate and download it: every track shows each moment (a replay, timed layers, the scene cameras),
 *  and a scene camera the view looks through films it along its path. The clock is put back after. */
export async function exportTimelineAnimation(options: ExportOptions): Promise<void> {
    const settings = normaliseExportSettings(options.settings);
    const {playbackClock} = await import("@/state/playbackClock");
    const {settlePlayback} = await import("@/state/playbackSettle");
    const state = playbackClock.state();
    if (state.tracks === 0 || state.duration <= 0) throw new Error("nothing is on the timeline");
    const range = playbackClock.range();
    const times = planTimelineFrames(range?.start ?? 0, Math.min(range?.end ?? state.duration, state.duration), settings.fps);
    const original = {time: state.time, playing: state.playing};
    playbackClock.pause();
    try {
        await renderFrames(
            {
                count: times.length,
                fps: settings.fps,
                // The moment, then whatever takes a while to show it (an animated sequence's
                // compiled result loading): the frame is taken once it is on screen.
                prepare: async (i) => {
                    playbackClock.seek(times[i]);
                    await settlePlayback();
                },
                overlay: (ctx, w, h, i) => drawTimeOverlay(ctx, w, h, times[i]),
                clockTime: (i) => times[i],
                fileName: `timeline.${settings.format}`,
            },
            settings,
            options,
        );
    } finally {
        playbackClock.seek(original.time);
        if (original.playing) playbackClock.play();
    }
}