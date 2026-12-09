// A wasm worker that crashes must fail the calls waiting on it and be replaced on the next call --
// before, every later clash check, diff or FEA call waited forever on the dead worker.
import assert from "node:assert/strict";
import { test } from "node:test";

import { recyclableWorker, WorkerCrashedError } from "@/utils/wasm/recyclableWorker";

type Api = { work(): Promise<string> };

class FakeWorker extends EventTarget {
  terminated = false;
  terminate() {
    this.terminated = true;
  }
}

function harness(answer: (n: number) => Promise<string>) {
  const workers: FakeWorker[] = [];
  const handle = recyclableWorker<Api>(
    "test",
    () => {
      const w = new FakeWorker();
      workers.push(w);
      return w;
    },
    () => {
      const n = workers.length;
      return { work: () => answer(n) } as never;
    },
  );
  return { workers, handle };
}

const hang = () => new Promise<string>(() => {});

test("an error event fails the pending call and the next call gets a new worker", async () => {
  const { workers, handle } = harness((n) => (n === 1 ? hang() : Promise.resolve(`worker ${n}`)));
  const pending = handle.call((api) => api.work());
  workers[0].dispatchEvent(Object.assign(new Event("error"), { message: "Aborted(OOM)" }));
  await assert.rejects(pending, (err: unknown) => err instanceof WorkerCrashedError && /Aborted\(OOM\)/.test(err.message));
  assert.equal(workers[0].terminated, true);
  assert.equal(await handle.call((api) => api.work()), "worker 2");
  assert.equal(workers.length, 2);
});

test("a call rejected by a wasm abort replaces the worker; an ordinary rejection does not", async () => {
  let fail = "RuntimeError: Aborted(). Build with -sASSERTIONS for more info.";
  const { workers, handle } = harness(() => Promise.reject(new Error(fail)));
  await assert.rejects(handle.call((api) => api.work()), /Aborted/);
  assert.equal(workers[0].terminated, true);
  fail = "no such file";
  await assert.rejects(handle.call((api) => api.work()), /no such file/);
  await assert.rejects(handle.call((api) => api.work()), /no such file/);
  assert.equal(workers.length, 2);
  assert.equal(workers[1].terminated, false);
});

test("recycling tells its listeners, and a messageerror counts as a crash", async () => {
  const { workers, handle } = harness(() => hang());
  let told = 0;
  handle.onRecycle(() => void told++);
  const pending = handle.call((api) => api.work());
  workers[0].dispatchEvent(new Event("messageerror"));
  await assert.rejects(pending, WorkerCrashedError);
  assert.equal(told, 1);
  handle.recycle(); // nothing running: nothing to tell
  assert.equal(told, 1);
});
