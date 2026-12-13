// Street-View-style 2D Minimap (Plan View + Side Elevation Level Indicator) for First-Person Walk mode.
// Positioned in the lower-left of the 3D viewport:
//   - Plan View (top-down): automatically slices away decks/roofs above the engineer's current level
//     (`minZ > feetElev + 2.35 m`) so walking inside an enclosed room shows the room's own floor & walls,
//     with a live moving position marker + rotating FOV cone wedge.
//   - Side Elevation View: shows all decks stacked vertically with a live horizontal elevation line
//     and height dot indicating which deck level the engineer is currently on.
//
// Zero per-frame React re-renders: reads live pose from a shared mutable snapshot updated by
// WalkModeController and renders onto lightweight HiDPI 2D canvases only when pose/cuts change.

import React from "react";

import {
  collectWalkMinimapSnapshot,
  getWalkCutBoxes,
  type WalkMinimapSnapshot,
} from "@/viewport/api/threeWalkCollision";
import type { Vec3 } from "@/utils/camera/walkController";

export interface WalkMinimapPose {
  feet: Vec3;
  forward: Vec3;
  up: Vec3;
  crouching: boolean;
  flying: boolean;
}

let livePose: WalkMinimapPose | null = null;

/** Updated each physics frame by WalkModeController without triggering React renders. */
export function setWalkMinimapPose(pose: WalkMinimapPose | null): void {
  livePose = pose;
}

const PLAN_W = 160;
const PLAN_H = 136;
const ELEV_W = 76;
const ELEV_H = 136;
const PAD = 10;

function dot3(a: readonly [number, number, number], b: readonly [number, number, number]): number {
  return a[0] * b[0] + a[1] * b[1] + a[2] * b[2];
}

function drawPlanCanvas(
  ctx: CanvasRenderingContext2D,
  snap: WalkMinimapSnapshot,
  pose: WalkMinimapPose,
): void {
  const dpr = Math.min(2, window.devicePixelRatio || 1);
  if (ctx.canvas.width !== PLAN_W * dpr || ctx.canvas.height !== PLAN_H * dpr) {
    ctx.canvas.width = PLAN_W * dpr;
    ctx.canvas.height = PLAN_H * dpr;
  }
  ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
  ctx.clearRect(0, 0, PLAN_W, PLAN_H);

  // Blueprint dark slate background + subtle grid
  ctx.fillStyle = "rgba(10, 16, 24, 0.88)";
  ctx.fillRect(0, 0, PLAN_W, PLAN_H);

  const spanU = Math.max(1, snap.maxU - snap.minU);
  const spanV = Math.max(1, snap.maxV - snap.minV);
  const scale = Math.min((PLAN_W - PAD * 2) / spanU, (PLAN_H - PAD * 2) / spanV);
  const cx = PLAN_W * 0.5;
  const cy = PLAN_H * 0.5;
  const midU = 0.5 * (snap.minU + snap.maxU);
  const midV = 0.5 * (snap.minV + snap.maxV);

  const toX = (u: number) => cx + (u - midU) * scale;
  const toY = (v: number) => cy - (v - midV) * scale;

  const feetElev = dot3(pose.feet, snap.upAxis);
  // Slice ceiling cleanly above head height so decks/roofs above the current room are hidden!
  const ceilCut = feetElev + 2.35;
  const floorBandLo = feetElev - 0.65;
  const floorBandHi = feetElev + 0.65;

  // Pass 1: lower decks faintly ghosted for edge awareness
  ctx.fillStyle = "rgba(100, 140, 185, 0.11)";
  for (let i = 0; i < snap.boxes.length; i++) {
    const b = snap.boxes[i];
    if (b.kind !== "deck" || b.maxZ >= floorBandLo) continue;
    const x0 = toX(b.minU);
    const y0 = toY(b.maxV);
    ctx.fillRect(x0, y0, Math.max(1, (b.maxU - b.minU) * scale), Math.max(1, (b.maxV - b.minV) * scale));
  }

  // Pass 2: current deck plates
  ctx.fillStyle = "rgba(56, 139, 200, 0.28)";
  ctx.strokeStyle = "rgba(125, 190, 235, 0.42)";
  ctx.lineWidth = 0.8;
  for (let i = 0; i < snap.boxes.length; i++) {
    const b = snap.boxes[i];
    if (b.kind !== "deck") continue;
    if (b.minZ > floorBandHi || b.maxZ < floorBandLo) continue;
    const x0 = toX(b.minU);
    const y0 = toY(b.maxV);
    const w = Math.max(1, (b.maxU - b.minU) * scale);
    const h = Math.max(1, (b.maxV - b.minV) * scale);
    ctx.fillRect(x0, y0, w, h);
    ctx.strokeRect(x0, y0, w, h);
  }

  // Pass 3: beams / girders on current level (excluding overhead roof girders above ceilCut)
  ctx.fillStyle = "rgba(148, 184, 218, 0.36)";
  for (let i = 0; i < snap.boxes.length; i++) {
    const b = snap.boxes[i];
    if (b.kind !== "beam") continue;
    if (b.minZ > ceilCut || b.maxZ < floorBandLo) continue;
    const x0 = toX(b.minU);
    const y0 = toY(b.maxV);
    ctx.fillRect(x0, y0, Math.max(1.2, (b.maxU - b.minU) * scale), Math.max(1.2, (b.maxV - b.minV) * scale));
  }

  // Pass 4: walls / bulkheads intersecting the engineer's standing height band
  ctx.fillStyle = "rgba(226, 232, 240, 0.82)";
  for (let i = 0; i < snap.boxes.length; i++) {
    const b = snap.boxes[i];
    if (b.kind !== "wall") continue;
    if (b.minZ > ceilCut || b.maxZ < feetElev + 0.15) continue;
    const x0 = toX(b.minU);
    const y0 = toY(b.maxV);
    ctx.fillRect(x0, y0, Math.max(1.6, (b.maxU - b.minU) * scale), Math.max(1.6, (b.maxV - b.minV) * scale));
  }

  // Pass 5: angle-grinder cut openings on current level
  const cuts = getWalkCutBoxes();
  if (cuts.length > 0) {
    ctx.fillStyle = "rgba(251, 146, 60, 0.92)";
    for (let i = 0; i < cuts.length; i++) {
      const c = cuts[i];
      const cz = dot3(c.center, snap.upAxis);
      if (Math.abs(cz - (feetElev + 1.0)) > 2.2) continue;
      const cu = dot3(c.center, snap.uAxis);
      const cv = dot3(c.center, snap.vAxis);
      ctx.beginPath();
      ctx.arc(toX(cu), toY(cv), 2.8, 0, Math.PI * 2);
      ctx.fill();
    }
  }

  // Live Street-View indicator: directional FOV wedge + position dot
  const pu = dot3(pose.feet, snap.uAxis);
  const pv = dot3(pose.feet, snap.vAxis);
  const px = Math.max(6, Math.min(PLAN_W - 6, toX(pu)));
  const py = Math.max(6, Math.min(PLAN_H - 6, toY(pv)));

  const fu = dot3(pose.forward, snap.uAxis);
  const fv = dot3(pose.forward, snap.vAxis);
  const fLen = Math.hypot(fu, fv);
  if (fLen > 1e-4) {
    // Canvas Y points down while +V points up
    const ang = Math.atan2(-fv, fu);
    const coneHalf = 0.52; // ~60° FOV wedge
    const coneR = 22;
    const grad = ctx.createRadialGradient(px, py, 2, px, py, coneR);
    grad.addColorStop(0, "rgba(251, 191, 36, 0.65)");
    grad.addColorStop(1, "rgba(251, 191, 36, 0.0)");
    ctx.fillStyle = grad;
    ctx.beginPath();
    ctx.moveTo(px, py);
    ctx.arc(px, py, coneR, ang - coneHalf, ang + coneHalf);
    ctx.closePath();
    ctx.fill();
  }

  ctx.beginPath();
  ctx.arc(px, py, 4.2, 0, Math.PI * 2);
  ctx.fillStyle = pose.flying ? "#38bdf8" : "#fbbf24";
  ctx.fill();
  ctx.lineWidth = 1.5;
  ctx.strokeStyle = "#0f172a";
  ctx.stroke();

  // Subtle compass 'N' / '+Y' tag
  ctx.fillStyle = "rgba(148, 163, 184, 0.65)";
  ctx.font = "600 8px ui-sans-serif, system-ui, sans-serif";
  ctx.fillText("PLAN", 5, 11);
}

function drawElevCanvas(
  ctx: CanvasRenderingContext2D,
  snap: WalkMinimapSnapshot,
  pose: WalkMinimapPose,
): void {
  const dpr = Math.min(2, window.devicePixelRatio || 1);
  if (ctx.canvas.width !== ELEV_W * dpr || ctx.canvas.height !== ELEV_H * dpr) {
    ctx.canvas.width = ELEV_W * dpr;
    ctx.canvas.height = ELEV_H * dpr;
  }
  ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
  ctx.clearRect(0, 0, ELEV_W, ELEV_H);

  ctx.fillStyle = "rgba(10, 16, 24, 0.88)";
  ctx.fillRect(0, 0, ELEV_W, ELEV_H);

  const spanU = Math.max(1, snap.maxU - snap.minU);
  const spanZ = Math.max(2, snap.maxZ - snap.minZ);
  const padX = 8;
  const padTop = 16;
  const padBot = 12;
  const scaleX = (ELEV_W - padX * 2) / spanU;
  const scaleZ = (ELEV_H - padTop - padBot) / spanZ;
  const scale = Math.min(scaleX, scaleZ);
  const cx = ELEV_W * 0.5;
  const midU = 0.5 * (snap.minU + snap.maxU);
  const midZ = 0.5 * (snap.minZ + snap.maxZ);
  const cy = padTop + (ELEV_H - padTop - padBot) * 0.5;

  const toX = (u: number) => cx + (u - midU) * scale;
  const toY = (z: number) => cy - (z - midZ) * scale;

  // Vertical walls/columns silhouette
  ctx.fillStyle = "rgba(148, 163, 184, 0.25)";
  for (let i = 0; i < snap.boxes.length; i++) {
    const b = snap.boxes[i];
    if (b.kind !== "wall") continue;
    const x0 = toX(b.minU);
    const y0 = toY(b.maxZ);
    ctx.fillRect(x0, y0, Math.max(1, (b.maxU - b.minU) * scale), Math.max(1.5, (b.maxZ - b.minZ) * scale));
  }

  // Deck levels as crisp horizontal bands
  ctx.fillStyle = "rgba(96, 165, 250, 0.65)";
  for (let i = 0; i < snap.boxes.length; i++) {
    const b = snap.boxes[i];
    if (b.kind !== "deck") continue;
    const x0 = toX(b.minU);
    const y0 = toY(b.maxZ);
    ctx.fillRect(x0, y0, Math.max(2, (b.maxU - b.minU) * scale), Math.max(1.8, (b.maxZ - b.minZ) * scale));
  }

  // Current elevation horizontal guide line + engineer marker
  const pu = dot3(pose.feet, snap.uAxis);
  const pz = dot3(pose.feet, snap.upAxis);
  const py = Math.max(padTop, Math.min(ELEV_H - padBot, toY(pz)));
  const px = Math.max(6, Math.min(ELEV_W - 6, toX(pu)));

  ctx.strokeStyle = pose.flying ? "rgba(56, 189, 248, 0.75)" : "rgba(251, 191, 36, 0.78)";
  ctx.lineWidth = 1;
  ctx.setLineDash([3, 2]);
  ctx.beginPath();
  ctx.moveTo(3, py);
  ctx.lineTo(ELEV_W - 3, py);
  ctx.stroke();
  ctx.setLineDash([]);

  // Standing height tick above feet dot
  const headY = Math.max(padTop - 2, py - (pose.crouching ? 1.05 : 1.7) * scale);
  ctx.strokeStyle = pose.flying ? "#38bdf8" : "#fbbf24";
  ctx.lineWidth = 2;
  ctx.beginPath();
  ctx.moveTo(px, py);
  ctx.lineTo(px, Math.min(py - 2.5, headY));
  ctx.stroke();

  ctx.beginPath();
  ctx.arc(px, py, 3.2, 0, Math.PI * 2);
  ctx.fillStyle = pose.flying ? "#38bdf8" : "#fbbf24";
  ctx.fill();
  ctx.lineWidth = 1.2;
  ctx.strokeStyle = "#0f172a";
  ctx.stroke();

  ctx.fillStyle = "rgba(148, 163, 184, 0.65)";
  ctx.font = "600 8px ui-sans-serif, system-ui, sans-serif";
  ctx.fillText("LEVEL", 5, 11);
}

export const WalkMinimap: React.FC = () => {
  const [collapsed, setCollapsed] = React.useState(false);
  const [elevText, setElevText] = React.useState("EL 0.0 m");
  const planRef = React.useRef<HTMLCanvasElement | null>(null);
  const elevRef = React.useRef<HTMLCanvasElement | null>(null);

  React.useEffect(() => {
    if (collapsed) return;
    let raf = 0;
    let snap: WalkMinimapSnapshot | null = null;
    let lastSnapAt = 0;
    let lastDrawAt = 0;
    let lastElevLabel = "";

    const loop = (now: number) => {
      raf = requestAnimationFrame(loop);
      const pose = livePose;
      if (!pose) return;
      if (now - lastDrawAt < 45) return; // ~22 Hz is super crisp and light on CPU
      lastDrawAt = now;

      if (!snap || now - lastSnapAt > 1200) {
        snap = collectWalkMinimapSnapshot(pose.up);
        lastSnapAt = now;
      }

      const planCtx = planRef.current?.getContext("2d");
      if (planCtx) drawPlanCanvas(planCtx, snap, pose);
      const elevCtx = elevRef.current?.getContext("2d");
      if (elevCtx) drawElevCanvas(elevCtx, snap, pose);

      const elev = dot3(pose.feet, snap.upAxis);
      const label = `EL ${elev >= 0 ? "+" : ""}${elev.toFixed(1)} m`;
      if (label !== lastElevLabel) {
        lastElevLabel = label;
        setElevText(label);
      }
    };

    raf = requestAnimationFrame(loop);
    return () => cancelAnimationFrame(raf);
  }, [collapsed]);

  if (collapsed) {
    return (
      <button
        type="button"
        onClick={() => setCollapsed(false)}
        className="pointer-events-auto absolute left-3 bottom-14 z-[47] rounded-sm border border-[var(--ada-panel-border)] bg-[var(--ada-panel-bg)]/90 px-2 py-1 text-[10px] font-medium text-[var(--ada-panel-text)] shadow-md backdrop-blur-sm hover:opacity-100 opacity-85"
        title="Show 2D Plan & Level minimap"
        data-walk-minimap-toggle=""
      >
        Map · {elevText}
      </button>
    );
  }

  return (
    <div
      className="pointer-events-auto absolute left-3 bottom-14 z-[47] flex flex-col rounded-sm border border-[var(--ada-panel-border)] bg-[var(--ada-panel-bg)]/95 shadow-xl backdrop-blur-sm select-none overflow-hidden"
      data-walk-minimap=""
    >
      <div className="flex items-center justify-between gap-2 border-b border-[var(--ada-panel-border)] px-2 py-0.5 text-[10px] text-[var(--ada-panel-text)]">
        <span className="font-semibold tracking-wide opacity-90">Position</span>
        <span className="font-mono text-[10px] text-amber-300/95">{elevText}</span>
        <button
          type="button"
          onClick={() => setCollapsed(true)}
          className="ml-1 rounded-sm px-1 text-[11px] leading-none opacity-70 hover:opacity-100"
          title="Collapse minimap"
        >
          −
        </button>
      </div>
      <div className="flex items-center gap-px bg-slate-800/80">
        <canvas
          ref={planRef}
          style={{ width: PLAN_W, height: PLAN_H }}
          className="block"
        />
        <canvas
          ref={elevRef}
          style={{ width: ELEV_W, height: ELEV_H }}
          className="block"
        />
      </div>
    </div>
  );
};
