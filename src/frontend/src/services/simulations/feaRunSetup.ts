// FEA run setup: the model, analysis steps, supports, loads and solver settings of a run of an `fea`
// provider, as the parameters the provider's JSON Schema takes.
//
// Engine-agnostic. The parameter shape is the FEA setup a provider advertises in its schema (steps,
// boundary_conditions, loads, solver); a provider whose schema has no `steps` is not one of those,
// and the form falls back to the generic schema form for it (`isFeaSetupSchema`). The server checks
// everything again (the schema before the run is queued, the provider before the solver starts):
// what is here only keeps the Start button from offering a run that is sure to be refused.

import type { ParameterSchema } from "@/services/api/simulations";

export type StepType = "static" | "eigen" | "buckling";
export type Axis = "x" | "y" | "z";

export interface FeaTarget {
  set?: string;
  axis?: Axis;
  at?: "min" | "max" | number;
  tol?: number;
}

export interface FeaStep {
  name: string;
  type: StepType;
  nl_geom?: boolean;
  num_modes?: number;
}

export interface FeaSupport {
  name: string;
  target: FeaTarget;
  dofs: number[];
}

export interface FeaLoad {
  name: string;
  type: "gravity" | "point";
  step?: string;
  acceleration?: number;
  target?: FeaTarget;
  dof?: number;
  magnitude?: number;
}

export interface FeaSetup {
  run_deck_as_is?: boolean;
  steps: FeaStep[];
  boundary_conditions: FeaSupport[];
  loads: FeaLoad[];
  solver?: Record<string, unknown>;
}

/** The file suffixes an FEA run reads as a model (a mesh) or, run unchanged, as a ready deck. */
export const MODEL_SUFFIXES = [".fem", ".inp", ".med"] as const;
export const DECK_SUFFIXES = [".inp", ".zip"] as const;

export const DOF_LABELS = ["Ux", "Uy", "Uz", "Rx", "Ry", "Rz"] as const;
export const SUPPORT_PRESETS: Record<string, number[]> = {
  Fixed: [1, 2, 3, 4, 5, 6],
  Pinned: [1, 2, 3],
  "Roller z": [3],
};

const NAME = /^[A-Za-z][A-Za-z0-9_]{0,23}$/;

/** Whether the provider takes this shape of parameters (it advertises `steps` and `boundary_conditions`). */
export function isFeaSetupSchema(schema: ParameterSchema | null | undefined): boolean {
  const props = (schema as { properties?: Record<string, unknown> } | null | undefined)?.properties;
  return !!props && "steps" in props && "boundary_conditions" in props && "loads" in props;
}

/** The sub-schema of the solver section, for the generic form; null when the provider has none. */
export function solverSchema(schema: ParameterSchema): ParameterSchema | null {
  const props = (schema as { properties?: Record<string, unknown> }).properties ?? {};
  const solver = props.solver as ParameterSchema | undefined;
  return solver && typeof solver === "object" ? solver : null;
}

/** A new run's setup: one linear static step, the model fixed at its lowest x, gravity on it. */
export function defaultSetup(): FeaSetup {
  return {
    steps: [{ name: "static1", type: "static" }],
    boundary_conditions: [{ name: "fix", target: { axis: "x", at: "min", tol: 1e-4 }, dofs: [1, 2, 3, 4, 5, 6] }],
    loads: [{ name: "gravity", type: "gravity", step: "static1", acceleration: -9.81 }],
  };
}

/** The setup held in a run's parameters (anything missing taken from the default). */
export function setupFromParameters(value: Readonly<Record<string, unknown>>): FeaSetup {
  const d = defaultSetup();
  return {
    run_deck_as_is: value.run_deck_as_is === true,
    steps: Array.isArray(value.steps) ? (value.steps as FeaStep[]) : d.steps,
    boundary_conditions: Array.isArray(value.boundary_conditions)
      ? (value.boundary_conditions as FeaSupport[])
      : d.boundary_conditions,
    loads: Array.isArray(value.loads) ? (value.loads as FeaLoad[]) : d.loads,
    solver: (value.solver as Record<string, unknown> | undefined) ?? undefined,
  };
}

/** The parameters to send: what the schema takes, nothing the user left blank. */
export function parametersFromSetup(setup: FeaSetup, previous: Readonly<Record<string, unknown>> = {}): Record<string, unknown> {
  const out: Record<string, unknown> = { ...previous };
  out.run_deck_as_is = !!setup.run_deck_as_is;
  if (setup.run_deck_as_is) {
    delete out.steps;
    delete out.boundary_conditions;
    delete out.loads;
  } else {
    out.steps = setup.steps.map((s) => {
      const step: Record<string, unknown> = { name: s.name, type: s.type };
      if (s.type === "static" && s.nl_geom) step.nl_geom = true;
      if (s.type !== "static") step.num_modes = s.num_modes ?? 10;
      return step;
    });
    out.boundary_conditions = setup.boundary_conditions.map((b) => ({ name: b.name, target: cleanTarget(b.target), dofs: [...b.dofs].sort() }));
    out.loads = setup.loads.map((l) => {
      const load: Record<string, unknown> = { name: l.name, type: l.type };
      if (l.step) load.step = l.step;
      if (l.type === "gravity") load.acceleration = l.acceleration ?? -9.81;
      else Object.assign(load, { target: cleanTarget(l.target ?? {}), dof: l.dof, magnitude: l.magnitude });
      return load;
    });
  }
  if (setup.solver) out.solver = setup.solver;
  return out;
}

function cleanTarget(t: FeaTarget): FeaTarget {
  if (t.set) return { set: t.set };
  const out: FeaTarget = { axis: t.axis, at: t.at };
  if (t.tol !== undefined) out.tol = t.tol;
  return out;
}

function targetProblem(t: FeaTarget | undefined, where: string): string | null {
  if (!t) return `${where}: choose where it applies`;
  if (t.set) return null;
  if (!t.axis) return `${where}: choose an axis or a node set`;
  if (t.at === undefined || t.at === null || (typeof t.at === "number" && !Number.isFinite(t.at)))
    return `${where}: give min, max or a coordinate`;
  return null;
}

/** Why this setup cannot be started yet; empty when it can. */
export function setupProblems(setup: FeaSetup, inputs: readonly string[]): string[] {
  const out: string[] = [];
  const model = inputs[0];
  if (!model) out.push("Choose the model (a mesh) to analyse");
  else if (setup.run_deck_as_is && !DECK_SUFFIXES.some((s) => model.toLowerCase().endsWith(s)))
    out.push("A deck run unchanged is an Abaqus .inp or a Code_Aster .comm+.med zip");
  else if (!setup.run_deck_as_is && ![...MODEL_SUFFIXES, ".adafea"].some((s) => model.toLowerCase().endsWith(s)))
    out.push("The model is a mesh: .FEM, .inp or .med (or an FEA object)");
  if (setup.run_deck_as_is) return out;

  if (setup.steps.length === 0) out.push("Add at least one analysis step");
  const names = setup.steps.map((s) => s.name);
  for (const [i, s] of setup.steps.entries()) {
    if (!NAME.test(s.name)) out.push(`Step ${i + 1}: a name of letters, digits and _ (starting with a letter)`);
    if (s.type !== "static" && !(Number(s.num_modes) >= 1)) out.push(`Step ${s.name}: at least one mode`);
  }
  if (new Set(names).size !== names.length) out.push("Step names must be unique");
  if (setup.boundary_conditions.length === 0) out.push("Add a support: an unsupported model is a mechanism");
  for (const b of setup.boundary_conditions) {
    const p = targetProblem(b.target, `Support ${b.name}`);
    if (p) out.push(p);
    if (b.dofs.length === 0) out.push(`Support ${b.name}: hold at least one DOF`);
  }
  for (const l of setup.loads) {
    if (l.step && !names.includes(l.step)) out.push(`Load ${l.name}: no step ${l.step}`);
    const step = setup.steps.find((s) => s.name === l.step);
    if (step && step.type === "eigen") out.push(`Load ${l.name}: an eigen step takes no loads`);
    if (l.type === "point") {
      const p = targetProblem(l.target, `Load ${l.name}`);
      if (p) out.push(p);
      if (!l.dof) out.push(`Load ${l.name}: choose a DOF`);
      if (l.magnitude === undefined || !Number.isFinite(l.magnitude)) out.push(`Load ${l.name}: give a magnitude`);
    }
  }
  if (setup.loads.length > 0 && !setup.steps.some((s) => s.type !== "eigen"))
    out.push("Loads need a static or buckling step");
  return out;
}

/** The scope's files a run can take as its model, newest kinds first: meshes, then ready decks. */
export function modelCandidates(keys: readonly string[]): string[] {
  const lower = (k: string) => k.toLowerCase();
  // A run's own artefacts (`_simulations/<run>/artefacts/model/fea.med`, the deck it wrote) are not
  // models to start from: they would be listed beside every mesh after the first run.
  const isModel = (k: string) =>
    !k.startsWith("_simulations/") && [...MODEL_SUFFIXES, ...DECK_SUFFIXES].some((s) => lower(k).endsWith(s));
  return [...new Set(keys.filter(isModel))].sort((a, b) => {
    const am = MODEL_SUFFIXES.some((s) => lower(a).endsWith(s)) ? 0 : 1;
    const bm = MODEL_SUFFIXES.some((s) => lower(b).endsWith(s)) ? 0 : 1;
    return am - bm || a.localeCompare(b);
  });
}

/** An object schema split in two: the schema of its non-object properties (`flat`), and each
 *  object property's own schema (`nested`, by name) -- so a form can show an object property as a
 *  small form of its own instead of a JSON text box. */
export function splitObjectProperties(schema: ParameterSchema): { flat: ParameterSchema; nested: [string, ParameterSchema][] } {
  const s = schema as { properties?: Record<string, { type?: unknown; properties?: unknown }> };
  const props = s.properties ?? {};
  const flatProps: Record<string, unknown> = {};
  const nested: [string, ParameterSchema][] = [];
  for (const [name, sub] of Object.entries(props)) {
    if (sub && sub.type === "object" && sub.properties && typeof sub.properties === "object") nested.push([name, sub as ParameterSchema]);
    else flatProps[name] = sub;
  }
  return { flat: { ...(schema as object), properties: flatProps } as ParameterSchema, nested };
}

/** The subject kind of a finite element mesh (`ada.simulation.subjects.FEM_MODEL_KIND`). */
export const FEM_MODEL_KIND = "fem-model";

/** Whether a storage key is a mesh an FEA provider can be started on (`fem-model`): by its suffix,
 *  as the server tells it (`FEM_MODEL_SUFFIXES`). A run's own artefacts are not offered. */
export function isFemModelKey(key: string): boolean {
  if (key.startsWith("_simulations/")) return false;
  // An ADA Studio FEA object (`.adafea`) is a fem-model too: a mesh by reference with its settings.
  return [...MODEL_SUFFIXES, ".adafea"].some((s) => key.toLowerCase().endsWith(s));
}

/** The model a run of this form is on: the chosen subject (a mesh offered with "Run FEA on this"),
 *  else the first input the form picked. */
export function runModelKey(inputs: readonly string[], subject?: { kind: string; key: string } | null): string | undefined {
  return subject && subject.kind === FEM_MODEL_KIND ? subject.key : inputs[0];
}

/** A name not yet used among `taken`: `<base>1`, `<base>2`, ... */
export function nextName(base: string, taken: readonly string[]): string {
  for (let i = 1; ; i++) if (!taken.includes(`${base}${i}`)) return `${base}${i}`;
}

/** The run's result file (role `result`), the one the FEA result view opens. */
export function resultArtefactKey(run: { artefacts: readonly { role: string; key: string; partial?: boolean }[] }): string | null {
  const final = run.artefacts.filter((a) => a.role === "result" && !a.partial);
  return final[0]?.key ?? null;
}
