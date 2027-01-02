// The clash-check routes: `POST /api/scopes/{scope}/clash-check`, `POST .../clash-detail`.
//
// A clash check identifies the joints in a loaded model's SOURCE -- never its GLB, which is
// triangles with no members -- and groups them by type (`ada.clash/result@1`,
// `src/ada/clash/result.py`). A clash-detail hand-off re-derives a chosen group's joints from the
// CACHED result (same options hash, so the ids are stable) and calls a registered spec's builder
// on the capability it advertises. Both are ordinary worker jobs, polled through the SAME
// `/convert/{job_id}` route every other job in this viewer uses (`./conversion`'s
// `convertStatus`) -- there is no separate clash job-status endpoint (Phase 6 brief).
//
// This module returns WIRE shapes only (snake_case, exactly what the route sends);
// `state/clashCheckStore.ts` is the one place that parses them into the model the panel reads,
// the same Wire/model split `services/api/assets.ts` + `@/assets/*` already hold.

import { runtime } from "@/runtime/config";
import type { GroupMember } from "@/utils/groups/savedGroups";

import { postCoreJob } from "@/services/compute/coreJobs";

import { authedFetch, jsonOrThrow, type ScopeUrl } from "./client";
import { filesApi } from "./files";

/** One registered spec that could detail a joint, exactly as the result document names it.
 *
 *  `capability` ABSENT (`null`/`undefined`) means a BUILT-IN spec that runs in core's own
 *  default pool -- it needs no live worker, so the panel offers it unconditionally
 *  (`ada/clash/builtin_specs.py`: "THEY CARRY NO CAPABILITY. A built-in spec runs wherever core
 *  runs ... so its capability is `None` and the panel offers it without asking a heartbeat.").
 *  `capability` PRESENT names the pool an out-of-tree spec is routed to; core never learns which
 *  package registered it (Decision 1's "capabilities present, never provider id" convention). */
export interface WireClashApplicableSpec {
  readonly spec: string;
  readonly capability?: string | null;
  readonly tags?: readonly string[];
  readonly priority?: number;
}

export interface WireClashJointMember {
  readonly name: string;
  /** `MemberKind.name` -- `"BEAM" | "PLATE"`, core vocabulary only. */
  readonly kind: string;
  readonly guid?: string | null;
  /** The section FAMILY (`section.type.value.upper()`, e.g. `"I"`, `"BOX"`) -- never the full
   *  profile designation, which no spec compares against. */
  readonly section?: string | null;
  /** Column | Girder | Brace for a beam; absent for a plate. */
  readonly member_type?: string | null;
  /** `incoming` | `landing`, where the checker resolved which member lands on which. @2. */
  readonly role?: string | null;
  /** `start` | `end`: which end of this member is at the contact. @2. */
  readonly end?: string | null;
}

/** What a geometric pass measured at a contact (`ClashContact`, `ada/clash/result.py`). Every
 *  field optional, and ABSENT means not measured -- never zero. `near_points` follows the joint's
 *  `members` order; `normal` points from the first member to the second. */
export interface WireClashContact {
  readonly normal?: readonly [number, number, number];
  /** How deep the solids overlap, 0 where they only touch or are apart. Without a `gap` beside it
   *  (a document written before there was one) it may be the size of a gap instead. */
  readonly penetration_depth?: number;
  /** How far apart they are, 0 where they touch or overlap. */
  readonly gap?: number;
  readonly near_points?: readonly (readonly [number, number, number])[];
  readonly contact_area?: number;
  readonly security_margin?: number;
  readonly incoming_angle_deg?: number;
  /** The unit of its points; the result's where it says none. Its sizes are in metres whatever it is. */
  readonly units?: string;
  /** The checker's own, outside this vocabulary. Shown, never interpreted. */
  readonly extras?: Readonly<Record<string, unknown>>;
}

export interface WireClashJoint {
  readonly id: string;
  readonly centre: readonly [number, number, number];
  /** Which PASS found this joint (`ada/clash/passes.py`). Absent in a document written before
   *  joints carried their producer, where core's beam pass was the only one there. */
  readonly origin?: string;
  /** What a geometric pass measured at the contact; absent for a pass that works on axes. */
  readonly contact?: WireClashContact | null;
  readonly members: readonly WireClashJointMember[];
  readonly type_key: string;
  readonly type_label: string;
  readonly applicable?: readonly WireClashApplicableSpec[];
}

export interface WireClashGroup {
  readonly type_key: string;
  readonly type_label: string;
  readonly count: number;
  readonly joint_ids: readonly string[];
  readonly applicable?: readonly WireClashApplicableSpec[];
}

/** `ada.clash/result@1` on the wire. `counts` OMITS what was not measured -- a pass that could
 *  not run (no CAD backend for the plate passes, e.g.) leaves its key absent rather than zeroed,
 *  so "no plate joints" and "plate joints were never looked for" stay distinguishable. `members`
 *  is always present when the check ran at all, which is what lets the panel tell "this source
 *  has no members" (`members === 0`, a normal, successful answer) apart from every other empty
 *  state. */
export interface WireClashResult {
  readonly schema: string;
  readonly source_key: string;
  readonly source_sha256?: string | null;
  readonly options: Readonly<Record<string, unknown>>;
  readonly counts: Readonly<Record<string, number>>;
  readonly joints: readonly WireClashJoint[];
  readonly groups: readonly WireClashGroup[];
  readonly provenance: Readonly<Record<string, unknown>>;
  readonly warnings?: readonly string[];
  /** Every pass the check knew about, run or not. What the producer filter is built from. */
  readonly passes?: readonly WireClashPass[];
  /** The unit of the joints' centres and the contacts' points: `m` or `mm`. Absent in a document written before it was
   *  stated. The options and the contacts' sizes are in metres whatever it is. */
  readonly units?: string | null;
  /** The checker that ran, and its pool (@2). Absent on @1, where core's was the only one. */
  readonly checker?: string | null;
  readonly checker_capability?: string | null;
}

/** Core's own options -- tolerances and a subtree scope (`ada/clash/options.py`'s `ClashOptions`).
 *  No provider's OWN option rides in this document; `geometry_provider` names a provider id as
 *  data, the way a manifest does. */
export interface ClashCheckOptions {
  readonly out_of_plane_tol?: number;
  readonly point_tol?: number;
  readonly root?: string | null;
  readonly include_plate_joints?: boolean;
  /** Which registered PASSES to run, by name (`ada/clash/passes.py`). Omitted means every pass
   *  core can run by itself; a capability-bearing pass -- one a plugin contributed, routed to the
   *  pool that carries it -- is opt-in, because a pass routed to a pool that is not there would
   *  make every default check report a failure nobody asked for.
   *
   *  Pass NAMES, never a provider id: core never learns which package contributed one, the same
   *  convention `applicable`'s `capability` already follows. */
  readonly passes?: readonly string[];
  /** Which CHECKER runs the check (`ClashChecker`). Omitted means core's own. A contributed
   *  checker is routed to the pool advertising it, and owns its passes. */
  readonly checker?: string;
  /** The checker's own settings, as its advertised `options` form describes them. */
  readonly checker_options?: Readonly<Record<string, unknown>>;
  /** Which asset provider the members' GEOMETRY is read from (`ClashOptions.geometry_provider`).
   *  Omitted means each node is read by the provider that published it. A provider id here names
   *  one a live pool can read into members (`listGeometryProviders`); a node another provider
   *  published in the same collection is matched to it by NAME on the worker. */
  readonly geometry_provider?: string;
}

/** A provider a check could take its members' geometry from (`GET …/clash-check/geometry-providers`). */
export interface WireGeometryProvider {
  readonly id: string;
  readonly label?: string;
  /** Whether a live pool can read it into members right now. */
  readonly readable: boolean;
  readonly capability?: string | null;
  readonly origin?: string;
  readonly unavailable_reason?: string;
}

/** One setting a checker takes, as it advertises it. The panel draws these generically. */
export interface WireClashCheckerOption {
  readonly key: string;
  readonly label?: string;
  readonly type: "number" | "integer" | "boolean" | "string";
  readonly default?: number | boolean | string | null;
  readonly min?: number;
  readonly max?: number;
  readonly unit?: string;
  readonly help?: string;
}

/** A clash-check ENGINE the deployment could run (`GET …/clash-check/checkers`). */
export interface WireClashChecker {
  readonly slug: string;
  readonly name: string;
  readonly label?: string;
  readonly description?: string;
  /** The pool it runs on; `null` for core's, which runs anywhere. */
  readonly capability?: string | null;
  readonly passes?: readonly string[];
  readonly options?: readonly WireClashCheckerOption[];
  /** Whether core's tolerances (out-of-plane, point, plate joints) apply to it. */
  readonly uses_core_options?: boolean;
  readonly priority?: number;
  readonly origin?: string;
}

/** One pass the check knew about, and what became of it. Present for passes that were available
 *  and NOT selected too: "not run" and "found nothing" are different answers, and the panel
 *  offers the difference as a checkbox. */
export interface WireClashPass {
  readonly name: string;
  readonly ran: boolean;
  readonly found?: number;
  readonly reason?: string;
  /** The pool that can run it, or absent for one core runs anywhere. Lets the panel say WHY a
   *  pass is unavailable rather than merely that it is. */
  readonly capability?: string | null;
}

/** `POST …/clash-check/geometry-plan`: which of a check's members the chosen geometry provider has a
 *  node for, answered BEFORE the check by the same matching the worker runs. Members are in the
 *  group wire shape, as the CHECK resolves them (revision and provider filled in). */
export interface WireGeometryPlan {
  readonly geometry_provider: string;
  /** Re-addressed to the provider's node of the same name. */
  readonly matched: readonly { readonly from: GroupMember; readonly to: GroupMember }[];
  /** Would be left out: why, and the name the member was looked for under (`null` when its own
   *  provider published none) -- what a provider asked to publish it has to find it by -- and the
   *  row id its own provider published it under (`null` when its tree does not place it). */
  readonly unmatched: readonly {
    readonly member: GroupMember;
    readonly reason: string;
    readonly label?: string | null;
    readonly row?: string | null;
  }[];
  /** Read as they are: files, and nodes the provider published itself. */
  readonly unchanged: readonly GroupMember[];
}

export interface ClashCheckResponse {
  readonly job_id: string | null;
  readonly derived_key: string;
  /** `true`: the result already sits at `derived_key` -- nothing was enqueued (Decision 3's "a
   *  repeat is not a job", the same convention `assetsApi.buildAssetNode`'s `cached` follows). */
  readonly cached: boolean;
}

export interface ClashDetailResponse {
  readonly job_id: string | null;
  /** The RESULT document (`…/result.stats.json`) -- the produced-joints take-off, not a model. */
  readonly derived_key: string;
  /** The produced GLB. This, never `derived_key`, is what the scene loads: asking the converter
   *  for the stats json answers 415 Unsupported Media Type, which is how the viewer reported a
   *  detail run that had in fact succeeded. */
  readonly glb_key?: string;
  readonly cached?: boolean;
  /** The run's id among the scope's detail models (`GET .../clash-detail/models`). */
  readonly detail_id?: string;
}

/** One kept detail model, as `GET /scopes/{scope}/clash-detail/models` lists it (newest first):
 *  what it was detailed from, its spec, how its run ended, and -- once done -- what it holds. */
export interface WireDetailModel {
  readonly detail_id: string;
  readonly created_at: string;
  /** `queued` / `running` while its job is; then `done`, `error` or `cancelled`. */
  readonly status: string;
  readonly job_id?: string | null;
  readonly error?: string | null;
  readonly spec: string;
  /** The pool the spec ran on (`null`: core's own). */
  readonly capability?: string | null;
  readonly source: {
    /** `result`: a clash result (`result_key`); `run`: a convex-contact run (`run_key`). */
    readonly kind: "result" | "run" | string;
    readonly result_key?: string;
    readonly run_key?: string;
    readonly source_key?: string;
    readonly target?: Readonly<Record<string, unknown>>;
    readonly label?: string;
  };
  readonly label: string;
  /** How many joints were handed to the spec. */
  readonly requested?: number;
  readonly glb_key: string;
  readonly stats_key: string;
  readonly counts?: {
    readonly joints: number;
    readonly welds: number;
    readonly plates?: number;
    readonly skipped?: number;
    /** Joints not built (declined by every spec tried, or failed). */
    readonly not_built?: number;
    /** Seams of built joints that are not in the model. */
    readonly weld_failures?: number;
    /** Welds dropped because another joint's weld lies on the same seam (the seam is welded once). */
    readonly duplicate_welds?: number;
  } | null;
  /** Which specs built how many joints (a spec can fall through to a sibling). */
  readonly built_by?: Readonly<Record<string, number>> | null;
}

function checkBase(scope: ScopeUrl): string {
  return `${runtime.apiBase()}/scopes/${encodeURIComponent(scope)}/clash-check`;
}
function detailBase(scope: ScopeUrl): string {
  return `${runtime.apiBase()}/scopes/${encodeURIComponent(scope)}/clash-detail`;
}

/** WHAT IS BEING CHECKED, and the route takes exactly one addressing form.
 *
 *  A FILE is a source key core can read -- the same key the scene was loaded from. A NODE is a
 *  published asset subject, whose provider reads a format core has none: the check reaches the
 *  model through `ada.assets.concepts`, and core never learns the format.
 *
 *  A node is NOT addressed by its source key, even though it has one. A single upload is commonly
 *  referenced by many subjects, so the key answers "which bytes" and not "which node" -- and a
 *  check over a storey is not a check over the export containing it.
 */
export type ClashCheckTarget =
  | { readonly kind: "file"; readonly sourceKey: string }
  | {
      readonly kind: "node";
      readonly collection: string;
      readonly subject: string;
      readonly revision?: string | null;
      /** The node actually checked, when it differs from the subject that covers it. */
      readonly node?: string | null;
      /** Who published the covering subject, and every provider with content in the collection.
       *  For the panel's "geometry from" choice only -- never sent: the route reads the provider
       *  off the manifest itself. */
      readonly provider?: string | null;
      readonly collectionProviders?: readonly string[];
    }
  /** A SAVED GROUP: members from several models (files and/or nodes), checked together as one
   *  combined model. The members go on the wire exactly as the group stores them. */
  | {
      readonly kind: "group";
      readonly name: string;
      readonly members: readonly GroupMember[];
      /** The saved group's id, when it was picked from the saved groups -- what a convex-contact run
       *  is filed under. Never sent with a check: the members are the group there. */
      readonly id?: string | null;
    };

/** How a target reads in a job label or an error -- never parsed, only shown. */
export function describeClashTarget(target: ClashCheckTarget): string {
  if (target.kind === "file") return target.sourceKey;
  if (target.kind === "group") return `group ${target.name}`;
  return `${target.collection}/${target.subject}`;
}

/** The addressing part of the request body -- exactly one form. Exported for its test. */
export function clashTargetBody(target: ClashCheckTarget): Record<string, unknown> {
  if (target.kind === "file") return {source_key: target.sourceKey};
  if (target.kind === "group") return {group: {name: target.name, members: target.members}};
  return {
    collection: target.collection,
    subject: target.subject,
    ...(target.revision ? {revision: target.revision} : {}),
    ...(target.node ? {node: target.node} : {}),
  };
}

export const clashCheckApi = {
  async runClashCheck(
    scope: ScopeUrl,
    body: { target: ClashCheckTarget; options?: ClashCheckOptions },
  ): Promise<ClashCheckResponse> {
    // Run in this browser first when the execution policy says so (core_job, clash_check): the
    // route answers with the job as a claim and `postCoreJob` runs it here (services/compute/coreJobs.ts).
    return postCoreJob<ClashCheckResponse>(
      scope,
      checkBase(scope),
      // Exactly one addressing shape goes on the wire: the route refuses both at once, because
      // which model was checked would otherwise depend on the order it reads them in.
      { ...clashTargetBody(body.target), options: body.options ?? {} },
      "clash_check",
      `runClashCheck(${describeClashTarget(body.target)})`,
    );
  },

  /** Which members `geometryProvider` has no node for -- asked before a check through it, so the
   *  missing ones can be requested first. Reads published documents only; enqueues nothing. A file
   *  target has no provider and is never planned. */
  async geometryPlan(
    scope: ScopeUrl,
    body: { target: ClashCheckTarget; geometryProvider: string },
  ): Promise<WireGeometryPlan> {
    const r = await authedFetch(`${checkBase(scope)}/geometry-plan`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ ...clashTargetBody(body.target), geometry_provider: body.geometryProvider }),
    });
    return jsonOrThrow<WireGeometryPlan>(r, `geometryPlan(${describeClashTarget(body.target)})`);
  },

  async runClashDetail(
    scope: ScopeUrl,
    body: { result_key: string; joint_ids: readonly string[]; spec: string; options?: Record<string, unknown> },
  ): Promise<ClashDetailResponse> {
    return postCoreJob<ClashDetailResponse>(
      scope,
      detailBase(scope),
      { result_key: body.result_key, joint_ids: body.joint_ids, spec: body.spec, options: body.options ?? {} },
      "clash_detail",
      `runClashDetail(${body.spec})`,
    );
  },

  /** The scope's kept detail models, newest first. */
  async listDetailModels(scope: ScopeUrl): Promise<readonly WireDetailModel[]> {
    const r = await authedFetch(`${detailBase(scope)}/models`);
    return (await jsonOrThrow<{ models?: readonly WireDetailModel[] }>(r, "listDetailModels")).models ?? [];
  },

  /** Delete one kept detail model with its files. */
  async deleteDetailModel(scope: ScopeUrl, detailId: string): Promise<void> {
    const r = await authedFetch(`${detailBase(scope)}/models/${encodeURIComponent(detailId)}`, { method: "DELETE" });
    await jsonOrThrow<unknown>(r, `deleteDetailModel(${detailId})`);
  },

  /** The result document at `key` -- gzip-at-rest JSON through the blob route, the same pattern
   *  as `assetsApi.getBuildSummary`: `fetch` decompresses it before `.json()` ever runs. */
  async getClashResult(scope: ScopeUrl, key: string): Promise<unknown> {
    const r = await authedFetch(filesApi.blobUrl(scope, key));
    return jsonOrThrow<unknown>(r, `getClashResult(${key})`);
  },

  /** The SOURCE file's bytes, for a check that runs in the browser.
   *
   *  Bytes rather than a URL handed to the worker: the blob route is authed, and a wasm worker
   *  streaming a URL directly carries no credentials. Where a presigned URL exists the scan can
   *  stream it through OPFS instead (`nativeIfcMemberScanStreaming`) and never materialise this. */
  async getSourceBytes(scope: ScopeUrl, key: string): Promise<ArrayBuffer> {
    const r = await authedFetch(filesApi.blobUrl(scope, key));
    if (!r.ok) throw new Error(`getSourceBytes(${key}) failed: ${r.status}`);
    return r.arrayBuffer();
  },

  /** A detail run's take-off (`…/result.stats.json`): `{joints: {count, by_type, items}, skipped?}`.
   *  The same blob fetch as the result document -- what differs is which document it is, and that
   *  is the caller's business, not the transport's. */
  async getDetailStats(scope: ScopeUrl, key: string): Promise<unknown> {
    const r = await authedFetch(filesApi.blobUrl(scope, key));
    return jsonOrThrow<unknown>(r, `getDetailStats(${key})`);
  },

  /** Which SEARCHES a check could run: core's own passes, unioned with whatever a live pool
   *  currently advertises on its heartbeat.
   *
   *  Read BEFORE the first run, which is the whole point of it. A pass contributed by a plugin
   *  would otherwise be discoverable only by seeing one in a result -- a checkbox that appears
   *  after you have already managed to do the thing it turns on.
   *
   *  A pass naming a `capability` runs only on a pool advertising it; core's answer `null` and
   *  run anywhere. Which package contributed one is never reported -- the capability is the whole
   *  of what core knows, the convention `applicable` already follows. */
  async listPasses(scope: ScopeUrl): Promise<readonly WireClashPassSpec[]> {
    const r = await authedFetch(`${checkBase(scope)}/passes`);
    const body = await jsonOrThrow<{ passes?: readonly WireClashPassSpec[] }>(r, "listPasses");
    return body.passes ?? [];
  },

  /** Which ENGINES a check can run with: core's own, unioned with every checker a live pool
   *  advertises. A contributed one is listed only while its pool is up. */
  async listCheckers(scope: ScopeUrl): Promise<readonly WireClashChecker[]> {
    const r = await authedFetch(`${checkBase(scope)}/checkers`);
    const body = await jsonOrThrow<{ checkers?: readonly WireClashChecker[] }>(r, "listCheckers");
    return body.checkers ?? [];
  },

  /** Which providers a check can take its members' GEOMETRY from: every provider a live pool can
   *  read into objects. One that publishes meshes only is absent -- it has no reader anywhere. */
  async listGeometryProviders(scope: ScopeUrl): Promise<readonly WireGeometryProvider[]> {
    const r = await authedFetch(`${checkBase(scope)}/geometry-providers`);
    const body = await jsonOrThrow<{ providers?: readonly WireGeometryProvider[] }>(r, "listGeometryProviders");
    return body.providers ?? [];
  },

  /** The capabilities a connection spec could be routed to right now -- the live union behind
   *  `isSpecAvailable`. A capability absent from this set has no pool serving it. */
  async listLiveConnectionCapabilities(scope: ScopeUrl): Promise<ReadonlySet<string>> {
    const r = await authedFetch(`${checkBase(scope)}/connection-specs`);
    const body = await jsonOrThrow<{ connection_specs?: readonly { capability?: string | null }[] }>(
      r,
      "listLiveConnectionCapabilities",
    );
    const out = new Set<string>();
    for (const spec of body.connection_specs ?? []) {
      if (typeof spec.capability === "string" && spec.capability.trim()) out.add(spec.capability);
    }
    return out;
  },
};

/** One pass the deployment could run, as the listing route describes it. Distinct from
 *  `WireClashPass`, which is what a RESULT says became of a pass on one particular run. */
export interface WireClashPassSpec {
  readonly slug: string;
  readonly name: string;
  readonly label?: string;
  readonly needs_backend?: boolean;
  readonly priority?: number;
  readonly capability?: string | null;
  /** `"code"` for one core carries, `"live"` for one a pool advertises -- `merge_catalog_specs`'
   *  own vocabulary, surfaced so the panel can say where a pass came from. */
  readonly origin?: string;
}
