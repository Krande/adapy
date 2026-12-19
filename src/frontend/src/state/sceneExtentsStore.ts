import {create} from "zustand";

import type {Box6} from "@/utils/scene/sceneExtents";

// Scene extents: a box around the real model that hides (and keeps out of fit-to-view) the geometry
// stray from it. Plain data; the three.js-free viewport applies it (viewport/native/sceneExtentsBinding).

interface SceneExtentsState {
    enabled: boolean;
    /** World coordinates (the loaded scene's, as the objects' boxes). */
    box: Box6 | null;
    /** The box is the detector's, not edited by the user: it follows the loaded models. */
    auto: boolean;
    /** The gizmo is on the box. */
    editing: boolean;
    /** Objects outside the box (hidden by it unless the user had hidden them) / objects with a box. */
    stray: number;
    total: number;
    setEnabled: (enabled: boolean) => void;
    setBox: (box: Box6 | null, auto: boolean) => void;
    setEditing: (editing: boolean) => void;
    setCounts: (stray: number, total: number) => void;
}

export const useSceneExtentsStore = create<SceneExtentsState>()((set) => ({
    enabled: false,
    box: null,
    auto: true,
    editing: false,
    stray: 0,
    total: 0,
    setEnabled: (enabled) => set({enabled}),
    setBox: (box, auto) => set({box, auto}),
    setEditing: (editing) => set({editing}),
    setCounts: (stray, total) => set((s) => (s.stray === stray && s.total === total ? s : {stray, total})),
}));

/** What the viewport on screen offers; set while it is up (null: it has no such helper). */
export interface SceneExtentsHost {
    /** Run the detector and put the extents on (enabling them). */
    detect(): void;
    /** Put the gizmo on the box (detecting one first when there is none). */
    edit(): void;
    /** Take the gizmo off; the extents stay. */
    stopEditing(): void;
}

let host: SceneExtentsHost | null = null;

export function setSceneExtentsHost(next: SceneExtentsHost | null): void {
    host = next;
}

export const sceneExtentsHost = (): SceneExtentsHost | null => host;

/** Why the helper cannot be used now, in words for the user; null when it can. */
export const sceneExtentsUnavailable = (): string | null => (host ? null : "Only on the WebGPU (adacpp-native) viewport");

export function toggleSceneExtents(): void {
    const s = useSceneExtentsStore.getState();
    if (s.enabled) {
        host?.stopEditing();
        s.setEnabled(false);
    } else if (s.box) s.setEnabled(true);
    else host?.detect();
}
