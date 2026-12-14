// The "Verify" pane's header: compact volume-diff & max-deviation summary, visualization mode
// selector (Filled / Missing, Deviation on Original / Meshed, Signed on Original / Meshed),
// tolerance & max-scale controls, layer toggles, and inline color-legend chips.

import React from "react";

import { usePartitionStore } from "@/state/partition/partitionStore";
import { useVerifyStore } from "@/state/partition/verifyStore";
import {
  effectiveMaxScaleMm,
  VERIFY_FILLED_HEX,
  VERIFY_MISSING_HEX,
  VERIFY_MODE_LABELS,
  verifyLegendLabels,
  type VerifyVisMode,
} from "@/utils/partition/verifyDiff";

const MODES: readonly VerifyVisMode[] = [
  "filled-missing",
  "dev-on-original",
  "dev-on-mesh",
  "signed-on-original",
  "signed-on-mesh",
];
const TOL_OPTIONS = [0.25, 0.5, 1, 2, 5, 10] as const;
const MAX_SCALE_OPTIONS = [2, 5, 10, 25, 50, 100] as const;

const btn = "px-1 rounded hover:bg-gray-700";
const on = "bg-cyan-800";

function fmtPct(v: number): string {
  if (!Number.isFinite(v)) return "0%";
  const a = Math.abs(v);
  if (a < 0.005) return "0%";
  return `${v >= 0 ? "" : ""}${a >= 10 ? v.toFixed(1) : v.toFixed(2)}%`;
}

function fmtSignedPct(delta: number, base: number): string {
  if (base <= 0 || !Number.isFinite(delta)) return "0%";
  const pct = (delta / base) * 100;
  const sign = pct > 0.005 ? "+" : "";
  return `${sign}${fmtPct(pct)}`;
}

function fmtMm(v: number): string {
  if (!Number.isFinite(v)) return "0";
  return v >= 100 ? v.toFixed(0) : v >= 10 ? v.toFixed(1) : v.toFixed(2);
}

export default function VerifyPaneHeader() {
  const hasMesh = usePartitionStore((s) => !!s.meshVol || !!s.meshGlb);
  const status = useVerifyStore((s) => s.status);
  const error = useVerifyStore((s) => s.error);
  const data = useVerifyStore((s) => s.data);
  const mode = useVerifyStore((s) => s.mode);
  const tolMm = useVerifyStore((s) => s.tolMm);
  const maxScaleMm = useVerifyStore((s) => s.maxScaleMm);
  const showFilled = useVerifyStore((s) => s.showFilled);
  const showMissing = useVerifyStore((s) => s.showMissing);
  const showGhost = useVerifyStore((s) => s.showGhost);

  const vs = useVerifyStore.getState();

  if (!hasMesh) {
    return <span className="text-amber-300" data-testid="verify-status">no mesh in this run</span>;
  }
  if (status === "running") {
    return <span className="text-cyan-300" data-testid="verify-status">Verifying…</span>;
  }
  if (status === "error") {
    return (
      <>
        <span className="text-red-300 truncate max-w-[16rem]" data-testid="verify-error" title={error ?? undefined}>
          {error ?? "Verification failed"}
        </span>
        <button className={btn} onClick={() => void vs.runVerify({ openPane: false })} title="Retry volume diff">
          retry
        </button>
      </>
    );
  }
  if (!data) {
    return (
      <button className={`${btn} bg-cyan-800`} onClick={() => void vs.runVerify({ openPane: false })} data-testid="verify-run-inline">
        Run verify
      </button>
    );
  }

  const effMax = effectiveMaxScaleMm(data, { mode, tolMm, maxScaleMm });
  const legend = mode !== "filled-missing" ? verifyLegendLabels(data, { mode, tolMm, maxScaleMm }) : null;
  const summaryTitle = [
    `Original union: ${data.originalUnionVolume.toPrecision(5)} m³`,
    `Meshed volume: ${data.meshVolume.toPrecision(5)} m³`,
    `Net ΔV: ${data.netDeltaVolume >= 0 ? "+" : ""}${data.netDeltaVolume.toPrecision(4)} m³`,
    `Filled-in: ${data.addedVolume.toPrecision(4)} m³ (${fmtPct(data.addedPct)})`,
    `Missing: ${data.missingVolume.toPrecision(4)} m³ (${fmtPct(data.missingPct)})`,
    `IoU: ${(data.iou * 100).toFixed(2)}%`,
    `Hausdorff max: ${fmtMm(data.hausdorffMm)} mm`,
  ].join("\n");

  return (
    <>
      <span className="text-gray-300 tabular-nums" data-testid="verify-summary" title={summaryTitle}>
        ΔV {fmtSignedPct(data.netDeltaVolume, data.originalUnionVolume)} · filled +{fmtPct(data.addedPct)} · missing -{fmtPct(data.missingPct)} · max {fmtMm(data.hausdorffMm)} mm
      </span>
      <select
        className="bg-gray-800 rounded px-1 py-0"
        value={mode}
        onChange={(e) => vs.setMode(e.target.value as VerifyVisMode)}
        data-testid="verify-mode"
        title="Verification visualization mode"
      >
        {MODES.map((m) => (
          <option key={m} value={m}>
            {VERIFY_MODE_LABELS[m]}
          </option>
        ))}
      </select>
      {mode === "filled-missing" ? (
        <>
          <button
            className={`${btn} inline-flex items-center gap-1 ${showFilled ? on : ""}`}
            aria-pressed={showFilled}
            onClick={() => vs.setShowFilled(!showFilled)}
            data-testid="verify-toggle-filled"
            title="Show filled-in / excess mesh geometry"
          >
            <span className="inline-block w-2 h-2 rounded-sm" style={{ background: VERIFY_FILLED_HEX }} />
            Filled
          </button>
          <button
            className={`${btn} inline-flex items-center gap-1 ${showMissing ? on : ""}`}
            aria-pressed={showMissing}
            onClick={() => vs.setShowMissing(!showMissing)}
            data-testid="verify-toggle-missing"
            title="Show missing original geometry"
          >
            <span className="inline-block w-2 h-2 rounded-sm" style={{ background: VERIFY_MISSING_HEX }} />
            Missing
          </button>
          <button
            className={`${btn} ${showGhost ? on : ""}`}
            aria-pressed={showGhost}
            onClick={() => vs.setShowGhost(!showGhost)}
            data-testid="verify-toggle-ghost"
            title="Show translucent ghost of matching geometry"
          >
            Ghost
          </button>
        </>
      ) : null}
      <label className="inline-flex items-center gap-0.5 text-gray-300" title="Deviation tolerance (mm)">
        <span>Tol</span>
        <select
          className="bg-gray-800 rounded px-0.5"
          value={tolMm}
          onChange={(e) => vs.setTolMm(Number(e.target.value))}
          data-testid="verify-tol"
        >
          {TOL_OPTIONS.map((t) => (
            <option key={t} value={t}>
              {t} mm
            </option>
          ))}
        </select>
      </label>
      {mode !== "filled-missing" ? (
        <>
          <label className="inline-flex items-center gap-0.5 text-gray-300" title="Upper scale bound for colormap (mm)">
            <span>Max</span>
            <select
              className="bg-gray-800 rounded px-0.5"
              value={maxScaleMm === null ? "auto" : String(maxScaleMm)}
              onChange={(e) => vs.setMaxScaleMm(e.target.value === "auto" ? null : Number(e.target.value))}
              data-testid="verify-max-scale"
            >
              <option value="auto">Auto ({fmtMm(effMax)} mm)</option>
              {MAX_SCALE_OPTIONS.map((m) => (
                <option key={m} value={String(m)}>
                  {m} mm
                </option>
              ))}
            </select>
          </label>
          {legend ? (
            <span className="inline-flex items-center gap-0.5" data-testid="verify-legend">
              {legend.map((b, idx) => (
                <span key={idx} className="inline-block w-2.5 h-2.5 rounded-sm border border-black/30" style={{ background: b.hex }} title={b.label} />
              ))}
            </span>
          ) : null}
        </>
      ) : null}
    </>
  );
}
