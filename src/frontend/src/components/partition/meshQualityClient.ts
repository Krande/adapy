// The mesh-quality inspector's backend: by default a Web Worker running the native adacpp_meshq
// module (meshQuality.worker.ts), made on first use, so the UI never blocks and nothing loads until
// the inspector asks. Tests (and anything without workers) put an in-process one in its place.

import type { MeshqEngine, Metric } from "@/utils/partition/meshQuality";
import { MeshQualitySession, type ElementRow, type LoadOptions, type QualityQuery, type QualitySummary, type SkinDraw } from "@/utils/partition/meshQualitySession";
import { planExecution } from "@/services/compute/executionPolicy";
import { filesApi } from "@/services/api/files";
import { feedFile } from "@/services/partitionFeed";
import { usePartitionStore } from "@/state/partition/partitionStore";
import { useSelectionRunStore } from "@/state/partition/selectionRunStore";

import type { QualityMesh } from "./studioBinding";

export interface MeshQualityBackend {
  load(bytes: ArrayBuffer, opts: LoadOptions): Promise<QualitySummary>;
  query(m: Metric, threshold: number, n: number): Promise<QualityQuery>;
  element(e: number): Promise<ElementRow | null>;
  draw(m: Metric, threshold: number | null): Promise<SkinDraw>;
  pick(origin: number[], dir: number[], m: Metric, threshold: number | null): Promise<ElementRow | null>;
  box(elements: number[]): Promise<[number[], number[]] | null>;
  triangles(elements: number[]): Promise<Float32Array>;
  dispose(): void;
}

/** The family the execution policy routes mesh quality by; only the browser's native module runs it. */
export const QUALITY_FAMILY = "fem_quality";

/** Why the policy keeps mesh quality from running here, or null when it may (native first). */
export function policyBlocks(): string | null {
  const plan = planExecution("core_job", QUALITY_FAMILY, (e) => e === "native");
  return plan.engines[0] === "native" ? null : `the execution policy runs ${QUALITY_FAMILY} on ${plan.engines.join(", ") || "nothing"}; only the browser's native module (adacpp_meshq) computes mesh quality`;
}

/** A backend over a session in this thread (tests; a stand-in engine). */
export function inProcessBackend(engine: MeshqEngine): MeshQualityBackend {
  let s: MeshQualitySession | null = null;
  const need = () => {
    if (!s) throw new Error("no mesh loaded");
    return s;
  };
  return {
    load: async (bytes, opts) => (s = new MeshQualitySession(bytes, engine, opts)).summary(),
    query: async (m, t, n) => need().query(m, t, n),
    element: async (e) => need().element(e),
    draw: async (m, t) => need().draw(m, t),
    pick: async (o, d, m, t) => need().pick(o, d, m, t),
    box: async (els) => need().box(els),
    triangles: async (els) => need().triangles(els),
    dispose: () => void (s = null),
  };
}

function workerBackend(): MeshQualityBackend {
  const worker = new Worker(new URL("./meshQuality.worker.ts", import.meta.url), { type: "module" });
  let next = 1;
  const pending = new Map<number, { resolve: (v: unknown) => void; reject: (e: Error) => void }>();
  worker.onmessage = (ev: MessageEvent<{ id: number; ok: boolean; value?: unknown; error?: string }>) => {
    const p = pending.get(ev.data.id);
    if (!p) return;
    pending.delete(ev.data.id);
    if (ev.data.ok) p.resolve(ev.data.value);
    else p.reject(new Error(ev.data.error ?? "mesh quality failed"));
  };
  worker.onerror = (ev) => {
    for (const p of pending.values()) p.reject(new Error(ev.message || "the mesh-quality worker failed"));
    pending.clear();
  };
  const call = <T>(op: string, args: unknown[], transfer: Transferable[] = []) =>
    new Promise<T>((resolve, reject) => {
      const id = next++;
      pending.set(id, { resolve: resolve as (v: unknown) => void, reject });
      worker.postMessage({ id, op, args }, transfer);
    });
  return {
    load: (bytes, opts) => call("load", [bytes, opts], [bytes]),
    query: (m, t, n) => call("query", [m, t, n]),
    element: (e) => call("element", [e]),
    draw: (m, t) => call("draw", [m, t]),
    pick: (o, d, m, t) => call("pick", [o, d, m, t]),
    box: (els) => call("box", [els]),
    triangles: (els) => call("triangles", [els]),
    dispose: () => worker.terminate(),
  };
}

let factory: (() => MeshQualityBackend) | null = null;

/** Put a backend factory in place of the worker (tests); null puts the worker back. */
export function setMeshQualityBackend(f: (() => MeshQualityBackend) | null): void {
  factory = f;
}

export function createMeshQualityBackend(): MeshQualityBackend {
  return (factory ?? workerBackend)();
}

/** What the inspector draws on and picks in (the Studio binding's quality helpers). */
export interface QualityView {
  setQualityOverlay(meshes: readonly QualityMesh[] | null, fadeBase?: boolean): void;
  setQualityHighlight(tris: Float32Array | null): void;
  qualityRay(clientX: number, clientY: number): { origin: number[]; dir: number[] } | null;
  hookQualityPresses(handler: (clientX: number, clientY: number) => void): () => void;
  frameQualityBox(lo: readonly number[], hi: readonly number[]): void;
}

let viewOverride: QualityView | null = null;
/** Put a view in place of the Studio binding (tests); null puts it back. */
export function setQualityView(v: QualityView | null): void {
  viewOverride = v;
}
/** The view, loaded on use (the binding is renderer code). */
export async function qualityView(): Promise<QualityView> {
  return viewOverride ?? (await import("./studioBinding"));
}

let fetchOverride: ((runId: string, name: string) => Promise<ArrayBuffer | null>) | null = null;
/** Put a file source in place of the run feed (tests); null puts it back. */
export function setMeshVolSource(f: ((runId: string, name: string) => Promise<ArrayBuffer | null>) | null): void {
  fetchOverride = f;
}
/** The open run, as `runFile` names it: a feed run's id, or the key of a run opened from a selection;
 *  null for a partition opened any other way. */
export function useMeshRunId(): string | null {
  const feed = usePartitionStore((s) => s.feed?.runId ?? null);
  const key = usePartitionStore((s) => s.key);
  const fromSelection = useSelectionRunStore((s) => key !== null && !!s.runs[key]);
  return feed ?? (fromSelection ? key : null);
}
/** A run's file (`useMeshRunId`), from the feed, the scope's storage or the test's source; null when
 *  the run does not have it. */
export function runFile(runId: string, name: string): Promise<ArrayBuffer | null> {
  if (fetchOverride) return fetchOverride(runId, name);
  const run = useSelectionRunStore.getState().runs[runId];
  if (run) return filesApi.getBlob(run.scope, `${runId.slice(0, runId.lastIndexOf("/"))}/${name}`).catch(() => null);
  return feedFile(runId, name);
}