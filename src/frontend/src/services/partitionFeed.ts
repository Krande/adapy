// The partition run feed (DEV ONLY, `ada.comms.rest.partition_feed`): the runs a partition
// algorithm writes to the folder `ADA_PARTITION_FEED_DIR` names, listed and served by the local
// viewer under `/api/dev/partition-feed`, and the user's feedback written back as
// `journal/<run_id>/<seq>.json`. Without the env var the routes are not mounted: a 404 means
// "no feed", and the run picker stays hidden.

import { runtime } from "@/runtime/config";
import { authedFetch } from "@/services/api/client";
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