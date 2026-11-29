// The background bake of the stored cases a base bake left out: in order, one at a time,
// holding back for anything in the foreground, never twice, pausable and cancellable.

import assert from "node:assert/strict";
import { describe, it } from "node:test";

import type { BackgroundBakeDeps } from "../../services/fea/feaBackgroundBake";
import {
  backgroundBakeStatus,
  backgroundBakeText,
  startBackgroundBake,
} from "../../services/fea/feaBackgroundBake";
import type { FeaCombinationStep, FeaManifest } from "../../services/viewerApi";

const stored = (n: number): FeaCombinationStep => ({
  n,
  stored: true,
  complex: false,
  terms: [[n, 1, 0]],
  coefficients: [[1, 0]],
  needs_raw: true,
  recipe_hash: `${n}`.padStart(64, "0"),
});

const MANIFEST = {
  fields: [],
  combination_steps: [stored(3), stored(2), { ...stored(101), stored: undefined }, stored(4)],
} as unknown as FeaManifest;

let k = 0;
const source = () => ({ scope: "s" as never, sourceKey: `results/deck${k++}.sin` });

function fakeDeps(over: Partial<BackgroundBakeDeps> = {}) {
  const baked: number[] = [];
  const known = new Set<number>();
  let fg = 0;
  const listeners = new Set<() => void>();
  const gates = new Map<number, () => void>();
  const deps: BackgroundBakeDeps = {
    async resolve(_m, _s, n) {
      known.add(n);
      await new Promise<void>((r) => gates.set(n, r));
      baked.push(n);
    },
    known: (_k, step) => known.has(step.n),
    foreground: () => fg,
    onForeground: (l) => {
      listeners.add(l);
      return () => listeners.delete(l);
    },
    engine: () => "pyodide",
    opfs: () => true,
    enqueueOnServer: async () => {},
    ...over,
  };
  const tick = () => new Promise((r) => setTimeout(r, 0));
  return {
    deps,
    baked,
    known,
    gates,
    tick,
    setForeground(n: number) {
      fg = n;
      for (const l of [...listeners]) l();
    },
    async waitFor(n: number) {
      for (let i = 0; i < 50 && !gates.has(n); i++) await tick();
    },
    async release(n: number) {
      for (let i = 0; i < 50 && !gates.has(n); i++) await tick();
      gates.get(n)?.();
      gates.delete(n);
      await tick();
    },
  };
}

describe("background bake of the remaining stored cases", () => {
  it("bakes every remaining stored case, in case order, one at a time -- not the combinations", async () => {
    const f = fakeDeps();
    const src = source();
    const h = startBackgroundBake(MANIFEST, src, f.deps)!;
    assert.ok(h);
    await f.waitFor(2);
    assert.deepEqual([...f.gates.keys()], [2], "the next case waits for the one under way");
    await f.release(2);
    await f.release(3);
    await f.release(4);
    const end = await h.finished;
    assert.deepEqual(f.baked, [2, 3, 4]);
    assert.deepEqual([end.state, end.done, end.total], ["done", 3, 3]);
    assert.equal(backgroundBakeStatus(src.sourceKey)?.state, "done");
  });

  it("holds back while a case someone chose is in flight, and skips one baked meanwhile", async () => {
    const f = fakeDeps();
    const h = startBackgroundBake(MANIFEST, source(), f.deps)!;
    await f.waitFor(2);
    // Someone chooses case 4 while case 2 is under way: the pass waits after it ...
    f.setForeground(1);
    await f.release(2);
    await f.tick();
    assert.equal(f.gates.size, 0, "no background case starts while the foreground runs");
    f.known.add(4); // ... the chosen case is baked on request ...
    f.setForeground(0);
    await f.release(3);
    const end = await h.finished;
    // ... and not again.
    assert.deepEqual(f.baked, [2, 3]);
    assert.equal(end.done, 3);
  });

  it("pauses, resumes, cancels; the status line says so", async () => {
    const f = fakeDeps();
    const src = source();
    const h = startBackgroundBake(MANIFEST, src, f.deps)!;
    await f.waitFor(2);
    h.pause();
    assert.equal(backgroundBakeText(backgroundBakeStatus(src.sourceKey)), "baking remaining cases 1/3 (paused)");
    await f.release(2); // the case under way finishes
    await f.tick();
    assert.equal(f.gates.size, 0, "paused: no next case");
    h.resume();
    await f.waitFor(3);
    assert.ok(f.gates.has(3));
    assert.equal(backgroundBakeText(backgroundBakeStatus(src.sourceKey)), "baking remaining cases 2/3");
    h.cancel();
    await f.release(3);
    const end = await h.finished;
    assert.equal(end.state, "cancelled");
    assert.deepEqual(f.baked, [2, 3]);
  });

  it("one pass per source; nothing to do, or no OPFS copy in the browser, starts none", () => {
    const f = fakeDeps();
    const src = source();
    const a = startBackgroundBake(MANIFEST, src, f.deps);
    assert.equal(startBackgroundBake(MANIFEST, src, f.deps), a);
    a!.cancel();
    assert.equal(startBackgroundBake(MANIFEST, source(), fakeDeps({ opfs: () => false }).deps), null);
    assert.equal(startBackgroundBake({ ...MANIFEST, combination_steps: [] } as FeaManifest, source(), f.deps), null);
    assert.equal(startBackgroundBake(MANIFEST, source(), fakeDeps({ engine: () => null }).deps), null);
  });

  it("where the policy puts the worker first, every remaining case is enqueued on the server at once", async () => {
    const enqueued: number[] = [];
    const f = fakeDeps({ engine: () => "worker", opfs: () => false, enqueueOnServer: async (_s, step) => void enqueued.push(step.n) });
    const src = source();
    const end = await startBackgroundBake(MANIFEST, src, f.deps)!.finished;
    assert.deepEqual(enqueued, [2, 3, 4]);
    assert.equal(end.state, "queued-on-worker");
    assert.deepEqual(f.baked, []);
    assert.equal(backgroundBakeText(backgroundBakeStatus(src.sourceKey)), "remaining 3 cases baking on the worker");
  });

  it("a case that fails stays on request; the pass goes on", async () => {
    const f = fakeDeps();
    const resolve = f.deps.resolve;
    f.deps.resolve = async (m, s, n) => {
      if (n === 3) throw new Error("boom");
      return resolve(m, s, n);
    };
    const h = startBackgroundBake(MANIFEST, source(), f.deps)!;
    await f.release(2);
    await f.release(4);
    const end = await h.finished;
    assert.deepEqual([end.done, end.failed], [2, 1]);
  });
});
