// How a procedural model opens in a UI without modes (the classic one): side by side, so a compile shows
// the simulation model beside the topology it came from, or the topology on its own, the compiled model
// taking its place, as it always did. Side by side by default; the user's choice is remembered in this
// browser. A UI with modes has a mode of its own for the compiled model and does not read this.

import {create} from "zustand";
import {createJSONStorage, persist} from "zustand/middleware";

/** The localStorage entry the setting is kept under. */
export const BUILDER_OPEN_VIEW_STORAGE_KEY = "ada:builder-open-side-by-side";

interface BuilderOpenViewState {
    /** Open a model side by side. */
    sideBySide: boolean;
    setSideBySide(on: boolean): void;
}

export const useBuilderOpenViewStore = create<BuilderOpenViewState>()(
    persist(
        (set) => ({
            sideBySide: true,
            setSideBySide: (on) => set({sideBySide: on}),
        }),
        {
            name: BUILDER_OPEN_VIEW_STORAGE_KEY,
            version: 1,
            storage: createJSONStorage(() => localStorage),
            partialize: (s) => ({sideBySide: s.sideBySide}),
        },
    ),
);
