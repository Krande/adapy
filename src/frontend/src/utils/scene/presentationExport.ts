// Save the view as a picture (PNG), or as a film (MP4) while a presentation is shown
// (viewport/api/viewportPresentation.ts): through the animation export's frame loop, which draws at the
// file's own size. A film is not a recording of the screen: the presentation's clock is moved on by one
// frame at a time, so it runs evenly however long each frame takes to draw. No three.js here.

import {downloadBlob} from "@/utils/downloadBlob";
import {activeViewport} from "@/viewport/api/viewportApi";
import type {ViewportPresentation} from "@/viewport/api/viewportPresentation";

import {runFrameLoop, type ExportProgress, type FrameLoopDeps, type FrameSource} from "./fea/animationExport/frameLoop";
import {normaliseExportSettings, type ExportAspect} from "./fea/animationExport/framePlan";
import type {FrameSink} from "./fea/animationExport/frameSink";

export interface PresentationFile {
    /** How long the film is, seconds; without it, a picture of the view as it is now. */
    seconds?: number;
    /** The film's frames per second [30]. */
    fps?: number;
    /** The short side in pixels, 720, 1080, 1440 or 2160 [1080], and the shape, "view" as on screen ["view"]. */
    resolution?: number;
    aspect?: ExportAspect;
    /** Without its extension ["view"]. */
    fileName?: string;
    onProgress?: (progress: ExportProgress) => void;
    /** Aborted: nothing is saved, and the call rejects with an AbortError. */
    signal?: AbortSignal;
}

/** The most frames a film has. */
export const MAX_FILM_FRAMES = 7200;

const pictureSink = (canvas: HTMLCanvasElement): FrameSink => ({
    add: async () => {},
    finish: () =>
        new Promise((resolve, reject) => {
            canvas.toBlob((blob) => (blob ? resolve(blob) : reject(new Error("the picture could not be made"))), "image/png");
        }),
    cancel: async () => {},
});

const browserDeps = (film: boolean): FrameLoopDeps => ({
    viewport: activeViewport(),
    canvas: (width, height) => {
        const canvas = Object.assign(document.createElement("canvas"), {width, height});
        return {canvas, ctx: canvas.getContext("2d")!};
    },
    sink: async (canvas, fps) => (film ? (await import("./fea/animationExport/mp4Sink")).createMp4Sink(canvas, fps, "medium") : pictureSink(canvas)),
    pose: () => null,
    save: downloadBlob,
});

/** `shown`: the presentation whose clock a film runs on, from where it stands now; it runs on from the film's end. */
export async function savePresentation(shown: ViewportPresentation | null, file: PresentationFile, deps?: FrameLoopDeps): Promise<void> {
    const {seconds, fps = 30, resolution = 1080, aspect = "view", fileName = "view"} = file;
    const settings = {...normaliseExportSettings({format: "mp4", resolution, aspect}), legend: false, gizmo: false};
    if (seconds === undefined) {
        const picture: FrameSource = {count: 1, fps, prepare: () => {}, clockTime: () => null, fileName: `${fileName}.png`};
        return runFrameLoop(picture, settings, file, deps ?? browserDeps(false));
    }
    if (!shown) throw new Error("there is nothing to film");
    if (!(seconds > 0 && fps > 0)) throw new Error("a film needs a length and a frame rate above 0");
    const start = shown.time();
    const film: FrameSource = {
        count: Math.min(MAX_FILM_FRAMES, Math.max(1, Math.round(seconds * fps))),
        fps,
        prepare: (i) => shown.holdTime(start + i / fps),
        clockTime: () => null,
        fileName: `${fileName}.mp4`,
    };
    try {
        await runFrameLoop(film, settings, file, deps ?? browserDeps(true));
    } finally {
        shown.holdTime(null);
    }
}
