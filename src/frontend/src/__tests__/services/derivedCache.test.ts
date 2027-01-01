// A file converted in the browser for viewing is shown at once and stored on the server in the
// background, so whoever opens it next loads the stored copy instead of converting it again.
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { afterEach, describe, it } from "node:test";

// conversion/index.ts and viewerApi reach services/auth/oidc.ts (sessionStorage at module load).
const memory = new Map<string, string>();
const storage = {
  getItem: (k: string): string | null => (memory.has(k) ? (memory.get(k) as string) : null),
  setItem: (k: string, v: string): void => void memory.set(k, String(v)),
  removeItem: (k: string): void => void memory.delete(k),
  clear: (): void => memory.clear(),
  key: (): string | null => null,
  get length(): number {
    return memory.size;
  },
};
(globalThis as unknown as { sessionStorage: unknown; localStorage: unknown }).sessionStorage = storage;
(globalThis as unknown as { sessionStorage: unknown; localStorage: unknown }).localStorage = storage;

const { ApiError } = await import("@/services/api/client");
const { derivedKeyFor, lookupStoredDerived, scheduleDerivedUpload, storeDerived } = await import(
  "@/services/conversion/derivedCache"
);
const { clearLocalDerived, localDerivedBytes, noteDerivedShown } = await import("@/services/conversion/localDerived");
type DerivedStatus = import("@/services/api/files").DerivedStatus;

const SCOPE = "user:me";
const SOURCE = "models/frame.ifc";
const KEY = "_derived/models/frame.ifc.glb";
const GLB = new Uint8Array([0x67, 0x6c, 0x54, 0x46, 2, 0, 0, 0]);

/** A server's derived store: what is stored, and every PUT it was sent. */
function fakeServer(opts: { stored?: boolean; failPuts?: number[]; etag?: string } = {}) {
  const stored = new Map<string, Uint8Array>();
  if (opts.stored) stored.set(KEY, GLB);
  const failPuts = [...(opts.failPuts ?? [])];
  const puts: Array<{ source: string; sourceEtag: string | null | undefined }> = [];
  const status = (source: string): DerivedStatus => {
    const key = derivedKeyFor(source, "glb");
    const have = stored.get(key);
    return {
      key,
      source,
      source_exists: true,
      source_etag: opts.etag ?? '"rev-1"',
      source_last_modified: null,
      exists: Boolean(have),
      valid: Boolean(have),
      size: have?.byteLength ?? null,
      last_modified: null,
      reason: have ? null : "not stored",
    };
  };
  const api = {
    derivedStatus: async (_scope: string, source: string) => status(source),
    putDerivedBlob: async (_scope: string, source: string, _t: string, body: BodyInit, o?: { sourceEtag?: string | null }) => {
      puts.push({ source, sourceEtag: o?.sourceEtag });
      const fail = failPuts.shift();
      if (fail !== undefined) throw new ApiError("putDerivedBlob", fail, "");
      stored.set(derivedKeyFor(source, "glb"), body as Uint8Array);
      return derivedKeyFor(source, "glb");
    },
  };
  return { api, puts, stored };
}

const logs: string[] = [];
const deps = (api: ReturnType<typeof fakeServer>["api"]) => ({
  api,
  sleep: async () => {},
  log: (m: string) => void logs.push(m),
});

afterEach(() => {
  clearLocalDerived();
  logs.length = 0;
});

describe("background upload of a browser conversion", () => {
  it("returns the derived key at once, shows the local bytes, and uploads after the model is shown", async () => {
    const server = fakeServer();
    let shownFirst = false;
    const api = {
      ...server.api,
      putDerivedBlob: async (...a: Parameters<typeof server.api.putDerivedBlob>) => {
        assert.ok(shownFirst, "the upload must wait for the model to be shown");
        return server.api.putDerivedBlob(...a);
      },
    };
    const outcome = scheduleDerivedUpload(
      { scope: SCOPE, sourceKey: SOURCE, target: "glb", bytes: GLB, sourceEtag: '"rev-1"' },
      { startAfterMs: 60_000 },
      // The start-after fallback never fires here: only the shown model releases the upload.
      { ...deps(server.api), api, sleep: (ms: number) => (ms >= 60_000 ? new Promise<void>(() => {}) : Promise.resolve()) },
    );
    // The viewer's storage load finds the bytes here, before anything was uploaded.
    assert.deepEqual(localDerivedBytes(SCOPE, KEY), GLB);
    assert.equal(server.puts.length, 0);
    shownFirst = true;
    noteDerivedShown(SCOPE, KEY);
    assert.equal(await outcome, "uploaded");
    assert.deepEqual(server.puts, [{ source: SOURCE, sourceEtag: '"rev-1"' }]);
    assert.equal(localDerivedBytes(SCOPE, KEY), null, "stored: later loads read the server copy");
    assert.equal(logs.length, 1);
    assert.match(logs[0], /stored on the server in the background/);
  });

  it("storeDerived in background mode does not wait for the upload", async () => {
    const server = fakeServer();
    let release!: () => void;
    const gate = new Promise<void>((r) => (release = r));
    const api = { ...server.api, putDerivedBlob: async () => (await gate, KEY) };
    const key = await storeDerived(SCOPE, SOURCE, "glb", GLB, { background: true }, { ...deps(server.api), api });
    assert.equal(key, KEY);
    assert.deepEqual(localDerivedBytes(SCOPE, KEY), GLB);
    release();
  });

  it("storeDerived without background mode awaits the upload (an explicit conversion)", async () => {
    const server = fakeServer();
    const key = await storeDerived(SCOPE, SOURCE, "glb", GLB, { sourceEtag: '"rev-1"' }, deps(server.api));
    assert.equal(key, KEY);
    assert.equal(server.puts.length, 1);
    assert.equal(localDerivedBytes(SCOPE, KEY), null);
  });

  it("sends what the product lacks along, at once and in the background", async () => {
    const sent: unknown[] = [];
    const server = fakeServer();
    const api = { ...server.api, putDerivedBlob: async (...a: unknown[]) => (sent.push(a[4]), KEY) };
    const lacks = { sourceEtag: "v1", warnings: ["1 shapes: left out"] };
    await storeDerived(SCOPE, SOURCE, "glb", GLB, lacks, { ...deps(server.api), api });
    await scheduleDerivedUpload({ scope: SCOPE, sourceKey: SOURCE, target: "glb", bytes: GLB, ...lacks }, {}, { ...deps(server.api), api });
    assert.deepEqual(sent, [lacks, lacks]);
  });

  it("the second open finds the uploaded copy on the server", async () => {
    const server = fakeServer();
    const first = await lookupStoredDerived(SCOPE, SOURCE, "glb", deps(server.api));
    assert.deepEqual(first, { key: KEY, valid: false, sourceEtag: '"rev-1"' });
    const outcome = scheduleDerivedUpload(
      { scope: SCOPE, sourceKey: SOURCE, target: "glb", bytes: GLB, sourceEtag: first!.sourceEtag },
      {},
      deps(server.api),
    );
    noteDerivedShown(SCOPE, KEY);
    assert.equal(await outcome, "uploaded");
    const second = await lookupStoredDerived(SCOPE, SOURCE, "glb", deps(server.api));
    assert.deepEqual(second, { key: KEY, valid: true, sourceEtag: '"rev-1"' });
  });

  it("skips the upload when the server already holds a valid copy", async () => {
    const server = fakeServer({ stored: true });
    const outcome = scheduleDerivedUpload({ scope: SCOPE, sourceKey: SOURCE, target: "glb", bytes: GLB }, {}, deps(server.api));
    noteDerivedShown(SCOPE, KEY);
    assert.equal(await outcome, "present");
    assert.equal(server.puts.length, 0);
    assert.equal(localDerivedBytes(SCOPE, KEY), null);
    assert.match(logs.join("\n"), /already holds a valid copy/);
  });

  it("skips quietly, with one log line, where the user may not write (403)", async () => {
    const server = fakeServer({ failPuts: [403] });
    const outcome = scheduleDerivedUpload({ scope: SCOPE, sourceKey: SOURCE, target: "glb", bytes: GLB }, {}, deps(server.api));
    noteDerivedShown(SCOPE, KEY);
    assert.equal(await outcome, "skipped");
    assert.equal(server.puts.length, 1, "a 403 is not retried");
    assert.equal(logs.length, 1);
    assert.match(logs[0], /no write access/);
    // Kept for this session: a viewport switch can still show it.
    assert.deepEqual(localDerivedBytes(SCOPE, KEY), GLB);
  });

  it("retries a network or server failure, then gives up with one log line", async () => {
    const retried = fakeServer({ failPuts: [0, 503] });
    const ok = scheduleDerivedUpload({ scope: SCOPE, sourceKey: SOURCE, target: "glb", bytes: GLB }, {}, deps(retried.api));
    noteDerivedShown(SCOPE, KEY);
    assert.equal(await ok, "uploaded");
    assert.equal(retried.puts.length, 3);

    logs.length = 0;
    const down = fakeServer({ failPuts: [503, 503, 503, 503] });
    const failed = scheduleDerivedUpload({ scope: SCOPE, sourceKey: SOURCE, target: "glb", bytes: GLB }, { attempts: 4 }, deps(down.api));
    noteDerivedShown(SCOPE, KEY);
    assert.equal(await failed, "failed");
    assert.equal(down.puts.length, 4);
    assert.equal(logs.length, 1);
    assert.match(logs[0], /failed after 4 attempts/);
  });

  it("a lookup the server cannot answer is a miss, not an error", async () => {
    const api = {
      derivedStatus: async () => {
        throw new ApiError("derivedStatus", 405, "");
      },
      putDerivedBlob: async () => KEY,
    };
    assert.equal(await lookupStoredDerived(SCOPE, SOURCE, "glb", { api, log: () => {} }), null);
  });
});

describe("opening a file for viewing", () => {
  const read = (rel: string): string => readFileSync(new URL(`../../${rel}`, import.meta.url), "utf8");

  it("looks up the stored copy first and converts in background-store mode on a miss", () => {
    const src = read("services/conversion/index.ts");
    const ensure = src.slice(src.indexOf("export async function ensureConverted"), src.indexOf("function extOf"));
    assert.match(ensure, /lookupStoredDerived\(scope, sourceKey, targetFormat\)/);
    assert.match(ensure, /if \(stored\?\.valid\)[\s\S]*?return stored\.key;/);
    assert.match(ensure, /store = \{background: true, sourceEtag: stored\?\.sourceEtag \?\? null\}/);
    assert.match(ensure, /runNative\(scope, sourceKey, targetFormat, ctx, store\)/);
    assert.match(ensure, /runPyodide\(scope, sourceKey, targetFormat, ctx, store\)/);
  });

  it("both browser GLB pipelines hand their product to storeDerived", () => {
    for (const f of ["services/conversion/nativeCadGlbPipeline.ts", "services/conversion/pyodidePipeline.ts"]) {
      const src = read(f);
      assert.match(src, /await storeDerived\(scope, sourceKey, targetFormat, outBytes, \{\.\.\.opts, sourceEtag(, warnings)?\}\)/, f);
      // The version is asked for before a byte of the source is.
      const asked = src.indexOf("await sourceVersion(scope, sourceKey, targetFormat, opts?.sourceEtag)");
      assert.ok(asked > 0 && asked < src.indexOf("viewerApi.requestDownloadUrl("), f);
      assert.ok(asked < src.indexOf("viewerApi.getBlob(scope, sourceKey)"), f);
      assert.doesNotMatch(src, /viewerApi\.putDerivedBlob/, f);
    }
  });

  it("the storage load takes a browser-made product from memory and releases its upload", () => {
    const src = read("components/viewer/sceneHelpers/loadModel.ts");
    assert.match(src, /readStoredModel\(/);
    assert.match(read("utils/scene/storedBlob.ts"), /localDerivedBytes\(scope, key\)/);
    assert.match(src, /noteDerivedShown\(scope, glbKey\)/);
  });
});

describe("storing a copy when somebody else stored a current one", () => {
  const refusing = (body: string) => {
    const server = fakeServer({ stored: true });
    server.api.putDerivedBlob = async () => {
      throw new ApiError("refused", 409, body);
    };
    return server;
  };

  it("reads the stored one", async () => {
    const { api } = refusing(JSON.stringify({ detail: "stored already", code: "file_not_yours" }));
    assert.equal(await storeDerived(SCOPE, SOURCE, "glb", GLB, undefined, deps(api)), KEY);
    assert.equal(logs.length, 1);
  });

  it("still fails when the source changed", async () => {
    const { api } = refusing(JSON.stringify({ detail: "the source changed" }));
    await assert.rejects(storeDerived(SCOPE, SOURCE, "glb", GLB, undefined, deps(api)), { status: 409 });
  });
});
