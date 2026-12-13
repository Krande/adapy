// Run & Model Selector for the default FEA > Results UI:
//   - Pick which FEA object & analysis run to inspect in the primary viewport.
//   - Load any Solver Run OR any Model/Geometry layer (`Input Model | Adjusted Model | Partition
//     Model | Mesh`) into the SAME 3D scene OR in a neighboring side-by-side viewport (with linked
//     cameras and cross-viewport cell/part -> FEA element selection!).

import React, { Suspense, lazy, useEffect, useMemo, useState } from "react";

import { runtime } from "@/runtime/config";
import type { ScopeUrl } from "@/services/api/client";
import {
  feaObjectRuns,
  getFeaObject,
  listFeaObjects,
  resultArtefacts,
  type FeaObject,
  type FeaObjectSummary,
  type FeaSolverRunRecord,
} from "@/services/simulations/feaObject";
import { useFeaAnimationStore } from "@/state/feaAnimationStore";
import { useFeaCompareStore, type CompareItemKind, type CompareOption } from "@/state/feaCompareStore";
import { useFeaSetupStore } from "@/state/feaSetup/feaSetupStore";
import { usePartitionStore } from "@/state/partition/partitionStore";
import { currentScope } from "@/utils/systems/systems";

const FeaCompareStage = lazy(() => import("./FeaCompareStage"));
const loadOverlayHelpers = () => import("@/utils/scene/fea/feaOverlayRuns");

const btn =
  "rounded border border-gray-600 bg-gray-800/80 px-1.5 py-0.5 text-[11px] text-gray-200 hover:border-cyan-500 hover:text-white disabled:opacity-40 whitespace-nowrap";
const btnPrimary =
  "rounded border border-cyan-600/80 bg-cyan-900/70 px-1.5 py-0.5 text-[11px] text-cyan-100 hover:bg-cyan-800 disabled:opacity-40 whitespace-nowrap";
const sel =
  "rounded border border-gray-600 bg-gray-800 px-1.5 py-0.5 text-[11px] text-white min-w-0";

function fmtRunLabel(r: FeaSolverRunRecord): string {
  const st0 = (r.summary as { steps?: { max_u_mm?: number }[] } | undefined)?.steps?.[0];
  const u = typeof st0?.max_u_mm === "number" ? ` · |U|=${st0.max_u_mm.toFixed(3)} mm` : "";
  const ext = r.result_format ? ` (.${r.result_format})` : "";
  return `${r.solver.toUpperCase()}${ext}${u}`;
}

export const FeaRunSelector: React.FC = () => {
  const scope = (currentScope() || "shared") as ScopeUrl;
  const activeSourceName = useFeaAnimationStore((s) => s.sourceName);
  const activeObjKey = useFeaSetupStore((s) => s.activeFeaObjectKey);
  const activeObj = useFeaSetupStore((s) => s.activeFeaObject);

  const overlayRuns = useFeaCompareStore((s) => s.overlayRuns);
  const splitPanes = useFeaCompareStore((s) => s.splitPanes);
  const linkCamera = useFeaCompareStore((s) => s.linkCamera);
  const syncResults = useFeaCompareStore((s) => s.syncResults);
  const activeViewportId = useFeaCompareStore((s) => s.activeViewportId);
  const setLinkCamera = useFeaCompareStore((s) => s.setLinkCamera);
  const setSyncResults = useFeaCompareStore((s) => s.setSyncResults);
  const setActiveViewportId = useFeaCompareStore((s) => s.setActiveViewportId);

  const [objects, setObjects] = useState<FeaObjectSummary[]>([]);
  const [selectedObjKey, setSelectedObjKey] = useState<string>(activeObjKey ?? "");
  const [loadedObj, setLoadedObj] = useState<FeaObject | null>(activeObj);
  const [batchRuns, setBatchRuns] = useState<FeaSolverRunRecord[]>([]);
  const [selectedRunKey, setSelectedRunKey] = useState<string>(activeSourceName ?? "");
  const [comparePick, setComparePick] = useState<string>("");
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);

  // List `.adafea` objects in scope when in REST mode
  useEffect(() => {
    if (!runtime.isRestMode()) return;
    let cancelled = false;
    void listFeaObjects(scope)
      .then((list) => {
        if (cancelled) return;
        setObjects(list);
        if (!selectedObjKey && !activeObjKey && list.length > 0) {
          const owner = activeSourceName
            ? list.find((o) =>
                Object.values(o.latest_runs ?? {}).some((r) => r.result_key === activeSourceName),
              )
            : null;
          setSelectedObjKey((owner ?? list[0]).key);
        }
      })
      .catch(() => undefined);
    return () => {
      cancelled = true;
    };
  }, [scope, activeObjKey, activeSourceName]);

  useEffect(() => {
    if (activeObjKey) {
      setSelectedObjKey(activeObjKey);
      if (activeObj) setLoadedObj(activeObj);
    }
  }, [activeObjKey, activeObj]);

  useEffect(() => {
    if (!runtime.isRestMode() || !selectedObjKey) return;
    let cancelled = false;
    void getFeaObject(scope, selectedObjKey)
      .then(async ({ object }) => {
        if (cancelled) return;
        setLoadedObj(object);
        try {
          const sims = await feaObjectRuns(scope, object);
          if (cancelled) return;
          const mapped: FeaSolverRunRecord[] = [];
          for (const sr of sims) {
            if (sr.status !== "done") continue;
            for (const art of resultArtefacts(sr)) {
              const ext = art.key.split(".").pop()?.toLowerCase();
              mapped.push({
                id: `${sr.run_id}:${art.name}`,
                solver: sr.provider.id,
                status: "done",
                revision: object.revision,
                created_at: sr.created_at ?? "",
                result_key: art.key,
                result_format: ext,
                scope,
                size_bytes: art.size ?? undefined,
              });
            }
          }
          setBatchRuns(mapped);
        } catch {
          setBatchRuns([]);
        }
      })
      .catch(() => undefined);
    return () => {
      cancelled = true;
    };
  }, [scope, selectedObjKey]);

  const allRuns = useMemo(() => {
    const out: FeaSolverRunRecord[] = [];
    const seen = new Set<string>();
    for (const r of [...(loadedObj?.runs ?? []), ...batchRuns]) {
      if (!r.result_key || seen.has(r.result_key)) continue;
      seen.add(r.result_key);
      out.push(r);
    }
    return out;
  }, [loadedObj, batchRuns]);

  // All options available for same-scene overlay OR neighboring comparison viewport:
  // Solver Results + Input Model | Adjusted Model | Partition Model | Mesh
  const compareOptions = useMemo<CompareOption[]>(() => {
    const opts: CompareOption[] = [];
    for (const r of allRuns) {
      if (!r.result_key) continue;
      opts.push({
        id: `res-${r.id}`,
        kind: "result",
        label: fmtRunLabel(r),
        solver: r.solver,
        resultKey: r.result_key,
        scope: r.scope ?? scope,
      });
    }
    if (loadedObj) {
      const addGeo = (kind: Exclude<CompareItemKind, "result">, label: string, key?: string | null) => {
        if (!key) return;
        opts.push({ id: `geo-${kind}`, kind, label, solver: kind, resultKey: key, scope });
      };
      addGeo("input", "Input Model", loadedObj.source_cad?.input_glb_key ?? loadedObj.source_cad?.input_topo_key);
      addGeo("adjusted", "Adjusted Model", loadedObj.source_cad?.adjusted_glb_key ?? loadedObj.source_cad?.adjusted_key);
      addGeo("partition", "Partition Model", loadedObj.partition?.topo_key ?? loadedObj.source_cad?.partition_key);
      addGeo("mesh", "Mesh", loadedObj.mesh.glb_key);
    }
    return opts;
  }, [allRuns, loadedObj, scope]);

  useEffect(() => {
    if (activeSourceName && allRuns.some((r) => r.result_key === activeSourceName)) {
      setSelectedRunKey(activeSourceName);
    } else if (!selectedRunKey && allRuns.length > 0 && allRuns[0].result_key) {
      setSelectedRunKey(allRuns[0].result_key);
    }
  }, [activeSourceName, allRuns]);

  // Default compare picker to Partition Model (if available) or a second solver run
  useEffect(() => {
    if (comparePick && compareOptions.some((o) => `${o.kind}::${o.resultKey}` === comparePick)) return;
    const secondRun = compareOptions.find((o) => o.kind === "result" && o.resultKey !== activeSourceName);
    const partOpt = compareOptions.find((o) => o.kind === "partition");
    const first = secondRun ?? partOpt ?? compareOptions[0];
    if (first) setComparePick(`${first.kind}::${first.resultKey}`);
  }, [compareOptions, activeSourceName]);

  useEffect(
    () => () => {
      if (useFeaCompareStore.getState().overlayRuns.length > 0) {
        void loadOverlayHelpers().then((m) => m.disposeAllOverlayRuns());
      }
    },
    [],
  );

  if (!runtime.isRestMode()) return null;
  if (!objects.length && !allRuns.length) return null;

  const selectedRun = allRuns.find((r) => r.result_key === selectedRunKey) ?? allRuns[0] ?? null;
  const selectedCompare =
    compareOptions.find((o) => `${o.kind}::${o.resultKey}` === comparePick) ?? compareOptions[0] ?? null;

  const ensurePartitionHydrated = async () => {
    if (!selectedObjKey) return;
    const pState = usePartitionStore.getState();
    if (pState.key === selectedObjKey && pState.meshVol && pState.index) return;
    try {
      const { openFeaObjectInStudio } = await import("@/utils/feaSetup/openFeaObject");
      await openFeaObjectInStudio(scope, selectedObjKey);
    } catch {
      // best-effort hydration for cross-viewport cell -> FEA element selection
    }
  };

  const switchPrimaryRun = async (resultKey: string) => {
    if (!resultKey) return;
    setSelectedRunKey(resultKey);
    setBusy(true);
    setErr(null);
    try {
      const { load_fea_with_defaults } = await import("@/utils/scene/handlers/load_fea_streaming");
      await load_fea_with_defaults(resultKey);
      const currentOverlays = useFeaCompareStore.getState().overlayRuns;
      if (currentOverlays.length > 0) {
        const ovMod = await loadOverlayHelpers();
        for (const ov of currentOverlays) {
          ovMod.disposeOverlayRun(ov.id);
          void ovMod.mountOrUpdateOverlayRun(ov);
        }
      }
    } catch (e) {
      setErr(e instanceof Error ? e.message : String(e));
    } finally {
      setBusy(false);
    }
  };

  const addToSameScene = async () => {
    if (!selectedCompare) return;
    setBusy(true);
    setErr(null);
    try {
      const st = useFeaCompareStore.getState();
      const id = `ov-${selectedCompare.id}-${Date.now().toString(36)}`;
      // Geometry overlays default to exact overlap (semi-transparent) so you can inspect alignment;
      // secondary solver runs default to side-by-side +X offset in the same scene.
      const isGeo = selectedCompare.kind !== "result";
      const ovMod = await loadOverlayHelpers();
      const offset: [number, number, number] = isGeo
        ? [0, 0, 0]
        : ovMod.suggestedSameSceneOffset(st.overlayRuns.length + 1);
      const entry = {
        id,
        kind: selectedCompare.kind,
        label: selectedCompare.label,
        solver: selectedCompare.solver,
        resultKey: selectedCompare.resultKey,
        scope: selectedCompare.scope,
        fieldName: null,
        reduction: null,
        opacity: isGeo ? 0.35 : 1.0,
        visible: true,
        offset,
        scaleFactor: 1.0,
        colormap: "viridis",
      };
      st.addOverlayRun(entry);
      await ovMod.mountOrUpdateOverlayRun({ ...entry, loading: true, error: null });
    } catch (e) {
      setErr(e instanceof Error ? e.message : String(e));
    } finally {
      setBusy(false);
    }
  };

  const openInNewViewport = async () => {
    if (!selectedCompare) return;
    setBusy(true);
    setErr(null);
    try {
      if (selectedCompare.kind !== "result") {
        await ensurePartitionHydrated();
      }
      useFeaCompareStore.getState().addSplitPane({
        id: `split-${selectedCompare.id}-${Date.now().toString(36)}`,
        kind: selectedCompare.kind,
        label: selectedCompare.label,
        solver: selectedCompare.solver,
        resultKey: selectedCompare.resultKey,
        scope: selectedCompare.scope,
      });
    } catch (e) {
      setErr(e instanceof Error ? e.message : String(e));
    } finally {
      setBusy(false);
    }
  };

  const resultCompareOpts = compareOptions.filter((o) => o.kind === "result");
  const modelCompareOpts = compareOptions.filter((o) => o.kind !== "result");

  return (
    <div
      className="rounded border border-gray-700 bg-gray-900/80 px-2 py-1.5 space-y-1.5 text-xs"
      data-testid="fea-run-selector"
    >
      {/* Row 1: Primary analysis run selector */}
      <div className="flex flex-wrap items-center gap-1.5">
        <span className="text-[11px] font-medium text-gray-300 shrink-0">Run</span>
        {objects.length > 1 && (
          <select
            className={`${sel} max-w-[11rem] truncate`}
            value={selectedObjKey}
            onChange={(e) => setSelectedObjKey(e.target.value)}
            aria-label="FEA Object"
            title="Select ADA FEA Object (.adafea)"
          >
            {objects.map((o) => (
              <option key={o.key} value={o.key}>
                {o.name}
              </option>
            ))}
          </select>
        )}

        <select
          className={`${sel} flex-1 min-w-[10rem]`}
          value={selectedRun?.result_key ?? ""}
          disabled={busy || !allRuns.length}
          onChange={(e) => void switchPrimaryRun(e.target.value)}
          aria-label="Analysis run"
          data-testid="fea-run-select"
        >
          {allRuns.length === 0 ? (
            <option value="">No solver runs yet</option>
          ) : (
            allRuns.map((r) => (
              <option key={r.id} value={r.result_key ?? ""}>
                {fmtRunLabel(r)}
              </option>
            ))
          )}
        </select>

        {/* Compare / Overlay picker: any Solver Run OR Input | Adjusted | Partition | Mesh */}
        {compareOptions.length > 0 && (
          <>
            <span className="text-[11px] text-gray-400 shrink-0">Compare</span>
            <select
              className={`${sel} max-w-[13rem] truncate`}
              value={comparePick}
              disabled={busy}
              onChange={(e) => setComparePick(e.target.value)}
              aria-label="Run or model to overlay or open in new viewport"
              data-testid="fea-compare-select"
            >
              {resultCompareOpts.length > 0 && (
                <optgroup label="Solver Results">
                  {resultCompareOpts.map((o) => (
                    <option key={o.id} value={`${o.kind}::${o.resultKey}`}>
                      {o.label}
                    </option>
                  ))}
                </optgroup>
              )}
              {modelCompareOpts.length > 0 && (
                <optgroup label="Model & Geometry">
                  {modelCompareOpts.map((o) => (
                    <option key={o.id} value={`${o.kind}::${o.resultKey}`}>
                      {o.label}
                    </option>
                  ))}
                </optgroup>
              )}
            </select>

            <button
              type="button"
              className={btn}
              disabled={busy || !selectedCompare}
              onClick={() => void addToSameScene()}
              title="Load the selected run or model layer into the SAME 3D scene"
              data-testid="fea-add-same-scene-btn"
            >
              + Same Scene
            </button>

            <button
              type="button"
              className={btnPrimary}
              disabled={busy || !selectedCompare}
              onClick={() => void openInNewViewport()}
              title="Open the selected run or model layer in a camera-linked neighboring viewport"
              data-testid="fea-open-new-viewport-btn"
            >
              + New Viewport
            </button>
          </>
        )}
      </div>

      {/* Active same-scene overlay runs / models */}
      {overlayRuns.length > 0 && (
        <div className="flex flex-wrap items-center gap-1.5 pt-0.5 border-t border-gray-800 text-[11px]">
          <span className="text-[10px] uppercase tracking-wide text-gray-400">Same scene:</span>
          {overlayRuns.map((ov) => (
            <div
              key={ov.id}
              className="flex items-center gap-1 rounded border border-gray-700 bg-gray-800/80 px-1.5 py-0.5"
              data-testid={`fea-overlay-chip-${ov.id}`}
            >
              <input
                type="checkbox"
                checked={ov.visible}
                onChange={(e) => {
                  const visible = e.target.checked;
                  const next = { ...ov, visible };
                  useFeaCompareStore.getState().updateOverlayRun(ov.id, { visible });
                  void loadOverlayHelpers().then((m) => {
                    if (!m.setOverlayRunAppearance(ov.id, { visible })) {
                      void m.mountOrUpdateOverlayRun(next);
                    }
                  });
                }}
                title="Show / hide in scene"
              />
              <span className="text-cyan-200 font-medium">{ov.kind === "result" ? ov.solver.toUpperCase() : ov.label}</span>
              {ov.loading ? <span className="text-gray-400">loading…</span> : null}
              {ov.error ? <span className="text-red-300" title={ov.error}>err</span> : null}
              <input
                type="range"
                min={0.1}
                max={1}
                step={0.05}
                value={ov.opacity}
                onChange={(e) => {
                  const opacity = Number(e.target.value);
                  const next = { ...ov, opacity };
                  useFeaCompareStore.getState().updateOverlayRun(ov.id, { opacity });
                  void loadOverlayHelpers().then((m) => {
                    if (!m.setOverlayRunAppearance(ov.id, { opacity })) {
                      void m.mountOrUpdateOverlayRun(next);
                    }
                  });
                }}
                className="w-12 accent-cyan-400"
                title={`Opacity: ${Math.round(ov.opacity * 100)}%`}
              />
              <button
                type="button"
                className="px-1 text-[10px] text-gray-300 hover:text-white"
                title={ov.offset[0] === 0 ? "Shift beside primary (+X)" : "Snap to overlap (0,0,0)"}
                onClick={() => {
                  void loadOverlayHelpers().then((m) => {
                    const nextOffset: [number, number, number] =
                      ov.offset[0] === 0 ? m.suggestedSameSceneOffset(1) : [0, 0, 0];
                    const next = { ...ov, offset: nextOffset, opacity: nextOffset[0] === 0 ? 0.45 : 1.0 };
                    useFeaCompareStore.getState().updateOverlayRun(ov.id, { offset: nextOffset, opacity: next.opacity });
                    void m.mountOrUpdateOverlayRun(next);
                  });
                }}
              >
                {ov.offset[0] === 0 ? "Overlap" : `+${ov.offset[0]}m`}
              </button>
              <button
                type="button"
                className="text-gray-400 hover:text-red-300 px-0.5"
                title="Remove from scene"
                onClick={() => {
                  void loadOverlayHelpers().then((m) => m.disposeOverlayRun(ov.id));
                  useFeaCompareStore.getState().removeOverlayRun(ov.id);
                }}
              >
                ✕
              </button>
            </div>
          ))}
        </div>
      )}

      {/* Active side-by-side comparison viewport controls */}
      {splitPanes.length > 0 && (
        <div className="flex flex-wrap items-center gap-1.5 pt-0.5 border-t border-gray-800 text-[11px]">
          <span className="text-[10px] uppercase tracking-wide text-gray-400">
            Side-by-side ({splitPanes.length}):
          </span>
          <label className="flex items-center gap-1 text-gray-300 cursor-pointer">
            <input type="checkbox" checked={linkCamera} onChange={(e) => setLinkCamera(e.target.checked)} />
            Link cameras
          </label>
          <label
            className="flex items-center gap-1 text-gray-300 cursor-pointer"
            title="Sync analysis step, field variable, component, and display settings across FEA result viewports"
          >
            <input
              type="checkbox"
              checked={syncResults}
              onChange={(e) => setSyncResults(e.target.checked)}
              data-testid="fea-sync-results-toggle"
            />
            {"Sync step & field"}
          </label>
          <button
            type="button"
            className={`rounded border px-1.5 py-0.5 text-[10px] ${
              activeViewportId === null
                ? "border-cyan-400 bg-cyan-950/70 text-cyan-200"
                : "border-gray-600 bg-gray-800/80 text-gray-300 hover:border-cyan-500"
            }`}
            onClick={() => setActiveViewportId(null)}
            title="Active viewport governing the surrounding FEA Results panels (click any viewport to switch)"
            data-testid="fea-active-viewport-badge"
          >
            Active: {activeViewportId === null ? "Primary" : (splitPanes.find((p) => p.id === activeViewportId)?.label ?? "Primary")}
          </button>
          <button
            type="button"
            className={btn}
            onClick={() => useFeaCompareStore.getState().clearSplitPanes()}
          >
            Close all split views
          </button>
        </div>
      )}

      {err ? <div className="text-[11px] text-red-300">{err}</div> : null}

      {/* Portal side-by-side comparison viewports next to the primary Studio viewport */}
      {splitPanes.length > 0 && (
        <Suspense fallback={null}>
          <FeaCompareStage options={compareOptions} />
        </Suspense>
      )}
    </div>
  );
};

export default FeaRunSelector;
