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

/** First-person engineer toolbelt selection while in Walk mode. */
export type WalkTool = "none" | "inspect" | "measure" | "weld" | "grind";

/** Live member/surface info under the first-person crosshair. */
export interface WalkTargetInfo {
  distance: number;
  point: [number, number, number];
  name: string | null;
  type: string | null;
  section: string | null;
  material: string | null;
  thickness: string | null;
  massKg: number | null;
}

/** 2-point laser tape measure readout in Walk mode. */
export interface WalkMeasureState {
  pointA: [number, number, number] | null;
  pointB: [number, number, number] | null;
  distance: number | null;
  horizontal: number | null;
  vertical: number | null;
}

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
  /** Active first-person engineer tool (1=none/walk, 2=inspect, 3=measure, 4=weld torch). */
  activeTool: WalkTool;
  /** True while the first-person hard-hat headlamp spotlight is on (toggle with H). */
  headlampOn: boolean;
  /** True while the optional auto-darkening welding helmet visor overlay is worn (toggle with V). */
  weldingMaskOn: boolean;
  /** True during frames when the welding arc is actively struck (triggers visor auto-darkening). */
  arcActive: boolean;
  /** True when the mouse automatically steers the camera over the 3D view even without Pointer Lock. */
  freeLook: boolean;
  /** True while the character is crouched (C toggle or ducking under a low girder). */
  crouching: boolean;
  /** User-toggled crouch state (press C or click Crouch in HUD). */
  crouchToggled: boolean;
  /** User-toggled sprint/run state (hold Shift, press CapsLock, or click Run in HUD). */
  sprintToggled: boolean;
  /** True while actively sprinting (Shift held or sprintToggled). */
  running: boolean;
  /** Vertical headroom clearance (metres) directly above the engineer's feet, or null if open sky. */
  headroom: number | null;
  /** Live member/surface under the crosshair when Inspect/Measure/Weld/Grind is active. */
  hudTarget: WalkTargetInfo | null;
  /** Active 2-point laser measurement state. */
  measure: WalkMeasureState;
  /** Number of weld bead strokes laid in the current walk session. */
  weldBeadCount: number;
  /** Monotonic counter bumped when the user clicks Clear Welds. */
  clearWeldsVersion: number;
  /** Number of angle-grinder cut openings active in the current walk session. */
  cutHoleCount: number;
  /** Monotonic counter bumped when the user clicks Restore Cuts. */
  clearCutsVersion: number;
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
  setActiveTool: (tool: WalkTool) => void;
  toggleHeadlamp: () => void;
  toggleWeldingMask: () => void;
  toggleCrouch: () => void;
  setCrouchToggled: (v: boolean) => void;
  toggleSprint: () => void;
  setRunning: (running: boolean) => void;
  setArcActive: (active: boolean) => void;
  setFreeLook: (freeLook: boolean) => void;
  setPhysicsStatus: (grounded: boolean, fellOff: boolean, crouching?: boolean, headroom?: number | null) => void;
  setHudTarget: (target: WalkTargetInfo | null) => void;
  setMeasure: (measure: WalkMeasureState) => void;
  clearMeasure: () => void;
  setWeldBeadCount: (count: number) => void;
  requestClearWelds: () => void;
  setCutHoleCount: (count: number) => void;
  requestClearCuts: () => void;
  setPointerLocked: (locked: boolean) => void;
  setPegmanDrag: (drag: PegmanDragState | null) => void;
}

const EMPTY_MEASURE: WalkMeasureState = {
  pointA: null,
  pointB: null,
  distance: null,
  horizontal: null,
  vertical: null,
};

export const useWalkModeStore = create<WalkModeState>((set, get) => ({
  active: false,
  navigationMode: "walk",
  activeTool: "none",
  headlampOn: false,
  weldingMaskOn: false,
  arcActive: false,
  freeLook: true,
  crouching: false,
  crouchToggled: false,
  sprintToggled: false,
  running: false,
  headroom: null,
  hudTarget: null,
  measure: EMPTY_MEASURE,
  weldBeadCount: 0,
  clearWeldsVersion: 0,
  cutHoleCount: 0,
  clearCutsVersion: 0,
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
      crouching: false,
      crouchToggled: false,
      sprintToggled: false,
      running: false,
      headroom: null,
      hudTarget: null,
      measure: EMPTY_MEASURE,
      weldBeadCount: 0,
      cutHoleCount: 0,
      arcActive: false,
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
      crouching: false,
      crouchToggled: false,
      headroom: null,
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
      activeTool: "none",
      headlampOn: false,
      weldingMaskOn: false,
      arcActive: false,
      grounded: false,
      fellOff: false,
      crouching: false,
      crouchToggled: false,
      sprintToggled: false,
      running: false,
      headroom: null,
      hudTarget: null,
      measure: EMPTY_MEASURE,
      weldBeadCount: 0,
      cutHoleCount: 0,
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
  setActiveTool: (activeTool) =>
    set((s) => ({
      activeTool,
      hudTarget: activeTool === "none" ? null : s.hudTarget,
    })),
  toggleHeadlamp: () => set((s) => ({ headlampOn: !s.headlampOn })),
  toggleWeldingMask: () => set((s) => ({ weldingMaskOn: !s.weldingMaskOn })),
  toggleCrouch: () => set((s) => ({ crouchToggled: !s.crouchToggled })),
  setCrouchToggled: (crouchToggled) =>
    set((s) => (s.crouchToggled === crouchToggled ? s : { crouchToggled })),
  toggleSprint: () => set((s) => ({ sprintToggled: !s.sprintToggled })),
  setRunning: (running) => set((s) => (s.running === running ? s : { running })),
  setArcActive: (arcActive) => set((s) => (s.arcActive === arcActive ? s : { arcActive })),
  setFreeLook: (freeLook) => set({ freeLook }),
  setPhysicsStatus: (grounded, fellOff, crouching = false, headroom = null) =>
    set((s) =>
      s.grounded === grounded &&
      s.fellOff === fellOff &&
      s.crouching === crouching &&
      s.headroom === headroom
        ? s
        : { grounded, fellOff, crouching, headroom },
    ),
  setHudTarget: (hudTarget) => set({ hudTarget }),
  setMeasure: (measure) => set({ measure }),
  clearMeasure: () => set({ measure: EMPTY_MEASURE }),
  setWeldBeadCount: (weldBeadCount) =>
    set((s) => (s.weldBeadCount === weldBeadCount ? s : { weldBeadCount })),
  requestClearWelds: () => set((s) => ({ clearWeldsVersion: s.clearWeldsVersion + 1, weldBeadCount: 0 })),
  setCutHoleCount: (cutHoleCount) =>
    set((s) => (s.cutHoleCount === cutHoleCount ? s : { cutHoleCount })),
  requestClearCuts: () => set((s) => ({ clearCutsVersion: s.clearCutsVersion + 1, cutHoleCount: 0 })),
  setPointerLocked: (pointerLocked) => set({ pointerLocked }),
  setPegmanDrag: (pegmanDrag) => set({ pegmanDrag }),
}));
