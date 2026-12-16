import {create} from "zustand";

import {emitCoreEvent, hasCoreEventListeners} from "@/coreState/events";
import {activeViewport} from "@/viewport/api/viewportApi";

// One number that moves whenever any mesh hides or shows a draw range. The hidden sets themselves
// live on the meshes (CustomBatchedMesh) and change in place, so nothing React-side could see them
// change; whatever draws visibility (the Scene tree's rows) subscribes to this and re-reads.

interface VisibilityState {
    version: number;
    bump: () => void;
}

// `visibility.changed` (@/viewer-core/state): every hide, show and isolate on either viewport ends
// in `bump`, once per mesh it touched, so the event is coalesced to one per task.
let eventQueued = false;
const flushEvent = (): void => {
    eventQueued = false;
    emitCoreEvent("visibility.changed", () => {
        const viewport = activeViewport();
        return {
            version: useVisibilityStore.getState().version,
            anyHidden: viewport?.hasHidden ? viewport.hasHidden() : null,
        };
    });
};

export const useVisibilityStore = create<VisibilityState>()((set) => ({
    version: 0,
    bump: () => {
        set((s) => ({version: s.version + 1}));
        if (!eventQueued && hasCoreEventListeners("visibility.changed")) {
            eventQueued = true;
            queueMicrotask(flushEvent);
        }
    },
}));
