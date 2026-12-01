// A SIN's record index for the browser's bake of it: the one the server keeps beside the bake
// (`_derived/<src>.fea/fea.sin_index.bin`), or -- when the "fea_index" execution policy puts the
// worker first -- the one a worker writes on request (`GET /fea/source-index`, `fea_index` job).
//
// Opened from its index, a base bake reads the model tables and one case: the worker downloads
// just those ranges (pyodide_worker.js sourceIndexPlan) instead of the whole file it otherwise
// walks to index. Writing the index reads the whole file -- which the worker does over the
// store's network, and a browser over the user's link. Where the policy puts the browser first,
// or the worker cannot be used, or anything fails, the answer is null and the browser downloads
// the whole source and indexes it itself, as before.

import { planExecution, type ExecutionPlan } from "@/services/compute/executionPolicy";
import { sourceQualifier } from "@/services/compute/executionPolicyModel";

/** Where a streamed bake reads the source's record index from. */
export interface SourceIndexRef {
  url: string;
  size: number;
  headers?: Record<string, string>;
}

export interface SourceIndexDeps {
  /** One ask of the server: where the index is (200), or the job writing it (202). */
  ask(runOnWorker: boolean): Promise<{ status: 200; key: string; bytes: number } | { status: 202; jobId: string }>;
  /** A job's state, from `/api/convert/{job_id}`. */
  jobStatus(jobId: string): Promise<{ status: string; error?: string | null; stage?: string | null }>;
  /** The URL (and headers) a stored key is read from. */
  read(key: string): { url: string; headers?: Record<string, string> };
  /** The "fea_index" plan for the source. */
  plan(): ExecutionPlan;
  sleep(ms: number): Promise<void>;
  now(): number;
  onProgress?: (stage: string) => void;
  log?: (msg: string) => void;
}

/** How long a worker may take to write the index before the browser downloads the source
 * itself: the job downloads the file over the store's network and indexes it natively. */
export const SOURCE_INDEX_WAIT_MS = 15 * 60 * 1000;
const POLL_MS = 2000;

const DONE = new Set(["done", "ready", "cached"]);
const FAILED = new Set(["error", "failed", "cancelled"]);

/** The source's record index to open its bake from, or null (see the module comment). */
export async function resolveSourceIndex(
  deps: SourceIndexDeps,
  { waitMs = SOURCE_INDEX_WAIT_MS }: { waitMs?: number } = {},
): Promise<SourceIndexRef | null> {
  const log = deps.log ?? ((m: string) => console.info(m));
  const plan = deps.plan();
  // The browser first (or the worker not allowed / not available here): it indexes the source
  // itself, from its own download.
  if (plan.engines[0] !== "worker") {
    log(`[fea] SIN record index: the policy runs it in the browser (${plan.engines.join(", ") || "none"})`);
    return null;
  }
  const runOnWorker = plan.browserPath;
  const found = (r: { key: string; bytes: number }): SourceIndexRef => ({ ...deps.read(r.key), size: r.bytes });
  try {
    let r = await deps.ask(runOnWorker);
    if (r.status === 200) return found(r);
    const started = deps.now();
    deps.onProgress?.("indexing the result records on the server");
    for (;;) {
      if (deps.now() - started > waitMs) {
        log("[fea] SIN record index: the server did not write it in time; the browser indexes the source itself");
        return null;
      }
      await deps.sleep(POLL_MS);
      const job = await deps.jobStatus(r.jobId);
      if (FAILED.has(job.status)) {
        log(`[fea] SIN record index: the server could not write it (${job.error ?? job.status}); the browser indexes the source itself`);
        return null;
      }
      if (DONE.has(job.status)) break;
    }
    r = await deps.ask(runOnWorker);
    return r.status === 200 ? found(r) : null;
  } catch (err) {
    // 403 (the policy or worker access), 503 (no worker here), a network error: the browser's turn.
    log(`[fea] SIN record index: not from the server (${err instanceof Error ? err.message : String(err)}); the browser indexes the source itself`);
    return null;
  }
}

/** The "fea_index" plan for ``sourceKey``: the worker can write the index, and the browser can,
 * from its download of the source (Pyodide, with adacpp_sin's native builder). */
export function sourceIndexPlan(sourceKey: string): ExecutionPlan {
  return planExecution("fea_index", sourceQualifier(sourceKey), (engine) => engine === "pyodide");
}
