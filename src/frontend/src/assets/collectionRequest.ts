// Ask a provider for a collection, then publish what it staged.
//
// THE ASSETS TAB ONLY EVER SHOWED WHAT WAS ALREADY PUBLISHED. A provider whose
// collections live in a system of record -- a design database a worker can read
// and the cluster cannot -- had no way in from here: the request had to be made
// in that provider's own panel, and core's browser stayed empty until it was.
//
// TWO JOBS, AND CORE NAMES NEITHER.
//
//   1. The provider's own job, as its spec DECLARES it (`asset_collection_request`:
//      the options to send and the option that names the collection). It fetches
//      the collection and STAGES it -- the bytes land under `assets/_staging/<id>/`
//      -- and returns that id as `asset_staging_id`. That is the whole contract.
//   2. Core's publish (`POST /assets/publish`) of that staging id under the
//      provider's id: the provider derives, core writes, manifests last. The same
//      route an upload uses, so a requested collection and an uploaded one are
//      published by one path.
//
// SLOW BY NATURE, SO THE TOAST HOLDS IT. Fetching a whole hierarchy from a live
// system can take most of an hour. Each job goes to the global toast, and a
// request that finishes while nobody is watching is not lost: its staged bytes
// are in the store, and `GET /assets/staging` lists them for a publish by hand.
//
// Pure apart from the injected api, so the flow runs under plain node.

import type { AssetCollectionRequest, AssetNodeRequest } from "@/services/assetScopeCollections";

export class CollectionRequestError extends Error {}

/** What enqueueing a job answers. `scope` is where the job ran -- the provider store for a provider
 *  job, whatever scope asked -- and so where its summary is read; absent on an older server, where it
 *  is the scope that asked. */
export interface JobHandle {
  job_id: string;
  derived_key: string;
  scope?: string;
}

export interface CollectionRequestApi {
  pluginJob(
    pluginId: string,
    body: { options: Record<string, unknown> },
    opts: { scope: string },
  ): Promise<JobHandle>;
  publish(scope: string, body: { provider: string; staging_id: string }): Promise<JobHandle>;
  jobStatus(jobId: string): Promise<{ status: string; stage?: string; error: string | null }>;
  /** A job's JSON summary at `key` (gzip-at-rest, decompressed by the blob route). */
  readJson(scope: string, key: string): Promise<unknown>;
}

export interface CollectionRequestDeps {
  api: CollectionRequestApi;
  trackJob?: (opts: { jobId: string; label: string; derivedKey?: string; scope?: string }) => void;
  onStage?: (stage: string) => void;
  wait?: (ms: number) => Promise<void>;
  now?: () => number;
  /** The collection's provider options (`@/assets/providerOptions`) for `providerId`, sent with
   *  every request for it. A failure to read them fails the request: sent without them, a
   *  request would publish something other than what the collection is set to. */
  providerOptions?: (scope: string, providerId: string, collection: string) => Promise<Record<string, unknown>>;
}

/** What a finished request published -- or, when `unchanged`, the existing publish it found still
 *  current (nothing was staged or published; `stagingId` is empty). */
export interface CollectionRequestOutcome {
  stagingId: string;
  collection: string;
  revision: string;
  subjects: readonly string[];
  unchanged?: boolean;
  /** The provider has nothing for what was asked (`asset_nothing`): nothing was staged or published,
   *  and asking again would get the same answer. Not a failure. */
  nothing?: boolean;
  /** The provider's own words for an unchanged or nothing answer, e.g. what it compared. */
  message?: string;
}

/** A provider's "I have nothing for that" answer: `{asset_nothing: true, message?}` in place of
 *  `asset_staging_id` -- a node its source does not carry (a site a source models and another does
 *  not, or one gone from the source's latest export). An answer, not an error: the job succeeded.
 *  Null for any other summary. */
export function nothingOf(summary: unknown): { message: string | null } | null {
  if (!summary || typeof summary !== "object") return null;
  const s = summary as Record<string, unknown>;
  if (s.asset_nothing !== true) return null;
  return { message: typeof s.message === "string" ? s.message : null };
}

/** A provider's "nothing changed" answer: `{asset_unchanged: true, revision, subjects?, message?}`
 *  in place of `asset_staging_id`. Its source is exactly what it last published, so publishing it
 *  again would only add a revision that says the same thing. Null for any other summary. */
export function unchangedOf(summary: unknown): { revision: string; subjects: string[]; message: string | null } | null {
  if (!summary || typeof summary !== "object") return null;
  const s = summary as Record<string, unknown>;
  if (s.asset_unchanged !== true) return null;
  return {
    revision: typeof s.revision === "string" ? s.revision : "",
    subjects: Array.isArray(s.subjects) ? s.subjects.map(String) : [],
    message: typeof s.message === "string" ? s.message : null,
  };
}

const POLL_INTERVAL_MS = 3000;
/** The provider's fetch. Generous, because a whole hierarchy from a live design
 *  system is measured in tens of minutes, and giving up early would strand a
 *  result that is about to arrive. */
const FETCH_TIMEOUT_MS = 90 * 60_000;
export const PUBLISH_TIMEOUT_MS = 15 * 60_000;

/** The options core sends: the declared ones, the collection under the declared
 *  name, and a `requested_at` stamp so a second request is a second job rather
 *  than a cache hit on the first. */
export function requestOptions(
  req: AssetCollectionRequest,
  collection: string,
  requestedAt: string,
): Record<string, unknown> {
  return { ...req.options, [req.collectionOption]: collection, requested_at: requestedAt };
}

/** The staging id a provider's summary hands back, or a sentence saying why not. (An
 *  `asset_unchanged` answer is handled before this is asked -- see `unchangedOf`.) */
export function stagingIdOf(summary: unknown): string {
  const id =
    summary && typeof summary === "object" ? (summary as Record<string, unknown>).asset_staging_id : undefined;
  if (typeof id !== "string" || !id.trim()) {
    throw new CollectionRequestError(
      "the provider's job finished without an asset_staging_id, so there is nothing to publish. " +
        "A provider that declares asset_collection_request must stage what it fetched and return its id.",
    );
  }
  return id.trim();
}

/** The options for a node request: the collection request's, plus the node's id -- as the
 *  browser shows it -- under the declared `nodeOption`, as a one-element list; and its label under
 *  `labelOption` when the provider declared one and a label is known. */
export function nodeRequestOptions(
  req: AssetNodeRequest,
  collection: string,
  node: string,
  requestedAt: string,
  label?: string,
): Record<string, unknown> {
  return nodesRequestOptions(req, collection, [{ id: node, label }], requestedAt);
}

/** One node of a request: its id as the browser shows it, and its label when known. */
export interface NodeTarget {
  id: string;
  label?: string;
}

/** `nodeRequestOptions` for several nodes in ONE request: the ids in order under `nodeOption`, and
 *  -- when declared and any label is known -- the labels index for index under `labelOption` (""
 *  for a node with none, so the two lists stay aligned). */
export function nodesRequestOptions(
  req: AssetNodeRequest,
  collection: string,
  nodes: readonly NodeTarget[],
  requestedAt: string,
): Record<string, unknown> {
  const options: Record<string, unknown> = {
    ...requestOptions(req, collection, requestedAt),
    [req.nodeOption]: nodes.map((n) => n.id),
  };
  if (req.labelOption && nodes.some((n) => n.label)) options[req.labelOption] = nodes.map((n) => n.label ?? "");
  return options;
}

/** `nodes` cut into the requests a provider takes: batches of its declared `maxNodes` (1 when it
 *  declared none), in order. */
export function nodeBatches<T>(req: AssetNodeRequest, nodes: readonly T[]): T[][] {
  const size = Math.max(1, req.maxNodes ?? 1);
  const out: T[][] = [];
  for (let i = 0; i < nodes.length; i += size) out.push(nodes.slice(i, i + size));
  return out;
}

export async function requestCollection(
  deps: CollectionRequestDeps,
  scope: string,
  providerId: string,
  req: AssetCollectionRequest,
  collection: string,
): Promise<CollectionRequestOutcome> {
  const now = deps.now ?? (() => Date.now());
  const options = requestOptions(req, collection, new Date(now()).toISOString());
  return stageAndPublish(deps, scope, providerId, req, options, collection, collection);
}

/** Ask a provider for one node of a published collection -- its geometry, typically, where the
 *  collection was published as a hierarchy alone -- and publish what it staged. The same two jobs
 *  as a collection request. */
export async function requestNode(
  deps: CollectionRequestDeps,
  scope: string,
  providerId: string,
  req: AssetNodeRequest,
  collection: string,
  node: string,
  nodeLabel?: string,
): Promise<CollectionRequestOutcome> {
  return requestNodes(deps, scope, providerId, req, collection, [{ id: node, label: nodeLabel }]);
}

/** `requestNode` for several nodes in one request -- one batch of `nodeBatches`. */
export async function requestNodes(
  deps: CollectionRequestDeps,
  scope: string,
  providerId: string,
  req: AssetNodeRequest,
  collection: string,
  nodes: readonly NodeTarget[],
): Promise<CollectionRequestOutcome> {
  const now = deps.now ?? (() => Date.now());
  const options = nodesRequestOptions(req, collection, nodes, new Date(now()).toISOString());
  const what = nodes.length === 1 ? `${collection} / ${nodes[0].label ?? nodes[0].id}` : `${collection} / ${nodes.length} nodes`;
  return stageAndPublish(deps, scope, providerId, req, options, collection, what);
}

async function stageAndPublish(
  deps: CollectionRequestDeps,
  scope: string,
  providerId: string,
  req: AssetCollectionRequest,
  options: Record<string, unknown>,
  collection: string,
  what: string,
): Promise<CollectionRequestOutcome> {
  const stage = (s: string) => deps.onStage?.(s);

  // The collection's provider options UNDER the declared ones: they add to a request, and never
  // change which job it is, which collection, or which nodes.
  if (deps.providerOptions) {
    let extra: Record<string, unknown>;
    try {
      extra = await deps.providerOptions(scope, providerId, collection);
    } catch (e) {
      throw new CollectionRequestError(
        `could not read the provider options for ${collection}, so ${what} was not requested: ${e instanceof Error ? e.message : String(e)}`,
      );
    }
    options = { ...extra, ...options };
  }

  stage(`asking ${req.pluginId} for ${what}`);
  const fetchJob = await deps.api.pluginJob(req.pluginId, { options }, { scope });
  const fetchScope = fetchJob.scope ?? scope;
  deps.trackJob?.({ jobId: fetchJob.job_id, label: `${req.label}: ${what}`, derivedKey: fetchJob.derived_key, scope: fetchScope });
  await pollToTerminal(deps, fetchJob.job_id, FETCH_TIMEOUT_MS, `the request for ${what}`, stage);
  const summary = await deps.api.readJson(fetchScope, fetchJob.derived_key);
  // Nothing changed at the source since the provider last published it: no staging, no publish.
  const same = unchangedOf(summary);
  if (same) {
    return {
      stagingId: "",
      collection,
      revision: same.revision,
      subjects: same.subjects,
      unchanged: true,
      message: same.message ?? `${what} is unchanged since ${same.revision || "its last publish"}`,
    };
  }
  // The source has nothing for what was asked: no staging, no publish, and no error.
  const nothing = nothingOf(summary);
  if (nothing) {
    return {
      stagingId: "",
      collection,
      revision: "",
      subjects: [],
      nothing: true,
      message: nothing.message ?? `${req.pluginId} has nothing for ${what}`,
    };
  }
  const stagingId = stagingIdOf(summary);

  stage(`publishing ${what}`);
  const publishJob = await deps.api.publish(scope, { provider: providerId, staging_id: stagingId });
  const publishScope = publishJob.scope ?? scope;
  deps.trackJob?.({ jobId: publishJob.job_id, label: `Publish ${what}`, derivedKey: publishJob.derived_key, scope: publishScope });
  await pollToTerminal(deps, publishJob.job_id, PUBLISH_TIMEOUT_MS, `the publish of ${what}`, stage);

  const outcome = (await deps.api.readJson(publishScope, publishJob.derived_key)) as Record<string, unknown> | null;
  return {
    stagingId,
    collection: typeof outcome?.collection === "string" ? outcome.collection : collection,
    revision: typeof outcome?.revision === "string" ? outcome.revision : "",
    subjects: Array.isArray(outcome?.subjects) ? outcome!.subjects.map(String) : [],
  };
}

/** A started choices job: enough to find it again -- poll it, read its summary -- after the panel
 *  that started it is closed, or the page reloaded. */
export interface OptionChoicesJob {
  jobId: string;
  derivedKey: string;
  /** Where the job ran, and so where its summary is read. */
  scope: string;
  /** Whether it was the provider's slow full survey (the `refresh` request), not a quick listing. */
  refresh: boolean;
  startedAt: string;
}

/** How long one wait for a choices job lasts before the panel says "still running". Not a limit on
 *  the job: it is never cancelled, and a later check reads its result. */
export const OPTION_CHOICES_WAIT_MS = PUBLISH_TIMEOUT_MS;

/** Start a provider's choices job (`asset_request_options.choices`) for `collection`. With
 *  `refresh`, its declared refresh options (`refresh: true` unless it declares others) are sent too:
 *  a provider that answers from a quick inventory re-surveys its source first. A provider that does
 *  not know the option ignores it and simply lists again. */
export async function startOptionChoices(
  deps: CollectionRequestDeps,
  scope: string,
  req: AssetCollectionRequest,
  collection: string,
  refresh?: Readonly<Record<string, unknown>> | null,
): Promise<OptionChoicesJob> {
  const now = deps.now ?? (() => Date.now());
  const startedAt = new Date(now()).toISOString();
  // Over the declared options (a refresh changes what the job does), under the collection and the
  // stamp (it never changes which collection, or makes the job a cache hit).
  const options = requestOptions({ ...req, options: { ...req.options, ...(refresh ?? {}) } }, collection, startedAt);
  deps.onStage?.(`asking ${req.pluginId} for the choices for ${collection}`);
  const job = await deps.api.pluginJob(req.pluginId, { options }, { scope });
  const jobScope = job.scope ?? scope;
  const label = refresh ? `${req.label} (survey): ${collection}` : `${req.label}: ${collection}`;
  deps.trackJob?.({ jobId: job.job_id, label, derivedKey: job.derived_key, scope: jobScope });
  return { jobId: job.job_id, derivedKey: job.derived_key, scope: jobScope, refresh: !!refresh, startedAt };
}

/** Where a choices job stands after one wait for it. `running` is the wait giving up, NOT the job:
 *  check again later. `failed` carries the job's status and error, and its summary when it left one
 *  (a provider's warnings explain a failure as often as a success). */
export type OptionChoicesOutcome =
  | { state: "done"; summary: unknown }
  | { state: "failed"; status: string; error: string | null; summary: unknown }
  | { state: "running"; status: string; stage: string | null };

/** Wait up to `timeoutMs` for a choices job; never throws for the job's own outcome. */
export async function awaitOptionChoices(
  deps: CollectionRequestDeps,
  job: OptionChoicesJob,
  timeoutMs: number = OPTION_CHOICES_WAIT_MS,
): Promise<OptionChoicesOutcome> {
  const st = await pollJob(deps, job.jobId, timeoutMs, (s) => deps.onStage?.(s));
  const read = async () => {
    try {
      return await deps.api.readJson(job.scope, job.derivedKey);
    } catch {
      return undefined;
    }
  };
  if (st.status === "done") return { state: "done", summary: await read() };
  if (st.status === "error" || st.status === "cancelled") {
    return { state: "failed", status: st.status, error: st.error, summary: await read() };
  }
  return { state: "running", status: st.status, stage: st.stage ?? null };
}

/** Ask a provider what its request options can be set to for `collection`
 *  (`asset_request_options.choices`), and return the job's summary -- `option_choices` on it is
 *  read by `@/assets/providerOptions`. Nothing is staged or published. Throws when the job fails or
 *  outlasts the wait; the panel uses `startOptionChoices`/`awaitOptionChoices`, which do not. */
export async function requestOptionChoices(
  deps: CollectionRequestDeps,
  scope: string,
  req: AssetCollectionRequest,
  collection: string,
): Promise<unknown> {
  const job = await startOptionChoices(deps, scope, req, collection);
  const out = await awaitOptionChoices(deps, job);
  if (out.state === "done") return out.summary;
  if (out.state === "failed") {
    throw new CollectionRequestError(`the choices for ${collection} ${out.status}${out.error ? `: ${out.error}` : ""}`);
  }
  throw new CollectionRequestError(
    `the choices for ${collection} are still ${out.status} after ${Math.round(OPTION_CHOICES_WAIT_MS / 60000)} min`,
  );
}

/** Poll until the job is terminal or `timeoutMs` has passed; the last status read either way. */
async function pollJob(
  deps: CollectionRequestDeps,
  jobId: string,
  timeoutMs: number,
  stage: (s: string) => void,
): Promise<{ status: string; stage?: string; error: string | null }> {
  const wait = deps.wait ?? ((ms: number) => new Promise<void>((resolve) => setTimeout(resolve, ms)));
  const now = deps.now ?? (() => Date.now());
  const startedAt = now();
  for (;;) {
    const st = await deps.api.jobStatus(jobId);
    if (st.status === "done" || st.status === "error" || st.status === "cancelled") return st;
    if (now() - startedAt >= timeoutMs) return st;
    if (st.stage) stage(st.stage);
    await wait(POLL_INTERVAL_MS);
  }
}

async function pollToTerminal(
  deps: CollectionRequestDeps,
  jobId: string,
  timeoutMs: number,
  what: string,
  stage: (s: string) => void,
): Promise<void> {
  const wait = deps.wait ?? ((ms: number) => new Promise<void>((resolve) => setTimeout(resolve, ms)));
  const now = deps.now ?? (() => Date.now());
  const startedAt = now();
  for (;;) {
    const st = await deps.api.jobStatus(jobId);
    if (st.status === "done") return;
    if (st.status === "error" || st.status === "cancelled") {
      throw new CollectionRequestError(`${what} ${st.status}${st.error ? `: ${st.error}` : ""}`);
    }
    if (now() - startedAt >= timeoutMs) {
      // Not cancelled: a job that does finish still stages its result, and the
      // staged list is where it will turn up.
      throw new CollectionRequestError(
        `${what} is still ${st.status} after ${Math.round(timeoutMs / 60000)} min. It was not cancelled; ` +
          "if it finishes, its result appears under Staged, not published.",
      );
    }
    if (st.stage) stage(st.stage);
    await wait(POLL_INTERVAL_MS);
  }
}
