// Capturing a run of frames from the viewport on screen, for an animation export
// (utils/scene/fea/animationExport): the viewport draws each frame at the export's size, filmed from a
// camera pose when one is given, and copies the picture into the export's canvas. Both viewports
// implement it: the three.js one renders its scene with a copy of its camera (and through the adacpp
// WebGPU mirror when captures are handed over to it), the three.js-free one holds its WebGPU drawing
// buffer at the export's size and draws each frame after its own loop has brought the moment up to
// date. No three.js in this module.

/** Where the camera of a captured frame is, in the world, and its vertical field of view. */
export interface CapturePose {
    eye: readonly [number, number, number];
    target: readonly [number, number, number];
    fovDeg: number;
}

/** The view's size in device pixels and the largest edge a frame may have. */
export interface CaptureLimits {
    width: number;
    height: number;
    maxEdge: number;
}

/** A capture in progress: frames of one size, until `end`. */
export interface FrameCapture {
    readonly width: number;
    readonly height: number;
    /** Draw what the view shows now (filmed from `pose` when given) into `ctx`, `width` x
     *  `height`. False when the viewport could not draw it. */
    capture(ctx: CanvasRenderingContext2D, pose?: CapturePose | null): Promise<boolean>;
    /** Give the view back at its own size. */
    end(): void;
}

/** Starts a capture: `size` picks the frames' size from the view's limits. Null when the viewport
 *  cannot capture now (no scene yet). */
export type BeginFrameCapture = (size: (limits: CaptureLimits) => [number, number]) => FrameCapture | null;
