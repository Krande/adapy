// The frame loop every animation export runs, whichever viewport is on screen: put frame i on the
// scene (a result step, a deformation, a moment of the playback clock), let the viewport capture it at
// the export's size -- filmed from a scene camera's pose when the view looks through one -- burn in
// the overlays, and hand the picture to the encoder. The viewport does the drawing through its frame
// capture (viewport/api/frameCapture.ts): the three.js viewport renders its scene, the three.js-free
// one its WebGPU renderer. No three.js here.

import type {CaptureLimits, CapturePose, FrameCapture} from "@/viewport/api/frameCapture";
import type {ViewportApi} from "@/viewport/api/viewportApi";

import {resolveExportSize, type ExportSettings} from "./framePlan";
import type {FrameSink} from "./frameSink";

export interface ExportProgress {
    done: number;
    total: number;
}

export interface ExportOptions {
    settings: Partial<ExportSettings>;
    onProgress?: (p: ExportProgress) => void;
    signal?: AbortSignal;
}

/** What one export renders: how many frames at what rate, what each frame shows before it is
 *  drawn, its burned-in overlay, and the file it is saved as. */
export interface FrameSource {
    count: number;
    fps: number;
    /** Put frame `i` on the scene (a step, a deformation, a moment of the clock). */
    prepare(i: number): Promise<void> | void;
    /** The burned-in legend of frame `i`. */
    overlay?(ctx: CanvasRenderingContext2D, w: number, h: number, i: number): void;
    /** The seconds on the playback clock frame `i` stands for: a scene camera looked through is
     *  posed at that moment. Null: the view's camera as it is. */
    clockTime(i: number): number | null;
    fileName: string;
}

/** What the loop is given to work with: the viewport, a canvas, an encoder, the camera to film
 *  from at a moment, extra decoration (the orientation gizmo) and where the result goes. */
export interface FrameLoopDeps {
    viewport: Pick<ViewportApi, "beginFrameCapture" | "kind"> | null;
    canvas(width: number, height: number): {canvas: HTMLCanvasElement; ctx: CanvasRenderingContext2D};
    sink(canvas: HTMLCanvasElement, fps: number): Promise<FrameSink>;
    pose(t: number): CapturePose | null;
    decorate?(ctx: CanvasRenderingContext2D, w: number, h: number): void;
    save(blob: Blob, fileName: string): void;
}

/** Render `source`'s frames through the viewport on screen, encode them and save the result. */
export async function runFrameLoop(source: FrameSource, settings: ExportSettings, options: Pick<ExportOptions, "onProgress" | "signal">, deps: FrameLoopDeps): Promise<void> {
    const viewport = deps.viewport;
    if (!viewport) throw new Error("no 3D view is on screen");
    if (!viewport.beginFrameCapture) throw new Error("this viewport cannot capture frames");
    const capture: FrameCapture | null = viewport.beginFrameCapture((limits: CaptureLimits) =>
        resolveExportSize(settings, limits.width, limits.height, limits.maxEdge),
    );
    if (!capture) throw new Error("the viewer is not ready");
    let sink: FrameSink | null = null;
    let finished = false;
    try {
        const w = capture.width, h = capture.height;
        const {canvas, ctx} = deps.canvas(w, h);
        sink = await deps.sink(canvas, source.fps);
        for (let i = 0; i < source.count; i++) {
            if (options.signal?.aborted) throw new DOMException("export cancelled", "AbortError");
            await source.prepare(i);
            const t = source.clockTime(i);
            const pose = t === null ? null : deps.pose(t);
            if (!(await capture.capture(ctx, pose))) {
                throw new Error(viewport.kind === "native" ? "the WebGPU renderer could not draw the frame" : "the renderer stopped during the export");
            }
            deps.decorate?.(ctx, w, h);
            if (settings.legend) source.overlay?.(ctx, w, h, i);
            await sink.add(i);
            options.onProgress?.({done: i + 1, total: source.count});
        }
        const blob = await sink.finish();
        finished = true;
        deps.save(blob, source.fileName);
    } finally {
        if (!finished) await sink?.cancel().catch(() => {});
        capture.end();
    }
}
