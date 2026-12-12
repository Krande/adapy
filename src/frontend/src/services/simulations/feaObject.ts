// The ADA Studio FEA object (`ada.fea/analysis@1`, a `<name>.adafea` file): a mesh by reference plus
// its analysis settings, solved by or exported to any FEA solver. The server's model is
// `ada.simulation.fea_object`; this is what the viewer does with one.
//
// Runs started from an object are filed in the API's run batch `fea-<object id>`: its history is that
// batch's runs, listed by the object's id (so a rename or a move keeps it), with nothing of the runs
// copied into the object. Each run records the settings revision it ran (`summary.fea_object`): a run
// of an older revision is stale, and stays attached.

import { runtime } from "@/runtime/config";
import { authedFetch, jsonOrThrow, type ScopeUrl } from "@/services/api/client";
import { filesApi } from "@/services/api/files";
import { simulationsApi, type SimulationRun } from "@/services/api/simulations";

import type { FeaSetup } from "./feaRunSetup";

export const FEA_OBJECT_SCHEMA = "ada.fea/analysis@1";
export const FEA_OBJECT_SUFFIX = ".adafea";
/** Internal hidden prefix where managed assets owned by `.adafea` objects are stored so they
 *  never appear as loose deletable sibling files in the Storage Explorer. */
export const FEA_OBJECT_ASSETS_PREFIX = "_fea_objects/";
/** The formats an object exports to, as the server names them, with what a person calls them. */
export const FEA_EXPORT_FORMATS: readonly { id: string; label: string }[] = [
  { id: "abaqus", label: "Abaqus (.inp)" },
  { id: "sesam", label: "Sesam (T1.FEM + sestra.inp)" },
  { id: "code_aster", label: "Code_Aster (.comm/.med/.export)" },
  { id: "calculix", label: "CalculiX (.inp)" },
];

export interface FeaPartitionRef {
  readonly partition_doc_key?: string;
  readonly topo_key?: string;
  readonly report_key?: string;
  readonly excludes_key?: string;
  readonly build?: string;
  readonly coverage?: number;
  readonly cell_count?: number;
  readonly run_id?: string;
  readonly sha256?: string;
}

export interface FeaSourceCadRef {
  readonly kind: "file" | "provider";
  readonly key?: string;
  readonly sha256?: string;
  readonly size?: number;
  readonly format?: string;
  readonly label?: string;
  readonly provider?: string;
  readonly collection?: string;
  readonly subject?: string;
  readonly revision?: string;
  readonly url?: string;
  readonly input_glb_key?: string;
  readonly input_topo_key?: string;
  readonly input_manifest_key?: string;
  readonly adjusted_step_key?: string;
  readonly adjusted_glb_key?: string;
  readonly adjusted_key?: string;
  readonly partition_key?: string;
  readonly run_id?: string;
}

export interface FeaSolverRunRecord {
  readonly id: string;
  readonly solver: string;
  readonly status: string;
  readonly revision: number;
  readonly created_at: string;
  readonly result_key?: string;
  readonly result_format?: string;
  readonly scope?: string;
  readonly size_bytes?: number;
  readonly deck_key?: string;
  readonly solve_s?: number;
  readonly summary?: Readonly<Record<string, unknown>>;
  readonly error?: string;
}

export interface FeaObject {
  readonly schema: string;
  readonly id: string;
  readonly name: string;
  readonly revision: number;
  readonly created_at: string;
  readonly updated_at: string;
  readonly mesh: {
    readonly key: string;
    readonly sha256?: string;
    readonly size?: number;
    readonly format?: string;
    readonly glb_key?: string;
    readonly npz_key?: string;
  };
  readonly setup: Readonly<Record<string, unknown>>;
  readonly source_cad?: FeaSourceCadRef;
  readonly partition?: FeaPartitionRef;
  readonly fea_setup?: Readonly<Record<string, unknown>>;
  readonly runs?: readonly FeaSolverRunRecord[];
}

export interface FeaObjectSummary {
  readonly key: string;
  readonly id: string;
  readonly name: string;
  readonly revision: number;
  readonly created_at: string;
  readonly updated_at: string;
  readonly mesh: FeaObject["mesh"];
  readonly source_cad?: FeaSourceCadRef | null;
  readonly partition?: FeaPartitionRef | null;
  readonly has_fea_setup?: boolean;
  readonly run_count: number;
  readonly solvers: readonly string[];
  readonly latest_runs?: Readonly<Record<string, FeaSolverRunRecord>>;
}

/** What a run records of the object it was started from (`summary.fea_object`). */
export interface FeaObjectRunRef {
  readonly id: string;
  readonly revision: number;
  readonly mesh_changed?: boolean;
}

export function isFeaObjectKey(key: string): boolean {
  return !key.startsWith("_simulations/") && !key.startsWith(FEA_OBJECT_ASSETS_PREFIX) && key.toLowerCase().endsWith(FEA_OBJECT_SUFFIX);
}

/** Collect every managed `_fea_objects/` asset key referenced by `obj` (for safe cascade cleanup
 *  when the `.adafea` object itself is explicitly deleted). */
export function feaObjectManagedAssetKeys(obj: FeaObject): string[] {
  const keys = new Set<string>();
  const add = (k?: string | null) => {
    if (k && k.startsWith(FEA_OBJECT_ASSETS_PREFIX)) keys.add(k);
  };
  add(obj.mesh.key);
  add(obj.mesh.glb_key);
  add(obj.mesh.npz_key);
  if (obj.source_cad) {
    add(obj.source_cad.key);
    add(obj.source_cad.input_glb_key);
    add(obj.source_cad.input_topo_key);
    add(obj.source_cad.input_manifest_key);
    add(obj.source_cad.adjusted_step_key);
    add(obj.source_cad.adjusted_glb_key);
    add(obj.source_cad.adjusted_key);
    add(obj.source_cad.partition_key);
  }
  if (obj.partition) {
    add(obj.partition.partition_doc_key);
    add(obj.partition.topo_key);
    add(obj.partition.report_key);
    add(obj.partition.excludes_key);
  }
  for (const r of obj.runs ?? []) {
    add(r.result_key);
    add(r.deck_key);
  }
  return [...keys];
}

/** The run batch every run started from the object is filed in. */
export function feaObjectBatchId(obj: Pick<FeaObject, "id">): string {
  return `fea-${obj.id}`;
}

export function feaObjectBatch(obj: Pick<FeaObject, "id" | "name">, key: string) {
  return { id: feaObjectBatchId(obj), label: obj.name.slice(0, 200), source: { kind: "fea-object" as const, key } };
}

/** A storage key for a new object beside its mesh: `<folder>/<name>.adafea`. */
export function feaObjectKeyFor(meshKey: string, name: string): string {
  const folder = meshKey.includes("/") ? meshKey.slice(0, meshKey.lastIndexOf("/") + 1) : "";
  const safe = name.trim().replace(/[^A-Za-z0-9_.-]+/g, "_") || "analysis";
  return `${folder}${safe}${FEA_OBJECT_SUFFIX}`;
}

const base = (scope: ScopeUrl) => `${runtime.apiBase()}/scopes/${encodeURIComponent(scope)}/fea/objects`;

export async function listFeaObjects(scope: ScopeUrl): Promise<FeaObjectSummary[]> {
  const r = await authedFetch(base(scope));
  const data = await jsonOrThrow<{ objects: FeaObjectSummary[] }>(r, "listFeaObjects");
  return data.objects ?? [];
}

export async function getFeaObject(scope: ScopeUrl, key: string): Promise<{ key: string; object: FeaObject }> {
  const encoded = key
    .replace(/^\/+/, "")
    .split("/")
    .map(encodeURIComponent)
    .join("/");
  const r = await authedFetch(`${base(scope)}/${encoded}`);
  return jsonOrThrow<{ key: string; object: FeaObject }>(r, "getFeaObject");
}

export async function readFeaObject(scope: ScopeUrl, key: string): Promise<FeaObject> {
  const text = new TextDecoder().decode(await filesApi.getBlob(scope, key));
  const obj = JSON.parse(text) as FeaObject;
  if (obj.schema !== FEA_OBJECT_SCHEMA) throw new Error(`${key} is not an FEA object (${obj.schema ?? "no schema"})`);
  return obj;
}

/** Save (create, or update with a new revision when the settings changed) the object at `key`. */
export async function saveFeaObject(
  scope: ScopeUrl,
  body: {
    key: string;
    name?: string;
    mesh_key?: string;
    mesh_glb_key?: string;
    mesh_npz_key?: string;
    setup?: FeaSetup | Readonly<Record<string, unknown>>;
    fea_setup?: Readonly<Record<string, unknown>> | null;
    source_cad?: FeaSourceCadRef | null;
    partition?: FeaPartitionRef | null;
    runs?: readonly FeaSolverRunRecord[];
    append_run?: FeaSolverRunRecord | readonly FeaSolverRunRecord[];
  },
): Promise<{ key: string; object: FeaObject; changed: boolean }> {
  const r = await authedFetch(base(scope), {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
  return jsonOrThrow(r, "saveFeaObject");
}

/** Every run started from the object, newest first (its run batch, read page by page). */
export async function feaObjectRuns(scope: ScopeUrl, obj: Pick<FeaObject, "id">): Promise<SimulationRun[]> {
  const out: SimulationRun[] = [];
  let before: string | undefined;
  for (let page = 0; page < 20; page++) {
    const p = await simulationsApi.listRunsPage(scope, { batch: feaObjectBatchId(obj), limit: 200, before });
    out.push(...p.runs);
    if (!p.next) break;
    before = p.next;
  }
  return out;
}

/** The revision a run ran, from its summary; null for a run that does not say (an older worker). */
export function runRevision(run: Pick<SimulationRun, "summary">): number | null {
  const ref = (run.summary as { fea_object?: FeaObjectRunRef } | null | undefined)?.fea_object;
  return ref && typeof ref.revision === "number" ? ref.revision : null;
}

/** The object's runs by solver (provider id), newest first in each; a run is `stale` when it ran an
 *  older revision of the settings than the object's. */
export function runsBySolver(
  runs: readonly SimulationRun[],
  revision: number,
): { provider: string; runs: { run: SimulationRun; stale: boolean; revision: number | null }[] }[] {
  const groups = new Map<string, { run: SimulationRun; stale: boolean; revision: number | null }[]>();
  for (const run of runs) {
    const rev = runRevision(run);
    const list = groups.get(run.provider.id) ?? [];
    list.push({ run, revision: rev, stale: rev !== null && rev < revision });
    groups.set(run.provider.id, list);
  }
  return [...groups.entries()]
    .map(([provider, list]) => ({
      provider,
      runs: list.sort((a, b) => (b.run.created_at ?? "").localeCompare(a.run.created_at ?? "")),
    }))
    .sort((a, b) => a.provider.localeCompare(b.provider));
}

/** The result files of a run (role `result`): one, or one per analysis of a run split by analysis. */
export function resultArtefacts(run: Pick<SimulationRun, "artefacts">) {
  return run.artefacts.filter((a) => a.role === "result" && !a.partial);
}

/** Write the object's decks for one solver on a worker; resolves with the zip's storage key. */
export async function exportFeaObject(
  scope: ScopeUrl,
  key: string,
  format: string,
  opts: { pollMs?: number; timeoutMs?: number; onStage?: (stage: string) => void } = {},
): Promise<string> {
  const r = await authedFetch(`${base(scope)}/export`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ key, format }),
  });
  const started = await jsonOrThrow<{ job_id: string | null; derived_key: string }>(r, "exportFeaObject");
  if (!started.job_id) throw new Error("the export did not start on a worker");
  const deadline = Date.now() + (opts.timeoutMs ?? 300_000);
  for (;;) {
    const s = await authedFetch(`${runtime.apiBase()}/convert/${encodeURIComponent(started.job_id)}`);
    const job = await jsonOrThrow<{ status: string; stage?: string; error?: string | null }>(s, "exportStatus");
    opts.onStage?.(job.stage ?? job.status);
    if (job.status === "done") return started.derived_key;
    if (job.status === "error" || job.status === "cancelled") throw new Error(job.error || `export ${job.status}`);
    if (Date.now() > deadline) throw new Error("the export took too long");
    await new Promise((res) => setTimeout(res, opts.pollMs ?? 1500));
  }
}

/** Delete the object; with `runs`, its runs (and their results) too. The caller has listed them and
 *  the user chose: nothing is deleted with the object unless asked. */
export async function deleteFeaObject(scope: ScopeUrl, key: string, runs: readonly SimulationRun[] = []): Promise<void> {
  if (runs.length > 0) await simulationsApi.deleteRuns(scope, runs.map((r) => r.run_id));
  await filesApi.deleteBlob(scope, key);
}
