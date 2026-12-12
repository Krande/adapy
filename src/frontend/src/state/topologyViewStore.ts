import {create} from "zustand";

/** Topology Output's "View" toolbar -- "Default" (as always) or "Transparent" (plates and
 *  solids drawn ~30% opaque in their own colour, edges still drawn; beams/stiffeners/girders
 *  stay opaque; `utils/scene/topologyTransparentView.ts` applies it to the loaded meshes). Per
 *  session, not persisted (the same convention `labelsStore`/`feaAnimationStore`'s `colormap`
 *  use): it survives a model swap within the page, restorable to "default" with one pick, but
 *  starts over on a page reload. */
export type TopologyViewMode = "default" | "transparent";

export interface TopologyViewState {
    /** Current mode's active view pick (kept reactive so existing selectors work unchanged). */
    mode: TopologyViewMode;
    /** Active shell mode id last reported by `syncActiveMode` (null in a modeless shell). */
    activeModeId: string | null;
    /** Per-mode defaults registered by a shell (e.g. "transparent" for Topology Input/Output). */
    defaultsByMode: Readonly<Record<string, TopologyViewMode>>;
    /** Per-mode explicit picks made by the user during this session. */
    picksByMode: Readonly<Record<string, TopologyViewMode>>;
    setMode: (mode: TopologyViewMode) => void;
    setDefaultModes: (defaults: Readonly<Record<string, TopologyViewMode>>) => void;
    syncActiveMode: (modeId: string | null) => void;
    modeFor: (modeId: string | null) => TopologyViewMode;
}

function resolveMode(
    modeId: string | null,
    picks: Readonly<Record<string, TopologyViewMode>>,
    defaults: Readonly<Record<string, TopologyViewMode>>,
    fallback: TopologyViewMode,
): TopologyViewMode {
    if (!modeId) return fallback;
    if (modeId in picks) return picks[modeId];
    if (modeId in defaults) return defaults[modeId];
    // Preserve an unscoped pick (set while activeModeId was null) when no per-mode defaults are
    // configured; once a shell registers per-mode defaults, unlisted modes fall back to "default".
    return Object.keys(defaults).length ? "default" : fallback;
}

export const useTopologyViewStore = create<TopologyViewState>((set, get) => ({
    mode: "default",
    activeModeId: null,
    defaultsByMode: {},
    picksByMode: {},
    setMode: (mode) =>
        set((s) => ({
            mode,
            picksByMode: s.activeModeId ? {...s.picksByMode, [s.activeModeId]: mode} : s.picksByMode,
        })),
    setDefaultModes: (defaults) =>
        set((s) => {
            const defaultsByMode = {...s.defaultsByMode, ...defaults};
            return {
                defaultsByMode,
                mode: resolveMode(s.activeModeId, s.picksByMode, defaultsByMode, s.mode),
            };
        }),
    syncActiveMode: (modeId) =>
        set((s) => {
            // If a user/test set `mode` while activeModeId was still null (before the first mode
            // sync), adopt that pick for the first active mode rather than discarding it.
            const picks =
                s.activeModeId === null && modeId && !(modeId in s.picksByMode) && s.mode !== "default"
                    ? {...s.picksByMode, [modeId]: s.mode}
                    : s.picksByMode;
            return {
                activeModeId: modeId,
                picksByMode: picks,
                mode: resolveMode(modeId, picks, s.defaultsByMode, s.mode),
            };
        }),
    modeFor: (modeId) => {
        const s = get();
        return resolveMode(modeId, s.picksByMode, s.defaultsByMode, s.mode);
    },
}));
