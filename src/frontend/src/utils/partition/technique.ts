// Mesh technique colours, Abaqus CAE's: green structured, yellow sweep, orange cannot be meshed,
// pink free (tet), grey not partitioned. The pipeline says only `sweep` / `free` (+ a reason) and,
// later, `structured`; whether a `free` cell is ORANGE or PINK depends on the mesh options: with
// no tet fallback (`mesh.fallback == "none"`) it cannot be meshed.

/** `rejected`: sweepable, but the mesher left it without elements (quality gate, a conflict with a
 *  neighbour) -- known only from a run's mesh (cellOutcome.ts). */
export type DisplayTechnique = "structured" | "sweep" | "rejected" | "unmeshable" | "free" | "none";

export const TECHNIQUE_COLORS: Readonly<Record<DisplayTechnique, string>> = {
  structured: "#43b047",
  sweep: "#f2d22e",
  rejected: "#c2410c",
  unmeshable: "#f28c28",
  free: "#f08bb8",
  none: "#9aa0a6",
};

export const TECHNIQUE_LABELS: Readonly<Record<DisplayTechnique, string>> = {
  structured: "Structured",
  sweep: "Sweep",
  rejected: "Sweepable, rejected",
  unmeshable: "Cannot be meshed",
  free: "Free (tet)",
  none: "Not partitioned",
};

/** Legend order, as Abaqus lists them. */
export const TECHNIQUE_ORDER: readonly DisplayTechnique[] = ["structured", "sweep", "rejected", "free", "unmeshable", "none"];

/** The colour class of a cell's technique under the mesh options' fallback. */
export function displayTechnique(technique: unknown, fallback: string | undefined): DisplayTechnique {
  switch (technique) {
    case "structured":
      return "structured";
    case "sweep":
      return "sweep";
    case "unmeshed":
      return "unmeshable";
    case "free":
      return !fallback || fallback === "none" ? "unmeshable" : "free";
    default:
      return "none";
  }
}

/** The techniques a user may assign to cells (the journal's `set_technique`). */
export const ASSIGNABLE_TECHNIQUES = ["sweep", "free", "structured", "unmeshed"] as const;
export type AssignableTechnique = (typeof ASSIGNABLE_TECHNIQUES)[number];

/** Counts per display technique, for the legend and the status line. */
export function techniqueCounts(techniques: Iterable<DisplayTechnique>): Record<DisplayTechnique, number> {
  const out: Record<DisplayTechnique, number> = { structured: 0, sweep: 0, rejected: 0, unmeshable: 0, free: 0, none: 0 };
  for (const t of techniques) out[t]++;
  return out;
}

/** `#rrggbb` -> [r, g, b] in 0..1. */
export function hexToRgb(hex: string): [number, number, number] {
  const v = parseInt(hex.replace("#", ""), 16);
  return [((v >> 16) & 255) / 255, ((v >> 8) & 255) / 255, (v & 255) / 255];
}
