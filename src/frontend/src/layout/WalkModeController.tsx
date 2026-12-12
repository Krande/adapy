// Headless controller + bottom-center HUD for first-person Walk mode.
// Works on BOTH the Three.js viewport and the Native WebGPU viewport through `ViewportApi`:
//   - WASD / Arrow keys move horizontally; Q/C down, E/Space up; Shift sprint, Alt slow
//   - Click-and-drag on the 3D canvas looks around immediately (also supports Pointer Lock via
//     the HUD button or pressing L); wheel adjusts speed; Escape exits Pointer Lock or Walk mode.

import React from "react";
import { createPortal } from "react-dom";

import { useWalkModeStore } from "@/state/walkModeStore";
import { getViewerRuntime } from "@/state/viewerRuntime";
import { isTextEntry } from "@/utils/gizmo/transformKeys";
import {
  applyLookDelta,
  defaultWalkSpeedForBounds,
  LOOK_DISTANCE,
  poseToWalkOrientation,
  stepWalkPose,
  walkBasis,
  type Vec3,
  type WalkKeys,
  type WalkOrientation,
} from "@/utils/camera/walkController";
import { activeViewport, followActiveViewport, type ViewportApi } from "@/viewport/api/viewportApi";
import { registerViewportOverlay, unregisterViewportOverlay } from "./viewportOverlays";

const WALK_HUD_ID = "core:walk-mode-hud";
const WHEEL_SPEED_FACTOR = 1.18;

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

const WalkModeHud: React.FC = () => {
  const active = useWalkModeStore((s) => s.active);
  const speed = useWalkModeStore((s) => s.speed);
  const pointerLocked = useWalkModeStore((s) => s.pointerLocked);
  if (!active) return null;

  const lockPointer = () => {
    const els = activeViewport()?.elements?.();
    const el = els?.input ?? els?.view;
    el?.requestPointerLock?.();
  };

  return (
    <div
      className="pointer-events-auto flex items-center gap-3 rounded-sm border border-[var(--ada-panel-border)] bg-[var(--ada-panel-bg)] px-3 py-1.5 text-[11px] text-[var(--ada-panel-text)] shadow-lg backdrop-blur-sm select-none"
      data-walk-mode-hud=""
    >
      <span className="font-semibold">Walk</span>
      <span className="opacity-80">
        WASD move · Q/E up/down · {pointerLocked ? "Mouse look (Esc unlock)" : "Drag to look"} · Scroll {speed.toFixed(1)} m/s · Shift fast
      </span>
      {!pointerLocked && (
        <button
          type="button"
          className="rounded-sm border border-[var(--ada-panel-border)] px-1.5 py-0.5 text-[10px] hover:opacity-100 opacity-85"
          onClick={lockPointer}
          title="Lock mouse cursor for free look (Esc to unlock)"
        >
          Lock mouse
        </button>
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
  // Seed a sensible default speed on entry based on the model's size.
  const bounds = vp.modelBounds();
  if (bounds) store.setSpeed(defaultWalkSpeedForBounds(bounds));

  const droppedPose = store.consumePendingPose();
  let eye: Vec3 = droppedPose ? [...droppedPose.eye] : [...initialPose.eye];
  let orientation: WalkOrientation = droppedPose
    ? poseToWalkOrientation(droppedPose.eye, droppedPose.target, initialPose.up)
    : poseToWalkOrientation(initialPose.eye, initialPose.target, initialPose.up);
  const keys: WalkKeys = {};
  let rafId: number | null = null;
  let swoopRafId: number | null = null;
  let lastTime = 0;

  const cancelSwoop = () => {
    if (swoopRafId !== null) {
      cancelAnimationFrame(swoopRafId);
      swoopRafId = null;
    }
  };

  const applyPose = () => {
    cancelSwoop();
    const { forward } = walkBasis(orientation);
    const target: Vec3 = [
      eye[0] + forward[0] * LOOK_DISTANCE,
      eye[1] + forward[1] * LOOK_DISTANCE,
      eye[2] + forward[2] * LOOK_DISTANCE,
    ];
    vp.setCameraPose(eye, target, 0);
  };

  // When dropped via Pegman with an animation duration, swoop smoothly from the overview camera
  // into the standing pose; otherwise snap the look target to LOOK_DISTANCE ahead immediately.
  if (droppedPose && droppedPose.animateMs && droppedPose.animateMs > 0) {
    const startEye: Vec3 = [...initialPose.eye];
    const startTarget: Vec3 = [...initialPose.target];
    const endEye: Vec3 = [...droppedPose.eye];
    const endTarget: Vec3 = [...droppedPose.target];
    const duration = droppedPose.animateMs;
    const t0 = performance.now();
    const stepSwoop = (now: number) => {
      swoopRafId = null;
      if (!useWalkModeStore.getState().active) return;
      const rawT = Math.min(1, (now - t0) / duration);
      // Cubic ease-out for a crisp Street-View-like landing.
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
      }
    };
    swoopRafId = requestAnimationFrame(stepSwoop);
  } else {
    applyPose();
  }

  const anyMoveKey = () =>
    !!(keys.forward || keys.backward || keys.left || keys.right || keys.up || keys.down);

  const tick = (now: number) => {
    rafId = null;
    if (!useWalkModeStore.getState().active) return;
    const dt = lastTime > 0 ? (now - lastTime) / 1000 : 1 / 60;
    lastTime = now;
    const step = stepWalkPose(eye, orientation, keys, dt, useWalkModeStore.getState().speed);
    eye = step.eye;
    if (step.moved) vp.setCameraPose(step.eye, step.target, 0);
    if (anyMoveKey()) {
      rafId = requestAnimationFrame(tick);
    } else {
      lastTime = 0;
    }
  };

  const ensureLoop = () => {
    cancelSwoop();
    if (rafId === null && anyMoveKey()) {
      lastTime = performance.now();
      rafId = requestAnimationFrame(tick);
    }
  };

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
      case "KeyE":
      case "Space":
        keys.up = down;
        return true;
      case "KeyQ":
      case "KeyC":
        keys.down = down;
        return true;
      case "ShiftLeft":
      case "ShiftRight":
        keys.sprint = down;
        return false; // keep modifier flag updated without blocking other combos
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
  };

  const els = vp.elements?.();
  const inputEl = els?.input ?? els?.view ?? null;

  // Pause Three.js Orbit/CameraControls while Walk mode owns the camera (restored on exit).
  const controls = getViewerRuntime().controls.current;
  const prevControlsEnabled = controls ? controls.enabled : true;
  if (controls) controls.enabled = false;

  // Intercept pointer drags on the viewport: use `takePresses` on the native WebGPU viewport
  // (where it blocks the native camera), and capture-phase pointer events on the Three.js canvas.
  let releasePresses: () => void;
  if (vp.takePresses) {
    releasePresses = vp.takePresses((ev) => {
      if (ev.button !== 0 && ev.button !== 2) return null;
      let lastX = ev.clientX;
      let lastY = ev.clientY;
      return (me) => {
        const dx = me.clientX - lastX;
        const dy = me.clientY - lastY;
        lastX = me.clientX;
        lastY = me.clientY;
        orientation = applyLookDelta(orientation, dx, dy);
        applyPose();
      };
    });
  } else if (inputEl) {
    let dragId: number | null = null;
    let lastX = 0;
    let lastY = 0;
    const onPointerDown = (ev: PointerEvent) => {
      if (ev.button !== 0 && ev.button !== 2) return;
      dragId = ev.pointerId;
      lastX = ev.clientX;
      lastY = ev.clientY;
      inputEl.setPointerCapture?.(ev.pointerId);
      ev.stopPropagation();
    };
    const onPointerMove = (ev: PointerEvent) => {
      if (dragId === null || ev.pointerId !== dragId) return;
      const dx = ev.clientX - lastX;
      const dy = ev.clientY - lastY;
      lastX = ev.clientX;
      lastY = ev.clientY;
      orientation = applyLookDelta(orientation, dx, dy);
      applyPose();
    };
    const endDrag = (ev: PointerEvent) => {
      if (dragId !== ev.pointerId) return;
      dragId = null;
      inputEl.releasePointerCapture?.(ev.pointerId);
    };
    const onContextMenu = (ev: MouseEvent) => ev.preventDefault();
    inputEl.addEventListener("pointerdown", onPointerDown, true);
    window.addEventListener("pointermove", onPointerMove);
    window.addEventListener("pointerup", endDrag);
    window.addEventListener("pointercancel", endDrag);
    inputEl.addEventListener("contextmenu", onContextMenu);
    releasePresses = () => {
      inputEl.removeEventListener("pointerdown", onPointerDown, true);
      window.removeEventListener("pointermove", onPointerMove);
      window.removeEventListener("pointerup", endDrag);
      window.removeEventListener("pointercancel", endDrag);
      inputEl.removeEventListener("contextmenu", onContextMenu);
    };
  } else {
    releasePresses = () => {};
  }

  // Mouse-look while Pointer Lock is active.
  const onPointerLockChange = () => {
    const locked = !!inputEl && document.pointerLockElement === inputEl;
    useWalkModeStore.getState().setPointerLocked(locked);
  };
  const onMouseMove = (ev: MouseEvent) => {
    if (!inputEl || document.pointerLockElement !== inputEl) return;
    orientation = applyLookDelta(orientation, ev.movementX, ev.movementY);
    applyPose();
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
  return <PegmanDragOverlay />;
};

export default WalkModeController;
