import {create} from "zustand";

/** T3: Topology Output's "View" toolbar -- "Default" (as always) or "Transparent" (plates and
 *  solids drawn ~30% opaque in their own colour, edges still drawn; beams/stiffeners/girders
 *  stay opaque; `utils/scene/topologyTransparentView.ts` applies it to the loaded meshes). Per
 *  session, not persisted (the same convention `labelsStore`/`feaAnimationStore`'s `colormap`
 *  use): it survives a model swap within the page, restorable to "default" with one pick, but
 *  starts over on a page reload. */
export type TopologyViewMode = "default" | "transparent";

export interface TopologyViewState {
    mode: TopologyViewMode;
    setMode: (mode: TopologyViewMode) => void;
}

export const useTopologyViewStore = create<TopologyViewState>((set) => ({
    mode: "default",
    setMode: (mode) => set({mode}),
}));
