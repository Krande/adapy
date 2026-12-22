// "Open in FEA Studio" for the selection: its exact solid bodies partitioned on the server
// (`POST .../fem/partition-runs/from-selection`, `routes/fem_jobs.py`) and the run opened in
// FEM > Partition.
//
// The selection is named exactly as "Download as…" names it (`selectionExport.ts`): one row of a
// model loaded from storage goes through `planSelectionExport`, several -- from one model or
// several, a provider's nodes and imported files mixed -- go as a `group`. What cannot be
// partitioned is said BEFORE anything is sent, so the menu item is disabled with the reason:
//
//   - no server, or nothing selected that was loaded from storage;
//   - a GLB, or a source whose tree is not built from objects: no solid bodies behind it;
//   - a provider's node nothing can read into objects: delivered as a MESH, or published by a
//     provider the server has no reader for -- and no other provider the server can read either.
//
// Where another provider CAN be read, the bodies are taken from its publish of the same elements
// (`geometry_provider`), chosen as "Download as…" chooses it (`planGroupExport`); what that provider
// lacks of the selection is asked about before the run (`confirmGeometryCoverage`).
//
// React-free and store-free (types only), so it runs under `node --test` without stubs;
// `openSelectionInFeaStudio.ts` assembles the real dependencies.

import type { WireGeometryPlan, WireGeometryProvider } from "@/services/api/clashCheck";
import { missingFromPlan } from "@/utils/export/missingGeometry";
import type { GroupMember } from "@/utils/groups/savedGroups";

import {
  SELECTION_SOURCE_EXTS,
  meshDeliveredProviders,
  planGroupExport,
  selectionExportBody,
  type LoadedAssetFacts,
  type SelectionExportPlan,
} from "@/utils/export/selectionExport";

export type PartitionSelectionPlan =
  | {
      readonly ok: true;
      readonly body: Record<string, unknown>;
      readonly label: string;
      readonly count: number;
      /** The provider the bodies are read from in place of the members' own; null for their own. */
      readonly geometryProvider: string | null;
    }
  | { readonly ok: false; readonly reason: string };

function extOf(key: string): string {
  const base = key.split("/").pop() ?? key;
  const dot = base.lastIndexOf(".");
  return dot > 0 ? base.slice(dot).toLowerCase() : "";
}

/** Whether the selection can be opened in FEA Studio, and the route's body if it can.
 *
 *  `single`: `planSelectionExport` of the panel's one selected row (null when there is none);
 *  `members`: the selection as group members (`captureSelection`); `captureReason`: why there are
 *  none. One member and a usable `single` plan go as one element, anything else as a group --
 *  the server treats one element as a group of one, so both name the same run.
 *  `providers`: the server's list of providers it can read into objects; null while not known,
 *  and then no other provider is chosen. */
export function planPartitionSelection(args: {
  readonly restMode: boolean;
  readonly single: SelectionExportPlan | null;
  readonly members: readonly GroupMember[];
  readonly captureReason?: string | null;
  readonly loadedAssets: readonly LoadedAssetFacts[];
  readonly providers?: readonly WireGeometryProvider[] | null;
  /** The selection's name, for the run's tag and the progress toast. */
  readonly label?: string;
}): PartitionSelectionPlan {
  const { restMode, single, members, loadedAssets } = args;
  if (!restMode) {
    return { ok: false, reason: "Partitioning runs on the server, and this viewer is not connected to one." };
  }
  const source = planGroupExport({ members, loadedAssets, providers: args.providers ?? null });
  const geometryProvider = source.defaultProvider;
  // `single` refuses a mesh, which another provider's objects can stand in for.
  if (members.length <= 1 && single && !single.ok && !geometryProvider) return { ok: false, reason: single.reason };
  if (members.length === 0 && !single?.ok) {
    return { ok: false, reason: args.captureReason || "Select objects of a model loaded from storage." };
  }
  const meshes = meshDeliveredProviders(members, loadedAssets);
  if (meshes.length && !geometryProvider) {
    return {
      ok: false,
      reason:
        `${meshes.join(", ")} delivered ${meshes.length > 1 ? "these models" : "this model"} as a mesh: there are no ` +
        "solid bodies behind it to partition. Load the selection from a provider that publishes objects.",
    };
  }
  if (source.meshProviders.length && !geometryProvider) {
    return {
      ok: false,
      reason:
        `The server cannot read ${source.meshProviders.join(", ")} into objects, and no provider it can read is ` +
        "available: there are no solid bodies to partition.",
    };
  }
  for (const m of members) {
    if (m.target.kind !== "file") continue;
    const ext = extOf(m.target.source_key);
    if (!SELECTION_SOURCE_EXTS.has(ext)) {
      return {
        ok: false,
        reason:
          ext === ".glb" || ext === ".gltf"
            ? `${m.target.source_key} is a GLB -- triangles with no solid bodies behind them.`
            : `A ${ext || "extensionless"} source has no objects behind its tree to take solid bodies from.`,
      };
    }
  }
  const label = (args.label || (single?.ok ? single.request.element || single.request.label : "") || "selection").trim();
  if (geometryProvider) {
    const body = { group: { name: label, members }, label, geometry_provider: geometryProvider };
    return { ok: true, body, label, count: members.length, geometryProvider };
  }
  if (members.length <= 1 && single?.ok) {
    const { format: _format, ...body } = selectionExportBody(single.request, "step");
    return { ok: true, body, label, count: 1, geometryProvider: null };
  }
  return { ok: true, body: { group: { name: label, members }, label }, label, count: members.length, geometryProvider: null };
}

// --- the flow ------------------------------------------------------------------------------

/** What the route answers (`api_fem_partition_from_selection`). */
export interface PartitionSelectionResponse {
  readonly job_id: string | null;
  readonly derived_key: string;
  readonly run_prefix: string;
  readonly specs_key: string;
  /** `true`: the run already finished -- nothing was enqueued. */
  readonly cached: boolean;
}

export interface PartitionSelectionDeps {
  readonly api: {
    partitionFromSelection(scope: string, body: Record<string, unknown>): Promise<PartitionSelectionResponse>;
    jobStatus(jobId: string): Promise<{ status: string; error: string | null }>;
  };
  readonly trackJob?: (opts: { jobId: string; label: string; derivedKey?: string }) => void;
  /** Poll backoff. Defaults to a real 2 s timer; tests inject an instant no-op. */
  readonly wait?: (ms: number) => Promise<void>;
  readonly now?: () => number;
}

export class PartitionSelectionError extends Error {
  constructor(message: string) {
    super(message);
    this.name = "PartitionSelectionError";
  }
}

/** Before a run read from another provider: whether that provider has the selection. True to go on,
 *  false when the user declined to run without what it lacks; an error when it has none of it. */
export async function confirmGeometryCoverage(
  deps: {
    geometryPlan(members: readonly GroupMember[], geometryProvider: string): Promise<WireGeometryPlan>;
    confirm(question: { title: string; body: string }): Promise<boolean>;
    readonly providerName?: (id: string) => string;
  },
  members: readonly GroupMember[],
  geometryProvider: string,
): Promise<boolean> {
  let plan: WireGeometryPlan;
  try {
    plan = await deps.geometryPlan(members, geometryProvider);
  } catch {
    return true; // the run says what it can when it reads the members
  }
  const missing = missingFromPlan(plan);
  if (!missing) return true;
  const from = deps.providerName?.(geometryProvider) ?? geometryProvider;
  const n = missing.unmatched.length;
  if (!missing.present) {
    throw new PartitionSelectionError(
      `The selection has to be read from ${from}, which has published none of it. Request its geometry from ${from} first.`,
    );
  }
  const names = missing.unmatched.map((u) => u.label || u.reason || "").filter(Boolean);
  const shown = names.slice(0, 10).join("\n") + (names.length > 10 ? `\n… and ${names.length - 10} more` : "");
  return deps.confirm({
    title: `${n} of ${missing.members} selected are not in ${from}`,
    body: `The solid bodies are read from ${from}, which has not published:\n${shown}`,
  });
}

const POLL_INTERVAL_MS = 2000;
/** A partition of a large selection is minutes of work; giving up does not cancel the job --
 *  asking again opens its run once it is there. */
const POLL_TIMEOUT_MS = 60 * 60 * 1000;

/** Ask for the run, and wait for it if it is a job. Returns where its files are. */
export async function runPartitionSelection(
  deps: PartitionSelectionDeps,
  scope: string,
  body: Record<string, unknown>,
  label: string,
): Promise<{ runPrefix: string; derivedKey: string; cached: boolean }> {
  const resp = await deps.api.partitionFromSelection(scope, body);
  if (!resp.cached) {
    if (!resp.job_id) throw new PartitionSelectionError("the partition reported neither a finished run nor a job id");
    deps.trackJob?.({ jobId: resp.job_id, label: `Partition: ${label}`, derivedKey: resp.derived_key });
    const wait = deps.wait ?? ((ms: number) => new Promise<void>((resolve) => setTimeout(resolve, ms)));
    const now = deps.now ?? (() => Date.now());
    const startedAt = now();
    for (;;) {
      const status = await deps.api.jobStatus(resp.job_id);
      if (status.status === "done") break;
      if (status.status === "error" || status.status === "cancelled") {
        throw new PartitionSelectionError(status.error || `the partition ${status.status}`);
      }
      if (now() - startedAt >= POLL_TIMEOUT_MS) {
        throw new PartitionSelectionError(
          `the partition is still ${status.status} after ${Math.round(POLL_TIMEOUT_MS / 60000)} min. It was not ` +
            "cancelled -- asking again opens it once it is done.",
        );
      }
      await wait(POLL_INTERVAL_MS);
    }
  }
  return { runPrefix: resp.run_prefix, derivedKey: resp.derived_key, cached: resp.cached };
}

// --- opening the run -------------------------------------------------------------------------

type Bytes = ArrayBuffer | Uint8Array;

/** What `usePartitionStore.open` takes for a run published under `runPrefix`, read with `fetch`
 *  (null for a file the run does not have) -- the files a feed run is opened from
 *  (`FeedBar.openFeedRun`): the cells' topology, the partition document, the input and adjusted
 *  bodies, and the volume mesh (its surface GLB only when there is no volume mesh). */
export async function partitionRunOpenInput(
  runPrefix: string,
  fetch: (key: string) => Promise<Bytes | null>,
): Promise<{
  key: string;
  partitionJson: string | null;
  glb: Bytes;
  meshGlb: Bytes | null;
  meshVol: Bytes | null;
  inputGlb: Bytes | null;
  adjustedGlb: Bytes | null;
  inputTopoGlb: Bytes | null;
  adjustedTopoGlb: Bytes | null;
}> {
  const at = (name: string) => fetch(`${runPrefix}/${name}`).catch(() => null);
  const [partition, glb, meshVol, input, adjusted, inputTopo, adjustedTopo] = await Promise.all([
    at("partition.json"),
    at("topo.glb"),
    at("mesh.vol.bin"),
    at("input.glb"),
    at("input_adjusted.glb"),
    at("input_topo.glb"),
    at("input_adjusted_topo.glb"),
  ]);
  if (!glb) throw new PartitionSelectionError(`the run at ${runPrefix} has no topo.glb`);
  const meshGlb = meshVol ? null : await at("mesh.glb");
  return {
    key: `${runPrefix}/partition.json`,
    partitionJson: partition ? new TextDecoder().decode(partition) : null,
    glb,
    meshGlb,
    meshVol,
    inputGlb: input,
    adjustedGlb: adjusted,
    inputTopoGlb: inputTopo,
    adjustedTopoGlb: adjustedTopo,
  };
}

/** What a failed request says: the route's `detail` when it sent one. */
export function describePartitionError(e: unknown): string {
  const detail = (e as { detail?: unknown } | null)?.detail;
  if (typeof detail === "string" && detail) {
    try {
      const parsed = JSON.parse(detail) as { detail?: unknown };
      if (typeof parsed.detail === "string") return parsed.detail;
    } catch {
      // Not JSON: the body itself is the best explanation there is.
    }
    return detail;
  }
  return e instanceof Error ? e.message : String(e);
}
