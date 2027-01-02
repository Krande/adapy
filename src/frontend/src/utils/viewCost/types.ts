// The numbers of a measurement of both viewports (./runBothViews.ts), as the store keeps them and the panel
// shows them. No model, file, project, user or server is named in them.
import {RENDER_BACKEND_NAMES} from "@/state/perfStore";
import type {ViewportKind} from "@/viewport/api/viewportApi";
import type {FrameCounts, ViewVariant} from "@/viewport/api/viewMeasurer";

/** What is measured, in this order: the view as it is, with parts left out, and as it is once more. */
export type CostPart = "as-is" | ViewVariant | "as-is-again";

/** Milliseconds a frame over the batches of one part. */
export interface PartCost {
    median: number;
    low: number;
    high: number;
    /** The processor's share of the median frame. */
    processor: number;
}

/** Milliseconds between the frames seen on screen; null when too few were drawn to tell. */
export interface OnScreen {
    average: number;
    /** One frame in twenty takes this long or longer. */
    worst: number;
}

export interface CardFacts {
    /** The card as the browser names it; null when it does not. */
    name: string | null;
    /** Drawn by the processor and by no card. */
    software: boolean;
}

export interface PowerFacts {
    charging: boolean;
    percent: number;
}

export interface ViewCost {
    view: ViewportKind;
    card: CardFacts;
    /** Null where the browser does not tell. */
    power: PowerFacts | null;
    pixelRatio: number;
    window: [number, number];
    pixels: [number, number];
    samples: {moving: number; resting: number};
    counts: FrameCounts;
    /** Triangles of the loaded models, hidden ones included. */
    modelTriangles: number;
    parts: Partial<Record<CostPart, PartCost>>;
    turning: OnScreen | null;
    zooming: OnScreen | null;
}

export interface BothViews {
    /** In the order they were measured. */
    views: ViewCost[];
    /** Why the other view was not measured, a sentence; null when it was. */
    notMeasured: string | null;
    /** When, as "2026-01-31 14:05". */
    at: string;
    /** The processor's cores, as the browser tells. */
    cores: number | null;
    platform: string | null;
}

export const VIEW_NAMES: Readonly<Record<ViewportKind, string>> = {
    three: RENDER_BACKEND_NAMES.three,
    native: RENDER_BACKEND_NAMES["adacpp-native"],
};

export const PART_NAMES: Readonly<Record<CostPart, string>> = {
    "as-is": "As it is",
    "no-edges": "Without edges",
    "no-faces": "Without faces",
    "no-grid": "Without the grid",
    background: "Background only",
    "half-size": "Half the pixels each way",
    "four-samples": "4 samples a pixel",
    "as-is-again": "As it is, again",
};
export const PART_ORDER = Object.keys(PART_NAMES) as CostPart[];
