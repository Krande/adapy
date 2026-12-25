// The selection's default colours (sRGB, "#rrggbb"). The viewer reads the settings that start from
// them (state/appearanceStore.ts); the WebGPU-only embed, which has no settings and takes in no store,
// reads them from here. Imports nothing.

/** A bright, saturated blue: about 3:1 against both the default background and the default grey, and
 *  far from the darker blues models use. */
export const DEFAULT_SELECTION_COLOR = "#2f80ff";
/** White outlines it. */
export const DEFAULT_SELECTION_OUTLINE_COLOR = "#ffffff";
