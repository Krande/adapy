// First-person walk/fly navigation state: renderer-agnostic, works on any loaded model
// (Three.js or Native WebGPU viewport) through `ViewportApi.setCameraPose`.
//
// Walk mode requires a perspective camera: entering while orthographic is active temporarily
// switches to perspective and restores orthographic on exit.

import { create } from "zustand";
import { useProjectionStore } from "./projectionStore";

export const DEFAULT_WALK_SPEED = 3.0;
export const MIN_WALK_SPEED = 0.2;
export const MAX_WALK_SPEED = 100.0;

export function clampWalkSpeed(speed: number): number {
  if (!Number.isFinite(speed)) return DEFAULT_WALK_SPEED;
  return Math.min(MAX_WALK_SPEED, Math.max(MIN_WALK_SPEED, speed));
}

export interface WalkModeState {
  active: boolean;
  /** Movement speed in metres per second (scaled by Shift / Alt and mouse wheel). */
  speed: number;
  /** True while the browser holds Pointer Lock on the viewport canvas. */
  pointerLocked: boolean;
  /** Whether orthographic projection was active when Walk mode started (restored on exit). */
  restoreOrthoOnExit: boolean;
  enter: (initialSpeed?: number) => void;
  exit: () => void;
  toggle: () => void;
  setSpeed: (speed: number) => void;
  setPointerLocked: (locked: boolean) => void;
}

export const useWalkModeStore = create<WalkModeState>((set, get) => ({
  active: false,
  speed: DEFAULT_WALK_SPEED,
  pointerLocked: false,
  restoreOrthoOnExit: false,
  enter: (initialSpeed) => {
    if (get().active) return;
    const proj = useProjectionStore.getState();
    const wasOrtho = proj.orthographic;
    if (wasOrtho) proj.setOrthographic(false);
    set({
      active: true,
      speed: initialSpeed !== undefined ? clampWalkSpeed(initialSpeed) : get().speed,
      pointerLocked: false,
      restoreOrthoOnExit: wasOrtho,
    });
  },
  exit: () => {
    const s = get();
    if (!s.active) return;
    set({ active: false, pointerLocked: false, restoreOrthoOnExit: false });
    if (s.restoreOrthoOnExit) {
      useProjectionStore.getState().setOrthographic(true);
    }
  },
  toggle: () => {
    if (get().active) get().exit();
    else get().enter();
  },
  setSpeed: (speed) => set({ speed: clampWalkSpeed(speed) }),
  setPointerLocked: (pointerLocked) => set({ pointerLocked }),
}));
