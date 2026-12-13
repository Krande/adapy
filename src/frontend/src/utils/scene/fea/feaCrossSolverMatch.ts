// Cross-solver matching for FEA fields, components (reductions), and analysis steps.
//
// Solvers name the same physical quantity differently (e.g. Abaqus `U` / `S`, Code_Aster
// `DEPL` / `SIEQ_NOEU`, Sestra `DISP` / `G-STRESS`, components `U1`/`UX`/`DX`, `VONMISES`/`VMIS`).
// Pure and renderer-free so both multi-viewport sync and unit tests can use it directly.

import type { FeaManifest, FeaManifestField } from "@/services/viewerApi";
import { mergeCaseSteps } from "./caseSteps";

/** Whether a manifest field can be painted by a result viewport (nodal AFBL or element AFEL). */
export function isRenderableFeaField(field: FeaManifestField): boolean {
  return (!!field.blob && field.support === "nodal") || !!(field.per_type && field.per_type.length > 0);
}

/** Return all renderable fields of a manifest (nodal + element fields). */
export function renderableFeaFields(manifest: FeaManifest | null | undefined): FeaManifestField[] {
  if (!manifest) return [];
  return manifest.fields.filter(isRenderableFeaField);
}

const COMPONENT_GROUPS: readonly (readonly string[])[] = [
  ["MAGNITUDE", "MAG", "ALL", "NORM", "RESULTANT", "RES", "U_MAG", "UTOT"],
  ["X", "UX", "U1", "DX", "TX", "FX", "RF1", "RFX", "RX_T"],
  ["Y", "UY", "U2", "DY", "TY", "FY", "RF2", "RFY", "RY_T"],
  ["Z", "UZ", "U3", "DZ", "TZ", "FZ", "RF3", "RFZ", "RZ_T"],
  ["RX", "UR1", "DRX", "ROTX", "MX", "RM1"],
  ["RY", "UR2", "DRY", "ROTY", "MY", "RM2"],
  ["RZ", "UR3", "DRZ", "ROTZ", "MZ", "RM3"],
  ["VONMISES", "VMIS", "MISES", "VON_MISES", "SIGVM", "SIG_VM", "SEQV", "SVM", "EQV"],
  ["TRESCA", "TRESC"],
  ["PRESSURE", "PRESS", "PRES", "HYDROSTATIC", "P", "SMEAN"],
  ["S11", "SXX", "SIXX", "SX", "SIGXX", "SIG_XX", "E11", "EXX", "EPXX"],
  ["S22", "SYY", "SIYY", "SY", "SIGYY", "SIG_YY", "E22", "EYY", "EPYY"],
  ["S33", "SZZ", "SIZZ", "SZ", "SIGZZ", "SIG_ZZ", "E33", "EZZ", "EPZZ"],
  ["S12", "SXY", "SIXY", "TAU_XY", "SIGXY", "E12", "EXY", "EPXY"],
  ["S13", "SXZ", "SIXZ", "TAU_XZ", "SIGXZ", "E13", "EXZ", "EPXZ"],
  ["S23", "SYZ", "SIYZ", "TAU_YZ", "SIGYZ", "E23", "EYZ", "EPYZ"],
  ["P1", "MAX_PRINCIPAL", "SMAX", "S1", "PRIN1", "PRIN_1", "SIG1"],
  ["P2", "MID_PRINCIPAL", "SMID", "S2", "PRIN2", "PRIN_2", "SIG2"],
  ["P3", "MIN_PRINCIPAL", "SMIN", "S3", "PRIN3", "PRIN_3", "SIG3"],
];

const COMPONENT_GROUP_INDEX = new Map<string, number>();
COMPONENT_GROUPS.forEach((group, idx) => {
  for (const token of group) COMPONENT_GROUP_INDEX.set(token, idx);
});

function normToken(raw: string | null | undefined): string {
  return (raw ?? "").trim().toUpperCase().replace(/[\s\-/.]+/g, "_");
}

function fieldConcept(field: FeaManifestField): string {
  if (field.category && field.category !== "other") return field.category;
  const hay = `${normToken(field.name_canonical)}_${normToken(field.name_native)}`;
  if (/(^|_)(U|DISP|DISPL|DISPLACEMENT|DEPL)($|_)/.test(hay)) return "displacement";
  if (/(^|_)(S|STRESS|SIGM|SIEF|SIEQ|MISES|VMIS|G_STRESS|N_STRESS)($|_)/.test(hay)) return "stress";
  if (/(^|_)(E|STRAIN|EPSI|EPEQ|LE|PE)($|_)/.test(hay)) return "strain";
  if (/(^|_)(RF|REAC|REACTION|FORC)($|_)/.test(hay)) return "reaction";
  if (/(^|_)(TEMP|NT|TEMPERATURE)($|_)/.test(hay)) return "temperature";
  return "other";
}

/** Pick the default component/reduction for a field. */
export function defaultReductionForField(field: FeaManifestField): string {
  const def = field.default_view?.reduction;
  if (def && (def === "magnitude" || field.components.includes(def))) return def;
  if (field.components.includes("ALL")) return "ALL";
  if (field.components.includes("VONMISES")) return "VONMISES";
  if (field.components.includes("VMIS")) return "VMIS";
  if (!field.group_path && field.kind.startsWith("vector")) return "magnitude";
  if (field.components.length >= 3 && field.category === "displacement") return "magnitude";
  return field.components[0] ?? "magnitude";
}

/** Find the best matching field in `targetManifest` for a source field (from another solver).
 *  Returns `null` if no compatible field exists in `targetManifest`. */
export function matchFieldForManifest(
  targetManifest: FeaManifest | null | undefined,
  sourceField: FeaManifestField | null | undefined,
  sourceFieldName?: string | null,
): FeaManifestField | null {
  const candidates = renderableFeaFields(targetManifest);
  if (!candidates.length) return null;

  const srcCanonical = sourceField?.name_canonical ?? sourceFieldName ?? "";
  const srcNative = sourceField?.name_native ?? "";
  const normCanonical = normToken(srcCanonical);
  const normNative = normToken(srcNative);

  // 1. Exact canonical match
  if (srcCanonical) {
    const exact = candidates.find((f) => f.name_canonical === srcCanonical);
    if (exact) return exact;
    const ci = candidates.find((f) => normToken(f.name_canonical) === normCanonical);
    if (ci) return ci;
  }

  // 2. Exact native name match (or canonical <-> native match)
  if (normNative) {
    const nativeHit = candidates.find(
      (f) => normToken(f.name_native) === normNative || normToken(f.name_canonical) === normNative,
    );
    if (nativeHit) return nativeHit;
  }
  if (normCanonical) {
    const revNative = candidates.find((f) => normToken(f.name_native) === normCanonical);
    if (revNative) return revNative;
  }

  // 3. Semantic category / concept match across solvers (Abaqus <-> Code_Aster <-> Sestra)
  if (sourceField) {
    const concept = fieldConcept(sourceField);
    if (concept !== "other") {
      const sameConcept = candidates.filter((f) => fieldConcept(f) === concept);
      if (sameConcept.length === 1) return sameConcept[0];
      if (sameConcept.length > 1) {
        // Prefer same support (nodal vs element), then same surface/group hint, then first
        const sameSupport = sameConcept.filter((f) => f.support === sourceField.support);
        const pool = sameSupport.length ? sameSupport : sameConcept;
        // For stress, prefer a field that carries von Mises / equivalent stress if the source does
        const srcHasVm = sourceField.components.some(
          (c) => COMPONENT_GROUP_INDEX.get(normToken(c)) === COMPONENT_GROUP_INDEX.get("VONMISES"),
        );
        if (srcHasVm) {
          const vmHit = pool.find((f) =>
            f.components.some((c) => COMPONENT_GROUP_INDEX.get(normToken(c)) === COMPONENT_GROUP_INDEX.get("VONMISES")),
          );
          if (vmHit) return vmHit;
        }
        return pool[0];
      }
    }
  }

  return null;
}

/** Find the best matching component/reduction on `targetField` for `sourceReduction`. */
export function matchReductionForField(
  targetField: FeaManifestField,
  sourceReduction: string | null | undefined,
): string {
  const options: string[] = [];
  if (!targetField.group_path && targetField.kind.startsWith("vector")) options.push("magnitude");
  for (const c of targetField.components) {
    if (!options.includes(c)) options.push(c);
  }
  if (!options.length) return "magnitude";
  if (!sourceReduction) return defaultReductionForField(targetField);

  // 1. Exact match
  if (options.includes(sourceReduction)) return sourceReduction;

  // 2. Case/punctuation-insensitive match
  const srcNorm = normToken(sourceReduction);
  const ci = options.find((o) => normToken(o) === srcNorm);
  if (ci) return ci;

  // 3. Cross-solver component synonym match (e.g. U1 <-> DX <-> X, VONMISES <-> VMIS, ALL <-> magnitude)
  const grp = COMPONENT_GROUP_INDEX.get(srcNorm);
  if (grp !== undefined) {
    const syn = options.find((o) => COMPONENT_GROUP_INDEX.get(normToken(o)) === grp);
    if (syn) return syn;
  }

  return defaultReductionForField(targetField);
}

export interface StepMatchHint {
  readonly index: number;
  readonly name?: string | null;
  readonly label?: string | null;
  readonly value?: number | null;
}

/** Extract a matching hint for `stepIndex` from a manifest + field. */
export function stepHintFor(
  manifest: FeaManifest | null | undefined,
  field: FeaManifestField | null | undefined,
  stepIndex: number,
): StepMatchHint {
  const slots = mergeCaseSteps(manifest ?? null, field ?? null);
  const slot = slots[stepIndex];
  const raw = field?.steps?.[stepIndex];
  return {
    index: stepIndex,
    name: slot?.name ?? raw?.name ?? null,
    label: slot?.label ?? raw?.label ?? null,
    value: typeof slot?.value === "number" ? slot.value : typeof raw?.value === "number" ? raw.value : null,
  };
}

/** Find the best matching step index on `targetField` for a source step.
 *  Returns `null` if the target field has no steps. */
export function matchStepForField(
  targetManifest: FeaManifest | null | undefined,
  targetField: FeaManifestField | null | undefined,
  source: StepMatchHint,
): number | null {
  if (!targetField) return null;
  const slots = mergeCaseSteps(targetManifest ?? null, targetField);
  const count = slots.length || targetField.n_steps || targetField.steps?.length || 0;
  if (count <= 0) return null;

  const normName = normToken(source.name);
  const normLabel = normToken(source.label);

  // 1. Exact case/step name match
  if (normName && slots.length) {
    const hit = slots.find((s) => normToken(s.name) === normName);
    if (hit) return hit.slot;
  }

  // 2. Exact label match
  if (normLabel && slots.length) {
    const hit = slots.find((s) => normToken(s.label) === normLabel || normToken(s.name) === normLabel);
    if (hit) return hit.slot;
  }

  // 3. Numeric step value match (load case number, time, or frequency)
  if (typeof source.value === "number" && Number.isFinite(source.value) && slots.length) {
    const tol = Math.max(1e-6, Math.abs(source.value) * 1e-4);
    let bestSlot: number | null = null;
    let bestDiff = Infinity;
    for (const s of slots) {
      if (typeof s.value !== "number" || !Number.isFinite(s.value)) continue;
      const d = Math.abs(s.value - source.value);
      if (d <= tol && d < bestDiff) {
        bestDiff = d;
        bestSlot = s.slot;
      }
    }
    if (bestSlot !== null) return bestSlot;
  }

  // 4. Same step index (clamped to available steps)
  return Math.max(0, Math.min(source.index, count - 1));
}
