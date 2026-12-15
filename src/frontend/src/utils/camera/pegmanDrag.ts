// Street-View-style "Pegman" drag-and-drop controller for First-Person Walk mode.
//
// Pointer down on the Walk toolbar button starts a gesture:
//   - Release within PEGMAN_DRAG_THRESHOLD_PX -> normal click (toggles Walk mode as before).
//   - Drag >= PEGMAN_DRAG_THRESHOLD_PX -> enters Pegman drag mode:
//       * Updates `useWalkModeStore.pegmanDrag` for the animated floating Pegman cursor.
//       * Throttled `viewport.surfaceAt(localX, localY)` raycasts the 3D scene on either viewport
//         (Three.js or Native WebGPU) and draws a 3D landing ring + 1.7 m eye-height stem on the
//         `core:pegman-drop` overlay layer.
//       * Dropping on a valid surface enters (or teleports) Walk mode at eye height above the hit
//         point with a short smooth swoop; dropping over empty space or pressing Escape cancels.
//
// Renderer-agnostic — never imports three.js.

import { requestRender } from "@/state/perfStore";
import { getViewerRuntime } from "@/state/viewerRuntime";
import { useWalkModeStore } from "@/state/walkModeStore";
import { activeViewport, type ViewportApi } from "@/viewport/api/viewportApi";
import {
  pegmanDropOverlayGeometry,
  pegmanDropPose,
  WALK_EYE_HEIGHT,
  type Vec3,
} from "./walkController";

export const PEGMAN_DRAG_THRESHOLD_PX = 6;
const PEGMAN_OVERLAY_LAYER = "core:pegman-drop";
const PICK_INTERVAL_MS = 35;
const DROP_SWOOP_MS = 280;

const RING_COLOR: readonly [number, number, number] = [0.16, 0.85, 0.45]; // bright emerald
const STEM_COLOR: readonly [number, number, number] = [1.0, 0.78, 0.18]; // warm Pegman amber

let suppressNextClick = false;
let activeCancel: (() => void) | null = null;

/** Called by CommandButton's onClick to ignore the synthetic click that follows a Pegman drag. */
export function consumeSuppressedWalkClick(): boolean {
  if (!suppressNextClick) return false;
  suppressNextClick = false;
  return true;
}

function viewportLocalCoords(
  vp: ViewportApi,
  clientX: number,
  clientY: number,
): { x: number; y: number } | null {
  const el =
    vp.elements?.()?.view ??
    vp.elements?.()?.input ??
    getViewerRuntime().renderer.current?.domElement ??
    null;
  if (!el) return null;
  const rect = el.getBoundingClientRect();
  if (
    clientX < rect.left ||
    clientX > rect.right ||
    clientY < rect.top ||
    clientY > rect.bottom
  ) {
    return null;
  }
  return { x: clientX - rect.left, y: clientY - rect.top };
}

function drawLandingMarker(vp: ViewportApi | null, hitWorld: Vec3 | null): void {
  if (!vp) return;
  const layer = vp.overlays(PEGMAN_OVERLAY_LAYER);
  layer.clear();
  if (!hitWorld) {
    requestRender();
    return;
  }
  const pose = vp.cameraPose();
  const up: Vec3 = pose ? [pose.up[0], pose.up[1], pose.up[2]] : [0, 0, 1];
  // Scale the landing ring gently with model size so it stays legible on huge topsides and small parts alike.
  const bounds = vp.modelBounds();
  const diag = bounds
    ? Math.hypot(bounds[3] - bounds[0], bounds[4] - bounds[1], bounds[5] - bounds[2])
    : 20;
  const radius = Math.min(1.4, Math.max(0.35, diag * 0.012));

  const { ringSegments, stemSegments, eyePoint } = pegmanDropOverlayGeometry(
    hitWorld,
    up,
    radius,
    WALK_EYE_HEIGHT,
  );
  layer.addLines({ segments: ringSegments, color: RING_COLOR, widthPx: 2.5, onTop: true, fitted: false });
  layer.addLines({ segments: stemSegments, color: STEM_COLOR, widthPx: 2.5, onTop: true, fitted: false });
  layer.addPoints({ positions: eyePoint, color: STEM_COLOR, sizePx: 10, onTop: true, fitted: false });
  requestRender();
}

/**
 * Attach to `onPointerDown` on the Walk Mode toolbar button.
 * Handles click-vs-drag disambiguation and the entire Pegman drag-and-drop lifecycle.
 */
export function beginPegmanPointerDown(
  downEv: { button: number; clientX: number; clientY: number; pointerId: number },
  disabled: boolean,
): void {
  if (disabled || downEv.button !== 0) return;

  // Clean up any stale gesture before starting a new one.
  activeCancel?.();
  suppressNextClick = false;

  const startX = downEv.clientX;
  const startY = downEv.clientY;
  const pointerId = downEv.pointerId;
  let dragging = false;
  let cancelled = false;
  let lastClientX = startX;
  let lastClientY = startY;
  let lastHit: Vec3 | null = null;
  let lastHitNormal: Vec3 | null = null;
  let lastOver = false;
  let markerVp: ViewportApi | null = null;

  // Single-in-flight throttled async surface pick (used only when synchronous `raycastScreen` is unavailable).
  let picking = false;
  let queued: { clientX: number; clientY: number } | null = null;
  let lastPickAt = 0;
  let pickTimer: ReturnType<typeof setTimeout> | null = null;

  const runPick = (clientX: number, clientY: number) => {
    if (cancelled || !dragging) return;
    const vp = activeViewport();
    const local = vp ? viewportLocalCoords(vp, clientX, clientY) : null;
    if (!vp || !local) {
      lastOver = false;
      lastHit = null;
      lastHitNormal = null;
      drawLandingMarker(markerVp, null);
      markerVp = null;
      useWalkModeStore.getState().setPegmanDrag({
        clientX: lastClientX,
        clientY: lastClientY,
        overViewport: false,
        hitWorld: null,
      });
      return;
    }

    lastOver = true;
    markerVp = vp;

    // Fast synchronous screen-space raycast (Three.js viewport): zero lag, respects section planes.
    if (vp.raycastScreen) {
      const hit = vp.raycastScreen(local.x, local.y);
      const w = hit ? ([hit.point[0], hit.point[1], hit.point[2]] as Vec3) : null;
      const n = hit ? ([hit.normal[0], hit.normal[1], hit.normal[2]] as Vec3) : null;
      lastHit = w;
      lastHitNormal = n;
      drawLandingMarker(vp, w);
      useWalkModeStore.getState().setPegmanDrag({
        clientX: lastClientX,
        clientY: lastClientY,
        overViewport: true,
        hitWorld: w,
      });
      return;
    }

    if (!vp.surfaceAt) {
      lastHit = null;
      lastHitNormal = null;
      useWalkModeStore.getState().setPegmanDrag({
        clientX: lastClientX,
        clientY: lastClientY,
        overViewport: true,
        hitWorld: null,
      });
      return;
    }

    if (picking) {
      queued = { clientX, clientY };
      return;
    }
    const elapsed = performance.now() - lastPickAt;
    if (elapsed < PICK_INTERVAL_MS) {
      queued = { clientX, clientY };
      if (pickTimer === null) {
        pickTimer = setTimeout(() => {
          pickTimer = null;
          const next = queued;
          queued = null;
          if (next) runPick(next.clientX, next.clientY);
        }, PICK_INTERVAL_MS - elapsed);
      }
      return;
    }

    picking = true;
    lastPickAt = performance.now();
    void vp
      .surfaceAt(local.x, local.y)
      .then((hit) => {
        picking = false;
        if (cancelled || !dragging) return;
        const w = hit ? ([hit.world[0], hit.world[1], hit.world[2]] as Vec3) : null;
        lastHit = w;
        lastHitNormal = null;
        drawLandingMarker(vp, w);
        useWalkModeStore.getState().setPegmanDrag({
          clientX: lastClientX,
          clientY: lastClientY,
          overViewport: lastOver,
          hitWorld: w,
        });
        if (queued) {
          const next = queued;
          queued = null;
          runPick(next.clientX, next.clientY);
        }
      })
      .catch(() => {
        picking = false;
      });
  };

  const cleanup = () => {
    if (pickTimer !== null) {
      clearTimeout(pickTimer);
      pickTimer = null;
    }
    queued = null;
    window.removeEventListener("pointermove", onPointerMove, true);
    window.removeEventListener("pointerup", onPointerUp, true);
    window.removeEventListener("pointercancel", onCancel, true);
    window.removeEventListener("keydown", onKeyDown, true);
    if (markerVp) {
      drawLandingMarker(markerVp, null);
      markerVp = null;
    }
    if (dragging) {
      document.body.style.userSelect = "";
      useWalkModeStore.getState().setPegmanDrag(null);
    }
    if (activeCancel === cancel) activeCancel = null;
  };

  const cancel = () => {
    cancelled = true;
    cleanup();
  };
  activeCancel = cancel;

  const commitDrop = (vp: ViewportApi, hitWorld: Vec3, hitNormal: Vec3 | null = null) => {
    const pose = vp.cameraPose();
    if (!pose) return;
    const { eye, target } = pegmanDropPose(
      hitWorld,
      pose.eye,
      pose.target,
      pose.up,
      vp.modelBounds(),
      WALK_EYE_HEIGHT,
      hitNormal,
    );
    useWalkModeStore.getState().enterAt(eye, target, {
      animateMs: DROP_SWOOP_MS,
      navigationMode: "walk",
    });
    // Lock cursor inside the drop user-gesture so FPS mouse-look locks immediately on landing.
    const lockTarget = vp.elements?.()?.input;
    if (lockTarget && typeof lockTarget.requestPointerLock === "function") {
      try {
        const res = lockTarget.requestPointerLock() as unknown as Promise<void> | undefined;
        if (res && typeof res.catch === "function") void res.catch(() => {});
      } catch {
        // Ignore if Pointer Lock is blocked in this host; free-hover fallback stays active.
      }
    }
    requestRender();
  };

  const onPointerMove = (ev: PointerEvent) => {
    if (ev.pointerId !== pointerId || cancelled) return;
    lastClientX = ev.clientX;
    lastClientY = ev.clientY;
    if (!dragging) {
      if (Math.hypot(ev.clientX - startX, ev.clientY - startY) < PEGMAN_DRAG_THRESHOLD_PX) return;
      dragging = true;
      suppressNextClick = true;
      document.body.style.userSelect = "none";
    }
    ev.preventDefault();
    useWalkModeStore.getState().setPegmanDrag({
      clientX: ev.clientX,
      clientY: ev.clientY,
      overViewport: lastOver,
      hitWorld: lastHit,
    });
    runPick(ev.clientX, ev.clientY);
  };

  const onPointerUp = (ev: PointerEvent) => {
    if (ev.pointerId !== pointerId || cancelled) return;
    if (!dragging) {
      // Plain click — let the button's onClick toggle Walk mode normally.
      cleanup();
      return;
    }
    ev.preventDefault();
    const dropX = ev.clientX;
    const dropY = ev.clientY;
    const vp = activeViewport();
    const local = vp ? viewportLocalCoords(vp, dropX, dropY) : null;
    const cachedHit = lastHit;
    const cachedNormal = lastHitNormal;
    // Clear drag visuals immediately on release.
    cleanup();

    if (!vp || !local) return;
    // Do a fresh exact pick at the drop coordinates when available so rapid drops land accurately.
    if (vp.raycastScreen) {
      const hit = vp.raycastScreen(local.x, local.y);
      if (hit) {
        commitDrop(
          vp,
          [hit.point[0], hit.point[1], hit.point[2]],
          [hit.normal[0], hit.normal[1], hit.normal[2]],
        );
      } else if (cachedHit) {
        commitDrop(vp, cachedHit, cachedNormal);
      }
    } else if (vp.surfaceAt) {
      void vp
        .surfaceAt(local.x, local.y)
        .then((hit) => {
          const w = hit ? ([hit.world[0], hit.world[1], hit.world[2]] as Vec3) : cachedHit;
          if (w) commitDrop(vp, w, null);
        })
        .catch(() => {
          if (cachedHit) commitDrop(vp, cachedHit, cachedNormal);
        });
    } else if (cachedHit) {
      commitDrop(vp, cachedHit, cachedNormal);
    }
  };

  const onCancel = (ev: PointerEvent) => {
    if (ev.pointerId !== pointerId) return;
    cancel();
  };

  const onKeyDown = (ev: KeyboardEvent) => {
    if (ev.key === "Escape" && dragging) {
      ev.preventDefault();
      ev.stopPropagation();
      cancel();
    }
  };

  window.addEventListener("pointermove", onPointerMove, true);
  window.addEventListener("pointerup", onPointerUp, true);
  window.addEventListener("pointercancel", onCancel, true);
  window.addEventListener("keydown", onKeyDown, true);
}
