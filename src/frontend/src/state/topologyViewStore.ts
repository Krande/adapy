import {create} from "zustand";

/** Topology Output's "View" toolbar -- "Default" (as always) or "Transparent" (plates and
 *  solids drawn ~30% opaque in their own colour, edges still drawn; beams/stiffeners/girders
 *  stay opaque; `utils/scene/topologyTransparentView.ts` applies it to the loaded meshes). Per
 *  session, not persisted (the same convention `labelsStore`/`feaAnimationStore`'s `colormap`
 *  use): it survives a model swap within the page, restorable to "default" with one pick, but
 *  starts over on a page reload. */
export type TopologyViewMode = "default" | "transparent";

export interface TopologyViewState {
    /** The view of the ACTIVE mode: its own pick > its registered default > "default" (or, when
     *  no defaults are registered at all, the unscoped pick). Kept in step by every action. */
    mode: TopologyViewMode;
    /** The shell mode the view is currently resolved for; null before the first sync. */
    activeModeId: string | null;
    /** Per-mode defaults a shell registered (`setDefaultModes` merges). */
    defaultsByMode: Record<string, TopologyViewMode>;
    /** Per-mode picks the user made. */
    picksByMode: Record<string, TopologyViewMode>;
    /** A pick made while no mode was active yet. */
    unscopedPick: TopologyViewMode | null;
    /** Record the pick for the active mode (the unscoped pick when none is active). */
    setMode: (mode: TopologyViewMode) => void;
    setDefaultModes: (defaults: Record<string, TopologyViewMode>) => void;
    /** Report the active shell mode. The first sync adopts a pick made before it. */
    syncActiveMode: (modeId: string | null) => void;
    /** The view a mode resolves to. */
    modeFor: (modeId: string | null) => TopologyViewMode;
}

type Resolvable = Pick<TopologyViewState, "defaultsByMode" | "picksByMode" | "unscopedPick">;

function resolve(s: Resolvable, modeId: string | null): TopologyViewMode {
    if (modeId !== null) {
        const pick = s.picksByMode[modeId];
        if (pick) return pick;
        const def = s.defaultsByMode[modeId];
        if (def) return def;
    }
    if (Object.keys(s.defaultsByMode).length === 0 && s.unscopedPick) return s.unscopedPick;
    return "default";
}

export const useTopologyViewStore = create<TopologyViewState>((set, get) => ({
    mode: "default",
    activeModeId: null,
    defaultsByMode: {},
    picksByMode: {},
    unscopedPick: null,
    setMode: (mode) =>
        set((s) => {
            if (s.activeModeId === null) return {mode, unscopedPick: mode};
            return {mode, picksByMode: {...s.picksByMode, [s.activeModeId]: mode}};
        }),
    setDefaultModes: (defaults) =>
        set((s) => {
            const defaultsByMode = {...s.defaultsByMode, ...defaults};
            return {defaultsByMode, mode: resolve({...s, defaultsByMode}, s.activeModeId)};
        }),
    syncActiveMode: (modeId) =>
        set((s) => {
            let {picksByMode, unscopedPick} = s;
            if (s.activeModeId === null && modeId !== null && unscopedPick && !picksByMode[modeId]) {
                picksByMode = {...picksByMode, [modeId]: unscopedPick};
                // With defaults registered the pick belongs to that mode only; without, it stays the fallback.
                if (Object.keys(s.defaultsByMode).length > 0) unscopedPick = null;
            }
            return {activeModeId: modeId, picksByMode, unscopedPick, mode: resolve({...s, picksByMode, unscopedPick}, modeId)};
        }),
    modeFor: (modeId) => resolve(get(), modeId),
}));
