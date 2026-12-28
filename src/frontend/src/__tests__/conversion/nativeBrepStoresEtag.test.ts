// The browser B-rep writer (STEP<->IFC) stores its product the way the other browser pipelines do:
// with the source revision it read, so the server can refuse a product of a source that changed
// while the conversion ran.
import assert from "node:assert/strict";
import { test } from "node:test";

// Answers vite's `?worker` imports (the writer's worker client imports one).
await import("../fixtures/panelRealm");

const { viewerApi } = await import("@/services/viewerApi");
const { convertViaWasmBrepAndUpload, nativeBrepWriterSupported } = await import("@/services/conversion/nativeBrepWriterPipeline");

type Stubs = Partial<Record<keyof typeof viewerApi, unknown>>;

async function withApi<T>(stubs: Stubs, run: () => Promise<T>): Promise<T> {
  const api = viewerApi as unknown as Record<string, unknown>;
  const saved = Object.fromEntries(Object.keys(stubs).map((k) => [k, api[k]]));
  Object.assign(api, stubs);
  try {
    return await run();
  } finally {
    Object.assign(api, saved);
  }
}

const write = async () => ({ output: new Uint8Array([1, 2, 3]).buffer, products: 1, ms: 1 });

function apiStubs(puts: unknown[][], etag: string | null) {
  return {
    auditLocalCreate: async () => null,
    auditLocalUpdate: async () => {},
    requestDownloadUrl: async () => ({ url: "u", key: "k", method: "GET", expires_in_seconds: 60, size: 10, etag }),
    getBlob: async () => new ArrayBuffer(10),
    putDerivedBlob: async (...args: unknown[]) => {
      puts.push(args);
      return "_derived/m/model.step.ifc";
    },
  };
}

test("the product is stored with the etag of the source it read", async () => {
  const puts: unknown[][] = [];
  const key = await withApi(apiStubs(puts, '"rev-1"'), () =>
    convertViaWasmBrepAndUpload("s" as never, "m/model.step", "ifc", undefined, write as never),
  );
  assert.equal(key, "_derived/m/model.step.ifc");
  assert.equal(puts.length, 1);
  assert.deepEqual(puts[0][4], { sourceEtag: '"rev-1"' });
});

test("a revision the caller looked up first wins over the one read now", async () => {
  const puts: unknown[][] = [];
  await withApi(apiStubs(puts, '"rev-2"'), () =>
    convertViaWasmBrepAndUpload("s" as never, "m/model.step", "ifc", { sourceEtag: '"rev-1"' }, write as never),
  );
  assert.deepEqual(puts[0][4], { sourceEtag: '"rev-1"' });
});

test("the module is not used for IFC to STEP, whoever asks", async () => {
  const puts: unknown[][] = [];
  await assert.rejects(
    withApi(apiStubs(puts, null), () =>
      convertViaWasmBrepAndUpload("s" as never, "m/model.ifc", "step", undefined, write as never),
    ),
    /no readable solids/,
  );
  assert.equal(nativeBrepWriterSupported("m/model.ifc", "step"), false);
  assert.equal(nativeBrepWriterSupported("m/model.step", "ifc"), true);
  assert.equal(puts.length, 0);
});
