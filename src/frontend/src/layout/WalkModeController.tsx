// Headless controller + bottom-center HUD for Unreal-Engine-style First-Person Walk/Fly mode.
// Works on BOTH the Three.js viewport and the Native WebGPU viewport through `ViewportApi`:
//   - Walk mode (default): stand on plates/decks, step over stiffeners, slide along walls,
//     jump with Space, fall with gravity off edges, press R to respawn, F to toggle Fly mode.
//   - Fly mode: WASD / Arrow keys + Space/E up, Q/C down.
//   - Mouse look: click the 3D canvas to lock the cursor and look freely (Esc unlocks; Esc again
//     exits), or hold-and-drag at any time; scroll wheel or +/- adjusts speed; Shift sprints.

import React from "react";
import { createPortal } from "react-dom";

import { useWalkModeStore } from "@/state/walkModeStore";
import { getViewerRuntime } from "@/state/viewerRuntime";
import { isTextEntry } from "@/utils/gizmo/transformKeys";
import {
  applyLookDelta,
  createCharacterState,
  defaultWalkSpeedForBounds,
  isFellBelowBounds,
  LOOK_DISTANCE,
  pickWalkSpawnPose,
  poseToWalkOrientation,
  stepCharacterWalk,
  stepWalkPose,
  WALK_EYE_HEIGHT,
  walkBasis,
  type CharacterState,
  type Vec3,
  type WalkKeys,
  type WalkOrientation,
  type WalkRaycastFn,
} from "@/utils/camera/walkController";
import { activeViewport, followActiveViewport, type ViewportApi } from "@/viewport/api/viewportApi";
import { registerViewportOverlay, unregisterViewportOverlay } from "./viewportOverlays";

const WALK_HUD_ID = "core:walk-mode-hud";
const WHEEL_SPEED_FACTOR = 1.18;
const CLICK_DRAG_EPSILON_PX = 4;
const JUMP_BUFFER_SECONDS = 0.12;
const SPAWN_SWOOP_MS = 260;

function resolveInputElement(vp: ViewportApi | null): HTMLElement | null {
  const els = vp?.elements?.();
  return els?.input ?? els?.view ?? getViewerRuntime().renderer.current?.domElement ?? null;
}

function requestPointerLockSafe(el: HTMLElement | null): void {
  if (!el || typeof el.requestPointerLock !== "function") return;
  try {
    const maybePromise = el.requestPointerLock() as unknown as Promise<void> | undefined;
    if (maybePromise && typeof maybePromise.catch === "function") {
      void maybePromise.catch(() => {});
    }
  } catch {
    // Pointer lock can be rejected in sandboxed frames or before a user gesture; drag-look remains active.
  }
}

const PEGMAN_KEYFRAMES = `
@keyframes ada-pegman-swing {
  0%, 100% { transform: rotate(-11deg); }
  50% { transform: rotate(11deg); }
}
@keyframes ada-pegman-pulse {
  0%, 100% { transform: scale(0.92); opacity: 0.9; }
  50% { transform: scale(1.12); opacity: 0.45; }
}
`;

/** Floating Street-View-style Pegman cursor rendered while dragging the Walk button onto the 3D model. */
const PegmanDragOverlay: React.FC = () => {
  const drag = useWalkModeStore((s) => s.pegmanDrag);
  if (!drag || typeof document === "undefined") return null;

  const landed = drag.overViewport && drag.hitWorld !== null;
  const label = landed ? "Drop to walk here" : "Drag onto model";

  return createPortal(
    <div
      className="pointer-events-none fixed inset-0 z-[9999] select-none"
      data-pegman-drag-overlay=""
      data-pegman-valid={landed ? "true" : "false"}
    >
      <style>{PEGMAN_KEYFRAMES}</style>
      <div
        style={{
          position: "fixed",
          left: drag.clientX,
          top: drag.clientY,
          transform: "translate(-50%, -88%)",
        }}
        className="flex flex-col items-center"
      >
        <div
          style={{
            transformOrigin: "50% 18%",
            animation: landed ? "none" : "ada-pegman-swing 0.55s ease-in-out infinite",
            transition: "transform 120ms ease-out",
          }}
          className="relative flex items-center justify-center drop-shadow-[0_3px_6px_rgba(0,0,0,0.55)]"
        >
          <svg
            width="34"
            height="42"
            viewBox="0 0 34 42"
            fill="none"
            xmlns="http://www.w3.org/2000/svg"
            aria-hidden="true"
          >
            {/* Head */}
            <circle cx="17" cy="7.5" r="5" fill="#FBBF24" stroke="#78350F" strokeWidth="1.6" />
            {/* Torso */}
            <path
              d="M11 15.5C11 13.8 12.4 13 17 13C21.6 13 23 13.8 23 15.5V24.5C23 25.8 22 26.8 20.6 26.8H13.4C12 26.8 11 25.8 11 24.5V15.5Z"
              fill="#F59E0B"
              stroke="#78350F"
              strokeWidth="1.6"
            />
            {/* Arms: slightly raised while dangling, relaxed when over a valid surface */}
            <path
              d={landed ? "M11 16.5L7.5 23.5M23 16.5L26.5 23.5" : "M11 16L6 11.5M23 16L28 11.5"}
              stroke="#FBBF24"
              strokeWidth="3.2"
              strokeLinecap="round"
            />
            <path
              d={landed ? "M11 16.5L7.5 23.5M23 16.5L26.5 23.5" : "M11 16L6 11.5M23 16L28 11.5"}
              stroke="#78350F"
              strokeWidth="1.1"
              strokeLinecap="round"
            />
            {/* Legs */}
            <path
              d={landed ? "M14.2 26.8L13.8 37M19.8 26.8L20.2 37" : "M14.2 26.8L11.5 36.5M19.8 26.8L22.5 36.5"}
              stroke="#F59E0B"
              strokeWidth="3.6"
              strokeLinecap="round"
            />
            <path
              d={landed ? "M14.2 26.8L13.8 37M19.8 26.8L20.2 37" : "M14.2 26.8L11.5 36.5M19.8 26.8L22.5 36.5"}
              stroke="#78350F"
              strokeWidth="1.1"
              strokeLinecap="round"
            />
          </svg>
        </div>

        {/* Foot halo when hovering a valid surface */}
        {landed && (
          <div
            style={{ animation: "ada-pegman-pulse 0.9s ease-in-out infinite" }}
            className="-mt-1.5 h-3 w-7 rounded-full border-2 border-emerald-400 bg-emerald-400/25"
          />
        )}

        <div
          className={
            "mt-1 whitespace-nowrap rounded-sm border px-2 py-0.5 text-[10px] font-medium shadow-md backdrop-blur-sm " +
            (landed
              ? "border-emerald-400/70 bg-slate-900/90 text-emerald-200"
              : "border-white/20 bg-slate-900/85 text-slate-200")
          }
        >
          {label}
        </div>
      </div>
    </div>,
    document.body,
  );
};

/** Subtle center reticle shown only while Pointer Lock is active in First-Person Walk mode. */
const WalkReticleOverlay: React.FC = () => {
  const active = useWalkModeStore((s) => s.active);
  const pointerLocked = useWalkModeStore((s) => s.pointerLocked);
  if (!active || !pointerLocked || typeof document === "undefined") return null;

  return createPortal(
    <div
      className="pointer-events-none fixed inset-0 z-[9990] flex items-center justify-center select-none"
      data-walk-reticle=""
    >
      <div className="h-1.5 w-1.5 rounded-full bg-white/90 ring-1 ring-black/60 shadow-sm" />
    </div>,
    document.body,
  );
};

const WalkModeHud: React.FC = () => {
  const active = useWalkModeStore((s) => s.active);
  const navigationMode = useWalkModeStore((s) => s.navigationMode);
  const fellOff = useWalkModeStore((s) => s.fellOff);
  const speed = useWalkModeStore((s) => s.speed);
  const pointerLocked = useWalkModeStore((s) => s.pointerLocked);
  if (!active) return null;

  const isWalk = navigationMode === "walk";

  return (
    <div
      className="pointer-events-auto flex items-center gap-2.5 rounded-sm border border-[var(--ada-panel-border)] bg-[var(--ada-panel-bg)] px-3 py-1.5 text-[11px] text-[var(--ada-panel-text)] shadow-lg backdrop-blur-sm select-none"
      data-walk-mode-hud=""
    >
      <div className="flex items-center rounded-sm border border-[var(--ada-panel-border)] overflow-hidden text-[10px] font-semibold">
        <button
          type="button"
          className={
            "px-1.5 py-0.5 transition-colors " +
            (isWalk ? "bg-sky-500/25 text-[var(--ada-panel-text)]" : "opacity-60 hover:opacity-90")
          }
          onClick={() => useWalkModeStore.getState().setNavigationMode("walk")}
          title="Walk with gravity & jumping (F to toggle)"
        >
          Walk
        </button>
        <button
          type="button"
          className={
            "px-1.5 py-0.5 transition-colors " +
            (!isWalk ? "bg-sky-500/25 text-[var(--ada-panel-text)]" : "opacity-60 hover:opacity-90")
          }
          onClick={() => useWalkModeStore.getState().setNavigationMode("fly")}
          title="Free 3D fly mode (F to toggle)"
        >
          Fly
        </button>
      </div>

      {fellOff && isWalk ? (
        <span className="flex items-center gap-2 text-amber-300 font-medium">
          <span>Fell off structure</span>
          <button
            type="button"
            className="rounded-sm border border-amber-400/60 bg-amber-500/20 px-1.5 py-0.5 text-[10px] text-amber-200 hover:bg-amber-500/30"
            onClick={() => useWalkModeStore.getState().requestRespawn()}
            title="Return to last deck position (R)"
          >
            Respawn (R)
          </button>
        </span>
      ) : (
        <span className="opacity-80">
          {isWalk
            ? `WASD move · Space jump · Shift sprint · ${pointerLocked ? "Mouse look (Esc unlock)" : "Click/drag to look"} · Scroll ${speed.toFixed(1)} m/s · F fly · R respawn`
            : `WASD move · Space/E up · Q/C down · Shift fast · ${pointerLocked ? "Mouse look (Esc unlock)" : "Click/drag to look"} · Scroll ${speed.toFixed(1)} m/s · F walk`}
        </span>
      )}

      <button
        type="button"
        className="rounded-sm border border-[var(--ada-panel-border)] px-1.5 py-0.5 text-[10px] font-medium hover:opacity-100 opacity-90"
        onClick={() => useWalkModeStore.getState().exit()}
        title="Exit Walk mode (Esc)"
      >
        Exit
      </button>
    </div>
  );
};

function bindWalkSession(vp: ViewportApi): () => void {
  const initialPose = vp.cameraPose();
  if (!initialPose) return () => {};

  const store = useWalkModeStore.getState();
  const bounds = vp.modelBounds();
  store.setSpeed(defaultWalkSpeedForBounds(bounds));

  const raycast: WalkRaycastFn | null = vp.raycastWorld
    ? (o, d, m) => vp.raycastWorld!(o, d, m)
    : null;

  const droppedPose = store.consumePendingPose();
  let startPose: { eye: Vec3; target: Vec3; animateMs?: number } | null = droppedPose
    ? { eye: [...droppedPose.eye], target: [...droppedPose.target], animateMs: droppedPose.animateMs }
    : null;

  // Plain-click on the Walk button: automatically land on the structure so you start standing on a
  // deck with gravity instead of floating in mid-air. If the scene has no walkable geometry, fall back to Fly.
  if (!startPose && store.navigationMode === "walk") {
    if (raycast) {
      const autoSpawn = pickWalkSpawnPose(
        initialPose.eye,
        initialPose.target,
        initialPose.up,
        bounds,
        raycast,
      );
      if (autoSpawn) {
        startPose = { eye: autoSpawn.eye, target: autoSpawn.target, animateMs: SPAWN_SWOOP_MS };
      } else {
        store.setNavigationMode("fly");
      }
    } else {
      store.setNavigationMode("fly");
    }
  }

  let eye: Vec3 = startPose ? [...startPose.eye] : [...initialPose.eye];
  let orientation: WalkOrientation = startPose
    ? poseToWalkOrientation(startPose.eye, startPose.target, initialPose.up)
    : poseToWalkOrientation(initialPose.eye, initialPose.target, initialPose.up);
  let character: CharacterState = createCharacterState(eye, orientation.up, !!startPose);

  const keys: WalkKeys = {};
  let jumpBuffer = 0;
  let rafId: number | null = null;
  let swoopRafId: number | null = null;
  let lastTime = 0;
  let lastWrittenEye: Vec3 = [NaN, NaN, NaN];
  let lastWrittenYaw = NaN;
  let lastWrittenPitch = NaN;

  const writePose = (force = false) => {
    const moved =
      force ||
      Math.abs(eye[0] - lastWrittenEye[0]) > 1e-5 ||
      Math.abs(eye[1] - lastWrittenEye[1]) > 1e-5 ||
      Math.abs(eye[2] - lastWrittenEye[2]) > 1e-5 ||
      Math.abs(orientation.yaw - lastWrittenYaw) > 1e-5 ||
      Math.abs(orientation.pitch - lastWrittenPitch) > 1e-5;
    if (!moved) return;
    const { forward } = walkBasis(orientation);
    const target: Vec3 = [
      eye[0] + forward[0] * LOOK_DISTANCE,
      eye[1] + forward[1] * LOOK_DISTANCE,
      eye[2] + forward[2] * LOOK_DISTANCE,
    ];
    vp.setCameraPose(eye, target, 0);
    lastWrittenEye = [eye[0], eye[1], eye[2]];
    lastWrittenYaw = orientation.yaw;
    lastWrittenPitch = orientation.pitch;
  };

  const cancelSwoop = () => {
    if (swoopRafId !== null) {
      cancelAnimationFrame(swoopRafId);
      swoopRafId = null;
    }
  };

  const applyPoseNow = () => {
    cancelSwoop();
    writePose(true);
    ensureLoop();
  };

  const respawnToSafe = () => {
    cancelSwoop();
    const up = orientation.up;
    const safe = character.lastSafeFeet;
    character = {
      feet: [safe[0], safe[1], safe[2]],
      verticalVel: 0,
      grounded: true,
      coyoteTimer: 0.12,
      lastSafeFeet: [safe[0], safe[1], safe[2]],
    };
    eye = [
      safe[0] + up[0] * WALK_EYE_HEIGHT,
      safe[1] + up[1] * WALK_EYE_HEIGHT,
      safe[2] + up[2] * WALK_EYE_HEIGHT,
    ];
    jumpBuffer = 0;
    const st = useWalkModeStore.getState();
    if (st.navigationMode !== "walk") st.setNavigationMode("walk");
    st.setPhysicsStatus(true, false);
    writePose(true);
    ensureLoop();
  };

  const tick = (now: number) => {
    rafId = null;
    const st = useWalkModeStore.getState();
    if (!st.active) return;

    const dt = lastTime > 0 ? Math.min(0.05, Math.max(0, (now - lastTime) / 1000)) : 1 / 60;
    lastTime = now;

    if (st.navigationMode === "walk" && raycast) {
      const step = stepCharacterWalk(
        character,
        orientation,
        keys,
        jumpBuffer > 0,
        dt,
        st.speed,
        raycast,
      );
      character = step.state;
      eye = step.eye;
      if (step.jumped) {
        jumpBuffer = 0;
      } else if (jumpBuffer > 0) {
        jumpBuffer = Math.max(0, jumpBuffer - dt);
      }
      const fell = !character.grounded && isFellBelowBounds(character.feet, orientation.up, vp.modelBounds(), 25);
      st.setPhysicsStatus(character.grounded, fell);
      writePose();
    } else {
      const step = stepWalkPose(eye, orientation, keys, dt, st.speed);
      eye = step.eye;
      const up = orientation.up;
      character.feet = [
        eye[0] - up[0] * WALK_EYE_HEIGHT,
        eye[1] - up[1] * WALK_EYE_HEIGHT,
        eye[2] - up[2] * WALK_EYE_HEIGHT,
      ];
      character.verticalVel = 0;
      character.grounded = false;
      if (step.moved) writePose(true);
    }

    rafId = requestAnimationFrame(tick);
  };

  const ensureLoop = () => {
    if (rafId === null && swoopRafId === null && useWalkModeStore.getState().active) {
      lastTime = performance.now();
      rafId = requestAnimationFrame(tick);
    }
  };

  // Swoop smoothly into the standing pose when dropped via Pegman or auto-spawned on click,
  // then immediately hand off to the continuous physics loop.
  if (startPose && startPose.animateMs && startPose.animateMs > 0) {
    const startEye: Vec3 = [...initialPose.eye];
    const startTarget: Vec3 = [...initialPose.target];
    const endEye: Vec3 = [...startPose.eye];
    const endTarget: Vec3 = [...startPose.target];
    const duration = startPose.animateMs;
    const t0 = performance.now();
    const stepSwoop = (now: number) => {
      swoopRafId = null;
      if (!useWalkModeStore.getState().active) return;
      const rawT = Math.min(1, (now - t0) / duration);
      const t = 1 - (1 - rawT) ** 3;
      const curEye: Vec3 = [
        startEye[0] + (endEye[0] - startEye[0]) * t,
        startEye[1] + (endEye[1] - startEye[1]) * t,
        startEye[2] + (endEye[2] - startEye[2]) * t,
      ];
      const curTarget: Vec3 = [
        startTarget[0] + (endTarget[0] - startTarget[0]) * t,
        startTarget[1] + (endTarget[1] - startTarget[1]) * t,
        startTarget[2] + (endTarget[2] - startTarget[2]) * t,
      ];
      vp.setCameraPose(curEye, curTarget, 0);
      if (rawT < 1) {
        swoopRafId = requestAnimationFrame(stepSwoop);
      } else {
        writePose(true);
        ensureLoop();
      }
    };
    swoopRafId = requestAnimationFrame(stepSwoop);
  } else {
    writePose(true);
    ensureLoop();
  }

  // Subscribe to mode toggle (sync feet when switching Fly -> Walk) and HUD Respawn button.
  let prevNavMode = useWalkModeStore.getState().navigationMode;
  let prevRespawnVersion = useWalkModeStore.getState().respawnVersion;
  const unsubSessionStore = useWalkModeStore.subscribe((s) => {
    if (!s.active) return;
    if (s.navigationMode !== prevNavMode) {
      prevNavMode = s.navigationMode;
      if (s.navigationMode === "walk") {
        const up = orientation.up;
        character.feet = [
          eye[0] - up[0] * WALK_EYE_HEIGHT,
          eye[1] - up[1] * WALK_EYE_HEIGHT,
          eye[2] - up[2] * WALK_EYE_HEIGHT,
        ];
        character.verticalVel = 0;
        character.grounded = false;
      }
    }
    if (s.respawnVersion !== prevRespawnVersion) {
      prevRespawnVersion = s.respawnVersion;
      respawnToSafe();
    }
  });

  const setKey = (ev: KeyboardEvent, down: boolean): boolean => {
    const code = ev.code;
    switch (code) {
      case "KeyW":
      case "ArrowUp":
        keys.forward = down;
        return true;
      case "KeyS":
      case "ArrowDown":
        keys.backward = down;
        return true;
      case "KeyA":
      case "ArrowLeft":
        keys.left = down;
        return true;
      case "KeyD":
      case "ArrowRight":
        keys.right = down;
        return true;
      case "Space":
        if (useWalkModeStore.getState().navigationMode === "walk" && raycast) {
          if (down && !ev.repeat) jumpBuffer = JUMP_BUFFER_SECONDS;
        } else {
          keys.up = down;
        }
        return true;
      case "KeyE":
        keys.up = down;
        return true;
      case "KeyQ":
      case "KeyC":
        keys.down = down;
        return true;
      case "ShiftLeft":
      case "ShiftRight":
        keys.sprint = down;
        return false;
      case "AltLeft":
      case "AltRight":
        keys.slow = down;
        return false;
      default:
        return false;
    }
  };

  const onKeyDown = (ev: KeyboardEvent) => {
    if (!useWalkModeStore.getState().active) return;
    if (isTextEntry(ev.target)) return;
    if (ev.ctrlKey || ev.metaKey) return;
    if (ev.key === "Escape") {
      if (document.pointerLockElement) {
        document.exitPointerLock?.();
      } else {
        useWalkModeStore.getState().exit();
      }
      ev.preventDefault();
      ev.stopPropagation();
      return;
    }
    if (ev.code === "KeyF" && !ev.repeat) {
      if (raycast) {
        useWalkModeStore.getState().toggleNavigationMode();
      }
      ev.preventDefault();
      ev.stopPropagation();
      return;
    }
    if (ev.code === "KeyR" && !ev.repeat) {
      if (raycast) {
        respawnToSafe();
      }
      ev.preventDefault();
      ev.stopPropagation();
      return;
    }
    if (ev.key === "=" || ev.key === "+") {
      useWalkModeStore.getState().setSpeed(useWalkModeStore.getState().speed * WHEEL_SPEED_FACTOR);
      ev.preventDefault();
      ev.stopPropagation();
      return;
    }
    if (ev.key === "-" || ev.key === "_") {
      useWalkModeStore.getState().setSpeed(useWalkModeStore.getState().speed / WHEEL_SPEED_FACTOR);
      ev.preventDefault();
      ev.stopPropagation();
      return;
    }
    keys.sprint = ev.shiftKey;
    keys.slow = ev.altKey;
    if (setKey(ev, true)) {
      ev.preventDefault();
      ev.stopPropagation();
      cancelSwoop();
      ensureLoop();
    }
  };

  const onKeyUp = (ev: KeyboardEvent) => {
    keys.sprint = ev.shiftKey;
    keys.slow = ev.altKey;
    if (setKey(ev, false)) {
      ev.preventDefault();
      ev.stopPropagation();
    }
  };

  const onBlur = () => {
    keys.forward = keys.backward = keys.left = keys.right = keys.up = keys.down = false;
    keys.sprint = keys.slow = false;
    jumpBuffer = 0;
  };

  const inputEl = resolveInputElement(vp);

  // Pause Three.js Orbit/CameraControls while Walk mode owns the camera (restored on exit).
  const controls = getViewerRuntime().controls.current;
  const prevControlsEnabled = controls ? controls.enabled : true;
  if (controls) controls.enabled = false;

  // Intercept pointer input on the viewport:
  // - Click (left button, < 4 px travel) locks the mouse cursor for Unreal-style free mouse look.
  // - Hold-and-drag (left or right button) looks around immediately even if pointer lock is unavailable.
  let releasePresses: () => void;
  if (vp.takePresses) {
    releasePresses = vp.takePresses((ev) => {
      if (ev.button !== 0 && ev.button !== 2) return null;
      const startX = ev.clientX;
      const startY = ev.clientY;
      let lastX = startX;
      let lastY = startY;
      let dragged = false;
      return (me) => {
        const dx = me.clientX - lastX;
        const dy = me.clientY - lastY;
        lastX = me.clientX;
        lastY = me.clientY;
        if (!dragged && Math.hypot(me.clientX - startX, me.clientY - startY) >= CLICK_DRAG_EPSILON_PX) {
          dragged = true;
        }
        orientation = applyLookDelta(orientation, dx, dy);
        applyPoseNow();
      };
    });
  } else if (inputEl) {
    let dragId: number | null = null;
    let downButton = -1;
    let startX = 0;
    let startY = 0;
    let lastX = 0;
    let lastY = 0;
    let dragged = false;
    const onPointerDown = (ev: PointerEvent) => {
      if (ev.button !== 0 && ev.button !== 2) return;
      if (document.pointerLockElement === inputEl) {
        ev.stopPropagation();
        return;
      }
      dragId = ev.pointerId;
      downButton = ev.button;
      startX = lastX = ev.clientX;
      startY = lastY = ev.clientY;
      dragged = false;
      inputEl.setPointerCapture?.(ev.pointerId);
      ev.stopPropagation();
    };
    const onPointerMove = (ev: PointerEvent) => {
      if (dragId === null || ev.pointerId !== dragId) return;
      const dx = ev.clientX - lastX;
      const dy = ev.clientY - lastY;
      lastX = ev.clientX;
      lastY = ev.clientY;
      if (!dragged && Math.hypot(ev.clientX - startX, ev.clientY - startY) >= CLICK_DRAG_EPSILON_PX) {
        dragged = true;
      }
      if (dx !== 0 || dy !== 0) {
        orientation = applyLookDelta(orientation, dx, dy);
        applyPoseNow();
      }
    };
    const endDrag = (ev: PointerEvent) => {
      if (dragId !== ev.pointerId) return;
      const wasCleanLeftClick = downButton === 0 && !dragged;
      dragId = null;
      downButton = -1;
      inputEl.releasePointerCapture?.(ev.pointerId);
      ev.stopPropagation();
      if (wasCleanLeftClick && document.pointerLockElement !== inputEl) {
        requestPointerLockSafe(inputEl);
      }
    };
    const onContextMenu = (ev: MouseEvent) => ev.preventDefault();
    const onClickCapture = (ev: MouseEvent) => {
      ev.stopPropagation();
      ev.preventDefault();
    };
    inputEl.addEventListener("pointerdown", onPointerDown, true);
    inputEl.addEventListener("click", onClickCapture, true);
    window.addEventListener("pointermove", onPointerMove, true);
    window.addEventListener("pointerup", endDrag, true);
    window.addEventListener("pointercancel", endDrag, true);
    inputEl.addEventListener("contextmenu", onContextMenu);
    releasePresses = () => {
      inputEl.removeEventListener("pointerdown", onPointerDown, true);
      inputEl.removeEventListener("click", onClickCapture, true);
      window.removeEventListener("pointermove", onPointerMove, true);
      window.removeEventListener("pointerup", endDrag, true);
      window.removeEventListener("pointercancel", endDrag, true);
      inputEl.removeEventListener("contextmenu", onContextMenu);
    };
  } else {
    releasePresses = () => {};
  }

  // Mouse-look while Pointer Lock is active (free 360-degree look like Unreal Engine).
  const onPointerLockChange = () => {
    const locked = !!inputEl && document.pointerLockElement === inputEl;
    useWalkModeStore.getState().setPointerLocked(locked);
  };
  const onMouseMove = (ev: MouseEvent) => {
    if (!inputEl || document.pointerLockElement !== inputEl) return;
    // Ignore transient Chromium/WebView2 first-frame jump spikes on pointer lock acquisition.
    if (Math.abs(ev.movementX) > 350 || Math.abs(ev.movementY) > 350) return;
    if (ev.movementX === 0 && ev.movementY === 0) return;
    orientation = applyLookDelta(orientation, ev.movementX, ev.movementY);
    applyPoseNow();
  };

  // Mouse wheel adjusts walk speed instead of zooming the orbit camera.
  const onWheel = (ev: WheelEvent) => {
    if (!useWalkModeStore.getState().active) return;
    ev.preventDefault();
    ev.stopPropagation();
    const cur = useWalkModeStore.getState().speed;
    useWalkModeStore
      .getState()
      .setSpeed(ev.deltaY < 0 ? cur * WHEEL_SPEED_FACTOR : cur / WHEEL_SPEED_FACTOR);
  };

  window.addEventListener("keydown", onKeyDown, true);
  window.addEventListener("keyup", onKeyUp, true);
  window.addEventListener("blur", onBlur);
  document.addEventListener("pointerlockchange", onPointerLockChange);
  document.addEventListener("mousemove", onMouseMove);
  inputEl?.addEventListener("wheel", onWheel, { passive: false, capture: true });

  return () => {
    cancelSwoop();
    if (rafId !== null) cancelAnimationFrame(rafId);
    unsubSessionStore();
    releasePresses();
    window.removeEventListener("keydown", onKeyDown, true);
    window.removeEventListener("keyup", onKeyUp, true);
    window.removeEventListener("blur", onBlur);
    document.removeEventListener("pointerlockchange", onPointerLockChange);
    document.removeEventListener("mousemove", onMouseMove);
    inputEl?.removeEventListener("wheel", onWheel, true);
    if (inputEl && document.pointerLockElement === inputEl) {
      document.exitPointerLock?.();
    }
    if (controls) controls.enabled = prevControlsEnabled;
    // Restore a sensible orbit pivot ahead of the camera so orbiting immediately after exiting
    // Walk mode doesn't spin around a 1 m-away point.
    const { forward } = walkBasis(orientation);
    const b = vp.modelBounds();
    const diag = b ? Math.hypot(b[3] - b[0], b[4] - b[1], b[5] - b[2]) : 10;
    const pivotDist = Math.max(2, Math.min(20, diag * 0.15));
    const fallbackTarget: Vec3 = [
      eye[0] + forward[0] * pivotDist,
      eye[1] + forward[1] * pivotDist,
      eye[2] + forward[2] * pivotDist,
    ];
    vp.setCameraPose(eye, fallbackTarget, 0);
  };
}

const WalkModeController: React.FC = () => {
  React.useEffect(() => {
    registerViewportOverlay(
      { id: WALK_HUD_ID, anchor: "bottom-center", order: 2, render: () => <WalkModeHud /> },
      "core:walk-mode",
    );

    let teardown: (() => void) | null = null;
    const sync = () => {
      teardown?.();
      teardown = null;
      if (!useWalkModeStore.getState().active) return;
      const vp = activeViewport();
      if (vp) teardown = bindWalkSession(vp);
    };

    const unsubStore = useWalkModeStore.subscribe((s, prev) => {
      if (s.active !== prev.active || (s.active && s.poseVersion !== prev.poseVersion)) sync();
    });
    const unsubVp = followActiveViewport(() => {
      if (useWalkModeStore.getState().active) sync();
      return () => {};
    });
    sync();

    return () => {
      teardown?.();
      unsubStore();
      unsubVp();
      unregisterViewportOverlay(WALK_HUD_ID);
    };
  }, []);
  return (
    <>
      <PegmanDragOverlay />
      <WalkReticleOverlay />
    </>
  );
};

export default WalkModeController;
