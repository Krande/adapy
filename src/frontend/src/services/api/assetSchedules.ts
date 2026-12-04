// Provider change checks and provider-declared schedules -- the `asset_schedules` key of the
// asset-provider seam (`ada/comms/rest/routes/asset_schedules.py`).
//
//   scope routes  -- the Sources tab: run a check now, list runs, read one run's changed nodes
//   admin routes  -- Admin -> Providers -> Scheduled jobs: every value is a choice the server
//                    offered, and the server re-checks each one; nothing here sends free text.

import { runtime } from "@/runtime/config";

import { authedFetch, jsonOrThrow, type ScopeUrl } from "./client";

export type ChangeAction = "added" | "modified" | "deleted" | "changed" | "unknown";

/** One change-check run (`asset_change_runs`). `status` is `queued` until the job has finished
 *  and the server has copied its `asset_changes` headline in. */
export interface ChangeRun {
  id: string;
  scope: string;
  provider: string;
  collection: string;
  plugin_id: string;
  schedule_id: string | null;
  job_id: string | null;
  requested_by: string | null;
  requested_via: "schedule" | "user";
  status: "queued" | "done" | "error";
  created_at: string | null;
  finished_at: string | null;
  stale: boolean | null;
  up_to_date: boolean | null;
  message: string | null;
  counts: Partial<Record<"added" | "modified" | "deleted" | "unknown", number>> | null;
  users: string[];
  since: string | null;
  checked_at: string | null;
  has_items: boolean;
  error: string | null;
}

/** One changed node (`ada.assets/change-items@1`). `node` is its id in the published tree, or
 *  null for something the provider reports that is not published yet. */
export interface ChangeItem {
  node: string | null;
  action: ChangeAction;
  changed_at: string | null;
  changed_by: string | null;
  name: string | null;
  detail: string | null;
  ref?: string | null;
}

export interface ScheduleChoice {
  value: unknown;
  label: string;
}

export interface ScheduleSetting {
  name: string;
  type: string;
  title: string;
  description: string | null;
  default: unknown;
  source: "enum" | "spec" | "change_users";
  choices?: ScheduleChoice[];
  /** An enum a schedule holds SEVERAL of (a list): rendered as checkboxes, sent as a list. */
  multiple?: boolean;
  /** Core's own setting (e.g. an apply-changes entry's `missing_full_export`), not the provider's:
   *  never sent to its job, and its empty choice means core's `default`, not the provider's. */
  core?: boolean;
}

export interface ProviderScheduleJob {
  id: string;
  /** `sweep`: every collection the provider offers, one job each, each published
   *  (`routes/asset_sweeps.py`). Its schedule names no collection.
   *  `apply-changes`: one collection, or ALL (an empty collection, driven like a sweep), keeping
   *  the provider store current with what changed since a per-collection cursor. */
  kind: "change-check" | "job" | "sweep" | "apply-changes" | "geometry-compare";
  label: string;
  description: string | null;
  settings: ScheduleSetting[];
  /** What the provider calls its collections, plural ("projects"); the "All ..." option reads it. */
  collections_label?: string;
}

export interface ProviderSchedules {
  provider: string;
  plugin_id: string;
  collections: string[];
  jobs: ProviderScheduleJob[];
  /** Per-collection choices an admin may pin (`[{option, label, collections: {c: {default,
   *  choices}}}]`); read through `parseCollectionChoiceDecls`. Absent on an older API. */
  collection_choices?: unknown;
}

export interface ProviderSchedule {
  id: string;
  provider: string;
  job: string;
  kind: string | null;
  /** `providers` for a provider schedule: its jobs always run in the provider store. */
  scope?: string;
  collection: string | null;
  frequency: string | null;
  settings: Record<string, unknown>;
  enabled: boolean;
  declared: boolean;
  last_fired_at: string | null;
  next_fire_at: string | null;
  last_skipped_reason: string | null;
  last_job_id: string | null;
  last_run: ChangeRun | null;
  /** An `apply-changes` row: where each collection's "since" stands (`asset_apply_cursors`). */
  cursors?: Record<string, ApplyCursor>;
}

/** One collection's apply-changes cursor: the provider's opaque `next_cursor` and when core applied it. */
export interface ApplyCursor {
  cursor: string | null;
  applied_at: string | null;
}

export interface LegacyPluginSchedule {
  id: string;
  name: string;
  cron_expr: string;
  scope: string;
  plugin_id: string;
  options: Record<string, unknown>;
  enabled: boolean;
  last_fired_at: string | null;
}

export interface AssetSchedulesListing {
  providers: ProviderSchedules[];
  frequencies: { id: string; label: string; cron: string }[];
  schedules: ProviderSchedule[];
  legacy: LegacyPluginSchedule[];
}

/** What one collection of a sweep took. The provider's own phases (`provider`, e.g. `login_ms`,
 *  `export_ms`, `stage_ms`) and core's publish phases (`publish`: `derive_ms`, `write_ms`, ...) are
 *  as each summary reported them; the rest is wall-clock the API measured. */
export interface SweepItemTimings {
  queued_ms?: number;
  fetch_ms?: number;
  publish_ms?: number;
  total_ms?: number;
  provider?: Record<string, number>;
  login?: { mode?: string };
  publish?: Record<string, number>;
}

export interface SweepItem {
  position: number;
  collection: string;
  /** `excluded`: ticked off -- by the provider's default list or while the sweep ran -- and not run. */
  /** `no_full_export`: an apply-changes item left out because the provider store holds no full
   *  export of the collection yet -- not asked for changes, no cursor. */
  status:
    | "pending"
    | "excluded"
    | "fetching"
    | "publishing"
    | "done"
    | "unchanged"
    | "nothing"
    | "error"
    | "skipped"
    | "no_full_export"
    // Another run of the provider is working on this collection: `waiting` until it is free (the
    // message names that run), `busy` when it was still held after the wait.
    | "waiting"
    | "busy";
  fetch_job_id: string | null;
  publish_job_id: string | null;
  revision: string | null;
  message: string | null;
  error: string | null;
  timings: SweepItemTimings;
  /** Live, for an item in flight only: its job's queue status, stage and progress (0..1). */
  job_status?: string;
  stage?: string | null;
  progress?: number | null;
  /** An apply-changes run's per-collection answer (`ada.assets/apply-changes@1`, plus how each
   *  staging role was applied); absent on a sweep's item. Read through `applyChangesOf`. */
  apply_changes?: Record<string, unknown> | null;
  /** An apply-changes item's publish outcome per staging role, beside `apply_changes`. */
  roles?: Record<string, unknown> | null;
  /** A multi-target sweep item (`targets_setting`): each ticked target's outcome -- `{status,
   *  revision?, message?, error?, subjects?, timings}` -- in the order they ran. Read through
   *  `sweepTargetsOf`. */
  targets?: Record<string, unknown> | null;
  /** The per-collection picks this item's provider job was SENT (`{option: value}`); `{}` when the
   *  worker chose itself. Absent when the provider declares no such choice. */
  collection_choices?: Record<string, unknown> | null;
  /** The collection's own settings from the sweep defaults that this item ran with, over the
   *  run's (`{setting: value}`). Absent when it had none. */
  collection_settings?: Record<string, unknown> | null;
  /** "Pre-build meshes": `{subjects, cached, built, failed, skipped, ms, reason?, note?, errors?}`.
   *  Read through `prebuildOf`. */
  prebuild?: Record<string, unknown> | null;
  started_at: string | null;
  finished_at: string | null;
}

/** One sweep (`asset_sweep_runs`). `items` only on a single run's read; `counts` (items by status)
 *  only on the listing. `interrupted`: the API process driving it is gone. */
export interface SweepRun {
  id: string;
  scope?: string;
  provider: string;
  plugin_id: string;
  job: string;
  settings: Record<string, unknown>;
  schedule_id: string | null;
  requested_by: string | null;
  /** `apply-changes`: the full project export an apply-changes run queued for what it left out. */
  requested_via: "schedule" | "user" | "apply-changes" | (string & {});
  status: "running" | "done" | "error" | "cancelled" | "interrupted";
  /** Run-level notes: an apply-changes run names every collection it left out for want of a full
   *  export, and a full export it could not queue. Absent on an older API. */
  warnings?: string[];
  /** Run-level facts: an apply-changes run's `queued_full_exports: {run_id, collections}`; the
   *  queued run's `apply_changes_run_id`. */
  summary?: Record<string, unknown>;
  total: number;
  created_at: string | null;
  heartbeat_at: string | null;
  finished_at: string | null;
  error: string | null;
  /** A skip of the item at this position, asked for and not yet carried out. Absent on an older
   *  API. A skipped item ends `skipped` with the message "skipped by <user>". */
  skip_position?: number | null;
  /** Resumes after its driver was lost (a restart): every one, and the automatic ones (an API
   *  instance adopting it) since the last manual one; the latest, and who -- a user, or
   *  `auto: <instance>`. Absent on an older API. */
  resumed_count?: number;
  auto_resumed_count?: number;
  last_resumed_at?: string | null;
  last_resumed_by?: string | null;
  counts?: Partial<Record<SweepItem["status"], number>>;
  items?: SweepItem[];
}

function scopeBase(scope: ScopeUrl): string {
  return `${runtime.apiBase()}/scopes/${encodeURIComponent(scope)}/asset-changes`;
}

function json(method: string, body: unknown): RequestInit {
  return { method, headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) };
}

export const assetSchedulesApi = {
  /** Run a provider's change check for one collection now. */
  async checkAssetChanges(scope: ScopeUrl, provider: string, collection: string): Promise<ChangeRun> {
    const r = await authedFetch(`${scopeBase(scope)}/check`, json("POST", { provider, collection }));
    return jsonOrThrow(r, "checkAssetChanges");
  },

  /** This scope's change-check runs, newest first. */
  async listAssetChangeRuns(
    scope: ScopeUrl,
    filter: { provider?: string; collection?: string; limit?: number } = {},
  ): Promise<ChangeRun[]> {
    const q = new URLSearchParams();
    if (filter.provider) q.set("provider", filter.provider);
    if (filter.collection) q.set("collection", filter.collection);
    if (filter.limit) q.set("limit", String(filter.limit));
    const r = await authedFetch(`${scopeBase(scope)}/runs${q.toString() ? `?${q}` : ""}`);
    return (await jsonOrThrow<{ runs: ChangeRun[] }>(r, "listAssetChangeRuns")).runs;
  },

  /** One run's changed nodes. */
  async assetChangeRunItems(scope: ScopeUrl, runId: string): Promise<{ run: ChangeRun; items: ChangeItem[] }> {
    const r = await authedFetch(`${scopeBase(scope)}/runs/${encodeURIComponent(runId)}/items`);
    return jsonOrThrow(r, "assetChangeRunItems");
  },

  async adminAssetSchedules(): Promise<AssetSchedulesListing> {
    const r = await authedFetch(`${runtime.apiBase()}/admin/asset-schedules`);
    return jsonOrThrow(r, "adminAssetSchedules");
  },

  /** Each setting's choices for one job and collection. */
  async adminAssetScheduleChoices(
    provider: string,
    job: string,
    collection: string,
  ): Promise<Record<string, ScheduleChoice[]>> {
    const q = new URLSearchParams({ provider, job, collection });
    const r = await authedFetch(`${runtime.apiBase()}/admin/asset-schedules/choices?${q}`);
    return (await jsonOrThrow<{ settings: Record<string, ScheduleChoice[]> }>(r, "adminAssetScheduleChoices")).settings;
  },

  async adminCreateAssetSchedule(body: {
    provider: string;
    job: string;
    collection: string | null;
    frequency: string;
    settings: Record<string, unknown>;
    enabled?: boolean;
  }): Promise<unknown> {
    const r = await authedFetch(`${runtime.apiBase()}/admin/asset-schedules`, json("POST", body));
    return jsonOrThrow(r, "adminCreateAssetSchedule");
  },

  async adminUpdateAssetSchedule(
    id: string,
    body: { frequency?: string; settings?: Record<string, unknown>; enabled?: boolean },
  ): Promise<unknown> {
    const r = await authedFetch(
      `${runtime.apiBase()}/admin/asset-schedules/${encodeURIComponent(id)}`,
      json("PATCH", body),
    );
    return jsonOrThrow(r, "adminUpdateAssetSchedule");
  },

  async adminDeleteAssetSchedule(id: string): Promise<unknown> {
    const r = await authedFetch(`${runtime.apiBase()}/admin/asset-schedules/${encodeURIComponent(id)}`, {
      method: "DELETE",
    });
    return jsonOrThrow(r, "adminDeleteAssetSchedule");
  },

  /** Run a provider's sweep once, now -- the same choices a schedule of it is made from. */
  async adminStartAssetSweep(body: {
    provider: string;
    job: string;
    settings: Record<string, unknown>;
    /** An `apply-changes` run of ONE collection; omitted, every collection the provider offers. */
    collection?: string;
    /** Only these collections (the provider's default exclusions then do not apply). */
    collections?: string[];
    /** A full export (a `sweep`) of only the collections the store holds no full export of yet:
     *  core narrows the collections run (named, or every one offered) and refuses when none is left. */
    only_missing_full_export?: boolean;
    /** The apply-changes run this export is for: core links the two (its `queued_full_exports`). */
    apply_changes_run_id?: string;
  }): Promise<SweepRun> {
    const r = await authedFetch(`${runtime.apiBase()}/admin/asset-sweeps`, json("POST", body));
    return jsonOrThrow(r, "adminStartAssetSweep");
  },

  /** Forget one collection's apply-changes cursor: its next run is a baseline again (records where
   *  "since" starts, applies nothing). */
  async adminResetAssetApplyCursor(provider: string, collection: string): Promise<unknown> {
    const q = new URLSearchParams({ provider, collection });
    const r = await authedFetch(`${runtime.apiBase()}/admin/asset-apply-cursors?${q}`, { method: "DELETE" });
    return jsonOrThrow(r, "adminResetAssetApplyCursor");
  },

  async adminAssetSweeps(provider?: string, limit = 10): Promise<SweepRun[]> {
    const q = new URLSearchParams({ limit: String(limit) });
    if (provider) q.set("provider", provider);
    const r = await authedFetch(`${runtime.apiBase()}/admin/asset-sweeps?${q}`);
    return (await jsonOrThrow<{ runs: SweepRun[] }>(r, "adminAssetSweeps")).runs;
  },

  async adminAssetSweep(id: string): Promise<SweepRun> {
    const r = await authedFetch(`${runtime.apiBase()}/admin/asset-sweeps/${encodeURIComponent(id)}`);
    return jsonOrThrow(r, "adminAssetSweep");
  },

  async adminCancelAssetSweep(id: string): Promise<unknown> {
    const r = await authedFetch(
      `${runtime.apiBase()}/admin/asset-sweeps/${encodeURIComponent(id)}/cancel`,
      json("POST", {}),
    );
    return jsonOrThrow(r, "adminCancelAssetSweep");
  },

  /** Go on with an `interrupted` sweep under a new driver: what finished is kept, the collections
   *  that were in flight (`resumed`) run again, the rest run as they would have. 409 when it is not
   *  interrupted, its provider is offline, or another sweep of it is running. */
  async adminResumeAssetSweep(id: string): Promise<SweepRun & { resumed: string[] }> {
    const r = await authedFetch(
      `${runtime.apiBase()}/admin/asset-sweeps/${encodeURIComponent(id)}/resume`,
      json("POST", {}),
    );
    return jsonOrThrow(r, "adminResumeAssetSweep");
  },

  /** Give up on the collection the sweep is on and carry on with the next one. `position` is the
   *  item the caller SAW running: the server refuses (409) when the sweep has moved on since, so a
   *  late click never skips the collection after the one meant. */
  async adminSkipAssetSweepItem(id: string, position: number | null): Promise<{ skip_requested: number }> {
    const q = position == null ? "" : `?position=${position}`;
    const r = await authedFetch(
      `${runtime.apiBase()}/admin/asset-sweeps/${encodeURIComponent(id)}/skip${q}`,
      json("POST", {}),
    );
    return jsonOrThrow(r, "adminSkipAssetSweepItem");
  },

  /** Run a failed (or busy, or skipped) collection of a sweep again. A running sweep takes it up
   *  once a lane is free; a finished one is reopened (`reopened`). 409 when the item cannot be
   *  re-queued: not failed, the sweep cancelled or interrupted, or its provider offline. */
  async adminRequeueAssetSweepItem(
    id: string,
    position: number,
  ): Promise<{ requeued: number; collection: string; reopened: boolean }> {
    const r = await authedFetch(
      `${runtime.apiBase()}/admin/asset-sweeps/${encodeURIComponent(id)}/items/${position}/requeue`,
      json("POST", {}),
    );
    return jsonOrThrow(r, "adminRequeueAssetSweepItem");
  },

  /** Tick a collection the running sweep has not reached on (`run: true`) or off. 409 once the
   *  sweep has reached it. */
  async adminSetAssetSweepItemRun(id: string, position: number, run: boolean): Promise<{ status: string }> {
    const r = await authedFetch(
      `${runtime.apiBase()}/admin/asset-sweeps/${encodeURIComponent(id)}/items/${position}`,
      json("PATCH", { run }),
    );
    return jsonOrThrow(r, "adminSetAssetSweepItemRun");
  },

  /** A provider's default sweep list: every collection it offers, and which new sweeps leave out. */
  async adminAssetSweepDefaults(provider: string): Promise<SweepDefaults> {
    const q = new URLSearchParams({ provider });
    const r = await authedFetch(`${runtime.apiBase()}/admin/asset-sweeps/defaults?${q}`);
    return jsonOrThrow(r, "adminAssetSweepDefaults");
  },

  /** Save the default list; `collectionSettings`, when given, replaces the per-collection settings
   *  (left out, the saved ones are kept). */
  async adminSetAssetSweepDefaults(
    provider: string,
    excluded: string[],
    collectionSettings?: CollectionSettings,
  ): Promise<SweepDefaults> {
    const body = collectionSettings === undefined
      ? { provider, excluded }
      : { provider, excluded, collection_settings: collectionSettings };
    const r = await authedFetch(`${runtime.apiBase()}/admin/asset-sweeps/defaults`, json("PUT", body));
    return jsonOrThrow(r, "adminSetAssetSweepDefaults");
  },

  /** How many provider jobs all of a provider's runs may have in flight together, and why. */
  async adminAssetRunsMaxParallel(provider: string): Promise<RunBudget> {
    const q = new URLSearchParams({ provider });
    const r = await authedFetch(`${runtime.apiBase()}/admin/asset-runs/max-parallel?${q}`);
    return jsonOrThrow(r, "adminAssetRunsMaxParallel");
  },

  /** Lower a provider's shared cap to `maxParallel`, or `null` for "all live workers". */
  async adminSetAssetRunsMaxParallel(provider: string, maxParallel: number | null): Promise<RunBudget> {
    const r = await authedFetch(
      `${runtime.apiBase()}/admin/asset-runs/max-parallel`,
      json("PUT", { provider, max_parallel: maxParallel }),
    );
    return jsonOrThrow(r, "adminSetAssetRunsMaxParallel");
  },
};

/** A provider's shared worker budget (`/admin/asset-runs/max-parallel`): `cap` provider jobs across
 *  ALL its runs at once -- its declared `parallel` capped at its `live_workers`, lowered by an
 *  admin's `max_parallel` when set -- and how many slots are `in_use` now. */
export interface RunBudget {
  provider: string;
  cap: number | null;
  live_workers: number | null;
  declared: number | null;
  max_parallel: number | null;
  in_use?: number;
}

export interface SweepDefaults {
  provider: string;
  /** Present only on the read: every collection the provider offers now (plus any still listed as
   *  excluded that it no longer offers). */
  collections?: string[];
  excluded: string[];
  /** Per collection, its own value of a sweep setting: wins over the run's for that collection. */
  collection_settings?: CollectionSettings;
  /** Present only on the read: the sweep settings a collection may set (single dropdowns). */
  overridable?: OverridableSetting[];
}

/** `{collection: {setting: value}}` */
export type CollectionSettings = Record<string, Record<string, unknown>>;

export interface OverridableSetting {
  name: string;
  title: string;
  description?: string | null;
  choices: { value: unknown; label: string }[];
}
