// Simulation providers and runs (`routes/simulations.py`).
//
// A simulation provider is something a worker registered that runs simulations behind one
// interface. Its `domain` is the kind of simulation -- one of a closed set (`fea`, `robotics`,
// `cfd`) the server lists with the artefact roles a result of that kind has -- and its `engine`
// is free text. A run is an ordinary worker job with a record that outlives it: started with
// `startRun`, followed by polling `getRun`, and its artefacts are fetched through the blob route
// by their `key`.
//
// WIRE shapes only; `@/state/simulationStore` holds them and polls.

import { runtime } from "@/runtime/config";

import { ApiError, authedFetch, jsonOrThrow, readDetail, type ScopeUrl } from "./client";

/** The kinds of simulation the server knows. Open-ended in the type so a newer server's kind
 *  still lists; core's own UI names these three. */
export type SimulationDomainId = "fea" | "robotics" | "cfd" | (string & {});

export interface SimulationArtefactRole {
  readonly id: string;
  readonly description: string;
  /** A finished run of the domain always has a final artefact with this role. */
  readonly required: boolean;
}

export interface SimulationDomain {
  readonly id: SimulationDomainId;
  readonly title: string;
  readonly description: string;
  readonly artefact_roles: readonly SimulationArtefactRole[];
}

export interface SimulationRunKind {
  readonly id: string;
  readonly title: string;
  readonly description: string;
}

/** The part of JSON Schema a provider's parameters use (`ada.simulation.schema`). */
export interface ParameterSchema {
  readonly type?: string | readonly string[];
  readonly title?: string;
  readonly description?: string;
  readonly default?: unknown;
  readonly enum?: readonly unknown[];
  readonly minimum?: number;
  readonly maximum?: number;
  readonly properties?: Readonly<Record<string, ParameterSchema>>;
  readonly required?: readonly string[];
  readonly items?: ParameterSchema;
  readonly [key: string]: unknown;
}

export interface SimulationProviderInfo {
  readonly id: string;
  readonly domain: SimulationDomainId;
  readonly engine: string;
  readonly title: string;
  readonly version: string | null;
  readonly description: string | null;
  readonly kinds: readonly SimulationRunKind[];
  readonly parameters_schema: ParameterSchema;
  /** The kinds of subject (`ada.simulation.subjects`, e.g. `weld-assembly`) a run of it can be
   *  started on. Absent from a server that predates subjects: it takes none. */
  readonly accepts?: readonly string[];
  /** Offered by a remote Ada Studio this one hands runs to (`ada dev connections --sim-remote`): the
   *  server relays a run on it. Absent for a provider this server runs itself. */
  readonly remote?: boolean;
  /** The worker pool its runs go to. */
  readonly capability: string;
  /** A live worker serves it. A run cannot be started for an offline provider. */
  readonly online: boolean;
  readonly workers: number;
  /** Why a live worker does not serve it, when one withholds it. */
  readonly unavailable_reason?: string;
}

export interface SimulationProvidersResponse {
  readonly domains: readonly SimulationDomain[];
  readonly providers: readonly SimulationProviderInfo[];
}

export type SimulationRunStatus = "queued" | "running" | "done" | "error" | "cancelled";

export interface SimulationArtefact {
  readonly name: string;
  /** Storage key in the run's scope; fetched through the blob route. */
  readonly key: string;
  readonly media_type: string;
  readonly role: string;
  readonly size: number | null;
  /** Still being written: fetch it again when `revision` goes up. */
  readonly partial: boolean;
  readonly revision: number;
}

/** What a run is ON: the kind of subject and the storage key of its file in the run's scope. */
export interface SimulationSubjectRef {
  readonly kind: string;
  readonly key: string;
}

/** The runs a client started together (`ada.simulation.batches`): one per connection of a saved
 *  group, say. `id` is letters, digits, `.`, `_` and `-`; `label` is what a list shows; `source` says
 *  what the runs were started from, when the client said. */
export interface SimulationBatchRef {
  readonly id: string;
  readonly label?: string;
  /** `fea-object`: an ADA Studio FEA object's runs (its key; the batch id is `fea-<object id>`). */
  readonly source?: { readonly kind: "group" | "node" | "fea-object"; readonly key: string } | null;
}

/** A batch's line (`GET .../simulations/batches`): its runs counted by status, from their records. */
export interface SimulationBatch {
  readonly id: string;
  readonly label: string;
  readonly source: SimulationBatchRef["source"];
  /** The newest run's provider; `providers` names every one the batch's runs ran on. */
  readonly provider: { readonly id: string; readonly domain: SimulationDomainId };
  readonly providers: ReadonlyArray<{ readonly id: string; readonly domain: SimulationDomainId }>;
  readonly count: number;
  readonly counts: Readonly<Record<SimulationRunStatus, number>>;
  /** Queued and running. */
  readonly active: number;
  /** 0..1: the share of the runs that are not cancelled which has finished (done or error). */
  readonly progress: number;
  readonly newest_at: string | null;
  readonly oldest_at: string | null;
}

export interface SimulationBatchesResponse {
  readonly batches: readonly SimulationBatch[];
  /** How many of the scope's runs belong to no batch. */
  readonly unbatched: number;
}

/** A page of runs and where the next starts (`before`), null at the end. */
export interface SimulationRunsPage {
  readonly runs: SimulationRun[];
  readonly next: string | null;
}

export interface ListRunsOptions {
  readonly limit?: number;
  readonly provider?: string;
  readonly domain?: SimulationDomainId;
  /** A batch id: only its runs. `"none"`: only the runs of no batch. */
  readonly batch?: string;
  /** Only runs in these statuses. */
  readonly status?: readonly SimulationRunStatus[];
  /** Only runs older than this run id: a page's `next`. */
  readonly before?: string;
}

export interface SimulationRun {
  readonly run_id: string;
  readonly provider: { readonly id: string; readonly domain: SimulationDomainId; readonly engine: string; readonly version: string };
  readonly kind: string | null;
  /** What the run was started on; null (or absent, from a server without subjects) for none. */
  readonly subject?: SimulationSubjectRef | null;
  /** The batch it was started in; null (or absent, from an older server) for none. */
  readonly batch?: SimulationBatchRef | null;
  /** Where a run handed off to a remote Ada Studio lives there; absent for one run here. */
  readonly remote?: { readonly url: string; readonly scope: string; readonly run_id: string };
  readonly parameters: Readonly<Record<string, unknown>>;
  readonly inputs: readonly string[];
  readonly started_by: { readonly id: string; readonly display: string | null };
  readonly created_at: string;
  readonly started_at: string | null;
  readonly finished_at: string | null;
  readonly status: SimulationRunStatus;
  readonly stage: string;
  readonly progress: number;
  readonly error: string | null;
  readonly job_id: string | null;
  readonly artefacts: readonly SimulationArtefact[];
  readonly summary: Readonly<Record<string, unknown>>;
  /** A cancel was asked for and the run has not ended yet. */
  readonly cancel_requested: boolean;
}

export interface StartSimulationBody {
  readonly provider: string;
  readonly parameters?: Readonly<Record<string, unknown>>;
  /** Storage keys of the run's input files, in the scope the run is started in. */
  readonly inputs?: readonly string[];
  readonly kind?: string;
  /** What to run ON: a stored file of a subject kind the provider accepts. The server puts its
   *  key among the inputs, so a provider reads it as `case.subject`. */
  readonly subject?: SimulationSubjectRef;
  /** The batch this run is one of: every run a client starts together carries the same one, and
   *  the runs list shows them as one line. An older server ignores it. */
  readonly batch?: SimulationBatchRef;
}

/** Part of an artefact to fetch: from byte `start` (0 when left out) to byte `end` inclusive
 *  (the end of the artefact when left out). */
export interface ArtefactRange {
  readonly start?: number;
  readonly end?: number;
  readonly signal?: AbortSignal;
}

/** What `fetchArtefact` read. */
export interface ArtefactBytes {
  /** The bytes from `start` on. Empty when the artefact has nothing at `start` yet. */
  readonly bytes: Uint8Array;
  /** Where `bytes` begins in the artefact. */
  readonly start: number;
  /** How long the artefact was when it was read; null when the server did not say. */
  readonly total: number | null;
}

/**
 * The answer to an artefact fetch as the bytes that were asked for. The server answers a range
 * with 206 and the part, with 416 when the artefact ends before `start` (nothing new yet), or
 * with 200 and the whole artefact when it cannot serve a part (one stored compressed): the part
 * is then cut out here. Null for any other status.
 */
export function artefactBytesFrom(
  status: number,
  contentRange: string | null,
  body: Uint8Array,
  start: number,
  end: number | undefined,
): ArtefactBytes | null {
  const size = /\/(\d+)\s*$/.exec(contentRange ?? "")?.[1];
  const total = size !== undefined ? Number(size) : null;
  if (status === 206) return { bytes: body, start, total };
  if (status === 416) return { bytes: new Uint8Array(0), start, total };
  if (status !== 200) return null;
  const whole = body.length;
  if (start === 0 && end === undefined) return { bytes: body, start: 0, total: whole };
  const from = Math.min(start, whole);
  return { bytes: body.subarray(from, end === undefined ? whole : Math.min(whole, end + 1)), start, total: whole };
}

/** Whether a run has not ended: it is worth polling. */
export function isActiveRun(run: Pick<SimulationRun, "status">): boolean {
  return run.status === "queued" || run.status === "running";
}

/** One run's outcome in a bulk move / remove / delete (`simulation_admin`). */
export interface RunAdminResult {
  readonly run_id: string;
  /** moved / unchanged / refused (move); removed / unchanged / refused (remove); deleted / failed (delete). */
  readonly status: string;
  /** Why it was refused or failed: forbidden, missing, running, other_batch, cancel, storage. */
  readonly code?: string;
  readonly reason?: string;
  readonly bytes?: number;
  /** Nothing was left to delete. */
  readonly already?: boolean;
  /** Its worker was still stopping when it was deleted. */
  readonly pending?: boolean;
  readonly dry?: boolean;
  /** The batch it left (move). */
  readonly from?: string;
}

export interface RunAdminResponse {
  readonly results: readonly RunAdminResult[];
  readonly counts: Readonly<Record<string, number>>;
  /** Bytes freed (or, dry, that would be). */
  readonly bytes: number;
}

export interface MoveRunsResponse extends RunAdminResponse {
  readonly batch: { readonly id: string; readonly label: string; readonly source: SimulationBatchRef["source"] };
}

export interface DeleteBatchResponse extends RunAdminResponse {
  readonly batch: { readonly id: string; readonly deleted: boolean; readonly runs: number };
}

const scoped = (scope: ScopeUrl) => `${runtime.apiBase()}/scopes/${encodeURIComponent(scope)}/simulations`;

export const simulationsApi = {
  /** The domains and the providers, grouped by domain; `domain` lists one kind's only. */
  async listProviders(domain?: SimulationDomainId): Promise<SimulationProvidersResponse> {
    const query = domain ? `?domain=${encodeURIComponent(domain)}` : "";
    const r = await authedFetch(`${runtime.apiBase()}/simulation/providers${query}`);
    return jsonOrThrow<SimulationProvidersResponse>(r, "listSimulationProviders");
  },

  /** Start a run. The server checks the parameters against the provider's schema first, and a
   *  `subject` against the kinds the provider accepts (400) and its file (404 / 409). */
  async startRun(scope: ScopeUrl, body: StartSimulationBody): Promise<SimulationRun> {
    const r = await authedFetch(scoped(scope), {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
    });
    return (await jsonOrThrow<{ run: SimulationRun }>(r, "startSimulation")).run;
  },

  /** The scope's runs, newest first. */
  async listRuns(scope: ScopeUrl, opts: ListRunsOptions = {}): Promise<SimulationRun[]> {
    return (await simulationsApi.listRunsPage(scope, opts)).runs;
  },

  /** A page of the scope's runs, newest first, and where the next page starts (`opts.before`). An
   *  older server answers no `next`: read as the end. */
  async listRunsPage(scope: ScopeUrl, opts: ListRunsOptions = {}): Promise<SimulationRunsPage> {
    const params = new URLSearchParams();
    if (opts.limit) params.set("limit", String(opts.limit));
    if (opts.provider) params.set("provider", opts.provider);
    if (opts.domain) params.set("domain", opts.domain);
    if (opts.batch) params.set("batch", opts.batch);
    if (opts.status?.length) params.set("status", opts.status.join(","));
    if (opts.before) params.set("before", opts.before);
    const query = params.toString();
    const r = await authedFetch(`${scoped(scope)}${query ? `?${query}` : ""}`);
    const body = await jsonOrThrow<{ runs: SimulationRun[]; next?: string | null }>(r, "listSimulations");
    return { runs: body.runs, next: body.next ?? null };
  },

  /** The scope's batches of runs, newest first, and how many runs are in none. Null from a server
   *  that has no batches (it answers 404 or 405): its runs are then listed one by one. */
  async listBatches(scope: ScopeUrl): Promise<SimulationBatchesResponse | null> {
    const r = await authedFetch(`${scoped(scope)}/batches`);
    if (r.status === 404 || r.status === 405) return null;
    return jsonOrThrow<SimulationBatchesResponse>(r, "listSimulationBatches");
  },

  async getRun(scope: ScopeUrl, runId: string): Promise<SimulationRun> {
    const r = await authedFetch(`${scoped(scope)}/${encodeURIComponent(runId)}`);
    return (await jsonOrThrow<{ run: SimulationRun }>(r, "getSimulation")).run;
  },

  /** Ask a run to stop. `cancelled` is false when it had already ended. */
  async cancelRun(scope: ScopeUrl, runId: string): Promise<{ run: SimulationRun; cancelled: boolean }> {
    const r = await authedFetch(`${scoped(scope)}/${encodeURIComponent(runId)}/cancel`, { method: "POST" });
    return jsonOrThrow<{ run: SimulationRun; cancelled: boolean }>(r, "cancelSimulation");
  },

  /** Move runs into a batch, made (called `label`) when the scope has no runs of it yet. A run in
   *  another batch is refused unless `replace`; a running one is refused. */
  async moveRunsToBatch(
    scope: ScopeUrl,
    batchId: string,
    runIds: readonly string[],
    opts: { label?: string; replace?: boolean } = {},
  ): Promise<MoveRunsResponse> {
    const r = await authedFetch(`${scoped(scope)}/batches/${encodeURIComponent(batchId)}/runs`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ run_ids: runIds, ...opts }),
    });
    return jsonOrThrow<MoveRunsResponse>(r, "moveSimulationRuns");
  },

  /** Take runs out of a batch, back to the runs of no batch. */
  async removeRunsFromBatch(scope: ScopeUrl, batchId: string, runIds: readonly string[]): Promise<RunAdminResponse> {
    const r = await authedFetch(`${scoped(scope)}/batches/${encodeURIComponent(batchId)}/runs`, {
      method: "DELETE",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ run_ids: runIds }),
    });
    return jsonOrThrow<RunAdminResponse>(r, "removeSimulationRuns");
  },

  /** Delete runs (cancelled first while going). `dry` deletes nothing and says what would go. */
  async deleteRuns(scope: ScopeUrl, runIds: readonly string[], opts: { dry?: boolean } = {}): Promise<RunAdminResponse> {
    const r = await authedFetch(`${scoped(scope)}/delete`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ run_ids: runIds, ...(opts.dry ? { dry: true } : {}) }),
    });
    return jsonOrThrow<RunAdminResponse>(r, "deleteSimulationRuns");
  },

  /** Delete one run. */
  async deleteRun(scope: ScopeUrl, runId: string): Promise<RunAdminResult> {
    const r = await authedFetch(`${scoped(scope)}/${encodeURIComponent(runId)}`, { method: "DELETE" });
    return jsonOrThrow<RunAdminResult>(r, "deleteSimulation");
  },

  /** Delete a batch: its runs go back to no batch, or with `runs` are deleted too. */
  async deleteBatch(
    scope: ScopeUrl,
    batchId: string,
    opts: { runs?: boolean; dry?: boolean } = {},
  ): Promise<DeleteBatchResponse> {
    const params = new URLSearchParams();
    if (opts.runs) params.set("runs", "true");
    if (opts.dry) params.set("dry", "true");
    const query = params.toString();
    const r = await authedFetch(`${scoped(scope)}/batches/${encodeURIComponent(batchId)}${query ? `?${query}` : ""}`, {
      method: "DELETE",
    });
    return jsonOrThrow<DeleteBatchResponse>(r, "deleteSimulationBatch");
  },

  /**
   * One of a run's artefacts as bytes: all of it, or with `range` the part from a byte offset on.
   * An artefact that is still being written (`partial`) is followed by asking for what lies beyond
   * the bytes already read: `fetchArtefact(scope, artefact, { start: read })` gives the new bytes,
   * or none when there are none yet.
   */
  async fetchArtefact(
    scope: ScopeUrl,
    artefact: Pick<SimulationArtefact, "key">,
    range: ArtefactRange = {},
  ): Promise<ArtefactBytes> {
    const start = Math.max(0, Math.floor(range.start ?? 0));
    const end = range.end === undefined ? undefined : Math.floor(range.end);
    const ranged = start > 0 || end !== undefined;
    let url = this.artefactUrl(scope, artefact);
    // The range as query parameters and as a header, as `filesApi.getBlobRange` sends it: a proxy
    // that drops the header still passes the query.
    if (ranged) url += `?range_start=${start}&range_end=${end ?? ""}`;
    const r = await authedFetch(url, {
      signal: range.signal,
      headers: ranged ? { Range: `bytes=${start}-${end ?? ""}` } : undefined,
    });
    const body = r.ok ? new Uint8Array(await r.arrayBuffer()) : new Uint8Array(0);
    const read = artefactBytesFrom(r.status, r.headers.get("Content-Range"), body, start, end);
    if (!read) throw new ApiError(`fetchArtefact(${artefact.key})`, r.status, await readDetail(r));
    return read;
  },

  /** The blob-route URL of one of a run's artefacts (needs the bearer token when auth is on). */
  artefactUrl(scope: ScopeUrl, artefact: Pick<SimulationArtefact, "key">): string {
    // Spelled as `filesApi.blobUrl` spells it, so the two name the same resource.
    return `${runtime.apiBase()}/scopes/${encodeURIComponent(scope)}/blobs/${encodeURIComponent(artefact.key)}`;
  },
};

export type SimulationsApi = typeof simulationsApi;
