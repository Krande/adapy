// What a viewport offers a measurement of what its frames cost (utils/viewCost/measureView.ts): drawing a frame
// at once, waiting for the graphics card, and leaving parts of the picture out. One implementation per viewport
// (threeMeasurer.ts, ../native/nativeMeasurer.ts), each loaded when a measurement starts. No three.js here.

/** A part of the picture a measurement leaves out, or a setting it changes. */
export type ViewVariant = "no-edges" | "no-faces" | "no-grid" | "background" | "half-size" | "four-samples";

/** What drawing one frame took, the outline of the selection included. */
export interface FrameCounts {
    draws: number;
    triangles: number;
    /** What leaves out the geometry that is not seen. `gpu`: `triangles` is the count before that. */
    culling: "none" | "cpu" | "gpu";
}

/** A colour the user gave an object, by the source its model was loaded from. */
export interface ColoredObject {
    source: string;
    id: string;
    /** sRGB "#rrggbb". */
    color: string;
}

export interface ViewMeasurer {
    /** The element the view fills. */
    readonly container: HTMLElement;
    /** Triangles of the loaded models, hidden ones included: the same number in either viewport. */
    modelTriangles(): number;
    /** The size of the picture in its own pixels. */
    size(): [number, number];
    /** Samples a pixel: while the camera moves, and at rest. */
    samples(): {moving: number; resting: number};
    /** Stop the viewport's own drawing; `frame` draws from here on, with the samples of a moving camera. */
    hold(): void;
    /** Let the viewport draw by itself again, at rest as before `hold`. */
    release(): void;
    /** Turn the camera one step and draw what the viewport draws while the camera moves, now: the scene, and the
     *  outline of the selection unless the faces are left out. */
    frame(): void;
    /** What the last `frame` drew. */
    counts(): FrameCounts;
    /** Resolves once the graphics card has done what it was given. */
    cardDone(): Promise<void>;
    /** Put the camera back where it was when the measurer was made. */
    back(): void;
    /** What this viewport can leave out or change. */
    readonly variants: readonly ViewVariant[];
    /** Do so; what it returns puts everything back as it was. */
    apply(variant: ViewVariant): () => void;
    /** Released: turn or zoom by one step, for the viewport to draw. `zoom`: the factor of the distance. */
    turn(): void;
    zoom(factor: number): void;
    /** Frames the viewport has drawn by itself, counted since the measurer was made. */
    drawn(): number;
    /** What this viewport shows that loading the models again, here or in the other one, would lose: the rest of a
     *  sentence for the user ("a model was moved ..."), or null. */
    lostBySwitch(): string | null;
    coloredObjects(): ColoredObject[];
    colorObjects(objects: readonly ColoredObject[]): void;
    /** Called when the viewport can draw no more. Returns the unsubscribe function. */
    onLost(listener: () => void): () => void;
    /** Everything as it was, whatever was under way. */
    dispose(): void;
}
