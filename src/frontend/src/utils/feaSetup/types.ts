// FEA Setup document model (`ada.hexpipe/fea-setup@1`): boundary conditions, loads (nodal forces &
// moments, surface pressure, distributed traction, gravity), couplings/MPCs, load cases/steps and
// material properties assigned on either FEA mesh entities (nodes, elements, element faces) or
// geometry entities (partitioned or adjusted B-rep cells, faces, edges, vertices).
//
// Pure TypeScript: no stores, no DOM, no three.js.

import type { Vec3 } from "@/topo/ref";

export const FEA_SETUP_SCHEMA = "ada.hexpipe/fea-setup@1";
export const FEA_SETUP_SUFFIX = ".fea-setup.json";

/** Target layer shown in the unified FEA Setup viewport. */
export type FeaViewLayer = "mesh" | "partition" | "adjusted";

/** Pick mode in FEA Setup: mesh entities when viewing Mesh, B-rep entities when viewing geometry. */
export type FeaMeshPickKind = "node" | "element" | "element-face";
export type FeaGeoPickKind = "solid" | "face" | "edge" | "vertex";
export type FeaPickKind = FeaMeshPickKind | FeaGeoPickKind;

export const MESH_PICK_KINDS: readonly FeaMeshPickKind[] = ["node", "element", "element-face"];
export const GEO_PICK_KINDS: readonly FeaGeoPickKind[] = ["solid", "face", "edge", "vertex"];

export function isMeshPickKind(k: FeaPickKind): k is FeaMeshPickKind {
  return k === "node" || k === "element" || k === "element-face";
}

/** One element face on the volume mesh (`element` = global 0-based index, `localFace` = 0-based S1..S6). */
export interface MeshFaceRef {
  readonly element: number;
  readonly localFace: number;
}

/** Stable geometric locator stored alongside topology IDs so geometry targets survive re-runs. */
export interface GeoEntityLocator {
  readonly id: number;
  readonly point: Vec3;
  readonly normal?: Vec3;
  readonly sid?: string;
  readonly body?: string;
}

export type GeoTargetSource = "partition" | "adjusted";

/** Where a BC, load, or coupling slave is assigned. */
export type FeaTarget =
  | { readonly kind: "mesh-node"; readonly nodeIds: readonly number[] }
  | { readonly kind: "mesh-element"; readonly elementIds: readonly number[] }
  | { readonly kind: "mesh-face"; readonly faces: readonly MeshFaceRef[] }
  | { readonly kind: "geo-face"; readonly source: GeoTargetSource; readonly ids: readonly number[]; readonly locators: readonly GeoEntityLocator[] }
  | { readonly kind: "geo-edge"; readonly source: GeoTargetSource; readonly ids: readonly number[]; readonly locators: readonly GeoEntityLocator[] }
  | { readonly kind: "geo-vertex"; readonly source: GeoTargetSource; readonly ids: readonly number[]; readonly locators: readonly GeoEntityLocator[] }
  | { readonly kind: "geo-cell"; readonly source: GeoTargetSource; readonly ids: readonly number[]; readonly locators: readonly GeoEntityLocator[] };

/** Master reference of a coupling / MPC / rigid link. */
export type CouplingMaster =
  | { readonly kind: "point"; readonly position: Vec3 }
  | { readonly kind: "mesh-node"; readonly nodeId: number }
  | { readonly kind: "geo-vertex"; readonly source: GeoTargetSource; readonly id: number; readonly point: Vec3; readonly sid?: string };

export type DofMask = readonly [boolean, boolean, boolean, boolean, boolean, boolean];
export type DofValues = readonly [number, number, number, number, number, number];

export type BcPreset = "fixed" | "pinned" | "roller-x" | "roller-y" | "roller-z" | "custom";

export const BC_PRESETS: Readonly<Record<Exclude<BcPreset, "custom">, { readonly label: string; readonly dofs: DofMask }>> = {
  fixed: { label: "Fixed (U1-3, UR1-3)", dofs: [true, true, true, true, true, true] },
  pinned: { label: "Pinned (U1-3)", dofs: [true, true, true, false, false, false] },
  "roller-x": { label: "Roller X (U1)", dofs: [true, false, false, false, false, false] },
  "roller-y": { label: "Roller Y (U2)", dofs: [false, true, false, false, false, false] },
  "roller-z": { label: "Roller Z (U3)", dofs: [false, false, true, false, false, false] },
};

export const ZERO_DOF_VALUES: DofValues = [0, 0, 0, 0, 0, 0];
export const DOF_LABELS = ["U1", "U2", "U3", "UR1", "UR2", "UR3"] as const;

export interface FeaBc {
  readonly id: string;
  readonly name: string;
  readonly enabled: boolean;
  readonly preset: BcPreset;
  readonly dofs: DofMask;
  readonly values: DofValues;
  readonly target: FeaTarget;
}

export type FeaLoad =
  | {
      readonly kind: "nodal-force";
      readonly id: string;
      readonly name: string;
      readonly enabled: boolean;
      readonly loadCaseId: string;
      readonly target: FeaTarget;
      /** Force vector in N (`[Fx, Fy, Fz]`). */
      readonly force: Vec3;
      /** Moment vector in N*m (`[Mx, My, Mz]`). */
      readonly moment: Vec3;
      /** `"total"` divides across resolved nodes; `"per-node"` applies full vector to each node. */
      readonly mode: "total" | "per-node";
    }
  | {
      readonly kind: "surface-pressure";
      readonly id: string;
      readonly name: string;
      readonly enabled: boolean;
      readonly loadCaseId: string;
      readonly target: FeaTarget;
      /** Pressure magnitude in Pa (positive = inward normal compression, negative = suction). */
      readonly pressure: number;
    }
  | {
      readonly kind: "surface-traction";
      readonly id: string;
      readonly name: string;
      readonly enabled: boolean;
      readonly loadCaseId: string;
      readonly target: FeaTarget;
      /** Global vector: Pa when `mode === "traction"`, or total N divided by area when `mode === "total-force"`. */
      readonly traction: Vec3;
      readonly mode: "traction" | "total-force";
    }
  | {
      readonly kind: "gravity";
      readonly id: string;
      readonly name: string;
      readonly enabled: boolean;
      readonly loadCaseId: string;
      /** Acceleration vector in m/s^2 (default `[0, 0, -9.81]`). */
      readonly accel: Vec3;
      /** Optional element/cell target; null applies to the entire mesh. */
      readonly target: FeaTarget | null;
    };

export type CouplingType = "kinematic" | "distributing" | "rigid" | "tie";

export interface FeaCoupling {
  readonly id: string;
  readonly name: string;
  readonly enabled: boolean;
  readonly couplingType: CouplingType;
  readonly master: CouplingMaster;
  readonly slave: FeaTarget;
  readonly dofs: DofMask;
}

export interface FeaLoadCase {
  readonly id: string;
  readonly name: string;
  readonly description?: string;
}

export interface FeaMaterial {
  readonly name: string;
  /** Young's modulus in Pa. */
  readonly E: number;
  /** Poisson's ratio (0..0.499). */
  readonly nu: number;
  /** Mass density in kg/m^3. */
  readonly rho: number;
}

export const MATERIAL_PRESETS: Readonly<Record<string, FeaMaterial>> = {
  s355: { name: "STEEL_S355", E: 210e9, nu: 0.3, rho: 7850 },
  s235: { name: "STEEL_S235", E: 210e9, nu: 0.3, rho: 7850 },
  al6061: { name: "AL_6061_T6", E: 69e9, nu: 0.33, rho: 2700 },
};

export interface FeaSetupDoc {
  readonly schema: typeof FEA_SETUP_SCHEMA;
  readonly name: string;
  readonly runId?: string | null;
  readonly build?: string | null;
  readonly updatedAt?: string;
  readonly material: FeaMaterial;
  readonly loadCases: readonly FeaLoadCase[];
  readonly activeLoadCaseId: string;
  readonly bcs: readonly FeaBc[];
  readonly loads: readonly FeaLoad[];
  readonly couplings: readonly FeaCoupling[];
}

export function createEmptyFeaSetupDoc(opts: { name?: string; runId?: string | null; build?: string | null } = {}): FeaSetupDoc {
  const defaultCase: FeaLoadCase = { id: "lc-1", name: "LC1 — Static" };
  return {
    schema: FEA_SETUP_SCHEMA,
    name: opts.name ?? "fea-setup",
    runId: opts.runId ?? null,
    build: opts.build ?? null,
    material: { ...MATERIAL_PRESETS.s355 },
    loadCases: [defaultCase],
    activeLoadCaseId: defaultCase.id,
    bcs: [],
    loads: [],
    couplings: [],
  };
}

/** Match a DOF mask to a named preset (or `"custom"`). */
export function presetForDofs(dofs: DofMask): BcPreset {
  for (const [k, v] of Object.entries(BC_PRESETS) as [Exclude<BcPreset, "custom">, { dofs: DofMask }][]) {
    if (v.dofs.every((b, i) => b === dofs[i])) return k;
  }
  return "custom";
}

/** Human-readable compact summary of a DOF mask, e.g. `"U1,U2,U3"` or `"Fixed"`. */
export function formatDofMask(dofs: DofMask, values?: DofValues): string {
  const active: string[] = [];
  for (let i = 0; i < 6; i++) {
    if (!dofs[i]) continue;
    const v = values?.[i] ?? 0;
    active.push(Math.abs(v) > 1e-12 ? `${DOF_LABELS[i]}=${v}` : DOF_LABELS[i]);
  }
  if (!active.length) return "Free";
  if (dofs.every(Boolean) && (!values || values.every((v) => Math.abs(v) <= 1e-12))) return "Fixed (1-6)";
  if (dofs[0] && dofs[1] && dofs[2] && !dofs[3] && !dofs[4] && !dofs[5] && (!values || values.every((v) => Math.abs(v) <= 1e-12))) return "Pinned (1-3)";
  return active.join(",");
}

/** Short label describing a target before mesh resolution. */
export function formatTargetSummary(target: FeaTarget): string {
  switch (target.kind) {
    case "mesh-node":
      return `${target.nodeIds.length} mesh node${target.nodeIds.length === 1 ? "" : "s"}`;
    case "mesh-element":
      return `${target.elementIds.length} mesh elem${target.elementIds.length === 1 ? "" : "s"}`;
    case "mesh-face":
      return `${target.faces.length} elem face${target.faces.length === 1 ? "" : "s"}`;
    case "geo-face":
      return `${target.ids.length} ${target.source} face${target.ids.length === 1 ? "" : "s"}`;
    case "geo-edge":
      return `${target.ids.length} ${target.source} edge${target.ids.length === 1 ? "" : "s"}`;
    case "geo-vertex":
      return `${target.ids.length} ${target.source} vertex${target.ids.length === 1 ? "" : "es"}`;
    case "geo-cell":
      return `${target.ids.length} ${target.source} ${target.source === "adjusted" ? "bod" : "cell"}${target.ids.length === 1 ? (target.source === "adjusted" ? "y" : "") : target.source === "adjusted" ? "ies" : "s"}`;
  }
}

/** Generate a short unique item id within a collection. */
export function nextFeaItemId(prefix: string, existing: readonly { id: string }[]): string {
  const taken = new Set(existing.map((x) => x.id));
  for (let i = existing.length + 1; ; i++) {
    const id = `${prefix}-${i}`;
    if (!taken.has(id)) return id;
  }
}

/** Parse and validate a serialized `FeaSetupDoc` JSON string or object; throws on invalid schema. */
export function parseFeaSetupDoc(input: string | Record<string, unknown>): FeaSetupDoc {
  const raw = typeof input === "string" ? (JSON.parse(input) as Record<string, unknown>) : input;
  if (!raw || typeof raw !== "object") throw new Error("FEA setup document must be a JSON object");
  if (raw.schema !== FEA_SETUP_SCHEMA) {
    throw new Error(`Unsupported FEA setup schema ${String(raw.schema)}, expected ${FEA_SETUP_SCHEMA}`);
  }
  const base = createEmptyFeaSetupDoc({
    name: typeof raw.name === "string" && raw.name ? raw.name : "fea-setup",
    runId: typeof raw.runId === "string" ? raw.runId : null,
    build: typeof raw.build === "string" ? raw.build : null,
  });
  const loadCases = Array.isArray(raw.loadCases) && raw.loadCases.length > 0 ? (raw.loadCases as FeaLoadCase[]) : base.loadCases;
  const activeLoadCaseId =
    typeof raw.activeLoadCaseId === "string" && loadCases.some((c) => c.id === raw.activeLoadCaseId)
      ? raw.activeLoadCaseId
      : loadCases[0].id;
  const matRaw = raw.material as Partial<FeaMaterial> | undefined;
  const material: FeaMaterial = {
    name: typeof matRaw?.name === "string" && matRaw.name ? matRaw.name : base.material.name,
    E: typeof matRaw?.E === "number" && matRaw.E > 0 ? matRaw.E : base.material.E,
    nu: typeof matRaw?.nu === "number" && matRaw.nu >= 0 && matRaw.nu < 0.5 ? matRaw.nu : base.material.nu,
    rho: typeof matRaw?.rho === "number" && matRaw.rho >= 0 ? matRaw.rho : base.material.rho,
  };
  return {
    schema: FEA_SETUP_SCHEMA,
    name: base.name,
    runId: base.runId,
    build: base.build,
    updatedAt: typeof raw.updatedAt === "string" ? raw.updatedAt : undefined,
    material,
    loadCases,
    activeLoadCaseId,
    bcs: Array.isArray(raw.bcs) ? (raw.bcs as FeaBc[]) : [],
    loads: Array.isArray(raw.loads) ? (raw.loads as FeaLoad[]) : [],
    couplings: Array.isArray(raw.couplings) ? (raw.couplings as FeaCoupling[]) : [],
  };
}

export function serialiseFeaSetupDoc(doc: FeaSetupDoc): string {
  return JSON.stringify({ ...doc, updatedAt: new Date().toISOString() }, null, 2);
}
