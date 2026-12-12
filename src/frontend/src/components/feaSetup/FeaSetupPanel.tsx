// FEM > FEA Setup left docked panel:
//   - Feed run picker (`FeedBar`) + auto-loading of saved `fea_setup.json`
//   - Live selection & geometry-to-mesh resolution readout with 1-click quick assign
//   - Authoring tabs: BCs | Loads (with Load Cases) | Couplings | Model & Validation
//   - Mounts `<FeaSetupStage />` over the Studio viewport while active.

import React, { useEffect, useMemo, useState } from "react";

import FeedBar from "@/components/partition/FeedBar";
import { LocalBridgePrompt } from "@/components/localBridge/LocalBridge";
import { Mode } from "@/layout/modes";
import { setShellMode } from "@/layout/shellModes";
import type { ScopeUrl } from "@/services/api/client";
import { filesApi } from "@/services/api/files";
import { localBridgeApi, type BridgeRequest } from "@/services/api/localBridge";
import { actionEnablement, findAction, lastFraction, statusText } from "@/services/localBridge/logic";
import { feedRunOf, getFeaSetup, getFeaSolveSummary, putFeaSetup } from "@/services/partitionFeed";
import { useLocalBridgePolling, useLocalBridgeStore } from "@/state/localBridgeStore";
import { usePartitionStore } from "@/state/partition/partitionStore";
import { currentScope } from "@/utils/systems/systems";
import {
  buildMasterFromSelection,
  buildTargetFromSelection,
  useFeaSetupStore,
  type FeaSetupTab,
} from "@/state/feaSetup/feaSetupStore";
import { buildMeshSurfaceIndex, resolveCouplingMaster, resolveFeaTarget, type ResolveContext } from "@/utils/feaSetup/resolveTargets";
import {
  BC_PRESETS,
  DOF_LABELS,
  formatDofMask,
  formatTargetSummary,
  MATERIAL_PRESETS,
  parseFeaSetupDoc,
  presetForDofs,
  serialiseFeaSetupDoc,
  ZERO_DOF_VALUES,
  type BcPreset,
  type CouplingMaster,
  type CouplingType,
  type DofMask,
  type DofValues,
  type FeaLoad,
  type FeaTarget,
} from "@/utils/feaSetup/types";
import type { Vec3 } from "@/topo/ref";

import FeaSetupStage from "./FeaSetupStage";

const btn = "px-2 py-0.5 rounded border border-gray-600 hover:border-gray-400 hover:bg-gray-700 disabled:opacity-40 text-xs";
const btnPrimary = "px-2 py-0.5 rounded border border-cyan-500 bg-cyan-800 hover:bg-cyan-700 disabled:opacity-40 text-xs text-white";
const inp = "bg-gray-800 border border-gray-600 rounded px-1.5 py-0.5 text-xs text-white w-full";
const numInp = "bg-gray-800 border border-gray-600 rounded px-1 py-0.5 text-xs text-white w-full tabular-nums";

const TABS: { id: FeaSetupTab; label: string }[] = [
  { id: "bcs", label: "BCs" },
  { id: "loads", label: "Loads" },
  { id: "couplings", label: "Couplings" },
  { id: "model", label: "Model" },
];

function fmtVec(v: Vec3): string {
  return `(${v.map((n) => Number(n.toPrecision(4))).join(", ")})`;
}

function fmtResolved(res: ReturnType<typeof resolveFeaTarget>): string {
  const parts: string[] = [];
  if (res.nodeIds.length) parts.push(`${res.nodeIds.length} nodes`);
  if (res.faces.length) parts.push(`${res.faces.length} faces`);
  if (res.elementIds.length) parts.push(`${res.elementIds.length} elems`);
  if (res.area > 0) parts.push(`${res.area.toPrecision(3)} m²`);
  return parts.length ? parts.join(" · ") : res.warning ?? "0 resolved";
}

function Vec3Input({
  label,
  value,
  unit,
  onChange,
}: {
  label: string;
  value: Vec3;
  unit?: string;
  onChange: (v: Vec3) => void;
}) {
  const axes = ["X", "Y", "Z"] as const;
  return (
    <div className="space-y-0.5">
      <div className="flex items-center justify-between text-[11px] text-gray-400">
        <span>{label}</span>
        {unit ? <span>{unit}</span> : null}
      </div>
      <div className="grid grid-cols-3 gap-1">
        {axes.map((ax, i) => (
          <label key={ax} className="flex items-center gap-1 text-[11px] text-gray-300">
            <span className="w-3 text-gray-400">{ax}</span>
            <input
              type="number"
              step="any"
              className={numInp}
              value={value[i]}
              onChange={(e) => {
                const n = Number(e.target.value);
                const next: [number, number, number] = [value[0], value[1], value[2]];
                next[i] = Number.isFinite(n) ? n : 0;
                onChange(next);
              }}
            />
          </label>
        ))}
      </div>
    </div>
  );
}

function DofGrid({
  dofs,
  values,
  showValues,
  onChange,
}: {
  dofs: DofMask;
  values?: DofValues;
  showValues?: boolean;
  onChange: (dofs: DofMask, values?: DofValues) => void;
}) {
  return (
    <div className="grid grid-cols-3 gap-1">
      {DOF_LABELS.map((lbl, i) => (
        <div key={lbl} className="flex items-center gap-1 rounded border border-gray-700 bg-gray-800/70 px-1.5 py-0.5">
          <label className="flex items-center gap-1 text-[11px] cursor-pointer select-none">
            <input
              type="checkbox"
              checked={dofs[i]}
              onChange={(e) => {
                const next = [...dofs] as [boolean, boolean, boolean, boolean, boolean, boolean];
                next[i] = e.target.checked;
                onChange(next, values);
              }}
            />
            <span>{lbl}</span>
          </label>
          {showValues && values && dofs[i] ? (
            <input
              type="number"
              step="any"
              className="ml-auto w-14 rounded bg-gray-900 border border-gray-600 px-1 text-[10px] tabular-nums"
              value={values[i]}
              title={`Prescribed ${lbl} value`}
              onChange={(e) => {
                const next = [...values] as [number, number, number, number, number, number];
                next[i] = Number(e.target.value) || 0;
                onChange(dofs, next);
              }}
            />
          ) : null}
        </div>
      ))}
    </div>
  );
}

// --- BCs Tab --------------------------------------------------------------------------------------

function BcsTab({ ctx, currentTarget }: { ctx: ResolveContext; currentTarget: FeaTarget | null }) {
  const bcs = useFeaSetupStore((s) => s.doc.bcs);
  const selectedId = useFeaSetupStore((s) => s.selectedItemId);
  const st = useFeaSetupStore.getState();

  const [name, setName] = useState("Support 1");
  const [preset, setPreset] = useState<BcPreset>("fixed");
  const [dofs, setDofs] = useState<DofMask>(BC_PRESETS.fixed.dofs);
  const [values, setValues] = useState<DofValues>(ZERO_DOF_VALUES);
  const [showPrescribed, setShowPrescribed] = useState(false);

  const applyPreset = (p: BcPreset) => {
    setPreset(p);
    if (p !== "custom") setDofs(BC_PRESETS[p].dofs);
  };

  const handleAdd = () => {
    if (!currentTarget) return;
    st.addBc({
      name: name.trim() || `Support ${bcs.length + 1}`,
      enabled: true,
      preset,
      dofs,
      values: showPrescribed ? values : ZERO_DOF_VALUES,
      target: currentTarget,
    });
    setName(`Support ${bcs.length + 2}`);
  };

  return (
    <div className="p-2 space-y-2 text-xs">
      <div className="rounded border border-gray-700 bg-gray-800/50 p-2 space-y-1.5">
        <div className="font-semibold text-gray-200">New Boundary Condition</div>
        <div className="grid grid-cols-2 gap-1.5">
          <input className={inp} value={name} onChange={(e) => setName(e.target.value)} placeholder="BC name" aria-label="BC name" />
          <select className={inp} value={preset} onChange={(e) => applyPreset(e.target.value as BcPreset)} aria-label="BC preset">
            {(Object.keys(BC_PRESETS) as Exclude<BcPreset, "custom">[]).map((k) => (
              <option key={k} value={k}>
                {BC_PRESETS[k].label}
              </option>
            ))}
            <option value="custom">Custom DOFs</option>
          </select>
        </div>
        <DofGrid
          dofs={dofs}
          values={values}
          showValues={showPrescribed}
          onChange={(nextDofs, nextVals) => {
            setDofs(nextDofs);
            setPreset(presetForDofs(nextDofs));
            if (nextVals) setValues(nextVals);
          }}
        />
        <label className="flex items-center gap-1.5 text-[11px] text-gray-300 cursor-pointer">
          <input type="checkbox" checked={showPrescribed} onChange={(e) => setShowPrescribed(e.target.checked)} />
          <span>Non-zero prescribed displacement</span>
        </label>
        <div className="flex items-center justify-between pt-0.5">
          <span className="text-[11px] text-gray-400">
            {currentTarget ? `Target: ${formatTargetSummary(currentTarget)}` : "Pick nodes, faces, edges, or vertices in viewport"}
          </span>
          <button type="button" className={btnPrimary} disabled={!currentTarget || !dofs.some(Boolean)} onClick={handleAdd} data-testid="add-bc-btn">
            + Assign BC
          </button>
        </div>
      </div>

      <div className="space-y-1">
        {!bcs.length ? (
          <div className="text-gray-400 italic px-1">No boundary conditions assigned yet.</div>
        ) : (
          bcs.map((bc) => {
            const res = resolveFeaTarget(bc.target, ctx);
            const active = selectedId === bc.id;
            return (
              <div
                key={bc.id}
                onClick={() => st.setSelectedItemId(active ? null : bc.id)}
                className={`rounded border p-1.5 cursor-pointer ${active ? "border-amber-400 bg-gray-800" : "border-gray-700 bg-gray-800/40 hover:bg-gray-800/80"}`}
                data-testid={`bc-item-${bc.id}`}
              >
                <div className="flex items-center gap-1.5">
                  <input
                    type="checkbox"
                    checked={bc.enabled}
                    onClick={(e) => e.stopPropagation()}
                    onChange={(e) => st.updateBc(bc.id, { enabled: e.target.checked })}
                  />
                  <span className="inline-block h-2 w-2 rounded-full bg-red-500 shrink-0" />
                  <span className="font-medium truncate">{bc.name}</span>
                  <span className="ml-auto text-[10px] text-gray-300">{formatDofMask(bc.dofs, bc.values)}</span>
                  <button
                    type="button"
                    className="px-1 text-gray-400 hover:text-red-300"
                    title="Delete BC"
                    onClick={(e) => {
                      e.stopPropagation();
                      st.removeBc(bc.id);
                    }}
                  >
                    ✕
                  </button>
                </div>
                <div className="mt-0.5 flex items-center justify-between text-[11px] text-gray-400">
                  <span>{formatTargetSummary(bc.target)}</span>
                  <span className={res.nodeIds.length ? "text-cyan-300" : "text-amber-300"}>{fmtResolved(res)}</span>
                </div>
                {active && currentTarget ? (
                  <div className="mt-1 pt-1 border-t border-gray-700 flex justify-end">
                    <button
                      type="button"
                      className={btn}
                      onClick={(e) => {
                        e.stopPropagation();
                        st.updateBc(bc.id, { target: currentTarget });
                      }}
                    >
                      Replace target with selection
                    </button>
                  </div>
                ) : null}
              </div>
            );
          })
        )}
      </div>
    </div>
  );
}

// --- Loads Tab ------------------------------------------------------------------------------------

type LoadKind = FeaLoad["kind"];

function LoadsTab({ ctx, currentTarget }: { ctx: ResolveContext; currentTarget: FeaTarget | null }) {
  const doc = useFeaSetupStore((s) => s.doc);
  const selectedId = useFeaSetupStore((s) => s.selectedItemId);
  const st = useFeaSetupStore.getState();

  const [kind, setKind] = useState<LoadKind>("surface-pressure");
  const [name, setName] = useState("Load 1");
  const [force, setForce] = useState<Vec3>([0, 0, -100_000]);
  const [moment, setMoment] = useState<Vec3>([0, 0, 0]);
  const [nodalMode, setNodalMode] = useState<"total" | "per-node">("total");
  const [pressure, setPressure] = useState<number>(1_000_000);
  const [traction, setTraction] = useState<Vec3>([0, 0, -100_000]);
  const [tractionMode, setTractionMode] = useState<"traction" | "total-force">("total-force");
  const [accel, setAccel] = useState<Vec3>([0, 0, -9.81]);
  const [gravityWholeModel, setGravityWholeModel] = useState(true);
  const [newCaseName, setNewCaseName] = useState("");

  const activeLoads = doc.loads.filter((l) => l.loadCaseId === doc.activeLoadCaseId);

  const canAssign = kind === "gravity" ? gravityWholeModel || !!currentTarget : !!currentTarget;

  const handleAdd = () => {
    if (!canAssign) return;
    const base = {
      name: name.trim() || `Load ${doc.loads.length + 1}`,
      enabled: true,
      loadCaseId: doc.activeLoadCaseId,
    };
    if (kind === "nodal-force" && currentTarget) {
      st.addLoad({ ...base, kind, target: currentTarget, force, moment, mode: nodalMode });
    } else if (kind === "surface-pressure" && currentTarget) {
      st.addLoad({ ...base, kind, target: currentTarget, pressure });
    } else if (kind === "surface-traction" && currentTarget) {
      st.addLoad({ ...base, kind, target: currentTarget, traction, mode: tractionMode });
    } else if (kind === "gravity") {
      st.addLoad({ ...base, kind, accel, target: gravityWholeModel ? null : currentTarget });
    }
    setName(`Load ${doc.loads.length + 2}`);
  };

  return (
    <div className="p-2 space-y-2 text-xs">
      {/* Load case selector */}
      <div className="rounded border border-gray-700 bg-gray-800/50 p-1.5 space-y-1">
        <div className="flex items-center gap-1">
          <span className="text-[11px] text-gray-400 shrink-0">Load case:</span>
          <select
            className={inp}
            value={doc.activeLoadCaseId}
            onChange={(e) => st.setActiveLoadCase(e.target.value)}
            aria-label="Active load case"
          >
            {doc.loadCases.map((c) => (
              <option key={c.id} value={c.id}>
                {c.name} ({doc.loads.filter((l) => l.loadCaseId === c.id).length})
              </option>
            ))}
          </select>
          <button
            type="button"
            className={btn}
            disabled={doc.loadCases.length <= 1}
            onClick={() => st.removeLoadCase(doc.activeLoadCaseId)}
            title="Remove active load case"
          >
            ✕
          </button>
        </div>
        <div className="flex items-center gap-1">
          <input
            className={inp}
            value={newCaseName}
            onChange={(e) => setNewCaseName(e.target.value)}
            placeholder="New load case name…"
          />
          <button
            type="button"
            className={btn}
            onClick={() => {
              st.addLoadCase(newCaseName.trim() || `LC${doc.loadCases.length + 1}`);
              setNewCaseName("");
            }}
          >
            + Case
          </button>
        </div>
      </div>

      {/* New load creator */}
      <div className="rounded border border-gray-700 bg-gray-800/50 p-2 space-y-1.5">
        <div className="font-semibold text-gray-200">New Load</div>
        <div className="grid grid-cols-2 gap-1.5">
          <input className={inp} value={name} onChange={(e) => setName(e.target.value)} placeholder="Load name" aria-label="Load name" />
          <select className={inp} value={kind} onChange={(e) => setKind(e.target.value as LoadKind)} aria-label="Load type">
            <option value="surface-pressure">Surface pressure</option>
            <option value="surface-traction">Surface traction / force</option>
            <option value="nodal-force">Point / nodal force</option>
            <option value="gravity">Gravity / acceleration</option>
          </select>
        </div>

        {kind === "nodal-force" ? (
          <>
            <Vec3Input label="Force" value={force} unit="N" onChange={setForce} />
            <Vec3Input label="Moment" value={moment} unit="N·m" onChange={setMoment} />
            <div className="flex items-center gap-3 text-[11px] text-gray-300">
              <label className="flex items-center gap-1 cursor-pointer">
                <input type="radio" checked={nodalMode === "total"} onChange={() => setNodalMode("total")} />
                Total (split across nodes)
              </label>
              <label className="flex items-center gap-1 cursor-pointer">
                <input type="radio" checked={nodalMode === "per-node"} onChange={() => setNodalMode("per-node")} />
                Per node
              </label>
            </div>
          </>
        ) : null}

        {kind === "surface-pressure" ? (
          <div className="space-y-0.5">
            <div className="flex items-center justify-between text-[11px] text-gray-400">
              <span>Normal pressure (+ inward / − suction)</span>
              <span>{(pressure / 1e6).toPrecision(3)} MPa</span>
            </div>
            <input
              type="number"
              step="any"
              className={numInp}
              value={pressure}
              onChange={(e) => setPressure(Number(e.target.value) || 0)}
              aria-label="Pressure in Pa"
            />
          </div>
        ) : null}

        {kind === "surface-traction" ? (
          <>
            <Vec3Input label={tractionMode === "total-force" ? "Total surface force" : "Traction vector"} value={traction} unit={tractionMode === "total-force" ? "N" : "Pa"} onChange={setTraction} />
            <div className="flex items-center gap-3 text-[11px] text-gray-300">
              <label className="flex items-center gap-1 cursor-pointer">
                <input type="radio" checked={tractionMode === "total-force"} onChange={() => setTractionMode("total-force")} />
                Total force (÷ area)
              </label>
              <label className="flex items-center gap-1 cursor-pointer">
                <input type="radio" checked={tractionMode === "traction"} onChange={() => setTractionMode("traction")} />
                Traction (Pa)
              </label>
            </div>
          </>
        ) : null}

        {kind === "gravity" ? (
          <>
            <Vec3Input label="Acceleration" value={accel} unit="m/s²" onChange={setAccel} />
            <label className="flex items-center gap-1.5 text-[11px] text-gray-300 cursor-pointer">
              <input type="checkbox" checked={gravityWholeModel} onChange={(e) => setGravityWholeModel(e.target.checked)} />
              Apply to entire model
            </label>
          </>
        ) : null}

        <div className="flex items-center justify-between pt-0.5">
          <span className="text-[11px] text-gray-400">
            {kind === "gravity" && gravityWholeModel
              ? "Target: Whole model"
              : currentTarget
                ? `Target: ${formatTargetSummary(currentTarget)}`
                : "Pick faces, nodes, or elements in viewport"}
          </span>
          <button type="button" className={btnPrimary} disabled={!canAssign} onClick={handleAdd} data-testid="add-load-btn">
            + Assign Load
          </button>
        </div>
      </div>

      {/* Active load case list */}
      <div className="space-y-1">
        {!activeLoads.length ? (
          <div className="text-gray-400 italic px-1">No loads in this load case.</div>
        ) : (
          activeLoads.map((load) => {
            const active = selectedId === load.id;
            const res = load.kind === "gravity" ? (load.target ? resolveFeaTarget(load.target, ctx) : null) : resolveFeaTarget(load.target, ctx);
            const detail =
              load.kind === "nodal-force"
                ? `F=${fmtVec(load.force)} N (${load.mode})`
                : load.kind === "surface-pressure"
                  ? `P=${(load.pressure / 1e6).toPrecision(3)} MPa`
                  : load.kind === "surface-traction"
                    ? `${load.mode === "total-force" ? "F" : "T"}=${fmtVec(load.traction)} ${load.mode === "total-force" ? "N" : "Pa"}`
                    : `g=${fmtVec(load.accel)} m/s²`;
            return (
              <div
                key={load.id}
                onClick={() => st.setSelectedItemId(active ? null : load.id)}
                className={`rounded border p-1.5 cursor-pointer ${active ? "border-amber-400 bg-gray-800" : "border-gray-700 bg-gray-800/40 hover:bg-gray-800/80"}`}
                data-testid={`load-item-${load.id}`}
              >
                <div className="flex items-center gap-1.5">
                  <input
                    type="checkbox"
                    checked={load.enabled}
                    onClick={(e) => e.stopPropagation()}
                    onChange={(e) => st.updateLoad(load.id, { enabled: e.target.checked })}
                  />
                  <span
                    className="inline-block h-2 w-2 rounded-full shrink-0"
                    style={{ background: load.kind === "gravity" ? "#f59e0b" : load.kind === "surface-pressure" ? "#34d399" : "#2ecc71" }}
                  />
                  <span className="font-medium truncate">{load.name}</span>
                  <span className="ml-auto text-[10px] text-gray-300 truncate max-w-[11rem]" title={detail}>
                    {detail}
                  </span>
                  <button
                    type="button"
                    className="px-1 text-gray-400 hover:text-red-300"
                    title="Delete load"
                    onClick={(e) => {
                      e.stopPropagation();
                      st.removeLoad(load.id);
                    }}
                  >
                    ✕
                  </button>
                </div>
                <div className="mt-0.5 flex items-center justify-between text-[11px] text-gray-400">
                  <span>{load.kind === "gravity" && !load.target ? "Whole model" : formatTargetSummary(load.target!)}</span>
                  {res ? <span className={res.nodeIds.length || res.faces.length ? "text-cyan-300" : "text-amber-300"}>{fmtResolved(res)}</span> : <span className="text-cyan-300">ALL_SOLID</span>}
                </div>
              </div>
            );
          })
        )}
      </div>
    </div>
  );
}

// --- Couplings Tab --------------------------------------------------------------------------------

function CouplingsTab({
  ctx,
  currentTarget,
  currentMaster,
}: {
  ctx: ResolveContext;
  currentTarget: FeaTarget | null;
  currentMaster: CouplingMaster | null;
}) {
  const couplings = useFeaSetupStore((s) => s.doc.couplings);
  const selectedId = useFeaSetupStore((s) => s.selectedItemId);
  const st = useFeaSetupStore.getState();

  const [name, setName] = useState("Coupling 1");
  const [couplingType, setCouplingType] = useState<CouplingType>("kinematic");
  const [masterPos, setMasterPos] = useState<Vec3>([0, 0, 0]);
  const [pickedMaster, setPickedMaster] = useState<CouplingMaster | null>(null);
  const [dofs, setDofs] = useState<DofMask>(BC_PRESETS.fixed.dofs);

  const master: CouplingMaster = pickedMaster ?? { kind: "point", position: masterPos };

  const setCentroidFromSelection = () => {
    if (!currentTarget) return;
    const res = resolveFeaTarget(currentTarget, ctx);
    if (res.centroid) {
      setPickedMaster(null);
      setMasterPos(res.centroid);
    }
  };

  const handleAdd = () => {
    if (!currentTarget) return;
    st.addCoupling({
      name: name.trim() || `Coupling ${couplings.length + 1}`,
      enabled: true,
      couplingType,
      master,
      slave: currentTarget,
      dofs,
    });
    setName(`Coupling ${couplings.length + 2}`);
  };

  return (
    <div className="p-2 space-y-2 text-xs">
      <div className="rounded border border-gray-700 bg-gray-800/50 p-2 space-y-1.5">
        <div className="font-semibold text-gray-200">New Coupling / MPC</div>
        <div className="grid grid-cols-2 gap-1.5">
          <input className={inp} value={name} onChange={(e) => setName(e.target.value)} placeholder="Coupling name" aria-label="Coupling name" />
          <select className={inp} value={couplingType} onChange={(e) => setCouplingType(e.target.value as CouplingType)} aria-label="Coupling type">
            <option value="kinematic">Kinematic coupling</option>
            <option value="distributing">Distributing coupling</option>
            <option value="rigid">Rigid body (RBE2)</option>
            <option value="tie">Tie constraint</option>
          </select>
        </div>

        {/* Master reference node/point */}
        <div className="space-y-1 rounded border border-gray-700/80 bg-gray-900/40 p-1.5">
          <div className="flex items-center justify-between text-[11px]">
            <span className="text-sky-300 font-medium">Master (Ref Node)</span>
            <span className="flex gap-1">
              <button type="button" className={btn} disabled={!currentTarget} onClick={setCentroidFromSelection} title="Set reference point to centroid of current selection">
                Slave centroid
              </button>
              <button
                type="button"
                className={btn}
                disabled={!currentMaster}
                onClick={() => currentMaster && setPickedMaster(currentMaster)}
                title="Use currently picked single mesh node or B-rep vertex as master"
              >
                Use picked
              </button>
            </span>
          </div>
          {pickedMaster ? (
            <div className="flex items-center justify-between text-[11px] text-gray-300">
              <span>
                {pickedMaster.kind === "mesh-node"
                  ? `Mesh Node #${pickedMaster.nodeId + 1}`
                  : pickedMaster.kind === "geo-vertex"
                    ? `${pickedMaster.source} V${pickedMaster.id}`
                    : fmtVec(pickedMaster.position)}
              </span>
              <button type="button" className="text-gray-400 hover:text-white" onClick={() => setPickedMaster(null)}>
                Use XYZ
              </button>
            </div>
          ) : (
            <Vec3Input label="Reference point" value={masterPos} unit="m" onChange={setMasterPos} />
          )}
        </div>

        <DofGrid dofs={dofs} onChange={(d) => setDofs(d)} />

        <div className="flex items-center justify-between pt-0.5">
          <span className="text-[11px] text-gray-400">
            {currentTarget ? `Slave: ${formatTargetSummary(currentTarget)}` : "Pick slave faces / nodes / edges"}
          </span>
          <button type="button" className={btnPrimary} disabled={!currentTarget} onClick={handleAdd} data-testid="add-coupling-btn">
            + Assign Coupling
          </button>
        </div>
      </div>

      <div className="space-y-1">
        {!couplings.length ? (
          <div className="text-gray-400 italic px-1">No couplings / MPCs defined yet.</div>
        ) : (
          couplings.map((cpl) => {
            const active = selectedId === cpl.id;
            const m = resolveCouplingMaster(cpl.master, ctx);
            const s = resolveFeaTarget(cpl.slave, ctx);
            return (
              <div
                key={cpl.id}
                onClick={() => st.setSelectedItemId(active ? null : cpl.id)}
                className={`rounded border p-1.5 cursor-pointer ${active ? "border-amber-400 bg-gray-800" : "border-gray-700 bg-gray-800/40 hover:bg-gray-800/80"}`}
                data-testid={`coupling-item-${cpl.id}`}
              >
                <div className="flex items-center gap-1.5">
                  <input
                    type="checkbox"
                    checked={cpl.enabled}
                    onClick={(e) => e.stopPropagation()}
                    onChange={(e) => st.updateCoupling(cpl.id, { enabled: e.target.checked })}
                  />
                  <span className="inline-block h-2 w-2 rounded-full bg-sky-400 shrink-0" />
                  <span className="font-medium truncate">{cpl.name}</span>
                  <span className="ml-auto text-[10px] uppercase text-fuchsia-300">{cpl.couplingType}</span>
                  <button
                    type="button"
                    className="px-1 text-gray-400 hover:text-red-300"
                    title="Delete coupling"
                    onClick={(e) => {
                      e.stopPropagation();
                      st.removeCoupling(cpl.id);
                    }}
                  >
                    ✕
                  </button>
                </div>
                <div className="mt-0.5 text-[11px] text-gray-400">
                  RP {fmtVec(m.position)} → {formatTargetSummary(cpl.slave)} ({fmtResolved(s)})
                </div>
              </div>
            );
          })
        )}
      </div>
    </div>
  );
}

// --- Model & Material Tab -------------------------------------------------------------------------

function ModelTab({ ctx }: { ctx: ResolveContext }) {
  const doc = useFeaSetupStore((s) => s.doc);
  const st = useFeaSetupStore.getState();
  const mat = doc.material;

  const resolvedBcs = doc.bcs.filter((b) => b.enabled).map((b) => ({ item: b, res: resolveFeaTarget(b.target, ctx) }));
  const resolvedLoads = doc.loads
    .filter((l) => l.enabled)
    .map((l) => ({ item: l, res: l.kind === "gravity" ? (l.target ? resolveFeaTarget(l.target, ctx) : null) : resolveFeaTarget(l.target, ctx) }));
  const unresolvedWarnings = [
    ...resolvedBcs.filter((x) => !x.res.nodeIds.length).map((x) => `BC "${x.item.name}": 0 nodes`),
    ...resolvedLoads
      .filter((x) => x.res && !x.res.nodeIds.length && !x.res.faces.length)
      .map((x) => `Load "${x.item.name}": 0 targets`),
  ];

  return (
    <div className="p-2 space-y-2 text-xs">
      <div className="rounded border border-gray-700 bg-gray-800/50 p-2 space-y-1.5">
        <div className="flex items-center justify-between">
          <span className="font-semibold text-gray-200">Material</span>
          <select
            className="bg-gray-800 border border-gray-600 rounded px-1 py-0.5 text-[11px]"
            value=""
            onChange={(e) => {
              const p = MATERIAL_PRESETS[e.target.value];
              if (p) st.setMaterial({ ...p });
            }}
          >
            <option value="">Presets…</option>
            <option value="s355">Steel S355</option>
            <option value="s235">Steel S235</option>
            <option value="al6061">Al 6061-T6</option>
          </select>
        </div>
        <label className="block space-y-0.5">
          <span className="text-[11px] text-gray-400">Material name</span>
          <input className={inp} value={mat.name} onChange={(e) => st.setMaterial({ ...mat, name: e.target.value })} />
        </label>
        <div className="grid grid-cols-3 gap-1.5">
          <label className="space-y-0.5">
            <span className="text-[11px] text-gray-400">E (GPa)</span>
            <input
              type="number"
              step="1"
              className={numInp}
              value={Number((mat.E / 1e9).toPrecision(5))}
              onChange={(e) => st.setMaterial({ ...mat, E: Math.max(1e6, (Number(e.target.value) || 0) * 1e9) })}
            />
          </label>
          <label className="space-y-0.5">
            <span className="text-[11px] text-gray-400">ν</span>
            <input
              type="number"
              step="0.01"
              min={0}
              max={0.49}
              className={numInp}
              value={mat.nu}
              onChange={(e) => st.setMaterial({ ...mat, nu: Math.max(0, Math.min(0.49, Number(e.target.value) || 0)) })}
            />
          </label>
          <label className="space-y-0.5">
            <span className="text-[11px] text-gray-400">ρ (kg/m³)</span>
            <input
              type="number"
              step="10"
              className={numInp}
              value={mat.rho}
              onChange={(e) => st.setMaterial({ ...mat, rho: Math.max(0, Number(e.target.value) || 0) })}
            />
          </label>
        </div>
      </div>

      <div className="rounded border border-gray-700 bg-gray-800/50 p-2 space-y-1">
        <div className="font-semibold text-gray-200">Solver Readiness</div>
        <div className="text-[11px] text-gray-300 space-y-0.5">
          <div>
            Volume mesh:{" "}
            {ctx.mesh ? (
              <span className="text-emerald-300">
                {ctx.mesh.nodeCount.toLocaleString("en-US")} nodes · {ctx.mesh.vol.elementCount.toLocaleString("en-US")} elements ·{" "}
                {ctx.mesh.skinFaces.length.toLocaleString("en-US")} skin faces
              </span>
            ) : (
              <span className="text-amber-300">Not loaded</span>
            )}
          </div>
          <div>
            Boundary conditions: <span className={doc.bcs.some((b) => b.enabled) ? "text-emerald-300" : "text-amber-300"}>{resolvedBcs.length} active</span>
          </div>
          <div>
            Loads: <span className={resolvedLoads.length ? "text-emerald-300" : "text-gray-400"}>{resolvedLoads.length} active across {doc.loadCases.length} load case{doc.loadCases.length === 1 ? "" : "s"}</span>
          </div>
          <div>
            Couplings / MPCs: <span className="text-cyan-300">{doc.couplings.filter((c) => c.enabled).length} active</span>
          </div>
        </div>
        {unresolvedWarnings.length ? (
          <div className="mt-1 rounded border border-amber-500/60 bg-amber-950/40 p-1.5 text-[11px] text-amber-200 space-y-0.5">
            {unresolvedWarnings.map((w) => (
              <div key={w}>⚠ {w}</div>
            ))}
          </div>
        ) : null}
      </div>

      <LocalBridgeSolveCard />
    </div>
  );
}

interface SolverStepSummary {
  step?: string;
  max_u_mm?: number;
  p99_vmis_mpa?: number;
  max_vmis_mpa?: number;
  rf_sum_n?: [number, number, number];
}

interface SolverRunSummary {
  solve_s?: number;
  total_s?: number;
  storage_key?: string;
  scope?: string;
  size_bytes?: number;
  steps?: SolverStepSummary[];
}

interface FeaSolveResult {
  scope?: string;
  abaqus?: SolverRunSummary;
  code_aster?: SolverRunSummary;
  comparison?: Record<string, number | number[]>;
}

function LocalBridgeSolveCard() {
  useLocalBridgePolling();
  const clients = useLocalBridgeStore((s) => s.clients);
  const bridgeErr = useLocalBridgeStore((s) => s.error);
  const runKey = usePartitionStore((s) => s.key);
  const runId = feedRunOf(runKey);
  const [solver, setSolver] = useState<"both" | "abaqus" | "code_aster">("both");
  const [cpus, setCpus] = useState(8);
  const [req, setReq] = useState<BridgeRequest | null>(null);
  const [savedSummary, setSavedSummary] = useState<FeaSolveResult | null>(null);
  const [busy, setBusy] = useState(false);
  const [openingKey, setOpeningKey] = useState<string | null>(null);
  const [err, setErr] = useState<string | null>(null);

  // Auto-load any previously saved solve summary (including uploaded .odb / .rmed keys) for this run.
  useEffect(() => {
    setSavedSummary(null);
    if (!runId) return;
    let cancelled = false;
    void getFeaSolveSummary(runId)
      .then((doc) => {
        if (!cancelled && doc) setSavedSummary(doc as unknown as FeaSolveResult);
      })
      .catch(() => undefined);
    return () => {
      cancelled = true;
    };
  }, [runId]);

  const action = "ada.fea.solve";
  const enable = actionEnablement(clients, bridgeErr, action, runId ? null : "Open a partition feed run first");

  const runSolve = async () => {
    if (!runId) return;
    setErr(null);
    setBusy(true);
    try {
      // Persist latest setup so the local bridge fetches up-to-date BCs & loads.
      const fea = useFeaSetupStore.getState();
      const payload = JSON.parse(serialiseFeaSetupDoc({ ...fea.doc, runId })) as Record<string, unknown>;
      await putFeaSetup(runId, payload);
      fea.markSaved("Saved before solve");

      const hit = findAction(clients, action);
      const scope = currentScope() || "shared";
      const started = await localBridgeApi.run(action, { run_id: runId, scope, upload_results: true, solver, cpus }, hit?.client.client_id);
      setReq(started);

      let after = started.next;
      let events = [...started.events];
      let cur = started;
      while (!cur.final) {
        cur = await localBridgeApi.status(started.request_id, after, 15);
        events = events.concat(cur.events);
        after = cur.next;
        setReq({ ...cur, events });
      }
      if (cur.status === "done") {
        if (cur.result) setSavedSummary(cur.result as unknown as FeaSolveResult);
        useFeaSetupStore.getState().setNote(`Local FEA solve (${solver}) finished and uploaded results`);
      }
    } catch (e) {
      setErr(e instanceof Error ? e.message : String(e));
    } finally {
      setBusy(false);
    }
  };

  const openInResults = async (storageKey: string) => {
    setErr(null);
    setOpeningKey(storageKey);
    try {
      setShellMode(Mode.FemResults);
      const { load_fea_with_defaults } = await import("@/utils/scene/handlers/load_fea_streaming");
      await load_fea_with_defaults(storageKey);
    } catch (e) {
      setErr(e instanceof Error ? e.message : String(e));
    } finally {
      setOpeningKey(null);
    }
  };

  const downloadResult = async (scope: string, storageKey: string) => {
    setErr(null);
    try {
      const name = storageKey.split("/").pop() || "result";
      await filesApi.downloadBlob(scope as ScopeUrl, storageKey, name);
    } catch (e) {
      setErr(e instanceof Error ? e.message : String(e));
    }
  };

  const result = (req?.result as unknown as FeaSolveResult | null) ?? savedSummary;
  const frac = req ? lastFraction(req.events) : null;

  return (
    <div className="rounded border border-gray-700 bg-gray-800/50 p-2 space-y-1.5" data-testid="fea-bridge-solve">
      <div className="flex items-center justify-between">
        <span className="font-semibold text-gray-200">Local FEA Solve (WebSocket Bridge)</span>
        <span className={`text-[10px] ${enable.enabled ? "text-emerald-300" : "text-gray-400"}`}>
          {enable.enabled ? "Bridge ready" : enable.needsBridge ? "Bridge offline" : "Unavailable"}
        </span>
      </div>

      {enable.needsBridge ? (
        <LocalBridgePrompt />
      ) : (
        <>
          <div className="grid grid-cols-3 gap-1.5">
            <select
              className={`${inp} col-span-2`}
              value={solver}
              disabled={busy}
              onChange={(e) => setSolver(e.target.value as "both" | "abaqus" | "code_aster")}
              aria-label="Solver selection"
            >
              <option value="both">Both (Abaqus + Code_Aster)</option>
              <option value="abaqus">Abaqus/Standard</option>
              <option value="code_aster">Code_Aster</option>
            </select>
            <input
              type="number"
              min={1}
              max={32}
              className={numInp}
              value={cpus}
              disabled={busy}
              onChange={(e) => setCpus(Math.max(1, Math.min(32, Number(e.target.value) || 4)))}
              title="CPU threads"
              aria-label="Solver CPUs"
            />
          </div>
          <div className="flex items-center gap-1.5">
            <button
              type="button"
              className={btnPrimary}
              disabled={busy || !enable.enabled}
              title={enable.reason ?? "Save setup and execute local solver(s) via bridge"}
              onClick={() => void runSolve()}
              data-testid="fea-run-solve-btn"
            >
              {busy ? "Solving…" : "Save & Run Solve"}
            </button>
            {busy && req ? (
              <button type="button" className={btn} onClick={() => void localBridgeApi.cancel(req.request_id)}>
                Cancel
              </button>
            ) : null}
          </div>
        </>
      )}

      {err ? <div className="text-[11px] text-red-300">{err}</div> : null}

      {req ? (
        <div className="space-y-1 text-[11px]">
          <div className="flex items-center justify-between text-gray-300">
            <span>{statusText(req)}</span>
            {frac !== null ? <span>{Math.round(frac * 100)}%</span> : null}
          </div>
          {frac !== null && !req.final ? (
            <div className="h-1.5 w-full rounded bg-gray-900 overflow-hidden">
              <div className="h-full bg-cyan-500 transition-all" style={{ width: `${Math.round(frac * 100)}%` }} />
            </div>
          ) : null}
          {req.events.length ? (
            <div className="max-h-24 overflow-y-auto rounded bg-gray-950/70 p-1 font-mono text-[10px] text-gray-300 space-y-0.5">
              {req.events.slice(-6).map((ev, i) => (
                <div key={i}>{ev.message ?? ev.status}</div>
              ))}
            </div>
          ) : null}
        </div>
      ) : null}

      {result && (result.abaqus || result.code_aster) ? (
        <div className="rounded border border-emerald-700/60 bg-emerald-950/30 p-1.5 text-[11px] space-y-1.5" data-testid="fea-solve-results">
          <div className="font-semibold text-emerald-200">Solve Results</div>
          {(["abaqus", "code_aster"] as const).map((k) => {
            const s = result[k];
            const st0 = s?.steps?.[0];
            if (!s || !st0) return null;
            const key = s.storage_key;
            const resScope = s.scope ?? result.scope ?? currentScope() ?? "shared";
            const extLabel = k === "abaqus" ? ".odb" : ".rmed";
            const mb = typeof s.size_bytes === "number" ? ` · ${(s.size_bytes / 1e6).toFixed(1)} MB` : "";
            return (
              <div key={k} className="rounded border border-gray-700/80 bg-gray-900/50 p-1.5 space-y-1">
                <div className="text-gray-200">
                  <span className="font-medium uppercase text-cyan-300">{k === "abaqus" ? "Abaqus" : "Code_Aster"}</span>:{" "}
                  max |U|={st0.max_u_mm?.toFixed(3)} mm · p99 σ_vM={st0.p99_vmis_mpa?.toFixed(1)} MPa · {s.solve_s}s{mb}
                </div>
                {key ? (
                  <div className="flex items-center gap-1.5">
                    <button
                      type="button"
                      className={btnPrimary}
                      disabled={openingKey !== null}
                      onClick={() => void openInResults(key)}
                      title={`Load ${key} in ADA Studio's FEM > Results mode`}
                      data-testid={`fea-open-${k}`}
                    >
                      {openingKey === key ? "Opening…" : `Open ${extLabel} in Results`}
                    </button>
                    <button
                      type="button"
                      className={btn}
                      onClick={() => void downloadResult(resScope, key)}
                      title={`Download ${key}`}
                      data-testid={`fea-download-${k}`}
                    >
                      Download {extLabel}
                    </button>
                  </div>
                ) : null}
              </div>
            );
          })}
          {result.comparison ? (
            <div className="text-emerald-300">
              Δ max |U|: {String(result.comparison.max_u_rel_diff_pct)}% · Δ RF: {String(result.comparison.rf_rel_diff_pct)}%
            </div>
          ) : null}
        </div>
      ) : null}
    </div>
  );
}

// --- Main Panel -----------------------------------------------------------------------------------

export default function FeaSetupPanel() {
  const runKey = usePartitionStore((s) => s.key);
  const runName = usePartitionStore((s) => s.doc?.name);
  const index = usePartitionStore((s) => s.index);
  const meshVol = usePartitionStore((s) => s.meshVol);
  const adjustedTopo = usePartitionStore((s) => s.adjustedTopo);

  const activeTab = useFeaSetupStore((s) => s.activeTab);
  const doc = useFeaSetupStore((s) => s.doc);
  const layer = useFeaSetupStore((s) => s.layer);
  const pickedNodes = useFeaSetupStore((s) => s.pickedNodes);
  const pickedElements = useFeaSetupStore((s) => s.pickedElements);
  const pickedFaces = useFeaSetupStore((s) => s.pickedFaces);
  const pickedGeoRefs = useFeaSetupStore((s) => s.pickedGeoRefs);

  // Sync active partition run and auto-load saved `fea_setup.json` from the feed if present.
  useEffect(() => {
    const fea = useFeaSetupStore.getState();
    const runId = feedRunOf(runKey);
    fea.syncSource(runKey, { name: runName ?? runId ?? "fea-setup", runId, build: index?.model.build ?? null });
    if (!runId) return;
    let cancelled = false;
    void getFeaSetup(runId)
      .then((raw) => {
        if (cancelled || !raw) return;
        const parsed = parseFeaSetupDoc(raw);
        useFeaSetupStore.getState().loadDoc(parsed, { sourceKey: runKey, dirty: false, note: `Loaded saved FEA setup for ${runId}` });
      })
      .catch(() => {
        /* ignore missing/unavailable feed */
      });
    return () => {
      cancelled = true;
    };
  }, [runKey, runName, index?.model.build]);

  // Keyboard shortcuts while FEA Setup panel is mounted.
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      const t = e.target as HTMLElement | null;
      if (t && (t.tagName === "INPUT" || t.tagName === "SELECT" || t.tagName === "TEXTAREA")) return;
      const st = useFeaSetupStore.getState();
      if (e.key === "Tab" && !e.ctrlKey && !e.altKey) {
        e.preventDefault();
        st.cyclePickKind(e.shiftKey);
      } else if (e.key === "Escape") {
        st.clearSelection();
      } else if ((e.ctrlKey || e.metaKey) && !e.shiftKey && e.key.toLowerCase() === "z") {
        if (st.undo()) {
          e.preventDefault();
          e.stopImmediatePropagation();
        }
      } else if ((e.ctrlKey || e.metaKey) && !e.shiftKey && e.key.toLowerCase() === "y") {
        if (st.redo()) {
          e.preventDefault();
          e.stopImmediatePropagation();
        }
      }
    };
    window.addEventListener("keydown", onKey, { capture: true });
    return () => window.removeEventListener("keydown", onKey, { capture: true });
  }, []);

  const ctx: ResolveContext = useMemo(
    () => ({
      mesh: meshVol ? buildMeshSurfaceIndex(meshVol) : null,
      partitionTopo: index,
      adjustedTopo,
    }),
    [meshVol, index, adjustedTopo],
  );

  const currentTarget = useMemo(
    () => buildTargetFromSelection({ layer, pickedNodes, pickedElements, pickedFaces, pickedGeoRefs }, index, adjustedTopo),
    [layer, pickedNodes, pickedElements, pickedFaces, pickedGeoRefs, index, adjustedTopo],
  );
  const currentMaster = useMemo(
    () => buildMasterFromSelection({ layer, pickedNodes, pickedGeoRefs }, index, adjustedTopo),
    [layer, pickedNodes, pickedGeoRefs, index, adjustedTopo],
  );
  const currentResolved = useMemo(() => (currentTarget ? resolveFeaTarget(currentTarget, ctx) : null), [currentTarget, ctx]);

  return (
    <div className="flex flex-col h-full min-h-0 text-white bg-gray-900" data-testid="fea-setup-panel">
      <div className="flex items-center justify-between px-2 py-1 border-b border-gray-700">
        <span className="text-sm font-semibold">FEA Setup</span>
        <span className="text-[11px] text-gray-400">
          {doc.bcs.length} BC · {doc.loads.length} Loads · {doc.couplings.length} Cpl
        </span>
      </div>

      {/* Share the partition feed run selector directly inside FEA Setup */}
      <FeedBar />

      {/* Live viewport selection & geometry-to-mesh resolution banner */}
      <div className="px-2 py-1.5 border-b border-gray-700 bg-gray-800/60 text-[11px]" data-testid="fea-selection-banner">
        {currentTarget ? (
          <div className="space-y-1">
            <div className="flex items-center justify-between">
              <span className="font-medium text-sky-300">Selected: {formatTargetSummary(currentTarget)}</span>
              <button type="button" className="text-gray-400 hover:text-white" onClick={() => useFeaSetupStore.getState().clearSelection()}>
                Clear
              </button>
            </div>
            {currentResolved ? (
              <div className="text-gray-300">
                Resolves to: <span className="text-cyan-300">{fmtResolved(currentResolved)}</span>
              </div>
            ) : null}
          </div>
        ) : (
          <div className="text-gray-400">Nothing selected — pick on Mesh, Partitioned, or Adjusted layer.</div>
        )}
      </div>

      {/* Tabs */}
      <div className="flex border-b border-gray-700 text-xs">
        {TABS.map((t) => {
          const count =
            t.id === "bcs"
              ? doc.bcs.length
              : t.id === "loads"
                ? doc.loads.length
                : t.id === "couplings"
                  ? doc.couplings.length
                  : null;
          return (
            <button
              key={t.id}
              type="button"
              className={`flex-1 px-2 py-1 text-center ${activeTab === t.id ? "bg-gray-700 text-white font-medium" : "text-gray-400 hover:text-white"}`}
              onClick={() => useFeaSetupStore.getState().setActiveTab(t.id)}
              data-testid={`fea-tab-${t.id}`}
            >
              {t.label}
              {count ? ` (${count})` : ""}
            </button>
          );
        })}
      </div>

      <div className="flex-1 min-h-0 overflow-y-auto">
        {activeTab === "bcs" ? (
          <BcsTab ctx={ctx} currentTarget={currentTarget} />
        ) : activeTab === "loads" ? (
          <LoadsTab ctx={ctx} currentTarget={currentTarget} />
        ) : activeTab === "couplings" ? (
          <CouplingsTab ctx={ctx} currentTarget={currentTarget} currentMaster={currentMaster} />
        ) : (
          <ModelTab ctx={ctx} />
        )}
      </div>

      {/* Unified FEA viewport stage portalled over the Studio view */}
      <FeaSetupStage />
    </div>
  );
}
