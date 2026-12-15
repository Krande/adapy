// Headless controller + engineer toolbelt HUD for Unreal-Engine-style First-Person Walk/Fly mode.
// Works on BOTH the Three.js viewport and the Native WebGPU viewport through `ViewportApi`:
//   - Walk mode (default): stand on plates/decks, step over stiffeners (<= 0.55 m), collide and
//     slide along walls & girders (0.58 m / 1.05 m / 1.65 m probes), crouch under low overhead
//     beams (C / Ctrl), jump with Space, fall with gravity off edges, R to respawn, F for Fly.
//   - Mouse-follows-view: uses Pointer Lock when granted AND seamless free-hover mouse look
//     (plus gentle edge-turn) over the 3D canvas even when Pointer Lock is blocked (e.g. WebView2).
//   - Engineer Toolbelt:
//       [1] Walk (Hands)  [2] Member Inspector  [3] Laser Measure  [4] Welding Torch  [H] Headlamp

import React from "react";
import { createPortal } from "react-dom";

import { requestRender } from "@/state/perfStore";
import { getViewerRuntime } from "@/state/viewerRuntime";
import { useWalkModeStore, type WalkTool } from "@/state/walkModeStore";
import { isTextEntry } from "@/utils/gizmo/transformKeys";
import {
  applyLookDelta,
  createCharacterState,
  defaultWalkSpeedForBounds,
  isFellBelowBounds,
  LOOK_DISTANCE,
  measureHeadroom,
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
import {
  createThreeWalkToolsFx,
  GRIND_REACH_METERS,
  resolveWalkTargetInfo,
  WELD_REACH_METERS,
} from "@/viewport/api/threeWalkTools";
import {
  activeViewport,
  followActiveViewport,
  type ViewportApi,
  type WorldRayHit,
} from "@/viewport/api/viewportApi";
import { viewportInputElement } from "@/viewport/input";
import { registerViewportOverlay, unregisterViewportOverlay } from "./viewportOverlays";
import { setWalkMinimapPose, WalkMinimap } from "./WalkMinimap";

const WALK_HUD_ID = "core:walk-mode-hud";
const WALK_MEASURE_OVERLAY = "core:walk-measure";
const WHEEL_SPEED_FACTOR = 1.18;
const CLICK_DRAG_EPSILON_PX = 4;
const JUMP_BUFFER_SECONDS = 0.12;
const SPAWN_SWOOP_MS = 260;
/** Responsive FPS mouse sensitivity multiplier relative to vertical FOV (180° in ~40% viewport sweep). */
const MOUSE_LOOK_GAIN = 2.6;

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

function resolveInputElement(vp: ViewportApi | null): HTMLElement | null {
  const els = vp?.elements?.();
  if (els?.input) return els.input;
  const renderer = getViewerRuntime().renderer.current;
  if (renderer) return viewportInputElement(renderer);
  return els?.view ?? null;
}

function resolveViewportContainer(vp: ViewportApi | null): HTMLElement | null {
  const input = resolveInputElement(vp);
  return input?.parentElement ?? null;
}

function blurFocusedButton(): void {
  if (typeof document === "undefined") return;
  const active = document.activeElement as HTMLElement | null;
  if (active && active.tagName === "BUTTON") active.blur();
}

function focusViewportInput(vp: ViewportApi | null): void {
  blurFocusedButton();
  const input = resolveInputElement(vp);
  if (!input) return;
  if (input.tabIndex < 0) {
    // Keep non-tabbable (`-1`) but programmatically focusable so Space never triggers toolbar buttons.
    input.tabIndex = -1;
  }
  input.style.outline = "none";
  try {
    input.focus({ preventScroll: true });
  } catch {
    // ignore
  }
}

function requestPointerLockSafe(el: HTMLElement | null): void {
  if (!el || typeof el.requestPointerLock !== "function") return;
  try {
    const maybePromise = el.requestPointerLock() as unknown as Promise<void> | undefined;
    if (maybePromise && typeof maybePromise.catch === "function") {
      void maybePromise.catch(() => {});
    }
  } catch {
    // Pointer lock can be rejected in WebView2/iframes; free-hover mouse look remains active.
  }
}

function formatMass(kg: number): string {
  return kg >= 1000 ? `${(kg / 1000).toFixed(2)} t` : `${kg.toFixed(1)} kg`;
}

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
            <circle cx="17" cy="7.5" r="5" fill="#FBBF24" stroke="#78350F" strokeWidth="1.6" />
            <path
              d="M11 15.5C11 13.8 12.4 13 17 13C21.6 13 23 13.8 23 15.5V24.5C23 25.8 22 26.8 20.6 26.8H13.4C12 26.8 11 25.8 11 24.5V15.5Z"
              fill="#F59E0B"
              stroke="#78350F"
              strokeWidth="1.6"
            />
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

/**
 * Center FPS crosshair + optional Auto-Darkening Welding Helmet overlay.
 * Portaled directly into the 3D viewport's own container (`absolute inset-0`) so the reticle
 * always aligns pixel-for-pixel with the 3D camera center regardless of docked side panels.
 */
const WalkViewportOverlays: React.FC = () => {
  const active = useWalkModeStore((s) => s.active);
  const activeTool = useWalkModeStore((s) => s.activeTool);
  const hudTarget = useWalkModeStore((s) => s.hudTarget);
  const weldingMaskOn = useWalkModeStore((s) => s.weldingMaskOn);
  const arcActive = useWalkModeStore((s) => s.arcActive);
  const [mountEl, setMountEl] = React.useState<HTMLElement | null>(null);

  React.useEffect(() => {
    if (!active) {
      setMountEl(null);
      return;
    }
    const updateMount = () => setMountEl(resolveViewportContainer(activeViewport()));
    updateMount();
    return followActiveViewport(() => {
      updateMount();
      return () => {};
    });
  }, [active]);

  if (!active || !mountEl) return null;

  const inWeldReach =
    activeTool === "weld" && hudTarget !== null && hudTarget.distance <= WELD_REACH_METERS;
  const inGrindReach =
    activeTool === "grind" && hudTarget !== null && hudTarget.distance <= GRIND_REACH_METERS;

  const visorShadeBg = arcActive
    ? "rgba(4, 30, 18, 0.62)"
    : activeTool === "grind"
      ? "rgba(24, 42, 48, 0.14)"
      : "rgba(12, 54, 34, 0.19)";

  return createPortal(
    <>
      {/* Optional Auto-Darkening Offshore Welding Helmet Visor (toggle with V) */}
      {weldingMaskOn && (
        <div
          className="pointer-events-none absolute inset-0 z-[45] overflow-hidden select-none"
          data-walk-welding-mask=""
          data-arc-active={arcActive ? "true" : "false"}
        >
          {/* Matte helmet shell framing the auto-darkening visor window */}
          <svg
            className="absolute inset-0 h-full w-full"
            viewBox="0 0 1000 600"
            preserveAspectRatio="none"
            aria-hidden="true"
          >
            <defs>
              <mask id="ada-weld-visor-cutout">
                <rect x="0" y="0" width="1000" height="600" fill="white" />
                <rect x="115" y="75" width="770" height="420" rx="52" ry="52" fill="black" />
              </mask>
              <linearGradient id="ada-helmet-shell" x1="0" y1="0" x2="0" y2="1">
                <stop offset="0%" stopColor="#14171c" stopOpacity="0.96" />
                <stop offset="50%" stopColor="#0c0e12" stopOpacity="0.98" />
                <stop offset="100%" stopColor="#07080a" stopOpacity="0.99" />
              </linearGradient>
            </defs>
            <rect
              x="0"
              y="0"
              width="1000"
              height="600"
              fill="url(#ada-helmet-shell)"
              mask="url(#ada-weld-visor-cutout)"
            />
            {/* Metallic inner visor bezel + sensor pods */}
            <rect
              x="115"
              y="75"
              width="770"
              height="420"
              rx="52"
              ry="52"
              fill="none"
              stroke="#334155"
              strokeWidth="6"
            />
            <rect
              x="120"
              y="80"
              width="760"
              height="410"
              rx="48"
              ry="48"
              fill="none"
              stroke="#0f172a"
              strokeWidth="3"
            />
            {/* Optical arc sensor windows on top bezel */}
            <circle cx="380" cy="54" r="7" fill="#1e293b" stroke="#475569" strokeWidth="1.5" />
            <circle cx="500" cy="50" r="8" fill="#1e293b" stroke="#475569" strokeWidth="1.5" />
            <circle cx="620" cy="54" r="7" fill="#1e293b" stroke="#475569" strokeWidth="1.5" />
          </svg>

          {/* Auto-darkening LCD optical filter tint:
              Idle: Shade 3 light optical green so you can line up the torch.
              Arc struck: Shade 11-12 deep dark surround (~91% dark) with a crisp optical window
              right around the bright weld puddle so fine bead/joint details pop clearly! */}
          <div
            style={{
              left: "11.5%",
              right: "11.5%",
              top: "12.5%",
              bottom: "17.5%",
              borderRadius: "28px",
              background: arcActive
                ? "radial-gradient(circle at center, rgba(12, 46, 26, 0.14) 0%, rgba(4, 24, 13, 0.42) 13%, rgba(1, 14, 7, 0.86) 28%, rgba(1, 9, 4, 0.93) 55%, rgba(0, 5, 2, 0.96) 100%)"
                : `linear-gradient(155deg, rgba(180,255,220,0.06) 0%, ${visorShadeBg} 38%, rgba(8,36,22,0.28) 100%)`,
              transition: arcActive ? "background 40ms ease-out" : "background 280ms ease-in",
              boxShadow: arcActive
                ? "inset 0 0 90px rgba(0,0,0,0.92)"
                : "inset 0 0 42px rgba(0,0,0,0.55)",
            }}
            className="absolute border border-emerald-400/15"
          >
            {/* Subtle digital auto-darkening visor readout */}
            <div className="absolute right-4 bottom-3 flex items-center gap-2 rounded-sm bg-black/70 px-2 py-0.5 font-mono text-[10px] tracking-wider text-emerald-300/95 border border-emerald-500/35">
              <span
                className={
                  "inline-block h-1.5 w-1.5 rounded-full " +
                  (arcActive ? "bg-amber-400 shadow-[0_0_6px_#fbbf24]" : "bg-emerald-400")
                }
              />
              <span>
                {arcActive
                  ? "SHADE 12 · ARC DETAIL"
                  : activeTool === "grind"
                    ? "SHADE 3 · GRIND"
                    : "SHADE 3 · READY"}
              </span>
            </div>
          </div>
        </div>
      )}

      {/* Lower-left 2D Street-View Plan & Elevation Minimap */}
      <WalkMinimap />

      {/* Exact 3D-viewport-centered crosshair reticle */}
      <div
        className="pointer-events-none absolute inset-0 z-[46] flex items-center justify-center select-none"
        data-walk-reticle=""
      >
        {activeTool === "none" && (
          <div className="h-1.5 w-1.5 rounded-full bg-white/90 ring-1 ring-black/60 shadow-sm" />
        )}
        {activeTool === "inspect" && (
          <div className="relative h-5 w-5 flex items-center justify-center">
            <div className="h-1.5 w-1.5 rounded-full bg-sky-300 ring-1 ring-black/70" />
            <div className="absolute inset-0 rounded-full border border-sky-300/75" />
          </div>
        )}
        {activeTool === "measure" && (
          <div className="relative h-5 w-5 flex items-center justify-center">
            <div className="h-2 w-2 rounded-full bg-rose-500 ring-1 ring-white/80 shadow-[0_0_6px_rgba(244,63,94,0.9)]" />
          </div>
        )}
        {activeTool === "weld" && (
          <div className="relative h-6 w-6 flex items-center justify-center">
            <div
              className={
                "h-1.5 w-1.5 rounded-full ring-1 ring-black/70 " +
                (inWeldReach
                  ? "bg-amber-300 shadow-[0_0_8px_rgba(251,191,36,0.95)]"
                  : "bg-slate-300/70")
              }
            />
            <div
              className={
                "absolute inset-0 rounded-full border " +
                (inWeldReach ? "border-amber-400/90" : "border-slate-400/50 border-dashed")
              }
            />
          </div>
        )}
        {activeTool === "grind" && (
          <div className="relative h-7 w-7 flex items-center justify-center">
            <div
              className={
                "h-1.5 w-1.5 rounded-full ring-1 ring-black/70 " +
                (inGrindReach
                  ? "bg-orange-400 shadow-[0_0_8px_rgba(251,146,60,0.95)]"
                  : "bg-slate-300/70")
              }
            />
            <div
              className={
                "absolute inset-0 rounded-full border-2 " +
                (inGrindReach ? "border-orange-400/90" : "border-teal-300/45 border-dashed")
              }
            />
          </div>
        )}
      </div>
    </>,
    mountEl,
  );
};

const TOOL_BUTTONS: readonly { id: WalkTool; keyHint: string; label: string; title: string }[] = [
  { id: "none", keyHint: "1", label: "Walk", title: "Free walk (1)" },
  { id: "inspect", keyHint: "2", label: "Inspect", title: "Inspect member name, section, material & mass (2)" },
  { id: "measure", keyHint: "3", label: "Measure", title: "2-point laser tape measure & clearance (3)" },
  { id: "weld", keyHint: "4", label: "Weld", title: "Welding torch — hold LMB on steel within 3.5 m (4)" },
  { id: "grind", keyHint: "5", label: "Grind", title: "Angle grinder — hold LMB on walls/beams to cut walk-through openings (5)" },
];

const WalkModeHud: React.FC = () => {
  const active = useWalkModeStore((s) => s.active);
  const navigationMode = useWalkModeStore((s) => s.navigationMode);
  const activeTool = useWalkModeStore((s) => s.activeTool);
  const headlampOn = useWalkModeStore((s) => s.headlampOn);
  const weldingMaskOn = useWalkModeStore((s) => s.weldingMaskOn);
  const pointerLocked = useWalkModeStore((s) => s.pointerLocked);
  const freeLook = useWalkModeStore((s) => s.freeLook);
  const crouching = useWalkModeStore((s) => s.crouching);
  const crouchToggled = useWalkModeStore((s) => s.crouchToggled);
  const sprintToggled = useWalkModeStore((s) => s.sprintToggled);
  const running = useWalkModeStore((s) => s.running);
  const headroom = useWalkModeStore((s) => s.headroom);
  const fellOff = useWalkModeStore((s) => s.fellOff);
  const speed = useWalkModeStore((s) => s.speed);
  const hudTarget = useWalkModeStore((s) => s.hudTarget);
  const measure = useWalkModeStore((s) => s.measure);
  const weldBeadCount = useWalkModeStore((s) => s.weldBeadCount);
  const cutHoleCount = useWalkModeStore((s) => s.cutHoleCount);

  if (!active) return null;

  const isWalk = navigationMode === "walk";
  const lowHeadroom = isWalk && headroom !== null && headroom < 2.05;

  return (
    <div className="pointer-events-none flex flex-col items-center gap-1.5 select-none" data-walk-mode-hud="">
      {/* Context readout card above toolbelt (headroom warning / inspector / laser measure / weld status) */}
      {(lowHeadroom || activeTool !== "none" || fellOff) && (
        <div className="pointer-events-auto flex flex-wrap items-center justify-center gap-2.5 rounded-sm border border-[var(--ada-panel-border)] bg-[var(--ada-panel-bg)]/95 px-2.5 py-1 text-[11px] text-[var(--ada-panel-text)] shadow-md backdrop-blur-sm">
          {fellOff && isWalk && (
            <span className="flex items-center gap-2 text-amber-300 font-medium">
              <span>Fell off structure</span>
              <button
                type="button"
                className="rounded-sm border border-amber-400/60 bg-amber-500/20 px-1.5 py-0.5 text-[10px] text-amber-200 hover:bg-amber-500/30"
                onClick={() => useWalkModeStore.getState().requestRespawn()}
              >
                Respawn (R)
              </button>
            </span>
          )}

          {lowHeadroom && headroom !== null && (
            <span className="text-amber-300 font-medium">
              Low headroom {headroom.toFixed(2)} m {crouching ? "(crouching)" : "(press C to crouch)"}
            </span>
          )}

          {activeTool === "inspect" && (
            <span className="flex items-center gap-2">
              {hudTarget ? (
                <>
                  <span className="font-semibold text-sky-300">
                    {hudTarget.name ?? "Surface"}
                  </span>
                  {hudTarget.section && <span className="opacity-90">{hudTarget.section}</span>}
                  {hudTarget.thickness && <span className="opacity-85">t={hudTarget.thickness}</span>}
                  {hudTarget.material && <span className="opacity-80">{hudTarget.material}</span>}
                  {hudTarget.massKg !== null && (
                    <span className="opacity-85">{formatMass(hudTarget.massKg)}</span>
                  )}
                  <span className="opacity-70">{hudTarget.distance.toFixed(2)} m</span>
                  {headroom !== null && !lowHeadroom && (
                    <span className="opacity-70">· Headroom {headroom.toFixed(2)} m</span>
                  )}
                  <span className="opacity-60">· Click to select</span>
                </>
              ) : (
                <span className="opacity-70">Aim at a beam, stiffener, girder or plate to inspect</span>
              )}
            </span>
          )}

          {activeTool === "measure" && (
            <span className="flex items-center gap-2">
              {measure.distance !== null ? (
                <>
                  <span className="font-semibold text-rose-300">
                    Dist {measure.distance.toFixed(3)} m
                  </span>
                  {measure.horizontal !== null && (
                    <span className="opacity-85">Horiz {measure.horizontal.toFixed(3)} m</span>
                  )}
                  {measure.vertical !== null && (
                    <span className="opacity-85">ΔZ {measure.vertical.toFixed(3)} m</span>
                  )}
                  <button
                    type="button"
                    className="rounded-sm border border-[var(--ada-panel-border)] px-1.5 py-0.5 text-[10px] hover:opacity-100 opacity-85"
                    onClick={() => useWalkModeStore.getState().clearMeasure()}
                  >
                    Clear (X)
                  </button>
                </>
              ) : measure.pointA ? (
                <span className="text-rose-300">
                  Point A set — click Point B
                  {hudTarget ? ` (${hudTarget.distance.toFixed(2)} m away)` : ""}
                </span>
              ) : (
                <span className="opacity-80">
                  Laser Measure — click Point A
                  {hudTarget ? ` · Target ${hudTarget.distance.toFixed(2)} m` : ""}
                  {headroom !== null ? ` · Headroom ${headroom.toFixed(2)} m` : ""}
                </span>
              )}
            </span>
          )}

          {activeTool === "weld" && (
            <span className="flex items-center gap-2">
              <span className="font-semibold text-amber-300">Welding Torch</span>
              {hudTarget && hudTarget.distance <= WELD_REACH_METERS ? (
                <span className="text-emerald-300">
                  Hold LMB to weld ({hudTarget.distance.toFixed(2)} m
                  {hudTarget.name ? ` · ${hudTarget.name}` : ""})
                </span>
              ) : (
                <span className="opacity-75">
                  Move closer to steel (≤ {WELD_REACH_METERS.toFixed(1)} m reach)
                </span>
              )}
              {weldBeadCount > 0 && (
                <button
                  type="button"
                  className="rounded-sm border border-[var(--ada-panel-border)] px-1.5 py-0.5 text-[10px] hover:opacity-100 opacity-85"
                  onClick={() => {
                    focusViewportInput(activeViewport());
                    useWalkModeStore.getState().requestClearWelds();
                  }}
                >
                  Clear welds (X)
                </button>
              )}
            </span>
          )}

          {activeTool === "grind" && (
            <span className="flex items-center gap-2">
              <span className="font-semibold text-orange-300">Angle Grinder</span>
              {hudTarget && hudTarget.distance <= GRIND_REACH_METERS ? (
                <span className="text-emerald-300">
                  Hold LMB to cut opening / beam ({hudTarget.distance.toFixed(2)} m
                  {hudTarget.name ? ` · ${hudTarget.name}` : ""})
                </span>
              ) : (
                <span className="opacity-75">
                  Move closer to wall or beam (≤ {GRIND_REACH_METERS.toFixed(1)} m reach)
                </span>
              )}
              {cutHoleCount > 0 && (
                <button
                  type="button"
                  className="rounded-sm border border-[var(--ada-panel-border)] px-1.5 py-0.5 text-[10px] hover:opacity-100 opacity-85"
                  onClick={() => {
                    focusViewportInput(activeViewport());
                    useWalkModeStore.getState().requestClearCuts();
                  }}
                >
                  Restore cuts ({cutHoleCount}) (X)
                </button>
              )}
            </span>
          )}
        </div>
      )}

      {/* Main bottom engineer toolbelt + navigation bar */}
      <div className="pointer-events-auto flex flex-wrap items-center gap-2 rounded-sm border border-[var(--ada-panel-border)] bg-[var(--ada-panel-bg)] px-2.5 py-1.5 text-[11px] text-[var(--ada-panel-text)] shadow-lg backdrop-blur-sm">
        {/* Walk / Fly toggle */}
        <div className="flex items-center rounded-sm border border-[var(--ada-panel-border)] overflow-hidden text-[10px] font-semibold">
          <button
            type="button"
            className={
              "px-1.5 py-0.5 transition-colors " +
              (isWalk ? "bg-sky-500/25 text-[var(--ada-panel-text)]" : "opacity-60 hover:opacity-90")
            }
            onClick={() => {
              focusViewportInput(activeViewport());
              useWalkModeStore.getState().setNavigationMode("walk");
            }}
            title="Walk with gravity, collision & jumping (F to toggle)"
          >
            Walk
          </button>
          <button
            type="button"
            className={
              "px-1.5 py-0.5 transition-colors " +
              (!isWalk ? "bg-sky-500/25 text-[var(--ada-panel-text)]" : "opacity-60 hover:opacity-90")
            }
            onClick={() => {
              focusViewportInput(activeViewport());
              useWalkModeStore.getState().setNavigationMode("fly");
            }}
            title="Free 3D fly mode (F to toggle; Space drops back to Walk)"
          >
            Fly
          </button>
        </div>

        {/* Toolbelt: 1-5 */}
        <div className="flex items-center gap-0.5 rounded-sm border border-[var(--ada-panel-border)] p-0.5 text-[10px]">
          {TOOL_BUTTONS.map((t) => {
            const selected = activeTool === t.id;
            return (
              <button
                key={t.id}
                type="button"
                className={
                  "rounded-sm px-1.5 py-0.5 transition-colors " +
                  (selected
                    ? t.id === "weld"
                      ? "bg-amber-500/30 text-amber-200 font-semibold"
                      : t.id === "grind"
                        ? "bg-orange-500/30 text-orange-200 font-semibold"
                        : t.id === "measure"
                          ? "bg-rose-500/30 text-rose-200 font-semibold"
                          : "bg-sky-500/30 text-[var(--ada-panel-text)] font-semibold"
                    : "opacity-75 hover:opacity-100")
                }
                onClick={() => {
                  focusViewportInput(activeViewport());
                  useWalkModeStore.getState().setActiveTool(t.id);
                }}
                title={t.title}
              >
                <span className="opacity-60 mr-0.5">{t.keyHint}</span>
                {t.label}
              </button>
            );
          })}
        </div>

        {/* Welding Helmet Mask */}
        <button
          type="button"
          className={
            "rounded-sm border px-1.5 py-0.5 text-[10px] transition-colors " +
            (weldingMaskOn
              ? "border-emerald-400/70 bg-emerald-500/25 text-emerald-200 font-semibold"
              : "border-[var(--ada-panel-border)] opacity-75 hover:opacity-100")
          }
          onClick={() => {
            focusViewportInput(activeViewport());
            useWalkModeStore.getState().toggleWeldingMask();
          }}
          title="Put on / lift auto-darkening welding helmet (V)"
        >
          Mask (V)
        </button>

        {/* Hard-hat headlamp */}
        <button
          type="button"
          className={
            "rounded-sm border px-1.5 py-0.5 text-[10px] transition-colors " +
            (headlampOn
              ? "border-amber-400/70 bg-amber-500/25 text-amber-200 font-semibold"
              : "border-[var(--ada-panel-border)] opacity-75 hover:opacity-100")
          }
          onClick={() => {
            focusViewportInput(activeViewport());
            useWalkModeStore.getState().toggleHeadlamp();
          }}
          title="Toggle hard-hat headlamp spotlight (H)"
        >
          Lamp (H)
        </button>

        {/* Clickable Run / Crouch posture pills (work both by keyboard AND single click!) */}
        <button
          type="button"
          className={
            "rounded-sm border px-1.5 py-0.5 text-[10px] transition-colors " +
            (running || sprintToggled
              ? "border-emerald-400/70 bg-emerald-500/25 text-emerald-200 font-semibold"
              : "border-[var(--ada-panel-border)] opacity-75 hover:opacity-100")
          }
          onClick={() => {
            focusViewportInput(activeViewport());
            useWalkModeStore.getState().toggleSprint();
          }}
          title="Run 3x faster — hold Shift, press CapsLock, or click to toggle Run"
        >
          {running || sprintToggled ? "Run ON" : "Run (Shift)"}
        </button>

        {isWalk && (
          <button
            type="button"
            className={
              "rounded-sm border px-1.5 py-0.5 text-[10px] transition-colors " +
              (crouching || crouchToggled
                ? "border-sky-400/70 bg-sky-500/25 text-sky-200 font-semibold"
                : "border-[var(--ada-panel-border)] opacity-75 hover:opacity-100")
            }
            onClick={() => {
              focusViewportInput(activeViewport());
              useWalkModeStore.getState().toggleCrouch();
            }}
            title="Toggle crouch to duck under low beams/girders (C)"
          >
            {crouching || crouchToggled ? "Crouch ON" : "Crouch (C)"}
          </button>
        )}

        {/* Clickable Mouse-look / Drag-look toggle + Pointer Lock status */}
        <button
          type="button"
          className={
            "rounded-sm border px-1.5 py-0.5 text-[10px] transition-colors " +
            (pointerLocked
              ? "border-emerald-400/70 bg-emerald-500/20 text-emerald-200 font-medium"
              : freeLook
                ? "border-sky-400/60 bg-sky-500/20 text-sky-200 font-medium"
                : "border-amber-400/60 bg-amber-500/20 text-amber-200 font-medium")
          }
          onClick={() => {
            const vp = activeViewport();
            focusViewportInput(vp);
            if (!freeLook) {
              useWalkModeStore.getState().setFreeLook(true);
            }
            requestPointerLockSafe(resolveInputElement(vp));
          }}
          title="Click 3D view to lock cursor to center dot (Esc unlocks) · Press M to toggle Drag look"
        >
          {pointerLocked ? "Locked (Esc free)" : freeLook ? "Click view to lock" : "Drag look (M)"}
        </button>

        <span className="opacity-75 text-[10px]">
          WASD · {isWalk ? "Space jump" : "E/Q up/down · Space walk"} · Scroll tool · +/- {speed.toFixed(1)} m/s
        </span>

        <button
          type="button"
          className="rounded-sm border border-[var(--ada-panel-border)] px-1.5 py-0.5 text-[10px] font-medium hover:opacity-100 opacity-90"
          onClick={() => useWalkModeStore.getState().exit()}
          title="Exit Walk mode (Esc)"
        >
          Exit
        </button>
      </div>
    </div>
  );
};

function drawLaserMeasureOverlay(
  vp: ViewportApi,
  pointA: Vec3 | null,
  pointB: Vec3 | null,
  previewPoint: Vec3 | null,
  up: Vec3,
): void {
  const layer = vp.overlays(WALK_MEASURE_OVERLAY);
  layer.clear();

  const pts: number[] = [];
  if (pointA) pts.push(pointA[0], pointA[1], pointA[2]);
  if (pointB) pts.push(pointB[0], pointB[1], pointB[2]);
  else if (previewPoint) pts.push(previewPoint[0], previewPoint[1], previewPoint[2]);

  if (pts.length > 0) {
    layer.addPoints({
      positions: new Float32Array(pts),
      color: [0.98, 0.25, 0.38],
      sizePx: 9,
      onTop: true,
      fitted: false,
    });
  }

  const endPt = pointB ?? previewPoint;
  if (pointA && endPt) {
    // Direct 3D laser line
    layer.addLines({
      segments: new Float32Array([
        pointA[0], pointA[1], pointA[2],
        endPt[0], endPt[1], endPt[2],
      ]),
      color: pointB ? [0.98, 0.25, 0.38] : [0.98, 0.55, 0.62],
      widthPx: 2.5,
      onTop: true,
      fitted: false,
    });

    // Vertical ΔZ / horizontal helper triangle
    const dx = endPt[0] - pointA[0];
    const dy = endPt[1] - pointA[1];
    const dz = endPt[2] - pointA[2];
    const alongUp = dx * up[0] + dy * up[1] + dz * up[2];
    if (Math.abs(alongUp) > 0.02) {
      const corner: Vec3 = [
        endPt[0] - up[0] * alongUp,
        endPt[1] - up[1] * alongUp,
        endPt[2] - up[2] * alongUp,
      ];
      layer.addLines({
        segments: new Float32Array([
          pointA[0], pointA[1], pointA[2],
          corner[0], corner[1], corner[2],
          corner[0], corner[1], corner[2],
          endPt[0], endPt[1], endPt[2],
        ]),
        color: [0.35, 0.85, 1.0],
        widthPx: 1.5,
        onTop: true,
        fitted: false,
      });
    }
  }
  requestRender();
}

function bindWalkSession(vp: ViewportApi): () => void {
  const initialPose = vp.cameraPose();
  if (!initialPose) return () => {};
  // Focus the viewport input surface and request Pointer Lock immediately if we're inside a
  // user gesture (Walk button click or Pegman drop) so the cursor locks to the center dot.
  focusViewportInput(vp);
  requestPointerLockSafe(resolveInputElement(vp));

  const store = useWalkModeStore.getState();
  const bounds = vp.modelBounds();
  store.setSpeed(defaultWalkSpeedForBounds(bounds));

  const raycast: WalkRaycastFn | null = vp.raycastWorld
    ? (o, d, m) => vp.raycastWorld!(o, d, m)
    : null;
  const toolsFx = createThreeWalkToolsFx();

  const droppedPose = store.consumePendingPose();
  let startPose: { eye: Vec3; target: Vec3; animateMs?: number } | null = droppedPose
    ? { eye: [...droppedPose.eye], target: [...droppedPose.target], animateMs: droppedPose.animateMs }
    : null;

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

  // Live tool / mouse states
  let lmbDown = false;
  let shiftHeld = false;
  let pointerInsideCanvas = false;
  let lastCrosshairHit: WorldRayHit | null = null;
  let lastHudSyncAt = 0;

  const inputEl = resolveInputElement(vp);

  // Responsive mouse sensitivity (~180° turn in ~40% of viewport width — no auto edge-spin needed).
  const lookSensitivity = (): number => {
    const pose = vp.cameraPose();
    const fovRad = ((pose?.fovDeg ?? 50) * Math.PI) / 180;
    const h = Math.max(300, inputEl?.clientHeight ?? 650);
    return (fovRad / h) * MOUSE_LOOK_GAIN;
  };
  const syncCursorStyle = () => {
    if (!inputEl) return;
    const st = useWalkModeStore.getState();
    const hideCursor = st.active && st.freeLook && pointerInsideCanvas && !keys.slow;
    inputEl.style.cursor = hideCursor ? "none" : "";
  };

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
      eyeHeight: WALK_EYE_HEIGHT,
      crouching: false,
    };
    eye = [
      safe[0] + up[0] * WALK_EYE_HEIGHT,
      safe[1] + up[1] * WALK_EYE_HEIGHT,
      safe[2] + up[2] * WALK_EYE_HEIGHT,
    ];
    jumpBuffer = 0;
    const st = useWalkModeStore.getState();
    if (st.navigationMode !== "walk") st.setNavigationMode("walk");
    st.setPhysicsStatus(true, false, false, null);
    writePose(true);
    ensureLoop();
  };

  const handleMeasureClick = (hit: WorldRayHit | null) => {
    if (!hit) return;
    const pt: Vec3 = [hit.point[0], hit.point[1], hit.point[2]];
    const st = useWalkModeStore.getState();
    const cur = st.measure;
    if (!cur.pointA || cur.pointB) {
      st.setMeasure({ pointA: pt, pointB: null, distance: null, horizontal: null, vertical: null });
      drawLaserMeasureOverlay(vp, pt, null, null, orientation.up);
    } else {
      const a = cur.pointA;
      const dx = pt[0] - a[0];
      const dy = pt[1] - a[1];
      const dz = pt[2] - a[2];
      const dist = Math.hypot(dx, dy, dz);
      const up = orientation.up;
      const vert = dx * up[0] + dy * up[1] + dz * up[2];
      const horiz = Math.sqrt(Math.max(0, dist * dist - vert * vert));
      st.setMeasure({ pointA: a, pointB: pt, distance: dist, horizontal: horiz, vertical: vert });
      drawLaserMeasureOverlay(vp, a, pt, null, up);
    }
  };

  const handleInspectClick = (hit: WorldRayHit | null) => {
    if (!hit?.ref) return;
    vp.setSelection([hit.ref]);
  };

  const tick = (now: number) => {
    rafId = null;
    const st = useWalkModeStore.getState();
    if (!st.active) return;

    const dt = lastTime > 0 ? Math.min(0.05, Math.max(0, (now - lastTime) / 1000)) : 1 / 60;
    lastTime = now;

    // Combine held Shift / toggle Run and toggle Crouch cleanly every frame.
    const effectiveSprint = shiftHeld || st.sprintToggled;
    keys.sprint = effectiveSprint;
    keys.crouch = st.navigationMode === "walk" ? st.crouchToggled : false;
    if (st.running !== effectiveSprint) st.setRunning(effectiveSprint);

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
      const fell =
        !character.grounded && isFellBelowBounds(character.feet, orientation.up, vp.modelBounds(), 25);
      const hr =
        now - lastHudSyncAt > 120
          ? measureHeadroom(character.feet, orientation.up, raycast, 12)
          : st.headroom;
      st.setPhysicsStatus(character.grounded, fell, !!character.crouching, hr);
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
      character.crouching = false;
      if (step.moved) writePose(true);
    }

    // Crosshair raycast for Inspect / Measure / Weld / Grind tools
    const { forward, right, up } = walkBasis(orientation);
    // Keep the lower-left 2D Street-View minimap in lockstep without React re-renders
    setWalkMinimapPose({
      feet: [character.feet[0], character.feet[1], character.feet[2]],
      forward,
      up,
      crouching: !!character.crouching,
      flying: st.navigationMode === "fly",
    });

    const needAimRay = st.activeTool !== "none" && vp.raycastWorld;
    let aimHit: WorldRayHit | null = null;
    if (needAimRay) {
      const maxRange =
        st.activeTool === "weld" || st.activeTool === "grind" ? 6.0 : 80.0;
      aimHit = vp.raycastWorld!(eye, forward, maxRange);
    }
    lastCrosshairHit = aimHit;

    // Update Three.js Welding Torch, Angle Grinder & Headlamp FX
    const fxRes = toolsFx.update({
      dt,
      nowS: now / 1000,
      eye,
      forward,
      right,
      up,
      activeTool: st.activeTool,
      headlampOn: st.headlampOn,
      weldingMaskOn: st.weldingMaskOn,
      welding: st.activeTool === "weld" && lmbDown,
      grinding: st.activeTool === "grind" && lmbDown,
      aimHit,
    });
    if (fxRes.beadCount !== st.weldBeadCount) {
      st.setWeldBeadCount(fxRes.beadCount);
    }
    if (fxRes.cutCount !== st.cutHoleCount) {
      st.setCutHoleCount(fxRes.cutCount);
    }
    if (fxRes.arcActive !== st.arcActive) {
      st.setArcActive(fxRes.arcActive);
    }

    // Live Measure preview overlay
    if (st.activeTool === "measure") {
      const m = st.measure;
      if (!m.pointB) {
        const preview = aimHit ? ([aimHit.point[0], aimHit.point[1], aimHit.point[2]] as Vec3) : null;
        drawLaserMeasureOverlay(vp, m.pointA, null, preview, up);
      }
    }

    // Throttled HUD target metadata update (~12 Hz keeps React overhead negligible)
    if (now - lastHudSyncAt > 85) {
      lastHudSyncAt = now;
      if (st.activeTool !== "none") {
        st.setHudTarget(aimHit ? resolveWalkTargetInfo(aimHit) : null);
      } else if (st.hudTarget !== null) {
        st.setHudTarget(null);
      }
    }

    rafId = requestAnimationFrame(tick);
  };

  const ensureLoop = () => {
    if (rafId === null && swoopRafId === null && useWalkModeStore.getState().active) {
      lastTime = performance.now();
      rafId = requestAnimationFrame(tick);
    }
  };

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

  let prevNavMode = useWalkModeStore.getState().navigationMode;
  let prevRespawnVersion = useWalkModeStore.getState().respawnVersion;
  let prevClearWeldsVersion = useWalkModeStore.getState().clearWeldsVersion;
  let prevClearCutsVersion = useWalkModeStore.getState().clearCutsVersion;
  let prevTool = useWalkModeStore.getState().activeTool;
  let prevMeasure = useWalkModeStore.getState().measure;
  let prevFreeLook = useWalkModeStore.getState().freeLook;
  const unsubSessionStore = useWalkModeStore.subscribe((s) => {
    if (!s.active) return;
    if (s.freeLook !== prevFreeLook) {
      prevFreeLook = s.freeLook;
      syncCursorStyle();
    }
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
    if (s.clearWeldsVersion !== prevClearWeldsVersion) {
      prevClearWeldsVersion = s.clearWeldsVersion;
      toolsFx.clearWelds();
    }
    if (s.clearCutsVersion !== prevClearCutsVersion) {
      prevClearCutsVersion = s.clearCutsVersion;
      toolsFx.clearCuts();
    }
    if (s.activeTool !== prevTool) {
      if (prevTool === "measure" && s.activeTool !== "measure") {
        vp.overlays(WALK_MEASURE_OVERLAY).clear();
        requestRender();
      }
      prevTool = s.activeTool;
      lmbDown = false;
    }
    if (s.measure !== prevMeasure) {
      prevMeasure = s.measure;
      if (!s.measure.pointA && !s.measure.pointB) {
        vp.overlays(WALK_MEASURE_OVERLAY).clear();
        requestRender();
      }
    }
  });

  const setKey = (ev: KeyboardEvent, down: boolean): boolean => {
    const code = ev.code;
    const k = ev.key.toLowerCase();
    const isWalkMode = useWalkModeStore.getState().navigationMode === "walk" && !!raycast;

    if (code === "KeyW" || code === "ArrowUp" || k === "w" || k === "arrowup") {
      keys.forward = down;
      return true;
    }
    if (code === "KeyS" || code === "ArrowDown" || k === "s" || k === "arrowdown") {
      keys.backward = down;
      return true;
    }
    if (code === "KeyA" || code === "ArrowLeft" || k === "a" || k === "arrowleft") {
      keys.left = down;
      return true;
    }
    if (code === "KeyD" || code === "ArrowRight" || k === "d" || k === "arrowright") {
      keys.right = down;
      return true;
    }
    if (code === "Space" || k === " ") {
      if (isWalkMode) {
        if (down && !ev.repeat) {
          // Jumping from crouch automatically stands you up (unless overhead girder blocks it).
          if (useWalkModeStore.getState().crouchToggled) {
            useWalkModeStore.getState().setCrouchToggled(false);
          }
          jumpBuffer = JUMP_BUFFER_SECONDS;
        }
      } else if (down && !ev.repeat && raycast) {
        // Pressing Jump while in Fly mode switches directly back to Walk mode (gravity on!).
        keys.up = false;
        useWalkModeStore.getState().setNavigationMode("walk");
      }
      return true;
    }
    if (code === "KeyE" || k === "e") {
      keys.up = down;
      return true;
    }
    if (code === "KeyQ" || k === "q") {
      keys.down = down;
      return true;
    }
    if (code === "KeyC" || k === "c") {
      if (isWalkMode) {
        // Clean toggle crouch on C press (never needs simultaneous hold with W, works over TeamViewer!).
        if (down && !ev.repeat) {
          useWalkModeStore.getState().toggleCrouch();
        }
      } else {
        keys.down = down;
      }
      return true;
    }
    if (code === "CapsLock") {
      if (down && !ev.repeat) {
        useWalkModeStore.getState().toggleSprint();
      }
      return true;
    }
    if (code === "ShiftLeft" || code === "ShiftRight" || k === "shift") {
      shiftHeld = down;
      keys.sprint = shiftHeld || useWalkModeStore.getState().sprintToggled;
      return true;
    }
    if (code === "AltLeft" || code === "AltRight" || k === "alt") {
      keys.slow = down;
      return false;
    }
    return false;
  };

  const onKeyDown = (ev: KeyboardEvent) => {
    if (!useWalkModeStore.getState().active) return;
    if (isTextEntry(ev.target)) return;
    if (ev.ctrlKey || ev.metaKey) return;

    const consumeKey = () => {
      ev.preventDefault();
      ev.stopPropagation();
      ev.stopImmediatePropagation();
    };

    if (ev.key === "Escape") {
      if (document.pointerLockElement) {
        document.exitPointerLock?.();
      } else {
        useWalkModeStore.getState().exit();
      }
      consumeKey();
      return;
    }
    if (!ev.repeat) {
      if (ev.code === "Digit1") {
        useWalkModeStore.getState().setActiveTool("none");
        consumeKey();
        return;
      }
      if (ev.code === "Digit2") {
        useWalkModeStore.getState().setActiveTool("inspect");
        consumeKey();
        return;
      }
      if (ev.code === "Digit3") {
        useWalkModeStore.getState().setActiveTool("measure");
        consumeKey();
        return;
      }
      if (ev.code === "Digit4") {
        useWalkModeStore.getState().setActiveTool("weld");
        consumeKey();
        return;
      }
      if (ev.code === "Digit5") {
        useWalkModeStore.getState().setActiveTool("grind");
        consumeKey();
        return;
      }
      if (ev.code === "KeyV") {
        useWalkModeStore.getState().toggleWeldingMask();
        consumeKey();
        return;
      }
      if (ev.code === "KeyH") {
        useWalkModeStore.getState().toggleHeadlamp();
        consumeKey();
        return;
      }
      if (ev.code === "KeyM") {
        const cur = useWalkModeStore.getState().freeLook;
        useWalkModeStore.getState().setFreeLook(!cur);
        consumeKey();
        return;
      }
      if (ev.code === "KeyX") {
        const st = useWalkModeStore.getState();
        if (st.activeTool === "measure") st.clearMeasure();
        else if (st.activeTool === "weld") st.requestClearWelds();
        else if (st.activeTool === "grind") st.requestClearCuts();
        consumeKey();
        return;
      }
      if (ev.code === "KeyF") {
        if (raycast) useWalkModeStore.getState().toggleNavigationMode();
        consumeKey();
        return;
      }
      if (ev.code === "KeyR") {
        if (raycast) respawnToSafe();
        consumeKey();
        return;
      }
    }
    if (ev.key === "=" || ev.key === "+") {
      useWalkModeStore.getState().setSpeed(useWalkModeStore.getState().speed * WHEEL_SPEED_FACTOR);
      consumeKey();
      return;
    }
    if (ev.key === "-" || ev.key === "_") {
      useWalkModeStore.getState().setSpeed(useWalkModeStore.getState().speed / WHEEL_SPEED_FACTOR);
      consumeKey();
      return;
    }
    shiftHeld = ev.shiftKey;
    keys.sprint = shiftHeld || useWalkModeStore.getState().sprintToggled;
    keys.slow = ev.altKey;
    syncCursorStyle();
    if (setKey(ev, true)) {
      consumeKey();
      cancelSwoop();
      ensureLoop();
    }
  };

  const onKeyUp = (ev: KeyboardEvent) => {
    shiftHeld = ev.shiftKey;
    keys.sprint = shiftHeld || useWalkModeStore.getState().sprintToggled;
    keys.slow = ev.altKey;
    syncCursorStyle();
    if (setKey(ev, false)) {
      ev.preventDefault();
      ev.stopPropagation();
      ev.stopImmediatePropagation();
    }
  };

  const onBlur = () => {
    keys.forward = keys.backward = keys.left = keys.right = keys.up = keys.down = false;
    shiftHeld = false;
    keys.sprint = useWalkModeStore.getState().sprintToggled;
    keys.slow = false;
    jumpBuffer = 0;
    lmbDown = false;
    pointerInsideCanvas = false;
  };

  const controls = getViewerRuntime().controls.current;
  const prevControlsEnabled = controls ? controls.enabled : true;
  if (controls) controls.enabled = false;

  // Pointer & mouse-follows-view input:
  // 1) Pointer Lock (when available): free 360° Unreal Engine mouse look.
  // 2) Free-hover mouse look (when unlocked, e.g. Excel WebView2): simply moving the mouse
  //    across the 3D canvas steers the view smoothly, with gentle edge-turn near borders.
  //    Holding Alt or moving onto HUD/toolbar pauses mouse-look cleanly.
  // 3) Left-click fires the active tool (Weld Torch hold / Measure point / Inspect select)
  //    or requests Pointer Lock in Walk mode.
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
        applyPoseNow();
      };
    });
  } else if (inputEl) {
    let dragId: number | null = null;
    let downButton = -1;
    let startX = 0;
    let startY = 0;
    let lastDragX = 0;
    let lastDragY = 0;
    let dragged = false;

    let hoverLastX: number | null = null;
    let hoverLastY: number | null = null;

    const onPointerEnter = (ev: PointerEvent) => {
      pointerInsideCanvas = true;
      keys.slow = ev.altKey;
      hoverLastX = ev.clientX;
      hoverLastY = ev.clientY;
      syncCursorStyle();
    };
    const onPointerLeave = () => {
      pointerInsideCanvas = false;
      hoverLastX = null;
      hoverLastY = null;
      syncCursorStyle();
    };

    const onCanvasHoverMove = (ev: PointerEvent) => {
      if (document.pointerLockElement === inputEl) return;
      if (dragId !== null) return; // drag handler handles look while dragging
      keys.slow = ev.altKey;
      const st = useWalkModeStore.getState();
      if (!st.active || !st.freeLook || ev.altKey) {
        hoverLastX = ev.clientX;
        hoverLastY = ev.clientY;
        syncCursorStyle();
        return;
      }
      pointerInsideCanvas = true;
      syncCursorStyle();
      if (hoverLastX !== null && hoverLastY !== null) {
        const dx = ev.clientX - hoverLastX;
        const dy = ev.clientY - hoverLastY;
        if (Math.abs(dx) < 250 && Math.abs(dy) < 250 && (dx !== 0 || dy !== 0)) {
          orientation = applyLookDelta(orientation, dx, dy, lookSensitivity());
          applyPoseNow();
        }
      }
      hoverLastX = ev.clientX;
      hoverLastY = ev.clientY;
    };

    const onPointerDown = (ev: PointerEvent) => {
      if (ev.button !== 0 && ev.button !== 2) return;
      const st = useWalkModeStore.getState();
      ev.stopPropagation();
      ev.stopImmediatePropagation();
      focusViewportInput(vp);

      // Lock the cursor to the center dot immediately on any left-click in the 3D view so the
      // cursor cannot escape the viewport and every mouse move rotates the first-person view.
      if (ev.button === 0 && st.freeLook && document.pointerLockElement !== inputEl) {
        requestPointerLockSafe(inputEl);
      }

      if (ev.button === 2 && st.activeTool === "measure") {
        st.clearMeasure();
        return;
      }

      if (ev.button === 0) {
        if (st.activeTool === "weld" || st.activeTool === "grind") {
          lmbDown = true;
        } else if (st.activeTool === "measure") {
          handleMeasureClick(lastCrosshairHit);
        } else if (st.activeTool === "inspect") {
          handleInspectClick(lastCrosshairHit);
        }
      }

      if (document.pointerLockElement === inputEl) return;

      dragId = ev.pointerId;
      downButton = ev.button;
      startX = lastDragX = ev.clientX;
      startY = lastDragY = ev.clientY;
      dragged = false;
      inputEl.setPointerCapture?.(ev.pointerId);
    };

    const onPointerMove = (ev: PointerEvent) => {
      if (document.pointerLockElement === inputEl) {
        dragId = null;
        return;
      }
      if (dragId === null || ev.pointerId !== dragId) return;
      const dx = ev.clientX - lastDragX;
      const dy = ev.clientY - lastDragY;
      lastDragX = ev.clientX;
      lastDragY = ev.clientY;
      hoverLastX = ev.clientX;
      hoverLastY = ev.clientY;
      if (!dragged && Math.hypot(ev.clientX - startX, ev.clientY - startY) >= CLICK_DRAG_EPSILON_PX) {
        dragged = true;
      }
      if (dx !== 0 || dy !== 0) {
        orientation = applyLookDelta(orientation, dx, dy, lookSensitivity());
        applyPoseNow();
      }
    };

    const endDrag = (ev: PointerEvent) => {
      if (ev.button === 0) lmbDown = false;
      if (dragId !== ev.pointerId) return;
      dragId = null;
      downButton = -1;
      inputEl.releasePointerCapture?.(ev.pointerId);
      ev.stopPropagation();
    };

    const onLockedMouseUp = (ev: MouseEvent) => {
      if (ev.button === 0) lmbDown = false;
    };

    const onContextMenu = (ev: MouseEvent) => {
      ev.preventDefault();
      ev.stopPropagation();
      ev.stopImmediatePropagation();
    };
    const onClickCapture = (ev: MouseEvent) => {
      ev.stopPropagation();
      ev.stopImmediatePropagation();
      ev.preventDefault();
    };

    inputEl.addEventListener("pointerenter", onPointerEnter);
    inputEl.addEventListener("pointerleave", onPointerLeave);
    inputEl.addEventListener("pointermove", onCanvasHoverMove);
    inputEl.addEventListener("pointerdown", onPointerDown, true);
    inputEl.addEventListener("click", onClickCapture, true);
    inputEl.addEventListener("contextmenu", onContextMenu, true);
    window.addEventListener("pointermove", onPointerMove, true);
    window.addEventListener("pointerup", endDrag, true);
    window.addEventListener("pointercancel", endDrag, true);
    window.addEventListener("mouseup", onLockedMouseUp, true);
    releasePresses = () => {
      inputEl.removeEventListener("pointerenter", onPointerEnter);
      inputEl.removeEventListener("pointerleave", onPointerLeave);
      inputEl.removeEventListener("pointermove", onCanvasHoverMove);
      inputEl.removeEventListener("pointerdown", onPointerDown, true);
      inputEl.removeEventListener("click", onClickCapture, true);
      inputEl.removeEventListener("contextmenu", onContextMenu, true);
      window.removeEventListener("pointermove", onPointerMove, true);
      window.removeEventListener("pointerup", endDrag, true);
      window.removeEventListener("pointercancel", endDrag, true);
      window.removeEventListener("mouseup", onLockedMouseUp, true);
    };
  } else {
    releasePresses = () => {};
  }

  // Mouse-look while Pointer Lock is active (free 360-degree look like Unreal Engine).
  const onPointerLockChange = () => {
    const locked = !!inputEl && document.pointerLockElement === inputEl;
    useWalkModeStore.getState().setPointerLocked(locked);
  };
  onPointerLockChange();
  const onMouseMove = (ev: MouseEvent) => {
    if (!inputEl || document.pointerLockElement !== inputEl) return;
    if (Math.abs(ev.movementX) > 350 || Math.abs(ev.movementY) > 350) return;
    if (ev.movementX === 0 && ev.movementY === 0) return;
    orientation = applyLookDelta(orientation, ev.movementX, ev.movementY, lookSensitivity());
    applyPoseNow();
  };

  // Middle mouse wheel cycles through the active first-person engineer tools (Shift+Wheel adjusts speed).
  const TOOL_ORDER: readonly WalkTool[] = ["none", "inspect", "measure", "weld", "grind"];
  let lastWheelToolAt = 0;
  const onWheel = (ev: WheelEvent) => {
    const st = useWalkModeStore.getState();
    if (!st.active) return;
    ev.preventDefault();
    ev.stopPropagation();
    ev.stopImmediatePropagation();
    if (ev.shiftKey) {
      st.setSpeed(ev.deltaY < 0 ? st.speed * WHEEL_SPEED_FACTOR : st.speed / WHEEL_SPEED_FACTOR);
      return;
    }
    const now = performance.now();
    if (now - lastWheelToolAt < 80) return;
    if (Math.abs(ev.deltaY) < 1) return;
    lastWheelToolAt = now;
    const idx = TOOL_ORDER.indexOf(st.activeTool);
    const dir = ev.deltaY > 0 ? 1 : -1;
    const nextIdx = (idx + dir + TOOL_ORDER.length) % TOOL_ORDER.length;
    st.setActiveTool(TOOL_ORDER[nextIdx]);
  };

  window.addEventListener("keydown", onKeyDown, true);
  window.addEventListener("keyup", onKeyUp, true);
  window.addEventListener("blur", onBlur);
  document.addEventListener("pointerlockchange", onPointerLockChange);
  document.addEventListener("mousemove", onMouseMove);
  window.addEventListener("wheel", onWheel, { passive: false, capture: true });

  return () => {
    cancelSwoop();
    if (rafId !== null) cancelAnimationFrame(rafId);
    unsubSessionStore();
    releasePresses();
    toolsFx.dispose();
    setWalkMinimapPose(null);
    vp.overlays(WALK_MEASURE_OVERLAY).clear();
    window.removeEventListener("keydown", onKeyDown, true);
    window.removeEventListener("keyup", onKeyUp, true);
    window.removeEventListener("blur", onBlur);
    document.removeEventListener("pointerlockchange", onPointerLockChange);
    document.removeEventListener("mousemove", onMouseMove);
    window.removeEventListener("wheel", onWheel, true);
    if (inputEl) inputEl.style.cursor = "";
    if (inputEl && document.pointerLockElement === inputEl) {
      document.exitPointerLock?.();
    }
    if (controls) controls.enabled = prevControlsEnabled;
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
      <WalkViewportOverlays />
    </>
  );
};

export default WalkModeController;
