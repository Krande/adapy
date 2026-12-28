// Conversion jobs: enqueue/poll a server-side convert, the caller's own job
// list, and client-computed (local/WASM) audit-run job bookkeeping.

import { runtime } from "@/runtime/config";

import {
  ApiError,
  authedFetch,
  jsonOrThrow,
  readDetail,
  runOnWorkerHeaders,
  type ConvertStatus,
  type ScopeUrl,
  type TargetFormat,
} from "./client";
import type { AuditEntry } from "./types/audit";

export interface ConvertResponse {
  job_id: string;
  source_key: string;
  derived_key: string;
  target_format?: TargetFormat;
  status: ConvertStatus;
  progress: number;
  stage: string;
  error: string | null;
  /** What the finished result lacks of its source, or states less exactly, a line each. */
  warnings?: string[] | null;
  cached: boolean;
  scope_kind?: string;
  scope_id?: string | null;
  /** The worker pool this job was routed to, as a NATS subject token.
   *
   * The API returns the whole queue record, and this field is the one that
   * explains a job nothing picks up: a pool no worker subscribes to accepts the
   * job and then never delivers it, so there is no error, no retry and no worker
   * log line — only a row that stays `queued`. */
  target_capability?: string | null;
  /** How much of a running job's output is already in storage. The FEA bake
   *  ships the mesh first and fields as they land (mesh first): ``mesh_ready``
   *  once a preliminary manifest naming the mesh is up, then ``fields_ready`` of
   *  ``fields_total``, ``complete`` with the final manifest. Absent elsewhere. */
  artefacts_ready?: {
    mesh_ready?: boolean;
    fields_ready?: number;
    fields_total?: number | null;
    complete?: boolean;
  } | null;
}

export interface ConvertTargetsResponse {
  source_key: string;
  targets: TargetFormat[];
}

export const conversionApi = {
  /** Open an audit row for an in-browser (WASM) conversion. Returns the
   * server-assigned ``wasm-<uuid>`` job id to pass to auditLocalUpdate.
   * ``auditRunId`` attaches the row to an admin audit-run sweep. A server
   * with no database keeps no audit: no request, and "" (no row) — which
   * every caller already treats as "proceed without an audit row". */
  async auditLocalCreate(
    scope: ScopeUrl,
    body: {
      key: string;
      target_format: string;
      audit_run_id?: string | null;
      image_tag?: string;
      // Which execution engine ran and what it fell back from (executionPolicy.ts).
      execution?: { engine: string; fallbacks: Array<{ engine: string; reason: string }> };
    },
  ): Promise<string> {
    if (!runtime.hasDatabase()) return "";
    const r = await authedFetch(
      `${runtime.apiBase()}/scopes/${encodeURIComponent(scope)}/audit/local`,
      {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(body),
      },
    );
    const j = await jsonOrThrow<{ job_id: string }>(r, "auditLocalCreate");
    return j.job_id;
  },

  /** Patch a WASM conversion's audit row to its terminal outcome with
   * captured metrics. Best-effort at the call site — a lost audit
   * update must never fail the conversion. No database (or no row): nothing
   * to patch, no request. */
  async auditLocalUpdate(
    scope: ScopeUrl,
    jobId: string,
    body: {
      status: "done" | "ok" | "error" | "skipped" | "cancelled";
      duration_ms?: number;
      read_bytes?: number;
      write_bytes?: number;
      peak_rss_kb?: number;
      error?: string | null;
      traceback?: string | null;
      metrics_samples?: Array<Record<string, number>>;
    },
  ): Promise<void> {
    if (!runtime.hasDatabase() || !jobId) return;
    const r = await authedFetch(
      `${runtime.apiBase()}/scopes/${encodeURIComponent(scope)}/audit/local/${encodeURIComponent(jobId)}`,
      {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(body),
      },
    );
    if (!r.ok) {
      throw new ApiError(
        `auditLocalUpdate(${jobId})`,
        r.status,
        await readDetail(r),
      );
    }
  },

  /** Enqueue a server-side conversion. Returns either a fresh queued
   * job, a synthesised "cached" response (derived already present),
   * or rejects with ApiError. ``step`` and ``field`` only apply to
   * FEA result sources (.sif) — set both to override the default
   * field selection, or leave both undefined for the auto pick. */
  async convert(
    scope: ScopeUrl,
    sourceKey: string,
    targetFormat: TargetFormat = "glb",
    opts?: {
      step?: number;
      field?: string;
      // Per-job knobs. Keys come from the conversion matrix's
      // ``options[<target>]`` schema (declared at the worker
      // ``@converter(options=...)`` site) plus the legacy
      // hardcoded set (use_sat_pcurves / skip_shapefix /
      // profile_conversions) that still ride
      // the env-var rail. Values are tri-state native:
      // ``null`` clears any global override; otherwise the
      // type matches the option's declared ``type``.
      conversionOptions?: Record<string, boolean | string | number | null>;
      // Re-convert: always re-run and write to the separate ``_reconvert/`` namespace so
      // a corpus scope's ``_derived/`` audit product is never overwritten.
      reconvert?: boolean;
      // The user chose the worker over an in-browser conversion (X-Ada-Run-On).
      runOnWorker?: boolean;
      // The execution-policy operation of that choice: "read" when the source is
      // opened for viewing, "convert" (the server's default) for an explicit one.
      operation?: "convert" | "read";
    },
  ): Promise<ConvertResponse> {
    const body: Record<string, unknown> = {
      source_key: sourceKey,
      target_format: targetFormat,
    };
    if (opts?.step !== undefined && opts?.field !== undefined) {
      body.step = opts.step;
      body.field = opts.field;
    }
    if (opts?.conversionOptions && Object.keys(opts.conversionOptions).length) {
      body.conversion_options = opts.conversionOptions;
    }
    if (opts?.reconvert) {
      body.reconvert = true;
    }
    const r = await authedFetch(
      `${runtime.apiBase()}/scopes/${encodeURIComponent(scope)}/convert`,
      {
        method: "POST",
        headers: {
          "Content-Type": "application/json",
          ...runOnWorkerHeaders(opts?.runOnWorker, opts?.operation),
        },
        body: JSON.stringify(body),
      },
    );
    return jsonOrThrow<ConvertResponse>(
      r,
      `convert(${sourceKey} -> ${targetFormat})`,
    );
  },

  /** Poll a single conversion job by id. Job_id is globally unique,
   * so the URL doesn't carry a scope — the server re-checks access
   * against the scope recorded on the job. */
  async convertStatus(jobId: string): Promise<ConvertResponse> {
    const r = await authedFetch(
      `${runtime.apiBase()}/convert/${encodeURIComponent(jobId)}`,
    );
    return jsonOrThrow<ConvertResponse>(r, `convertStatus(${jobId})`);
  },

  /** Enqueue a worker utility against a loaded scene model. Returns the job
   * (poll via ``convertStatus``; on ``done`` fetch ``derived_key`` for the
   * viewer-ops JSON). Mirrors :func:`convert` but hits the utility endpoint. */
  async runUtility(
    scope: ScopeUrl,
    sourceKey: string,
    utilityName: string,
    kwargs: Record<string, boolean | string | number | null>,
  ): Promise<ConvertResponse> {
    // In this browser first when the execution policy says so (core_job, utility): the same
    // @utility handler runs in Pyodide and its viewer-ops land at the same key.
    const { postCoreJob } = await import("@/services/compute/coreJobs");
    const settled = await postCoreJob<ConvertResponse>(
      scope,
      `${runtime.apiBase()}/scopes/${encodeURIComponent(scope)}/utility`,
      { source_key: sourceKey, utility_name: utilityName, kwargs },
      "utility",
      `runUtility(${utilityName} on ${sourceKey})`,
    );
    return settled as ConvertResponse;
  },

  /** In-flight conversions the current user started in this scope.
   *  Used by the bottom-right toast to repopulate on page reload so
   *  a long bake the user kicked off and walked away from still
   *  shows up when they come back. Errors are intentionally
   *  excluded — they're terminal and the toast's error row expects
   *  manual dismissal, not silent restore. The list is the audit table,
   *  so a server with no database has none: [] without a request. */
  async myJobs(scope: ScopeUrl, limit = 200): Promise<AuditEntry[]> {
    if (!runtime.hasDatabase()) return [];
    const r = await authedFetch(
      `${runtime.apiBase()}/scopes/${encodeURIComponent(scope)}/my-jobs` +
        `?limit=${encodeURIComponent(String(limit))}`,
    );
    const body = await jsonOrThrow<{ jobs: AuditEntry[] }>(
      r,
      `myJobs(${scope})`,
    );
    return body.jobs;
  },

  /** Cancel an in-flight conversion the current user owns. Returns
   *  true on success, false if the row was missing / not owned /
   *  already terminal. Worker isn't notified — the bake will keep
   *  going to completion in the background but its audit row is
   *  marked cancelled and disappears from the toast. */
  async cancelMyJob(scope: ScopeUrl, jobId: string): Promise<boolean> {
    const r = await authedFetch(
      `${runtime.apiBase()}/scopes/${encodeURIComponent(scope)}` +
        `/my-jobs/${encodeURIComponent(jobId)}/cancel`,
      { method: "POST" },
    );
    if (r.status === 404) return false;
    await jsonOrThrow<{ job_id: string; cancelled: boolean }>(
      r,
      `cancelMyJob(${jobId})`,
    );
    return true;
  },

  /** Extend a queued or running job's time limit by `seconds` (its owner's, or anyone's for an
   *  admin). Returns the job's total extension in seconds, or null when the job is missing, not
   *  the caller's, or already finished. A plugin that bounds its own steps grows them by as much,
   *  and a run waiting on the job (a sweep) waits as much longer. */
  async extendMyJob(scope: ScopeUrl, jobId: string, seconds: number): Promise<number | null> {
    const r = await authedFetch(
      `${runtime.apiBase()}/scopes/${encodeURIComponent(scope)}` +
        `/my-jobs/${encodeURIComponent(jobId)}/extend`,
      {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ seconds }),
      },
    );
    if (r.status === 404) return null;
    const body = await jsonOrThrow<{ job_id: string; extra_seconds: number }>(
      r,
      `extendMyJob(${jobId})`,
    );
    return body.extra_seconds;
  },

  /** Server-side viable-target listing. The frontend mirrors this
   * mapping client-side too, but this lets us cross-check. */
  async convertTargets(
    scope: ScopeUrl,
    sourceKey: string,
  ): Promise<TargetFormat[]> {
    const url =
      `${runtime.apiBase()}/scopes/${encodeURIComponent(scope)}` +
      `/convert/targets?source_key=${encodeURIComponent(sourceKey)}`;
    const r = await authedFetch(url);
    if (!r.ok) return [];
    const body = (await r.json()) as ConvertTargetsResponse;
    return body.targets || [];
  },
};
