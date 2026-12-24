// The ONLY module that turns a delivery claim into scene content.
//
// Everything upstream of here -- `rowFacts`, the tree, the badges -- only ever
// says WHAT a node claims (a `DeliveryKind`) and WHERE that claim is rooted (a
// badge's `at` subject). Nothing upstream fetches a claim or loads a model.
// This module does both, and is the one place core reads a provider-authored
// `mesh`/`build` document and decides to trust it.
//
// React-free and side-effect-free by construction: `loadNode` takes its API
// and scene-loading calls as injected dependencies (`LoadNodeDeps`), so it is
// driven under `node --test` against fakes -- no network, no three.js. The
// real dependencies (REST calls, `SceneHandle.loadModelFromUrl`, the global
// job toast) are assembled by the UI layer that calls this -- the Sources tab
// assembles a standalone plugin context -- rather than this module importing
// the plugin runtime itself.
//
// TWO THINGS THIS MODULE REFUSES TO DO SILENTLY, both because a wrong load is
// worse than a slow one:
//
//   1. Build summary validation mirrors `validate_build_summary` in
//      `ada/assets/build.py` field for field, and names the field that
//      disagrees -- a builder that wrote another request's summary (a cache
//      key bug) and a stale blob under a reused key are told apart by which
//      field is wrong, and a generic "invalid summary" would erase that.
//   2. A source name that is already loaded is answered from the scene, not
//      re-fetched -- `assetSourceName` IS the scene identity (the note this
//      module implements, `notes_core_asset_browser.md` §2c), so "is this
//      loaded" is a Set lookup, never a network round trip.

import { groupSourceName, nameGroupParts } from "@/utils/groups/groupModel";

import type { BuildUploadRequest } from "./buildUpload";
import type {
  BuildDelivery,
  DeliveryClaim,
  MeshDelivery,
  WireBuildAssetResponse,
  WireBuildOverride,
  WireDeliveryClaim,
} from "./types";

/** One node, resolved to the subject that actually carries its delivery claim.
 *
 * `subject` is the MANIFEST-OWNING node -- for a `solid` badge that IS the
 * clicked row; for a `ghost`/`below` badge (see `rowFacts`) it is the
 * COVERING ANCESTOR's subject, because core's routes read one manifest by
 * its own key and never walk ancestors themselves (`_manifest_for_node` in
 * `routes/assets.py` is a direct key read). The delivery route is asked
 * about `subject` (it only ever reads a manifest, never scopes a build).
 *
 * `node`, when present and different from `subject`, is the row the user
 * actually clicked. It is NOT just a display label: Decision 3 makes the
 * scoped node part of every build's fingerprint and derived key, so a build
 * sends `node` (the clicked row) and `subject` (the covering ancestor)
 * separately -- each covered row is its own build, with its own geometry,
 * under its own source name, rather than two rows sharing one ancestor-wide
 * GLB. */
export interface NodeRef {
  readonly provider: string;
  readonly collection: string;
  readonly subject: string;
  readonly revision: string;
  readonly node?: string;
}

/** `assets:<provider>/<collection>/<subject>@<revision>[#<node>]` -- stable,
 *  unique and revision-distinct. This is the scene identity: a node loaded
 *  through here is registered under this name (`registerLoadedSource`), so it
 *  shows up in the Files tab as an ordinary loaded root and the unload path
 *  (`unloadModel`) takes the same name back out. */
export function assetSourceName(ref: NodeRef): string {
  const suffix = ref.node && ref.node !== ref.subject ? `#${ref.node}` : "";
  return `assets:${ref.provider}/${ref.collection}/${ref.subject}@${ref.revision}${suffix}`;
}

export interface LoadedAsset {
  readonly sourceName: string;
  readonly ref: NodeRef;
  readonly revision: string;
  readonly provider: string;
  /** Present only for a `build` load -- a `mesh` load has no derived blob. */
  readonly glbKey?: string;
  readonly counts?: Readonly<Record<string, number>>;
  readonly warnings?: readonly string[];
  /** The name the model was loaded under (its root row's label), when the loader was given one. */
  readonly label?: string;
  /** Source names of the override models loaded WITH this build (see `planOverrideLoads`): they
   *  belong to it, so unloading it unloads them too. */
  readonly overrides?: readonly string[];
  /** Loaded as part of a group model: the model the scene holds it in, which its unload takes out. */
  readonly within?: GroupHolder;
}

/** A group model as its parts' `LoadedAsset`s name it: enough to unload it and to load it again. */
export interface GroupHolder {
  readonly sourceName: string;
  readonly glbKey: string;
  readonly label: string;
  /** Every node asked for, those with nothing to draw included: the set is the model's identity. */
  readonly nodes: readonly { readonly node: string; readonly label?: string }[];
}

/** One descendant a build excluded, to load from its own geometry. */
export interface OverrideLoad {
  readonly ref: NodeRef;
}

/** Which of a build's `overrides` to load, and as what. PURE: no network, no scene.
 *
 *  An override is a descendant with a newer element-level publish that the build left out, so the
 *  ancestor's mesh and the element's own geometry sit side by side. Entries that name no node,
 *  subject or revision are dropped (the answer is the provider's word), a repeat is loaded once,
 *  the parent's own source is never an override of itself, and one already in the scene is left
 *  alone. The ref is the element's OWN publish: its `subject` asked for the delivery, `node` only
 *  when it differs, exactly as the browser's own Load names a node. */
export function planOverrideLoads(
  parent: NodeRef,
  overrides: readonly Partial<WireBuildOverride>[] | null | undefined,
  isLoaded: (sourceName: string) => boolean,
): OverrideLoad[] {
  const seen = new Set<string>([assetSourceName(parent)]);
  const out: OverrideLoad[] = [];
  for (const o of overrides ?? []) {
    if (!o || !o.node || !o.subject || !o.revision) continue;
    const ref: NodeRef = {
      provider: o.provider || parent.provider,
      collection: parent.collection,
      subject: o.subject,
      revision: o.revision,
      ...(o.node !== o.subject ? { node: o.node } : {}),
    };
    const name = assetSourceName(ref);
    if (seen.has(name) || isLoaded(name)) continue;
    seen.add(name);
    out.push({ ref });
  }
  return out;
}

/** How many override models are prepared (built, downloaded) at once: a build can touch many
 *  elements, and each is a request and possibly a build job. */
export const OVERRIDE_CONCURRENCY = 3;

/** Run `fn` over `items` with at most `limit` in flight, in order of start. Never rejects: each
 *  result says whether it succeeded, so one failure does not stop the others. */
export async function mapLimited<T, R>(
  items: readonly T[],
  limit: number,
  fn: (item: T) => Promise<R>,
): Promise<PromiseSettledResult<R>[]> {
  const results: PromiseSettledResult<R>[] = new Array(items.length);
  let next = 0;
  const lane = async () => {
    while (next < items.length) {
      const i = next++;
      try {
        results[i] = { status: "fulfilled", value: await fn(items[i]) };
      } catch (reason) {
        results[i] = { status: "rejected", reason };
      }
    }
  };
  await Promise.all(Array.from({ length: Math.max(1, Math.min(limit, items.length)) }, lane));
  return results;
}

/** A refusal this module makes on purpose -- an unreadable/disagreeing build
 *  summary, or a job that ended in `error`/`cancelled`. Named separately from
 *  a plain network `Error` so a caller can show "refused" rather than
 *  "failed" when it matters, though both carry their reason in `.message`. */
export class DeliveryError extends Error {
  constructor(message: string) {
    super(message);
    this.name = "DeliveryError";
  }
}

/** The build's answer was "nothing here to draw" (`empty` in the summary, the builder's
 *  `NothingToBuild`): the node is real, but holds no element type the builder draws. Not a
 *  failure -- a caller reports these together, quietly, and never as an error. */
export class NothingToDraw extends DeliveryError {
  constructor(message: string) {
    super(message);
    this.name = "NothingToDraw";
  }
}

/** The load was cancelled (`LoadNodeDeps.signal`): it stopped where it was, by request. Neither a
 *  failure nor an answer -- a caller just clears the row. */
export class LoadCancelled extends DeliveryError {
  constructor() {
    super("load cancelled");
    this.name = "LoadCancelled";
  }
}

function throwIfCancelled(deps: LoadNodeDeps): void {
  if (deps.signal?.aborted) throw new LoadCancelled();
}

// --- wire -> the browser's model ---------------------------------------------------

export function parseDeliveryClaim(wire: WireDeliveryClaim): DeliveryClaim {
  if (wire.kind === "mesh") {
    const mesh: MeshDelivery = {
      kind: "mesh",
      url: wire.url,
      headers: wire.headers,
      sourceUpAxis: wire.source_up_axis,
      revision: wire.revision,
      provider: wire.provider,
    };
    return mesh;
  }
  const build: BuildDelivery = {
    kind: "build",
    capability: wire.capability,
    options: wire.options,
    fingerprintInputs: wire.fingerprint_inputs,
    revision: wire.revision,
    provider: wire.provider,
  };
  return build;
}

// --- the build summary: parse + validate, mirroring ada/assets/build.py ------------

const BUILD_SCHEMA = "ada.assets/build@1";

export interface BuildProvenance {
  readonly provider: string;
  readonly collection: string;
  readonly subject: string;
  readonly revision: string;
  readonly node: string | null;
  readonly fingerprint: string;
  readonly builtAt: string;
  readonly adapyVersion?: string;
  readonly providerVersion?: string;
  readonly hierarchySource?: string;
}

export interface ParsedBuildSummary {
  readonly ok: boolean;
  readonly glbKey: string;
  readonly glbSize?: number;
  readonly provenance: BuildProvenance;
  readonly counts: Readonly<Record<string, number>>;
  readonly warnings: readonly string[];
  readonly error: string | null;
  /** The builder found nothing to draw; `error` says why. */
  readonly empty: boolean;
  /** A group build's nodes: each one's own GLB, or why it drew nothing. */
  readonly parts: readonly { readonly node: string; readonly name: string | null; readonly glbKey: string | null; readonly error: string | null }[];
}

function isRecord(v: unknown): v is Record<string, unknown> {
  return typeof v === "object" && v !== null && !Array.isArray(v);
}

/** Read a build summary blob. An unknown schema is REFUSED, never partially
 *  read -- the same rule `parse_hierarchy`/`parse_manifest` hold elsewhere in
 *  this store: a document core cannot fully understand is not "mostly fine". */
export function parseBuildSummary(doc: unknown): ParsedBuildSummary {
  if (!isRecord(doc)) {
    throw new DeliveryError(`build summary must be a JSON object, got ${doc === null ? "null" : typeof doc}`);
  }
  if (doc.schema !== BUILD_SCHEMA) {
    throw new DeliveryError(
      `unknown build summary schema ${JSON.stringify(doc.schema)}: this core reads ${JSON.stringify(BUILD_SCHEMA)} only. ` +
        `Refusing rather than reading the fields it recognises.`,
    );
  }
  const provRaw = doc.provenance;
  if (!isRecord(provRaw)) {
    throw new DeliveryError("build summary has no 'provenance' object -- a build must name what it built");
  }
  const required = ["provider", "collection", "subject", "revision", "fingerprint"] as const;
  const missing = required.filter((k) => !(k in provRaw));
  if (missing.length) {
    throw new DeliveryError(`provenance missing required field(s): ${missing.join(", ")}`);
  }
  const provenance: BuildProvenance = {
    provider: String(provRaw.provider),
    collection: String(provRaw.collection),
    subject: String(provRaw.subject),
    revision: String(provRaw.revision),
    node: provRaw.node == null ? null : String(provRaw.node),
    fingerprint: String(provRaw.fingerprint),
    builtAt: provRaw.built_at != null ? String(provRaw.built_at) : "",
    adapyVersion: provRaw.adapy_version != null ? String(provRaw.adapy_version) : undefined,
    providerVersion: provRaw.provider_version != null ? String(provRaw.provider_version) : undefined,
    hierarchySource: provRaw.hierarchy_source != null ? String(provRaw.hierarchy_source) : undefined,
  };
  const countsRaw = doc.counts ?? {};
  if (!isRecord(countsRaw)) {
    throw new DeliveryError(`'counts' must be an object, got ${typeof countsRaw}`);
  }
  const counts: Record<string, number> = {};
  for (const [k, v] of Object.entries(countsRaw)) counts[k] = Number(v);
  return {
    ok: Boolean(doc.ok ?? false),
    glbKey: doc.glb_key != null ? String(doc.glb_key) : "",
    glbSize: typeof doc.glb_size === "number" ? doc.glb_size : undefined,
    provenance,
    counts,
    warnings: Array.isArray(doc.warnings) ? doc.warnings.map(String) : [],
    error: doc.error != null ? String(doc.error) : null,
    empty: doc.empty === true,
    parts: (Array.isArray(doc.parts) ? doc.parts : []).filter(isRecord).map((p) => ({
      node: String(p.node),
      name: p.name != null ? String(p.name) : null,
      glbKey: p.glb_key != null ? String(p.glb_key) : null,
      error: p.error != null ? String(p.error) : null,
    })),
  };
}

/** Refuse a summary that does not answer THIS request, naming the field that
 *  disagrees. Ported from `validate_build_summary` (`ada/assets/build.py`):
 *  core validates identity -- the fields the derived key was composed from --
 *  and that `glb_key` sits under the prefix core composed, and nothing else;
 *  everything past that in the document is the provider's word about itself. */
export function validateBuildSummary(
  summary: ParsedBuildSummary,
  request: {
    readonly provider: string;
    readonly collection: string;
    readonly subject: string;
    readonly revision: string;
    readonly node: string;
    readonly fingerprint: string;
    readonly derivedPrefix: string;
  },
): void {
  if (summary.empty) {
    throw new NothingToDraw(summary.error || "the build found nothing to draw");
  }
  if (!summary.ok) {
    throw new DeliveryError(summary.error || "build reported ok=false without an error");
  }
  const p = summary.provenance;
  const checks: readonly [string, string, string | null][] = [
    ["provider", request.provider, p.provider],
    ["collection", request.collection, p.collection],
    ["subject", request.subject, p.subject],
    ["revision", request.revision, p.revision],
    ["node", request.node, p.node],
    ["fingerprint", request.fingerprint, p.fingerprint],
  ];
  for (const [field, want, got] of checks) {
    if (want !== got) {
      throw new DeliveryError(
        `build summary answers a different request: provenance.${field} is ${JSON.stringify(got)}, ` +
          `this request is ${JSON.stringify(want)}`,
      );
    }
  }
  if (!summary.glbKey) {
    throw new DeliveryError("build summary has no 'glb_key'");
  }
  if (!summary.glbKey.startsWith(`${request.derivedPrefix}/`)) {
    throw new DeliveryError(
      `build summary's glb_key ${JSON.stringify(summary.glbKey)} is outside the prefix core composed ` +
        `(${request.derivedPrefix}/) -- a build may only write under its own derived prefix`,
    );
  }
}

// --- loadNode ------------------------------------------------------------------

/** REST + build-summary calls `loadNode` makes. Kept narrow (three methods,
 *  wire shapes in/out) so a test double is three one-line functions. */
export interface DeliveryApi {
  /** `subject` names the manifest-owning node when it differs from `node` --
   *  a covered (`ghost`/`below`) build. Omitted, the route defaults it to
   *  `node`. The derived key and fingerprint are always scoped by `node`, so
   *  two covered nodes under the same ancestor are two builds. */
  buildAssetNode(
    scope: string,
    body: {
      provider: string;
      collection: string;
      node?: string;
      /** Instead of `node`: several nodes of `subject`, built as one model (`loadGroupModel`). */
      nodes?: readonly string[];
      subject?: string;
      revision?: string;
      force?: boolean;
      browser?: boolean;
    },
    opts?: { runOnWorker?: boolean },
  ): Promise<WireBuildAssetResponse>;
  /** The parsed build summary at `key` (the blob route auto-decompresses
   *  gzip-at-rest JSON, so the caller hands back a plain parsed document). */
  getBuildSummary(scope: string, key: string): Promise<unknown>;
  /** One poll tick of a job's status -- mirrors the subset of `ConvertResponse`
   *  every job (conversion or plugin) reports through `GET /convert/{job_id}`. */
  jobStatus(jobId: string): Promise<{ status: string; error: string | null }>;
  /** A node's delivery claim as `provider` published it, asked of the SUBJECT that owns the
   *  manifest. Only what loading a build's overrides needs: without it they are skipped, warned. */
  getAssetDelivery?(
    scope: string,
    provider: string,
    collection: string,
    subject: string,
    opts?: { revision?: string },
  ): Promise<WireDeliveryClaim>;
}

/** Everything `loadNode` needs beyond the network: put a model in the scene
 *  (a provider's URL as given, a stored one by its key), ask whether a source
 *  name is already there, name a stored model by its blob URL, and (optionally) hand a build job to the global toast. */
export interface LoadNodeDeps {
  api: DeliveryApi;
  loadModelFromUrl: (
    owner: string,
    url: string,
    opts?: { sourceName?: string; displayName?: string; headers?: Record<string, string>; sourceUpAxis?: "z" | "y" },
  ) => Promise<void>;
  /** Load the model stored at `key` of `scope`: by a link to the object store first, through the
   *  server where that does not work. The link and the server's authorization are got at load
   *  time, not at prepare time: a bulk load prepares ahead, and a build can outlive both. */
  loadStoredModel: (
    scope: string,
    key: string,
    opts: { sourceName: string; displayName?: string; sourceUpAxis?: "z" | "y"; signal?: AbortSignal },
  ) => Promise<void>;
  isLoaded: (sourceName: string) => boolean;
  blobUrl: (scope: string, key: string) => string;
  trackJob?: (opts: { jobId: string; label: string; derivedKey?: string; scope?: string }) => void;
  /** Poll backoff between job-status checks. Defaults to a real 1.5s timer;
   *  tests inject an instant no-op so a job/poll test runs with no fake timers
   *  and no real delay. */
  wait?: (ms: number) => Promise<void>;
  /** Clock the poll timeout is measured against. Injected for the same reason
   *  as `wait`: a test proves the give-up path without waiting ten minutes. */
  now?: () => number;
  /** Aborted, the load stops at its next step with `LoadCancelled`: no build is asked for, a build
   *  is no longer waited on, and nothing more is put in the scene. Cancelling the build JOB is the
   *  owner of the signal's business (an operation cancels the jobs it tracked). */
  signal?: AbortSignal;
  /** Build in the browser where this viewer can (see `BrowserAssetBuild`). Absent, every build
   *  is the worker's, as before. */
  browserBuild?: BrowserAssetBuild;
}

/** Which engine builds a capability, and the browser's own build. The real one is
 *  `services/compute/assetBuild.ts`; tests hand in fakes. */
export interface BrowserAssetBuild {
  /** The execution policy's order for `asset_build` / `capability` (worker access applied), and
   *  whether the browser can build it at all (a baked wheel registers the capability's builder).
   *  `browserPath` false: the worker is the only path, asked without `X-Ada-Run-On`. */
  route(capability: string): Promise<{ engines: readonly ("pyodide" | "worker" | "native")[]; browserPath: boolean }>;
  /** Run the build `built` planned (`execution: "browser"`) and store it with the server, which
   *  validates it (`POST /assets/build/result`). Resolves once the summary is at `derived_key`. */
  run(scope: string, built: WireBuildAssetResponse, request: BuildUploadRequest, signal?: AbortSignal): Promise<void>;
}

const OWNER = "assets";
const POLL_INTERVAL_MS = 1500;
/** How long a build may sit before the tab stops waiting on it.
 *
 * BOUNDED BECAUSE THIS DESIGN MAKES "NOBODY WILL RUN IT" REACHABLE. A build
 * claim routes to the pool advertising its capability, and a capability no
 * pool advertises is an ordinary deployment state (an image without the
 * builder, a pool scaled to zero) -- the job is then perfectly healthy and
 * simply never picked up. An unbounded poll renders that as a spinner that
 * never resolves, which is the one reading that is certainly wrong. Giving up
 * does NOT cancel the job: it may still be picked up later, and loading the
 * node again will find its summary already at the derived key. */
const POLL_TIMEOUT_MS = 10 * 60 * 1000;

async function pollToTerminal(deps: LoadNodeDeps, jobId: string, capability: string): Promise<void> {
  const wait = deps.wait ?? ((ms: number) => new Promise<void>((resolve) => setTimeout(resolve, ms)));
  const now = deps.now ?? (() => Date.now());
  const startedAt = now();
  for (;;) {
    throwIfCancelled(deps);
    const status = await deps.api.jobStatus(jobId);
    if (status.status === "done") return;
    if (status.status === "error" || status.status === "cancelled") {
      throw new DeliveryError(`asset build ${status.status}${status.error ? `: ${status.error}` : ""}`);
    }
    if (now() - startedAt >= POLL_TIMEOUT_MS) {
      throw new DeliveryError(
        `asset build ${jobId} is still ${status.status} after ${Math.round(POLL_TIMEOUT_MS / 60000)} min. ` +
          `It is queued for the pool advertising '${capability}'; if no worker serves that capability ` +
          `the job waits indefinitely. The build was not cancelled -- loading this node again will pick ` +
          `up its result if it does finish.`,
      );
    }
    await wait(POLL_INTERVAL_MS);
  }
}

type BuildBody = { provider: string; collection: string; node: string; subject?: string; revision?: string };

/** `POST /assets/build`, routed by the execution policy's `asset_build` order.
 *
 *  The browser first (the default, when a baked wheel registers the capability's builder): the
 *  route plans the build without enqueueing it, the browser builds and uploads it, and the server
 *  validates the upload before storing it at the key it composed. A failed browser build falls to
 *  the worker when the order lists it next (an explicit choice, `X-Ada-Run-On: worker`, judged by
 *  the server). With no browser path, the worker builds it, unjudged, as before. Answers the
 *  route's reply: a cached one, a worker job, or a browser build already stored. */
async function requestBuild(
  deps: LoadNodeDeps,
  scope: string,
  body: BuildBody,
  capability: string,
): Promise<WireBuildAssetResponse> {
  const browser = deps.browserBuild;
  const route = browser ? await browser.route(capability) : null;
  if (!browser || !route || !route.browserPath) return deps.api.buildAssetNode(scope, body);
  const engines = route.engines.filter((e) => e === "pyodide" || e === "worker");
  if (!engines.length) {
    throw new DeliveryError(
      `No execution engine is allowed for asset_build (${capability}). ` +
        "Ask an administrator to change the execution policy in the Admin Panel (Execution).",
    );
  }
  let lastError: unknown = null;
  for (const engine of engines) {
    throwIfCancelled(deps);
    if (engine === "worker") {
      if (lastError) console.info(`[execution] asset_build ${capability}: Pyodide failed (${String((lastError as Error)?.message ?? lastError)}); trying Server worker`);
      return deps.api.buildAssetNode(scope, body, { runOnWorker: true });
    }
    try {
      const planned = await deps.api.buildAssetNode(scope, { ...body, browser: true });
      if (planned.cached || planned.execution !== "browser") return planned;
      if (!planned.build) throw new DeliveryError("the browser build was planned without a build block");
      await browser.run(scope, planned, { ...body, revision: planned.revision }, deps.signal);
      return planned;
    } catch (err) {
      if (err instanceof LoadCancelled || (err as { name?: string })?.name === "AbortError") throw err;
      lastError = err;
    }
  }
  throw lastError;
}

/** Turn one claim into scene content and hand back what got loaded.
 *
 *  `mesh`  -> resolve the URL (a storage key for `published`, already
 *             absolute for a live provider) and load it directly. No job, no
 *             derived blob, no provenance beyond the claim's own `revision`.
 *  `build` -> `POST /assets/build`; `cached: true` reads the summary straight
 *             from `derived_key` (no job was enqueued -- a REPEAT is not a
 *             job, per the route's own doc). Otherwise the job is handed to
 *             the toast (best-effort) and polled to `done` here, then the
 *             summary is read. Either way the summary is validated against
 *             the request BEFORE its `glb_key` is ever loaded.
 *
 *  A source name already in the scene short-circuits before any of the
 *  above: `assetSourceName` is scene identity, so a second load of the same
 *  node is a lookup, never a fetch.
 *
 *  `displayName` is the node as the tree shows it, for its root row in the scene. */
export async function loadNode(
  deps: LoadNodeDeps,
  scope: string,
  ref: NodeRef,
  claim: DeliveryClaim,
  displayName?: string,
): Promise<LoadedAsset> {
  if (deps.isLoaded(assetSourceName(ref))) {
    return { sourceName: assetSourceName(ref), ref, revision: ref.revision, provider: ref.provider };
  }
  return loadPrepared(deps, ref, prepareNode(deps, scope, ref, claim), displayName);
}

/** Everything `loadNode` needs to put a node in the scene, worked out ahead of doing so: the URL
 *  to load (a build's GLB, built first when it was not yet), and what the load reports. */
export interface PreparedNode {
  /** Where a provider's own model is fetched from, as the provider gave it. For a `stored` one its
   *  blob URL: the name its bytes are kept under when they are downloaded ahead of the load. */
  url: string;
  headers?: Record<string, string>;
  /** The model lies in the viewer's own storage, and is loaded by its key. */
  stored?: { readonly scope: string; readonly key: string };
  sourceUpAxis?: "z" | "y";
  revision: string;
  provider: string;
  glbKey?: string;
  /** The model's size in bytes, when the build's summary says: what a bulk load budgets the
   *  models it downloads ahead by. */
  glbSize?: number;
  counts?: Readonly<Record<string, number>>;
  warnings?: readonly string[];
  /** A build's `overrides` (and the scope to load them in), loaded after the build itself. */
  scope?: string;
  overrides?: readonly WireBuildOverride[];
}

/** The scene-side half of `loadNode`: put an already-prepared node in the scene. ``prepared`` is a
 *  promise so a bulk load can start preparing the next nodes -- their builds can take minutes --
 *  while this one loads; a node already in the scene is not loaded again. */
export async function loadPrepared(
  deps: LoadNodeDeps,
  ref: NodeRef,
  prepared: Promise<PreparedNode>,
  displayName?: string,
): Promise<LoadedAsset> {
  const sourceName = assetSourceName(ref);
  const p = await prepared;
  // A build that finished after the load was cancelled stays out of the scene.
  throwIfCancelled(deps);
  if (deps.isLoaded(sourceName)) {
    return { sourceName, ref, revision: p.revision, provider: p.provider };
  }
  await loadPreparedModel(deps, p, sourceName, displayName);
  const overrides = await loadOverrides(deps, ref, p);
  return {
    sourceName,
    ref,
    revision: p.revision,
    provider: p.provider,
    ...(overrides.length ? { overrides } : {}),
    ...(p.glbKey ? { glbKey: p.glbKey } : {}),
    ...(p.counts ? { counts: p.counts } : {}),
    ...(p.warnings ? { warnings: p.warnings } : {}),
    ...(displayName ? { label: displayName } : {}),
  };
}

/** Put a prepared model in the scene: a stored one by its key, a provider's own from its URL,
 *  with the provider's headers and no others. */
async function loadPreparedModel(deps: LoadNodeDeps, p: PreparedNode, sourceName: string, displayName?: string): Promise<void> {
  const opts = {
    sourceName,
    ...(displayName ? { displayName } : {}),
    ...(p.sourceUpAxis ? { sourceUpAxis: p.sourceUpAxis } : {}),
  };
  if (!p.stored) {
    const { headers } = p;
    await deps.loadModelFromUrl(OWNER, p.url, { ...opts, ...(headers && Object.keys(headers).length ? { headers } : {}) });
    return;
  }
  try {
    await deps.loadStoredModel(p.stored.scope, p.stored.key, { ...opts, ...(deps.signal ? { signal: deps.signal } : {}) });
  } catch (e) {
    // Cancelled while the link was asked for: a cancelled load, not a failed one.
    throwIfCancelled(deps);
    throw e;
  }
}

/** Load a build's overrides, each the way the browser loads a node normally -- its delivery asked
 *  of its own subject, then mesh / build -- with `OVERRIDE_CONCURRENCY` in flight. Part of the
 *  parent's load: the names it returns ride on the parent's `LoadedAsset`, so unloading the
 *  parent takes them out. A failed override is a console warning and costs nothing else. */
async function loadOverrides(deps: LoadNodeDeps, parent: NodeRef, p: PreparedNode): Promise<string[]> {
  const plan = planOverrideLoads(parent, p.overrides, deps.isLoaded);
  if (!plan.length) return [];
  const scope = p.scope;
  const getDelivery = deps.api.getAssetDelivery;
  if (!scope || !getDelivery) {
    console.warn(`build of ${assetSourceName(parent)}: ${plan.length} override(s) not loaded, no delivery route`);
    return [];
  }
  const results = await mapLimited(plan, OVERRIDE_CONCURRENCY, async ({ ref }) => {
    const wire = await getDelivery.call(deps.api, scope, ref.provider, ref.collection, ref.subject, { revision: ref.revision });
    const asset = await loadPrepared(deps, ref, prepareNode(deps, scope, ref, parseDeliveryClaim(wire)));
    return asset.sourceName;
  });
  const loaded: string[] = [];
  results.forEach((r, i) => {
    if (r.status === "fulfilled") loaded.push(r.value);
    else console.warn(`override ${assetSourceName(plan[i].ref)} not loaded:`, r.reason);
  });
  return loaded;
}

/** The network half of `loadNode`: a claim to the URL its model loads from -- for a `build`
 *  claim, after the build (a job, polled) has produced it. Touches nothing in the scene. */
export async function prepareNode(
  deps: LoadNodeDeps,
  scope: string,
  ref: NodeRef,
  claim: DeliveryClaim,
): Promise<PreparedNode> {
  throwIfCancelled(deps);
  if (claim.kind === "mesh") {
    // The built-in `published` provider mints `url` as a storage KEY, not an
    // absolute URL (`routes/assets.py`'s mesh branch: `"url": mesh_key`) --
    // told apart from a live provider's (possibly presigned) absolute URL by
    // SHAPE, never by provider id, so no provider-conditional code lands here.
    const absolute = /^[a-z][a-z0-9+.-]*:\/\//i.test(claim.url);
    const from = absolute
      ? { url: claim.url, headers: claim.headers }
      : { url: deps.blobUrl(scope, claim.url), stored: { scope, key: claim.url } };
    return { ...from, sourceUpAxis: claim.sourceUpAxis, revision: claim.revision, provider: claim.provider };
  }

  // `node` is the row actually built -- the clicked row for a covered load,
  // the subject itself otherwise. `subject` names the manifest-owning
  // ancestor whenever it differs, so the route reads the right claim while
  // still scoping the derived key/fingerprint to `node` (Decision 3): two
  // rows covered by the same ancestor are two builds, not one shared blob.
  const node = ref.node ?? ref.subject;
  const body = {
    provider: ref.provider,
    collection: ref.collection,
    node,
    subject: ref.subject,
    revision: ref.revision,
  };
  const built = await requestBuild(deps, scope, body, claim.capability);
  return (await finishBuild(deps, scope, ref, built, `${ref.collection}/${node}`)).prepared;
}

/** From the build route's answer to a model that can be loaded: the job waited for when there is
 *  one, then the summary read and validated against what was asked. */
async function finishBuild(
  deps: LoadNodeDeps,
  scope: string,
  ref: NodeRef,
  built: WireBuildAssetResponse,
  label: string,
): Promise<{ prepared: PreparedNode; summary: ParsedBuildSummary }> {
  if (!built.cached && built.execution !== "browser") {
    if (!built.job_id) {
      throw new DeliveryError("asset build reported neither a cached summary nor a job id");
    }
    deps.trackJob?.({
      jobId: built.job_id,
      label,
      derivedKey: built.derived_key,
    });
    await pollToTerminal(deps, built.job_id, built.capability);
  }

  // A cached answer brings its summary along; it is validated below like one fetched.
  const doc =
    built.cached && built.summary != null ? built.summary : await deps.api.getBuildSummary(scope, built.derived_key);
  const summary = parseBuildSummary(doc);
  const derivedPrefix = built.derived_key.slice(0, built.derived_key.lastIndexOf("/"));
  validateBuildSummary(summary, {
    provider: built.provider,
    collection: ref.collection,
    subject: built.subject,
    revision: built.revision,
    node: built.node,
    fingerprint: built.fingerprint,
    derivedPrefix,
  });

  const prepared: PreparedNode = {
    url: deps.blobUrl(scope, summary.glbKey),
    stored: { scope, key: summary.glbKey },
    revision: built.revision,
    provider: built.provider,
    glbKey: summary.glbKey,
    ...(summary.glbSize ? { glbSize: summary.glbSize } : {}),
    counts: summary.counts,
    warnings: summary.warnings.length ? summary.warnings : undefined,
    ...(built.overrides?.length ? { scope, overrides: built.overrides } : {}),
  };
  return { prepared, summary };
}

// --- several nodes as one model ------------------------------------------------------------------

/** Load `nodes` of `ref`'s subject as ONE model named `label`: one build, one download. Resolves
 *  what each node is loaded as (its own ref and GLB, `within` the one model), and the nodes that
 *  hold nothing to draw. `ref` is the subject at a settled revision, `capability` its claim's.
 *
 *  Rejects where that cannot be done -- a server without the route, a build this viewer's policy
 *  gives to the browser, parts that do not merge -- with nothing put in the scene: the caller then
 *  loads them one by one. Also where a node with a `called` is not called that in its model: the
 *  caller had only another provider's word for which node it is. */
export async function loadGroupModel(
  deps: LoadNodeDeps,
  scope: string,
  ref: NodeRef,
  capability: string,
  nodes: readonly { readonly node: string; readonly label?: string; readonly called?: string }[],
  label: string,
): Promise<{ sourceName: string; assets: LoadedAsset[]; empty: { node: string; reason: string }[] }> {
  throwIfCancelled(deps);
  const ids = nodes.map((n) => n.node);
  const sourceName = groupSourceName(ref, ids);
  if (deps.isLoaded(sourceName)) return { sourceName, assets: [], empty: [] };
  const route = deps.browserBuild ? await deps.browserBuild.route(capability) : null;
  const chosen = !!route?.browserPath;
  if (chosen && route?.engines.find((e) => e === "pyodide" || e === "worker") !== "worker") {
    throw new DeliveryError(`${capability} is built in the browser here, one node at a time`);
  }
  const { provider, collection, subject, revision } = ref;
  const body = { provider, collection, subject, revision, nodes: ids };
  const built = await deps.api.buildAssetNode(scope, body, chosen ? { runOnWorker: true } : undefined);
  if (!built.nodes) throw new DeliveryError("this server does not build several nodes as one model");
  const { prepared, summary } = await finishBuild(deps, scope, ref, built, label);
  throwIfCancelled(deps);
  const names = new Map(summary.parts.map((p) => [p.node, p.name]));
  const other = nodes.find((n) => n.called !== undefined && names.get(n.node) !== n.called);
  if (other) throw new DeliveryError(`${provider} does not publish ${other.called} as ${other.node}`);
  const labels = new Map(nodes.flatMap((n) => (n.label ? [[n.node, n.label] as const] : [])));
  nameGroupParts(sourceName, labels);
  await loadPreparedModel(deps, prepared, sourceName, label);
  const overrides = await loadOverrides(deps, ref, prepared);
  const within: GroupHolder = {
    sourceName,
    glbKey: summary.glbKey,
    label,
    nodes: nodes.map((n) => ({ node: n.node, ...(n.label ? { label: n.label } : {}) })),
  };
  const assets: LoadedAsset[] = [];
  const empty: { node: string; reason: string }[] = [];
  for (const part of summary.parts) {
    if (!part.glbKey) {
      empty.push({ node: part.node, reason: part.error ?? "the build found nothing to draw" });
      continue;
    }
    const partRef: NodeRef = { provider, collection, subject, revision, ...(part.node !== subject ? { node: part.node } : {}) };
    const name = labels.get(part.node);
    assets.push({
      sourceName: assetSourceName(partRef),
      ref: partRef,
      revision,
      provider,
      glbKey: part.glbKey,
      within,
      ...(name ? { label: name } : {}),
      // The model's own, told once: on its first part.
      ...(!assets.length && overrides.length ? { overrides } : {}),
      ...(!assets.length && prepared.warnings ? { warnings: prepared.warnings } : {}),
    });
  }
  return { sourceName, assets, empty };
}
