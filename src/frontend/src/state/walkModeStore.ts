// First-person walk/fly navigation state: renderer-agnostic, works on any loaded model
// (Three.js or Native WebGPU viewport) through `ViewportApi.setCameraPose`.
//
// Walk mode requires a perspective camera: entering while orthographic is active temporarily
// switches to perspective and restores orthographic on exit.

import { create } from "zustand";
import { useProjectionStore } from "./projectionStore";

export const DEFAULT_WALK_SPEED = 5.0;
export const MIN_WALK_SPEED = 0.5;
export const MAX_WALK_SPEED = 100.0;

export type WalkNavigationMode = "walk" | "fly";

export function clampWalkSpeed(speed: number): number {
  if (!Number.isFinite(speed)) return DEFAULT_WALK_SPEED;
  return Math.min(MAX_WALK_SPEED, Math.max(MIN_WALK_SPEED, speed));
}

export interface WalkDropPose {
  eye: [number, number, number];
  target: [number, number, number];
  /** Optional smooth camera swoop duration (ms) into the dropped position. */
  animateMs?: number;
  /** Initial physics mode for the dropped pose (defaults to "walk"). */
  navigationMode?: WalkNavigationMode;
}

export interface PegmanDragState {
  clientX: number;
  clientY: number;
  /** True while the pointer is inside the 3D viewport element. */
  overViewport: boolean;
  /** World-space surface hit under the pointer, or null when hovering empty space. */
  hitWorld: [number, number, number] | null;
}

export interface WalkModeState {
  active: boolean;
  /** Physics navigation mode: "walk" (gravity, floor standing, jump, wall slide) or "fly" (free 3D). */
  navigationMode: WalkNavigationMode;
  /** True while the character is standing on a walkable surface in "walk" mode. */
  grounded: boolean;
  /** True when the character has fallen well below the model bounds (prompts R to respawn / F to fly). */
  fellOff: boolean;
  /** Movement speed in metres per second (scaled by Shift / Alt and mouse wheel). */
  speed: number;
  /** True while the browser holds Pointer Lock on the viewport canvas. */
  pointerLocked: boolean;
  /** Whether orthographic projection was active when Walk mode started (restored on exit). */
  restoreOrthoOnExit: boolean;
  /** One-shot drop pose requested by Pegman drag-and-drop; consumed by WalkModeController. */
  pendingPose: WalkDropPose | null;
  /** Monotonic counter bumped whenever `enterAt` targets a new pose (even while already walking). */
  poseVersion: number;
  /** Monotonic counter bumped when the user clicks Respawn in the HUD. */
  respawnVersion: number;
  /** Live drag state while the user is dragging the Walk (Pegman) icon onto the 3D model. */
  pegmanDrag: PegmanDragState | null;
  enter: (initialSpeed?: number, navigationMode?: WalkNavigationMode) => void;
  enterAt: (
    eye: readonly [number, number, number],
    target: readonly [number, number, number],
    options?: { animateMs?: number; initialSpeed?: number; navigationMode?: WalkNavigationMode },
  ) => void;
  consumePendingPose: () => WalkDropPose | null;
  requestRespawn: () => void;
  exit: () => void;
  toggle: () => void;
  setSpeed: (speed: number) => void;
  setNavigationMode: (mode: WalkNavigationMode) => void;
  toggleNavigationMode: () => void;
  setPhysicsStatus: (grounded: boolean, fellOff: boolean) => void;
  setPointerLocked: (locked: boolean) => void;
  setPegmanDrag: (drag: PegmanDragState | null) => void;
}

export const useWalkModeStore = create<WalkModeState>((set, get) => ({
  active: false,
  navigationMode: "walk",
  grounded: false,
  fellOff: false,
  speed: DEFAULT_WALK_SPEED,
  pointerLocked: false,
  restoreOrthoOnExit: false,
  pendingPose: null,
  poseVersion: 0,
  respawnVersion: 0,
  pegmanDrag: null,
  enter: (initialSpeed, navigationMode = "walk") => {
    if (get().active) return;
    const proj = useProjectionStore.getState();
    const wasOrtho = proj.orthographic;
    if (wasOrtho) proj.setOrthographic(false);
    set({
      active: true,
      navigationMode,
      grounded: false,
      fellOff: false,
      speed: initialSpeed !== undefined ? clampWalkSpeed(initialSpeed) : get().speed,
      pointerLocked: false,
      restoreOrthoOnExit: wasOrtho,
      pendingPose: null,
    });
  },
  enterAt: (eye, target, options) => {
    const s = get();
    let restoreOrthoOnExit = s.restoreOrthoOnExit;
    if (!s.active) {
      const proj = useProjectionStore.getState();
      restoreOrthoOnExit = proj.orthographic;
      if (restoreOrthoOnExit) proj.setOrthographic(false);
    }
    const mode = options?.navigationMode ?? "walk";
    set({
      active: true,
      navigationMode: mode,
      grounded: false,
      fellOff: false,
      speed: options?.initialSpeed !== undefined ? clampWalkSpeed(options.initialSpeed) : s.speed,
      pointerLocked: false,
      restoreOrthoOnExit,
      pendingPose: {
        eye: [eye[0], eye[1], eye[2]],
        target: [target[0], target[1], target[2]],
        animateMs: options?.animateMs,
        navigationMode: mode,
      },
      poseVersion: s.poseVersion + 1,
    });
  },
  consumePendingPose: () => {
    const pose = get().pendingPose;
    if (pose !== null) set({ pendingPose: null });
    return pose;
  },
  requestRespawn: () => set((s) => ({ respawnVersion: s.respawnVersion + 1 })),
  exit: () => {
    const s = get();
    if (!s.active) return;
    set({
      active: false,
      grounded: false,
      fellOff: false,
      pointerLocked: false,
      restoreOrthoOnExit: false,
      pendingPose: null,
    });
    if (s.restoreOrthoOnExit) {
      useProjectionStore.getState().setOrthographic(true);
    }
  },
  toggle: () => {
    if (get().active) get().exit();
    else get().enter();
  },
  setSpeed: (speed) => set({ speed: clampWalkSpeed(speed) }),
  setNavigationMode: (navigationMode) =>
    set((s) => ({
      navigationMode,
      fellOff: navigationMode === "fly" ? false : s.fellOff,
    })),
  toggleNavigationMode: () => {
    const cur = get().navigationMode;
    get().setNavigationMode(cur === "walk" ? "fly" : "walk");
  },
  setPhysicsStatus: (grounded, fellOff) =>
    set((s) => (s.grounded === grounded && s.fellOff === fellOff ? s : { grounded, fellOff })),
  setPointerLocked: (pointerLocked) => set({ pointerLocked }),
  setPegmanDrag: (pegmanDrag) => set({ pegmanDrag }),
}));
