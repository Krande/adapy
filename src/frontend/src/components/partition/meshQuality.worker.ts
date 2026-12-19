// The mesh-quality inspector's worker: the native adacpp_meshq WebAssembly module (never Pyodide),
// loaded on the first request, and one MeshQualitySession at a time. Requests carry an id; each
// answer is { id, ok, value } or { id, ok: false, error }.

import { MeshQualitySession } from "@/utils/partition/meshQualitySession";
import type { MeshqEngine } from "@/utils/partition/meshQuality";
import { cachedModule } from "@/utils/wasm/emscriptenLoader";

export const MESHQ_URL = "/wasm/adacpp_meshq.js";

let session: MeshQualitySession | null = null;

type Req = { id: number; op: string; args: unknown[] };

const ops: Record<string, (...args: never[]) => unknown> = {
  async load(bytes: ArrayBuffer, opts: ConstructorParameters<typeof MeshQualitySession>[2]) {
    // Shared by every load; a failed module load is forgotten, so the next one retries.
    session = new MeshQualitySession(bytes, await cachedModule<MeshqEngine>(MESHQ_URL), opts);
    return session.summary();
  },
  query: (m: never, t: never, n: never) => need().query(m, t, n),
  element: (e: never) => need().element(e),
  draw: (m: never, t: never) => need().draw(m, t),
  pick: (o: never, d: never, m: never, t: never) => need().pick(o, d, m, t),
  box: (els: never) => need().box(els),
  triangles: (els: never) => need().triangles(els),
};

function need(): MeshQualitySession {
  if (!session) throw new Error("no mesh loaded");
  return session;
}

/** The buffers an answer can hand over instead of copying. */
function transferables(v: unknown): Transferable[] {
  if (v instanceof Float32Array) return [v.buffer];
  if (v && typeof v === "object" && "bins" in v) {
    const d = v as { bins: Float32Array[]; failing: Float32Array | null };
    return [...d.bins.map((b) => b.buffer), ...(d.failing ? [d.failing.buffer] : [])];
  }
  return [];
}

self.onmessage = async (ev: MessageEvent<Req>) => {
  const { id, op, args } = ev.data;
  try {
    const fn = ops[op];
    if (!fn) throw new Error(`unknown request ${op}`);
    const value = await (fn as (...a: unknown[]) => unknown)(...args);
    (self as unknown as Worker).postMessage({ id, ok: true, value }, transferables(value));
  } catch (e) {
    (self as unknown as Worker).postMessage({ id, ok: false, error: e instanceof Error ? e.message : String(e) });
  }
};
