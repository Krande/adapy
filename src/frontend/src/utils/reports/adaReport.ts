// A generic findings report (`ada.report@1`) a backend plugin returns from a model action
// (plugin API 1.46.0). Core renders it without knowing what was checked: a status, sections each
// with a counts table, findings that name the model's elements (selectable and coloured in the
// scene), downloads (storage keys) and the earlier runs. No three.js, no React: tested directly.

export type ReportSeverity = "ok" | "info" | "warning" | "error";

export interface ReportStatusSpec {
  label?: string;
  severity: ReportSeverity;
}

export interface ReportFinding {
  id: string;
  status: string;
  kind?: string;
  label?: string;
  detail?: string;
  /** Names the model's element may go by in the scene, most specific first. */
  select?: string[];
}

export interface ReportHistoryEntry {
  id: string;
  label?: string;
  at?: string;
  status?: string;
  user?: string | null;
  /** Another `ada.report@1` document in the scope's storage. */
  report_key?: string | null;
}

export interface ReportSection {
  id: string;
  title: string;
  subtitle?: string;
  status?: string;
  table?: { columns: string[]; rows: { label: string; values: Record<string, number> }[] };
  notes?: string[];
  text?: string;
  findings?: ReportFinding[];
  downloads?: { label: string; key: string }[];
  history?: ReportHistoryEntry[];
}

export interface AdaReport {
  schema: "ada.report@1";
  title: string;
  subtitle?: string;
  status: string;
  created_at?: string;
  statuses?: Record<string, ReportStatusSpec>;
  sections: ReportSection[];
}

export function isAdaReport(x: unknown): x is AdaReport {
  return !!x && typeof x === "object" && (x as { schema?: unknown }).schema === "ada.report@1"
    && Array.isArray((x as { sections?: unknown }).sections);
}

const SEVERITY_OF_STATUS: Record<string, ReportSeverity> = {
  ok: "ok",
  info: "info",
  warning: "warning",
  error: "error",
};

/** How serious `status` is: what the report says, else the status read as a severity, else info. */
export function severityOf(report: Pick<AdaReport, "statuses"> | null, status: string | undefined): ReportSeverity {
  if (!status) return "info";
  return report?.statuses?.[status]?.severity ?? SEVERITY_OF_STATUS[status] ?? "info";
}

/** The scene colour of a finding of that severity (sRGB, as CSS). */
export const SEVERITY_COLOR: Record<ReportSeverity, string> = {
  ok: "#3aa655",
  info: "#3b82f6",
  warning: "#f59e0b",
  error: "#e53935",
};

/** The element names to colour, per colour: every finding of `severities` (errors and warnings by
 *  default), each finding by all the names it may go by. */
export function namesToColour(
  report: AdaReport,
  severities: readonly ReportSeverity[] = ["error", "warning"],
): Map<string, string[]> {
  const out = new Map<string, string[]>();
  for (const s of report.sections) {
    for (const f of s.findings ?? []) {
      const sev = severityOf(report, f.status);
      if (!severities.includes(sev) || !f.select?.length) continue;
      const color = SEVERITY_COLOR[sev];
      const list = out.get(color) ?? [];
      list.push(...f.select);
      out.set(color, list);
    }
  }
  return out;
}

/** Findings of every section, the most serious first, then in the report's order. */
export function rankedFindings(report: AdaReport, section: ReportSection): ReportFinding[] {
  const rank: Record<ReportSeverity, number> = { error: 0, warning: 1, info: 2, ok: 3 };
  return (section.findings ?? [])
    .map((f, i) => ({ f, i }))
    .sort((a, b) => rank[severityOf(report, a.f.status)] - rank[severityOf(report, b.f.status)] || a.i - b.i)
    .map(({ f }) => f);
}

/** The model a scene source stands for, as model actions name it: a procedural model's id or a
 *  stored file's key. */
export function modelRefOf(activeProceduralId: string | null, loadedSourceName: string | null): string | null {
  if (activeProceduralId) return `procedural/${activeProceduralId}`;
  if (loadedSourceName && !loadedSourceName.startsWith("procedural:")) return `file/${loadedSourceName}`;
  return null;
}
