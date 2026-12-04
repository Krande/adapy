// The start form of an FEA run (`fea` domain): the model, the analysis steps, the supports, the
// loads and the solver settings, in place of the generic schema form (`core-fea` in
// `plugins/coreFeaSimulation.tsx`).
//
// Engine-agnostic: every FEA provider whose schema takes `steps`/`boundary_conditions`/`loads`
// gets this form (a Code_Aster, Abaqus or Sestra provider of an FEA worker does), and its own
// solver section comes from its schema (`solver`), so a solver option is added on the worker,
// never here. Supports and point loads apply to a named node set of the mesh or to the nodes on a
// plane (min/max/a coordinate along an axis), which needs nothing picked in the scene.
//
// Kept on the RUN: the setup is the run's parameters; the mesh is untouched.

import React, { useEffect, useMemo, useState } from "react";

import type { SimulationParameterFormArgs } from "@/plugins/registryTypes/slots";
import { filesApi } from "@/services/api/files";
import {
  DOF_LABELS,
  FEM_MODEL_KIND,
  MODEL_SUFFIXES,
  SUPPORT_PRESETS,
  runModelKey,
  splitObjectProperties,
  defaultSetup,
  modelCandidates,
  nextName,
  parametersFromSetup,
  setupFromParameters,
  setupProblems,
  solverSchema,
  type Axis,
  type FeaLoad,
  type FeaSetup,
  type FeaStep,
  type FeaSupport,
  type FeaTarget,
  type StepType,
} from "@/services/simulations/feaRunSetup";
import { feaObjectKeyFor, isFeaObjectKey, saveFeaObject, type FeaObject } from "@/services/simulations/feaObject";
import { runFeaOn } from "@/services/simulations/runFeaOn";
import { defaultParameters } from "@/services/simulations/schemaForm";
import SchemaForm from "../SchemaForm";
import FeaObjectCard from "./FeaObjectCard";

const INPUT = "text-gray-100 bg-gray-700 border border-gray-600 rounded-sm px-1 py-0.5 min-w-0";
const BUTTON =
  "rounded-sm bg-[var(--ada-panel-surface)] px-2 py-0.5 text-[var(--ada-panel-text)] hover:bg-[color-mix(in_srgb,var(--ada-panel-text)_20%,transparent)] disabled:opacity-40";
const SECTION = "flex flex-col gap-1 border-t border-[var(--ada-panel-border)] pt-1";
const HEAD = "flex items-center justify-between text-[var(--ada-panel-text)] font-medium";

/** Every key in the scope the run could take as its model: sources, and the meshes derived from them. */
async function listModelKeys(scope: string): Promise<string[]> {
  const keys: string[] = [];
  try {
    for (const f of await filesApi.listFilesWithDerived(scope)) {
      keys.push(f.key);
      for (const d of f.derived ?? []) keys.push(d.key);
    }
  } catch {
    // Not every caller may list derived files: the sources alone are still a choice.
    for (const f of await filesApi.listFiles(scope)) keys.push(f.key);
  }
  return modelCandidates(keys);
}

const TargetEditor: React.FC<{ value: FeaTarget; onChange: (t: FeaTarget) => void; label: string }> = ({ value, onChange, label }) => {
  const bySet = value.set !== undefined;
  const at = value.at;
  const atMode = at === "min" || at === "max" ? at : "value";
  return (
    <span className="flex items-center gap-1 flex-wrap" data-fea-target={label}>
      <select
        className={INPUT}
        aria-label={`${label}: applies to`}
        value={bySet ? "set" : "plane"}
        onChange={(e) => onChange(e.target.value === "set" ? { set: "" } : { axis: "x", at: "min", tol: 1e-4 })}
      >
        <option value="plane">nodes at</option>
        <option value="set">node set</option>
      </select>
      {bySet ? (
        <input className={`${INPUT} w-28`} aria-label={`${label}: node set`} placeholder="set name" value={value.set ?? ""} onChange={(e) => onChange({ set: e.target.value })} />
      ) : (
        <>
          <select className={INPUT} aria-label={`${label}: axis`} value={value.axis ?? "x"} onChange={(e) => onChange({ ...value, axis: e.target.value as Axis })}>
            {(["x", "y", "z"] as const).map((a) => (
              <option key={a} value={a}>
                {a}
              </option>
            ))}
          </select>
          <select
            className={INPUT}
            aria-label={`${label}: at`}
            value={atMode}
            onChange={(e) => onChange({ ...value, at: e.target.value === "value" ? 0 : (e.target.value as "min" | "max") })}
          >
            <option value="min">= min</option>
            <option value="max">= max</option>
            <option value="value">= value</option>
          </select>
          {atMode === "value" && (
            <input
              className={`${INPUT} w-20`}
              type="number"
              aria-label={`${label}: coordinate`}
              value={typeof at === "number" ? at : 0}
              onChange={(e) => onChange({ ...value, at: Number(e.target.value) })}
            />
          )}
          <span className="text-[var(--ada-panel-text-muted)]">±</span>
          <input
            className={`${INPUT} w-16`}
            type="number"
            step="any"
            aria-label={`${label}: tolerance`}
            title="Tolerance (model units)"
            value={value.tol ?? 1e-4}
            onChange={(e) => onChange({ ...value, tol: Number(e.target.value) })}
          />
        </>
      )}
    </span>
  );
};

export const FeaRunForm: React.FC<{ args: SimulationParameterFormArgs; onProblems?: (p: string[]) => void }> = ({ args, onProblems }) => {
  const { provider, scope, value, onChange, inputs, onInputsChange } = args;
  const [setup, setSetupState] = useState<FeaSetup>(() => (value.steps ? setupFromParameters(value) : defaultSetup()));
  const [models, setModels] = useState<string[] | null>(null);
  const [listError, setListError] = useState<string | null>(null);

  const setSetup = (next: FeaSetup) => {
    setSetupState(next);
    onChange(parametersFromSetup(next, value));
  };
  // The parameters carry the form's setup, not the schema's empty arrays -- and again whenever they
  // lose it. Once on mount was not enough: the panel resets the parameters to the schema's defaults
  // in ITS effect on a provider change, which React runs after this child's, so a run started
  // without touching the form went out with no steps at all ("no analysis step").
  useEffect(() => {
    if (!setup.run_deck_as_is && !Array.isArray(value.steps)) onChange(parametersFromSetup(setup, value));
  }, [value]); // eslint-disable-line react-hooks/exhaustive-deps

  useEffect(() => {
    let live = true;
    setModels(null);
    listModelKeys(scope)
      .then((k) => live && setModels(k))
      .catch((e) => live && setListError(e instanceof Error ? e.message : String(e)));
    return () => {
      live = false;
    };
  }, [scope]);

  // A mesh offered with "Run FEA on this…" is the run's subject: it is the model, and the picker
  // gives way to it (the run is started ON it; core puts its key first among the inputs).
  const subject = args.subject && args.subject.kind === FEM_MODEL_KIND ? args.subject : null;
  const modelKey = runModelKey(inputs, subject);
  const problems = useMemo(() => setupProblems(setup, modelKey ? [modelKey] : []), [setup, modelKey]);
  useEffect(() => onProblems?.(problems), [problems]); // eslint-disable-line react-hooks/exhaustive-deps

  // An ADA Studio FEA object as the subject: its settings fill the form (once per object and revision),
  // and its mesh goes among the inputs, which is what lets the provider read it.
  const objectKey = subject && isFeaObjectKey(subject.key) ? subject.key : null;
  const [appliedObject, setAppliedObject] = useState<string | null>(null);
  const [objectMesh, setObjectMesh] = useState<string | null>(null);
  // Again whenever the inputs lose it: the panel resets them on a provider change, and a run started on
  // the object without its mesh is refused by the provider ("not among the run's inputs").
  useEffect(() => {
    if (objectKey && objectMesh && !inputs.includes(objectMesh)) onInputsChange([objectMesh]);
  }, [objectKey, objectMesh, inputs]); // eslint-disable-line react-hooks/exhaustive-deps
  const onObjectLoaded = (obj: FeaObject) => {
    setObjectMesh(obj.mesh.key);
    if (!inputs.includes(obj.mesh.key)) onInputsChange([obj.mesh.key]);
    const tag = `${objectKey}@${obj.id}#${obj.revision}`;
    if (appliedObject === tag) return;
    setAppliedObject(tag);
    if (Array.isArray(obj.setup.steps)) setSetup(setupFromParameters(obj.setup));
  };
  // "Save as FEA object": the mesh and this setup, kept as a format-neutral object beside the mesh.
  const meshKey = !objectKey && modelKey && MODEL_SUFFIXES.some((s) => modelKey.toLowerCase().endsWith(s)) ? modelKey : null;
  const [objectName, setObjectName] = useState("");
  const [saving, setSaving] = useState(false);
  const [saveError, setSaveError] = useState<string | null>(null);
  const saveAsObject = async () => {
    if (!meshKey) return;
    setSaving(true);
    setSaveError(null);
    try {
      const name = objectName.trim() || (meshKey.split("/").pop() ?? "analysis").replace(/\.[^.]+$/, "");
      const saved = await saveFeaObject(scope, {
        key: feaObjectKeyFor(meshKey, name),
        name,
        mesh_key: meshKey,
        setup: parametersFromSetup(setup, {}),
      });
      await runFeaOn(scope, saved.key); // the object is the subject from here on: runs are filed under it
    } catch (e) {
      setSaveError(e instanceof Error ? e.message : String(e));
    } finally {
      setSaving(false);
    }
  };

  const stepNames = setup.steps.map((s) => s.name);
  const solver = solverSchema(provider.parameters_schema);
  const editStep = (i: number, s: Partial<FeaStep>) => {
    const steps = setup.steps.map((x, j) => (j === i ? { ...x, ...s } : x));
    // A renamed step keeps its loads.
    const loads = s.name !== undefined ? setup.loads.map((l) => (l.step === setup.steps[i].name ? { ...l, step: s.name } : l)) : setup.loads;
    setSetup({ ...setup, steps, loads });
  };
  const editSupport = (i: number, b: Partial<FeaSupport>) =>
    setSetup({ ...setup, boundary_conditions: setup.boundary_conditions.map((x, j) => (j === i ? { ...x, ...b } : x)) });
  const editLoad = (i: number, l: Partial<FeaLoad>) => setSetup({ ...setup, loads: setup.loads.map((x, j) => (j === i ? { ...x, ...l } : x)) });

  return (
    <div className="flex flex-col gap-1.5" data-fea-run-form>
      {/* MODEL */}
      <div className="flex flex-col gap-1">
        {subject ? (
          <div className="flex items-center gap-2" data-fea-subject>
            <span className="text-[var(--ada-panel-text)] w-20 shrink-0">Model</span>
            <span className="text-[var(--ada-panel-text)] truncate" title={subject.key}>
              {subject.label}
            </span>
            <span className="text-[var(--ada-panel-text-muted)]">(offered)</span>
          </div>
        ) : (
        <label className="flex items-center gap-2">
          <span className="text-[var(--ada-panel-text)] w-20 shrink-0">Model</span>
          <select
            className={`${INPUT} flex-1`}
            aria-label="Model"
            value={inputs[0] ?? ""}
            onChange={(e) => onInputsChange(e.target.value ? [e.target.value] : [])}
          >
            <option value="">{models === null ? "Listing the scope…" : models.length ? "(choose a mesh)" : "No mesh in this scope"}</option>
            {(models ?? []).map((k) => (
              <option key={k} value={k}>
                {k}
              </option>
            ))}
          </select>
        </label>
        )}
        {objectKey && (
          <FeaObjectCard scope={scope} objectKey={objectKey} setup={parametersFromSetup(setup, {})} onLoaded={onObjectLoaded} />
        )}
        {meshKey && !setup.run_deck_as_is && (
          <div className="flex items-center gap-1 flex-wrap" data-fea-save-object>
            <input
              className={`${INPUT} w-36`}
              aria-label="FEA object name"
              placeholder={(meshKey.split("/").pop() ?? "").replace(/\.[^.]+$/, "")}
              value={objectName}
              onChange={(e) => setObjectName(e.target.value)}
            />
            <button
              type="button"
              className={BUTTON}
              disabled={saving || problems.length > 0}
              title={
                problems.length > 0
                  ? problems.join("\n")
                  : "Keep this mesh and these settings as an ADA Studio FEA object: solve it on any FEA provider, export its decks, and see every run started from it"
              }
              onClick={() => void saveAsObject()}
            >
              {saving ? "Saving…" : "Save as FEA object"}
            </button>
            {saveError && <span className="text-[var(--ada-fail)] break-words">{saveError}</span>}
          </div>
        )}
        {listError && <div className="text-[var(--ada-fail)]">{listError}</div>}
        {!subject && models !== null && models.length === 0 && (
          <div className="text-[var(--ada-panel-text-muted)]">
            Mesh a model first (Topology › Output › Mesh), or upload a .FEM / .inp / .med.
          </div>
        )}
        <label className="flex items-center gap-2" title="The model is a ready deck for this solver: run it as it is.">
          <input type="checkbox" checked={!!setup.run_deck_as_is} onChange={(e) => setSetup({ ...setup, run_deck_as_is: e.target.checked })} />
          <span className="text-[var(--ada-panel-text)]">Run the deck unchanged (ignore the setup below)</span>
        </label>
      </div>

      {!setup.run_deck_as_is && (
        <>
          {/* STEPS */}
          <div className={SECTION} data-fea-steps>
            <div className={HEAD}>
              <span>Analysis steps</span>
              <button
                type="button"
                className={BUTTON}
                onClick={() => setSetup({ ...setup, steps: [...setup.steps, { name: nextName("step", stepNames), type: "eigen", num_modes: 10 }] })}
              >
                + Step
              </button>
            </div>
            {setup.steps.map((s, i) => (
              <div key={i} className="flex items-center gap-1 flex-wrap">
                <input className={`${INPUT} w-24`} aria-label={`Step ${i + 1} name`} value={s.name} onChange={(e) => editStep(i, { name: e.target.value })} />
                <select className={INPUT} aria-label={`Step ${i + 1} type`} value={s.type} onChange={(e) => editStep(i, { type: e.target.value as StepType })}>
                  <option value="static">Static</option>
                  <option value="eigen">Eigenfrequency</option>
                  <option value="buckling">Linear buckling</option>
                </select>
                {s.type === "static" ? (
                  <label className="flex items-center gap-1" title="Geometric nonlinearity (large displacements)">
                    <input type="checkbox" checked={!!s.nl_geom} onChange={(e) => editStep(i, { nl_geom: e.target.checked })} />
                    <span className="text-[var(--ada-panel-text)]">NLGEOM</span>
                  </label>
                ) : (
                  <label className="flex items-center gap-1">
                    <span className="text-[var(--ada-panel-text)]">modes</span>
                    <input
                      className={`${INPUT} w-14`}
                      type="number"
                      min={1}
                      max={500}
                      aria-label={`Step ${i + 1} modes`}
                      value={s.num_modes ?? 10}
                      onChange={(e) => editStep(i, { num_modes: Number(e.target.value) })}
                    />
                  </label>
                )}
                <button type="button" className={BUTTON} aria-label={`Remove step ${s.name}`} onClick={() => setSetup({ ...setup, steps: setup.steps.filter((_, j) => j !== i), loads: setup.loads.filter((l) => l.step !== s.name) })}>
                  ×
                </button>
              </div>
            ))}
          </div>

          {/* SUPPORTS */}
          <div className={SECTION} data-fea-supports>
            <div className={HEAD}>
              <span>Supports</span>
              <button
                type="button"
                className={BUTTON}
                onClick={() =>
                  setSetup({
                    ...setup,
                    boundary_conditions: [
                      ...setup.boundary_conditions,
                      { name: nextName("bc", setup.boundary_conditions.map((b) => b.name)), target: { axis: "x", at: "max", tol: 1e-4 }, dofs: [1, 2, 3] },
                    ],
                  })
                }
              >
                + Support
              </button>
            </div>
            {setup.boundary_conditions.map((b, i) => (
              <div key={i} className="flex flex-col gap-0.5 pl-1 border-l border-[var(--ada-panel-border)]">
                <div className="flex items-center gap-1 flex-wrap">
                  <input className={`${INPUT} w-20`} aria-label={`Support ${i + 1} name`} value={b.name} onChange={(e) => editSupport(i, { name: e.target.value })} />
                  <TargetEditor label={`Support ${i + 1}`} value={b.target} onChange={(target) => editSupport(i, { target })} />
                  <button type="button" className={BUTTON} aria-label={`Remove support ${b.name}`} onClick={() => setSetup({ ...setup, boundary_conditions: setup.boundary_conditions.filter((_, j) => j !== i) })}>
                    ×
                  </button>
                </div>
                <div className="flex items-center gap-1 flex-wrap">
                  {DOF_LABELS.map((lab, d) => (
                    <label key={lab} className="flex items-center gap-0.5">
                      <input
                        type="checkbox"
                        aria-label={`Support ${i + 1} ${lab}`}
                        checked={b.dofs.includes(d + 1)}
                        onChange={(e) => editSupport(i, { dofs: e.target.checked ? [...b.dofs, d + 1] : b.dofs.filter((x) => x !== d + 1) })}
                      />
                      <span className="text-[var(--ada-panel-text)]">{lab}</span>
                    </label>
                  ))}
                  {Object.entries(SUPPORT_PRESETS).map(([name, dofs]) => (
                    <button key={name} type="button" className={BUTTON} onClick={() => editSupport(i, { dofs })}>
                      {name}
                    </button>
                  ))}
                </div>
              </div>
            ))}
          </div>

          {/* LOADS */}
          <div className={SECTION} data-fea-loads>
            <div className={HEAD}>
              <span>Loads</span>
              <span className="flex gap-1">
                <button
                  type="button"
                  className={BUTTON}
                  onClick={() => setSetup({ ...setup, loads: [...setup.loads, { name: nextName("grav", setup.loads.map((l) => l.name)), type: "gravity", acceleration: -9.81, step: stepNames.find((n, j) => setup.steps[j].type !== "eigen") }] })}
                >
                  + Gravity
                </button>
                <button
                  type="button"
                  className={BUTTON}
                  onClick={() =>
                    setSetup({
                      ...setup,
                      loads: [
                        ...setup.loads,
                        { name: nextName("force", setup.loads.map((l) => l.name)), type: "point", target: { axis: "x", at: "max", tol: 1e-4 }, dof: 3, magnitude: -1000, step: stepNames.find((n, j) => setup.steps[j].type !== "eigen") },
                      ],
                    })
                  }
                >
                  + Nodal force
                </button>
              </span>
            </div>
            {setup.loads.map((l, i) => (
              <div key={i} className="flex flex-col gap-0.5 pl-1 border-l border-[var(--ada-panel-border)]">
                <div className="flex items-center gap-1 flex-wrap">
                  <input className={`${INPUT} w-20`} aria-label={`Load ${i + 1} name`} value={l.name} onChange={(e) => editLoad(i, { name: e.target.value })} />
                  <span className="text-[var(--ada-panel-text-muted)]">{l.type === "gravity" ? "gravity" : "nodal force"} in</span>
                  <select className={INPUT} aria-label={`Load ${i + 1} step`} value={l.step ?? ""} onChange={(e) => editLoad(i, { step: e.target.value || undefined })}>
                    <option value="">every static step</option>
                    {setup.steps.filter((s) => s.type !== "eigen").map((s) => (
                      <option key={s.name} value={s.name}>
                        {s.name}
                      </option>
                    ))}
                  </select>
                  <button type="button" className={BUTTON} aria-label={`Remove load ${l.name}`} onClick={() => setSetup({ ...setup, loads: setup.loads.filter((_, j) => j !== i) })}>
                    ×
                  </button>
                </div>
                {l.type === "gravity" ? (
                  <label className="flex items-center gap-1">
                    <span className="text-[var(--ada-panel-text)]">a_z</span>
                    <input className={`${INPUT} w-20`} type="number" step="any" aria-label={`Load ${i + 1} acceleration`} value={l.acceleration ?? -9.81} onChange={(e) => editLoad(i, { acceleration: Number(e.target.value) })} />
                    <span className="text-[var(--ada-panel-text-muted)]">m/s²</span>
                  </label>
                ) : (
                  <div className="flex items-center gap-1 flex-wrap">
                    <TargetEditor label={`Load ${i + 1}`} value={l.target ?? {}} onChange={(target) => editLoad(i, { target })} />
                    <select className={INPUT} aria-label={`Load ${i + 1} DOF`} value={l.dof ?? 3} onChange={(e) => editLoad(i, { dof: Number(e.target.value) })}>
                      {DOF_LABELS.map((lab, d) => (
                        <option key={lab} value={d + 1}>
                          {d < 3 ? `F${"xyz"[d]}` : `M${"xyz"[d - 3]}`}
                        </option>
                      ))}
                    </select>
                    <input className={`${INPUT} w-24`} type="number" step="any" aria-label={`Load ${i + 1} magnitude`} title="Per node, N or Nm" value={l.magnitude ?? 0} onChange={(e) => editLoad(i, { magnitude: Number(e.target.value) })} />
                    <span className="text-[var(--ada-panel-text-muted)]">per node</span>
                  </div>
                )}
              </div>
            ))}
          </div>
        </>
      )}

      {/* SOLVER: the provider's own section of its schema */}
      {solver && (
        <div className={SECTION} data-fea-solver>
          <div className={HEAD}>
            <span>Solver · {provider.engine}</span>
          </div>
          {(() => {
            // The schema's defaults shown (CPUs 2, 3600 s ...) rather than empty boxes the server would
            // fill; a nested object (the Code_Aster options) as a small form of its own under a heading
            // rather than SchemaForm's JSON text box.
            const current = (setup.solver ?? (value.solver as Record<string, unknown>) ?? defaultParameters(solver)) as Record<string, unknown>;
            const { flat, nested } = splitObjectProperties(solver);
            return (
              <>
                <SchemaForm schema={flat} value={current} onChange={(next) => setSetup({ ...setup, solver: { ...current, ...next } })} />
                {nested.map(([name, sub]) => (
                  <div key={name} className="flex flex-col gap-0.5 pl-1 border-l border-[var(--ada-panel-border)]" data-fea-solver-section={name}>
                    <span className="text-[var(--ada-panel-text-muted)]">{(sub as { title?: string }).title ?? name}</span>
                    <SchemaForm
                      schema={sub}
                      value={((current[name] as Record<string, unknown> | undefined) ?? defaultParameters(sub)) as Record<string, unknown>}
                      onChange={(next) => setSetup({ ...setup, solver: { ...current, [name]: next } })}
                    />
                  </div>
                ))}
              </>
            );
          })()}
        </div>
      )}

      {problems.length > 0 && (
        <ul className="text-[var(--ada-warn)] list-disc pl-4" data-fea-problems>
          {problems.map((p) => (
            <li key={p}>{p}</li>
          ))}
        </ul>
      )}
    </div>
  );
};

export default FeaRunForm;
