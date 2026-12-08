// Topology Input's per-kind "Show" toggles (Spaces, Equipment, Openings, and a plugin's own ref
// kinds that opt in -- `utils/cellbuilder/kindVisibility.ts`'s header note has the full rule).
// Remembered per browser/viewer in localStorage, like `groundGridStore.ts` -- a client-side
// preference, never written to the doc (it is not part of `ModelSnapshot`, so it survives
// undo/redo and a model close untouched, and never reaches a plugin's own compile of the doc). Reads and writes
// go through `legacyAwareStorage`'s own try/catch (a private window or blocked storage simply
// keeps the choice for this page only, never throwing).

import {create} from "zustand";
import {persist} from "zustand/middleware";

import {legacyAwareStorage} from "./legacyPersist";

/** The localStorage entry the toggles are kept under. */
export const KIND_VISIBILITY_STORAGE_KEY = "ada:kind-visibility";

interface KindVisibilityState {
    /** By kind-toggle key (`utils/cellbuilder/kindVisibility.ts`'s `KindToggle.key`); a key not
     *  present here is on (`isKindVisible`'s own default) -- a kind this browser has never
     *  toggled, or one that did not exist yet the last time it saved. */
    kindVisibility: Record<string, boolean>;
    setKindVisible(key: string, visible: boolean): void;
}

export const useKindVisibilityStore = create<KindVisibilityState>()(
    persist(
        (set, get) => ({
            kindVisibility: {},
            setKindVisible: (key, visible) => {
                const next = {...get().kindVisibility};
                // "on" is the default for a key with no entry at all -- dropping it instead of
                // storing `true` keeps a kind the user never touched from ever being written,
                // and a brand-new kind (a provider added after this was last saved) still reads
                // as on without this browser having to know about it first.
                if (visible) delete next[key];
                else next[key] = false;
                set({kindVisibility: next});
            },
        }),
        {
            name: KIND_VISIBILITY_STORAGE_KEY,
            version: 1,
            storage: legacyAwareStorage<Pick<KindVisibilityState, "kindVisibility">>(() => null),
            partialize: (s) => ({kindVisibility: s.kindVisibility}),
        },
    ),
);

/** `key`'s own toggle, read without a React subscription (the mesh-visibility appliers and the
 *  model-tree builder are plain functions, not components). */
export function kindVisible(key: string): boolean {
    return useKindVisibilityStore.getState().kindVisibility[key] !== false;
}
