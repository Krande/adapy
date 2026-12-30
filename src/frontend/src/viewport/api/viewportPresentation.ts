// The presentation mode: the model as a picture rather than a drawing -- a sea with its sky, a sun with
// shadows, weathered painted steel -- as plain data in the keys of the renderer's own settings (adacpp
// docs/render_effects.md). What `ctx.presentation` (plugins/pluginPresentation.ts) hands the viewport on
// screen.
//
// It changes what is drawn, never the model: selecting, hiding, cutting and measuring work as before.
// While it is shown the ground grid and the feature edges are left out, and the user's Appearance
// settings are kept but not all drawn (the sea brings its own background and sky).
//
// No three.js in this module.

/** The sea. Every field is optional; the default is in brackets. */
export interface PresentationOcean {
    /** The still water's level, z in the model's own coordinates (what a drawing gives), metres [0]. */
    levelZ?: number;
    /** Mean wind speed 10 m above the sea, m/s, 0..40 [8]. */
    windSpeed?: number;
    /** The way the wind's waves travel, radians from +x towards +y [0]. */
    windDirection?: number;
    /** The length of sea the wind has blown over, metres [300000]. */
    fetch?: number;
    /** The swell's significant height, metres [0], the way it travels, radians [0], and its peak period,
     *  seconds [10]. */
    swellHs?: number;
    swellDirection?: number;
    swellPeriod?: number;
    /** The side of the simulated patch, metres [400]: long waves need a larger one, which costs detail. */
    patchSize?: number;
    /** What deep water fades to, linear RGB. */
    waterColor?: readonly [number, number, number];
    /** Whether what lies in the water is seen through it [true], and how far, metres [25]. */
    transparent?: boolean;
    clarity?: number;
    opacity?: number;
    /** How much foam, spray and piled-up water the model makes where the waves meet it, 0..2 [1]. */
    structureFoam?: number;
    /** How much the steel shows that the waves have wetted it, 0..1 [1]. */
    wetness?: number;
    /** How much the `floating` models move on the waves, 0 held still .. 2 [1]. */
    motion?: number;
    quality?: "low" | "high";
    /** The model's reflection in the water [true], and its shadow on and in it [true]. */
    reflections?: boolean;
    shadows?: boolean;
    /** A sand floor [true], and the depth of water over it, metres; 0 is where the model ends [0]. */
    seabed?: boolean;
    waterDepth?: number;
    /** The water cut open by a vertical plane, the viewer's side taken away [false]: which way the plane
     *  faces, where it stands (0 the model's middle, -1 and 1 its ends), and whether the model is cut too. */
    cutaway?: boolean;
    cutawayDirection?: "camera" | "x" | "y";
    cutawayPosition?: number;
    cutawaySteel?: boolean;
}

/** The sun and the painted steel. Every field is optional; the default is in brackets. */
export interface PresentationAppearance {
    /** The sun: radians above the horizon [0.65] and from +x towards +y [0.9], and its colour, linear RGB. */
    sunElevation?: number;
    sunAzimuth?: number;
    sunColor?: readonly [number, number, number];
    /** A grey sky instead of a clear one [false]. */
    overcast?: boolean;
    /** The shares of the sky that low, heaped clouds and high, thin ones cover, 0..1 [0 each]. They are
     *  part of the sea's sky, so there are none without the sea. */
    cloudCover?: number;
    cloudCoverHigh?: number;
    /** Sun shadows [true], and finer ones [false]. */
    shadows?: boolean;
    highQualityShadows?: boolean;
    /** 0..1: how much parts differ in colour [0.12], how weathered they are [0.35], and how strong the fine
     *  texture of sprayed paint is in their reflections [0.15]. */
    jitterStrength?: number;
    weatheringStrength?: number;
    orangePeelStrength?: number;
    /** Where steel weathers as at a waterline, z in the model's own coordinates, metres [the sea's level]. */
    waterlineZ?: number;
}

/** A paint, or bare steel. */
export interface PresentationMaterial {
    /** Linear RGB, 0..1. */
    color: readonly [number, number, number];
    /** 0 mirror .. 1 matte [0.5]. */
    roughness?: number;
    /** What the appearance's orange peel, weathering and rust are multiplied by for this material [1 each]. */
    orangePeel?: number;
    weatheringBias?: number;
    rustBias?: number;
    /** No paint film [false]. */
    unpainted?: boolean;
}

/** Which material some of a model's objects have. */
export interface PresentationObjects {
    /** The source name the model was loaded from. */
    model: string;
    /** Object ids, each taking everything below it too; the whole model without them. */
    ids?: readonly string[];
    /** An index into `materials`: its colour in place of the model's own. */
    material?: number;
    /** A finish on the model's own colour, 0 glossy .. 1 matte. */
    roughness?: number;
}

/** A model that floats: it heaves, rolls and pitches on the sea, for the eye, not as a motion analysis. */
export interface PresentationFloating {
    /** The source name the model was loaded from. */
    model: string;
    /** 1..3: models with the same number move as one body [1]. */
    body?: number;
}

/** The most `materials` a presentation can have. */
export const MAX_PRESENTATION_MATERIALS = 64;
/** The most bodies that can float apart from each other. */
export const MAX_FLOATING_BODIES = 3;

export interface PresentationDescription {
    /** The sea; none when absent. */
    ocean?: PresentationOcean;
    /** The sun and the steel's look; the plain view's light when absent. */
    appearance?: PresentationAppearance;
    materials?: readonly PresentationMaterial[];
    /** A later entry wins over an earlier one for the objects both name. */
    objects?: readonly PresentationObjects[];
    /** The models that float; the others stand still. Nothing moves without the sea. */
    floating?: readonly PresentationFloating[];
    /** The tone mapping, exposure and bloom it is shown with [ACES, 1, on]. */
    look?: {toneMapping?: "none" | "neutral" | "aces"; exposure?: number; bloom?: boolean};
}

/** A presentation a viewport shows, until removed. */
export interface ViewportPresentation {
    /** Show `spec` in place of what was shown. Only what differs is sent to the renderer. */
    update(spec: PresentationDescription): void;
    remove(): void;
    /** The object ids that named nothing in their model, as last applied. */
    unresolved(): readonly string[];
    /** The moment that is shown, seconds on the clock the sea and the effects follow. */
    time(): number;
    /** Show the moment `seconds` and stay there, for a film's frames; null: run on from there. */
    holdTime(seconds: number | null): void;
}
