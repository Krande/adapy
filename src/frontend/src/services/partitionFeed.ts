// The partition run feed (DEV ONLY, `ada.comms.rest.partition_feed`): the runs a partition
// algorithm writes to the folder `ADA_PARTITION_FEED_DIR` names, listed and served by the local
// viewer under `/api/dev/partition-feed`, and the user's feedback written back as
// `journal/<run_id>/<seq>.json`. Without the env var the routes are not mounted: a 404 means
// "no feed", and the run picker stays hidden.

import { runtime } from "@/runtime/config";
import { authedFetch, type ScopeUrl } from "@/services/api/client";
import { parseExcludes, type ExcludesChange, type ExcludesDoc } from "@/utils/partition/excludes";

export interface FeedRun {
  readonly run_id: string;
  readonly finished_at: string;
  readonly files: readonly string[];
  readonly coverage?: number;
  readonly cells?: number;
  readonly unmeshed?: number;
  readonly failed_stages?: number;
  /** report.json `scope`: a run over a subset of the input bodies says so. */
  readonly scope?: { readonly kind?: string; readonly n_bodies?: number; readonly n_input_bodies?: number; readonly n_eligible_bodies?: number; readonly excludes_applied?: boolean; readonly n_excluded?: number };
  /** report.json `bodies`, counted: every input body, and the ones the run ignored. */
  readonly bodies?: { readonly total: number; readonly excluded: number };
  /** The scope whose storage holds the run (a selection opened in FEA Studio), when it is not one
   *  of the feed's: its export comes from there (`storedRun`). */
  readonly storedIn?: ScopeUrl;
}

/** A partition run in a scope's storage, by the key it is opened under
 *  (`partitionRunOpenInput`): its id, or null for any other partition. */
export function storedRunId(key: string | null | undefined): string | null {
  return /^_derived\/fem_partition\/([^/]+)\/partition\.json$/.exec(key ?? "")?.[1] ?? null;
}

/** The finished run `runId` in `scope`'s storage; null when it is not there. */
export async function storedRun(scope: ScopeUrl, runId: string): Promise<FeedRun | null> {
  const r = await authedFetch(runUrl(runId, scope));
  if (!r.ok) return null;
  const { files } = (await r.json()) as { files: string[] };
  return { run_id: runId, finished_at: "", files, storedIn: scope };
}

/** "Download input as STEP / IFC / ACIS (.sat)": the formats, and the file the export of every
 *  body (the ignored ones too) needs in the run. */
export type InputExportFormat = "step" | "ifc" | "sat";
export const INPUT_ALL_FILE = "input_all.step";
export const PARTITION_SAT_FILE = "partition.sat";
export const PARTITION_STEP_FILE = "partition.step";

/** The run's partition input and ignored bodies, counted (null when the run does not say). */
export function inputCounts(run: Pick<FeedRun, "bodies" | "scope">): { plates: number | null; ignored: number | null } {
  if (run.bodies) return { plates: run.bodies.total - run.bodies.excluded, ignored: run.bodies.excluded };
  return { plates: run.scope?.n_eligible_bodies ?? run.scope?.n_bodies ?? null, ignored: null };
}

/** "52 plates, 242 ignored". */
export function inputCountsText(run: Pick<FeedRun, "bodies" | "scope">): string {
  const { plates, ignored } = inputCounts(run);
  const parts = [plates !== null ? `${plates} plate${plates === 1 ? "" : "s"}` : null, ignored !== null ? `${ignored} ignored` : null];
  return parts.filter(Boolean).join(", ");
}

/** Why the ignored bodies cannot be included, or null when they can. */
export function includeIgnoredBlocked(run: Pick<FeedRun, "files">): string | null {
  return run.files.includes(INPUT_ALL_FILE) ? null : `This run has no exact geometry for its ignored bodies (no ${INPUT_ALL_FILE})`;
}

/** Why the partitioned cellular ACIS export is unavailable, or null when it can be built. */
export function partitionedExportBlocked(run: Pick<FeedRun, "files">): string | null {
  return run.files.includes(PARTITION_SAT_FILE) || run.files.includes(PARTITION_STEP_FILE)
    ? null
    : `This run has no partitioned geometry (no ${PARTITION_SAT_FILE} or ${PARTITION_STEP_FILE})`;
}

/** "adjusted": the bodies after the algorithmic adjustments, as partitioned; "raw": as given;
 *  "partitioned": non-manifold cellular ACIS (.sat) model with all cells intact for CAE. */
export type InputExportGeometry = "adjusted" | "raw" | "partitioned";

export function inputExportUrl(runId: string, format: InputExportFormat, includeIgnored: boolean, geometry: InputExportGeometry = "adjusted", storedIn?: ScopeUrl): string {
  const effectiveFormat: InputExportFormat = geometry === "partitioned" ? "sat" : format;
  const effectiveIgnored = geometry === "partitioned" ? "exclude" : includeIgnored ? "include" : "exclude";
  const q = new URLSearchParams({ format: effectiveFormat, ignored: effectiveIgnored, geometry });
  return `${runUrl(runId, storedIn)}/export?${q}`;
}

/** The export's file name, as the server names it. */
export function inputExportName(runId: string, format: InputExportFormat, includeIgnored: boolean, geometry: InputExportGeometry = "adjusted"): string {
  if (geometry === "partitioned" || format === "sat") return `${runId}_partitioned_cells.sat`;
  return `${runId}_input_${geometry}${includeIgnored ? "_with_ignored" : ""}.${format}`;
}

/** The exported bodies' health (`.../export/check`): the count, then body names per issue. */
export interface InputExportCheck {
  readonly bodies: number;
  readonly cells?: number;
  readonly shared_internal_faces?: number;
  readonly boundary_faces?: number;
  readonly faceted: readonly string[];
  readonly invalid: readonly string[];
  readonly surfaces: readonly string[];
  readonly short_edges?: readonly string[];
  readonly duplicate_faces?: readonly string[];
  readonly edge_gaps?: readonly string[];
  /** The model's largest side in the download, metres: shows the scale (a node is metres across). */
  readonly extent_m?: number;
  /** "report": the issue lists are the publisher's own (`report.json` `input_validity`). */
  readonly source?: string;
  readonly geometry?: InputExportGeometry;
  /** Adjusted only: the geometric adjustments in it (algorithmic plus the user's own journal edits;
   *  mesh-only ones left out) and the largest move (m), from `report.json`. */
  readonly adjustments?: {
    readonly count: number;
    readonly algorithmic?: number;
    readonly user?: number;
    readonly largest_move_m: number;
  } | null;
}

/** "197 adjustments (185 algorithmic, 12 from your edits), largest 25.7 mm", or "" when there is
 *  nothing to tell. The split is shown only when some came from the user's edits. */
export function adjustmentsText(c: Pick<InputExportCheck, "adjustments">): string {
  const a = c.adjustments;
  if (!a) return "";
  const user = a.user ?? 0;
  const split = user ? ` (${a.algorithmic ?? a.count - user} algorithmic, ${user} from your edit${user === 1 ? "" : "s"})` : "";
  return `${a.count} adjustment${a.count === 1 ? "" : "s"}${split}${a.count ? `, largest ${(a.largest_move_m * 1000).toFixed(1)} mm` : ""}`;
}

/** "N bodies; K faceted (names); J invalid (names)..." -- only the issues there are. */
export function inputCheckText(c: InputExportCheck): string {
  const size = c.extent_m ? `, ${c.extent_m < 0.1 ? `${(c.extent_m * 1000).toFixed(1)} mm` : `${c.extent_m.toFixed(1)} m`} across` : "";
  if (c.geometry === "partitioned" && typeof c.cells === "number") {
    const shared = typeof c.shared_internal_faces === "number" ? ` (${c.shared_internal_faces} shared internal faces)` : "";
    return `${c.cells} cell${c.cells === 1 ? "" : "s"}${shared}${size} — ACIS cellular topology for CAE`;
  }
  const list = (n: readonly string[]) => (n.length > 6 ? `${n.slice(0, 6).join(", ")}, +${n.length - 6}` : n.join(", "));
  const issue = (names: readonly string[] | undefined, what: string) => (names?.length ? `${names.length} ${what} (${list(names)})` : "");
  const text = [
    `${c.bodies} bod${c.bodies === 1 ? "y" : "ies"}${size}`,
    issue(c.faceted, "faceted"),
    issue(c.invalid, "invalid"),
    issue(c.surfaces, "surfaces only"),
    issue(c.short_edges, "with edges below tolerance"),
    issue(c.edge_gaps, "with edge gaps above tolerance"),
    issue(c.duplicate_faces, "with repeated faces"),
  ]
    .filter(Boolean)
    .join("; ");
  return c.source === "report" ? `${text} (the run's own check)` : text;
}

export async function fetchInputExportCheck(runId: string, includeIgnored: boolean, geometry: InputExportGeometry = "adjusted", storedIn?: ScopeUrl): Promise<InputExportCheck> {
  const q = new URLSearchParams({ ignored: includeIgnored ? "include" : "exclude", geometry });
  const r = await authedFetch(`${runUrl(runId, storedIn)}/export/check?${q}`);
  if (!r.ok) {
    let detail = `${r.status}`;
    try {
      detail = ((await r.json()) as { detail?: string }).detail ?? detail;
    } catch {
      /* not JSON */
    }
    throw new Error(detail);
  }
  return (await r.json()) as InputExportCheck;
}

/** Fetch the export and hand it to the browser as a download; returns the file name. */
export async function downloadInputExport(runId: string, format: InputExportFormat, includeIgnored: boolean, geometry: InputExportGeometry = "adjusted", storedIn?: ScopeUrl): Promise<string> {
  const r = await authedFetch(inputExportUrl(runId, format, includeIgnored, geometry, storedIn));
  if (!r.ok) {
    let detail = `${r.status}`;
    try {
      detail = ((await r.json()) as { detail?: string }).detail ?? detail;
    } catch {
      /* not JSON */
    }
    throw new Error(`export ${runId}: ${detail}`);
  }
  const name = /filename="([^"]+)"/.exec(r.headers.get("Content-Disposition") ?? "")?.[1] ?? inputExportName(runId, format, includeIgnored, geometry);
  const url = URL.createObjectURL(await r.blob());
  const a = document.createElement("a");
  a.href = url;
  a.download = name;
  document.body.appendChild(a);
  a.click();
  a.remove();
  window.setTimeout(() => URL.revokeObjectURL(url), 10_000);
  return name;
}

/** `report.json`: every field optional. */
export interface FeedReport {
  readonly coverage?: number;
  readonly stages?: readonly { stage?: string; ok?: boolean; message?: string; stats?: Record<string, unknown> }[];
  readonly cells?: readonly { id: number; status?: string; reason?: string }[];
  /** "unified": partition.json cells, report.json cells and mesh.vol.bin blocks all use the
   *  topology's cell ids (older runs number them by the partition, mapped by `attrs.partition_id`). */
  readonly cell_ids?: string | { readonly space?: string; readonly unified?: boolean };
  /** A run over a subset of the input bodies (`runScope.ts`). */
  readonly scope?: FeedRun["scope"];
  /** The excludes rules the run applied, each with the bodies it `resolved` to. */
  readonly excludes?: unknown;
  /** Per input body: what the run did with it ("excluded", "dropped", ...). */
  readonly bodies?: readonly { name: string; status?: string; reason?: string }[];
  readonly quality?: Record<string, unknown>;
  /** Crevice fills: bodies, locator, width, added_volume, status filled | skipped, reason. */
  readonly crevices?: readonly Record<string, unknown>[];
}

/** Whether a run's cell ids are the topology's everywhere (`cell_ids: "unified"`, or
 *  `{space: "topology", unified: true}`). */
export function unifiedCellIds(report: Pick<FeedReport, "cell_ids"> | null | undefined): boolean {
  const c = report?.cell_ids;
  return c === "unified" || (typeof c === "object" && c !== null && (c.unified === true || c.space === "topology"));
}

/** What one save sends back (the server adds schema, run id, time and user). */
export interface FeedFeedback {
  readonly build: string;
  readonly journal: readonly unknown[];
  readonly notes: readonly { entity: string; kind: string; id: number | string; locator: unknown; text: string }[];
  readonly reference: string;
}

/** How often the run list is polled for new runs. */
export const FEED_POLL_MS = 15_000;

/** The key a feed run is opened under (the owner of its refs). */
export const feedKey = (runId: string) => `feed:${runId}`;
export const feedRunOf = (key: string | null | undefined): string | null => (key && key.startsWith("feed:") ? key.slice(5) : null);

const base = () => `${runtime.apiBase()}/dev/partition-feed`;

/** Where a run is served: the feed, or the scope whose storage holds it. */
const runUrl = (runId: string, storedIn?: ScopeUrl) =>
  storedIn === undefined
    ? `${base()}/runs/${encodeURIComponent(runId)}`
    : `${runtime.apiBase()}/scopes/${encodeURIComponent(storedIn)}/fem/partition-runs/${encodeURIComponent(runId)}`;

/** The runs, newest first; null when there is no feed (the routes are not mounted). */
export async function listFeedRuns(): Promise<FeedRun[] | null> {
  const r = await authedFetch(base());
  if (r.status === 404) return null;
  if (!r.ok) throw new Error(`partition feed: ${r.status}`);
  const body = (await r.json()) as { runs?: FeedRun[] };
  return body.runs ?? [];
}

export async function feedFile(runId: string, name: string): Promise<ArrayBuffer | null> {
  const r = await authedFetch(`${base()}/runs/${encodeURIComponent(runId)}/${encodeURIComponent(name)}`);
  if (r.status === 404) return null;
  if (!r.ok) throw new Error(`partition feed ${runId}/${name}: ${r.status}`);
  return r.arrayBuffer();
}

export async function feedJson<T>(runId: string, name: string): Promise<T | null> {
  const b = await feedFile(runId, name);
  return b ? (JSON.parse(new TextDecoder().decode(b)) as T) : null;
}

export async function postFeedback(runId: string, body: FeedFeedback): Promise<{ seq: number; path: string }> {
  const r = await authedFetch(`${base()}/runs/${encodeURIComponent(runId)}/journal`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
  if (!r.ok) throw new Error(`partition feed journal: ${r.status}`);
  return (await r.json()) as { seq: number; path: string };
}

/** The runs in `next` not in `known` (by id), newest first. */
export function newRuns(known: readonly FeedRun[] | null, next: readonly FeedRun[]): FeedRun[] {
  const ids = new Set((known ?? []).map((r) => r.run_id));
  return next.filter((r) => !ids.has(r.run_id));
}

/** `93 %`, or an em dash. */
export function fmtCoverage(c: number | undefined): string {
  return typeof c === "number" && Number.isFinite(c) ? `${Math.round(c * 1000) / 10} %` : "—";
}

/** The run before `runId` in a newest-first list, if any. */
export function previousRun(runs: readonly FeedRun[], runId: string): FeedRun | null {
  const i = runs.findIndex((r) => r.run_id === runId);
  return i >= 0 && i + 1 < runs.length ? runs[i + 1] : null;
}

/** The feed's `excludes.json`; null when there is no feed. */
export async function getExcludes(): Promise<ExcludesDoc | null> {
  const r = await authedFetch(`${base()}/excludes`);
  if (r.status === 404) return null;
  if (!r.ok) throw new Error(`partition feed excludes: ${r.status}`);
  return parseExcludes(await r.json());
}

/** Merge a change into the latest `excludes.json` on the server; answers the new document. */
export async function putExcludes(change: ExcludesChange): Promise<ExcludesDoc> {
  const r = await authedFetch(`${base()}/excludes`, { method: "PUT", headers: { "Content-Type": "application/json" }, body: JSON.stringify(change) });
  if (!r.ok) throw new Error(`partition feed excludes: ${r.status}`);
  return parseExcludes(await r.json());
}

/** Read a saved FEA setup (`fea_setup.json`) for `runId`; null when absent (404). */
export async function getFeaSetup(runId: string): Promise<Record<string, unknown> | null> {
  const r = await authedFetch(`${base()}/runs/${encodeURIComponent(runId)}/fea-setup`);
  if (r.status === 404) return null;
  if (!r.ok) throw new Error(`partition feed fea-setup: ${r.status}`);
  return (await r.json()) as Record<string, unknown>;
}

/** Save an `ada.hexpipe/fea-setup@1` document beside `runId`. */
export async function putFeaSetup(runId: string, body: Record<string, unknown>): Promise<{ path: string }> {
  const r = await authedFetch(`${base()}/runs/${encodeURIComponent(runId)}/fea-setup`, {
    method: "PUT",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
  if (!r.ok) throw new Error(`partition feed fea-setup save: ${r.status}`);
  return (await r.json()) as { path: string };
}

/** Read the latest FEA solve summary (metrics + uploaded .odb/.rmed storage keys) for `runId`; null when absent. */
export async function getFeaSolveSummary(runId: string): Promise<Record<string, unknown> | null> {
  const r = await authedFetch(`${base()}/runs/${encodeURIComponent(runId)}/fea-solve-summary`);
  if (r.status === 404) return null;
  if (!r.ok) throw new Error(`partition feed fea-solve-summary: ${r.status}`);
  return (await r.json()) as Record<string, unknown>;
}