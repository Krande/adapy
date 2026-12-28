// A file replaced under the same name while the page stays open: opening it again shows the new model.
// What the page keeps of the old one -- the GLB it converted, the FEA blobs it read -- is not used.
import assert from "node:assert/strict";
import fs from "node:fs";
import { afterEach, beforeEach, describe, it } from "node:test";

const memory = new Map<string, string>();
const storage = {
  getItem: (k: string): string | null => memory.get(k) ?? null,
  setItem: (k: string, v: string): void => void memory.set(k, String(v)),
  removeItem: (k: string): void => void memory.delete(k),
  clear: (): void => memory.clear(),
  key: (): string | null => null,
  length: 0,
};
(globalThis as unknown as { sessionStorage: unknown }).sessionStorage = storage;
(globalThis as unknown as { localStorage: unknown }).localStorage = storage;

const { lookupStoredDerived, sourceVersion, storeDerived } = await import("@/services/conversion/derivedCache");
const { clearLocalDerived, keepLocalDerivedUnstored, localDerivedBytes, putLocalDerived } = await import(
  "@/services/conversion/localDerived"
);
const { warningsQuery } = await import("@/services/api/files");
const { useConversionStore } = await import("@/state/conversionStore");
const { convertViaServer } = await import("@/services/conversion/serverPipeline");
const { ensureConverted, resolveResultMeta } = await import("@/services/conversion");
const { fetchFeaManifest } = await import("@/services/feaManifestPoll");
const { noteOpenedBake } = await import("@/services/fea/openedBakes");
const { feaSourceId } = await import("@/services/fea/feaEngineChoice");
const { fetchFieldBlob } = await import("@/services/feaFieldBlob");
const { loadFeaWithDefaults } = await import("@/utils/scene/fea/streaming/loadWithDefaults");
const { defaultLocalEngineDeps } = await import("@/services/fea/feaLocalEngine");
const { searchExportApi } = await import("@/services/api/searchExport");
const { feaApi } = await import("@/services/api/fea");
const { useWorkerAccessStore } = await import("@/services/compute/workerAccess");
type FeaManifest = import("@/services/viewerApi").FeaManifest;

const SCOPE = "user:me";
const KEY = "_derived/models/frame.ifc.glb";
const OLD = new Uint8Array([1]);

/** A server: ``answer(url, init)`` per request; what was asked is kept. */
const asked: string[] = [];
let answer: (url: string, init?: RequestInit) => unknown = () => ({});
const realFetch = globalThis.fetch;
beforeEach(() => {
  asked.length = 0;
  globalThis.fetch = (async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = String(input instanceof Request ? input.url : input);
    asked.push(`${init?.method ?? "GET"} ${url}`);
    const out = answer(url, init);
    return out instanceof Response ? out : new Response(JSON.stringify(out), { status: 200 });
  }) as typeof fetch;
});
afterEach(() => {
  globalThis.fetch = realFetch;
  clearLocalDerived();
  useWorkerAccessStore.setState({ policy: null, loaded: false });
});

/** The page converted the old file and the server would not take the result. */
function keepOld(): void {
  putLocalDerived(SCOPE, KEY, OLD);
  keepLocalDerivedUnstored(SCOPE, KEY);
  assert.equal(localDerivedBytes(SCOPE, KEY), OLD);
}

describe("a GLB this page converted from the file as it was", () => {
  it("gives way to the server's copy of the file as it is", async () => {
    keepOld();
    answer = () => ({ key: KEY, valid: false, source_etag: "v2" });
    await lookupStoredDerived(SCOPE, "models/frame.ifc", "glb");
    assert.equal(localDerivedBytes(SCOPE, KEY), OLD); // nothing better yet
    answer = () => ({ key: KEY, valid: true, source_etag: "v2" });
    await lookupStoredDerived(SCOPE, "models/frame.ifc", "glb");
    assert.equal(localDerivedBytes(SCOPE, KEY), null);
  });

  it("gives way to a worker's conversion", async () => {
    keepOld();
    answer = () => ({ job_id: "", derived_key: KEY, status: "done", progress: 1, stage: "cached", cached: true });
    assert.equal(await convertViaServer(SCOPE, "models/frame.ifc", "glb"), KEY);
    assert.equal(localDerivedBytes(SCOPE, KEY), null);
  });
});

describe("a stored copy that lacks something of its source tells whoever opens it", () => {
  const lines = ["2 shapes: left out: cover & lid", "1 colours: gone"];
  const told = (key: string) => useConversionStore.getState().jobs[key]?.warnings;
  afterEach(() => useConversionStore.setState({ jobs: {} }));

  it("from the server's conversion", async () => {
    answer = () => ({ job_id: "", derived_key: KEY, status: "done", progress: 1, stage: "cached", cached: true, warnings: lines });
    await convertViaServer(SCOPE, "models/frame.ifc", "glb");
    assert.deepEqual(told("models/frame.ifc::glb"), lines);
  });

  for (const warnings of [lines, [], undefined]) {
    it(`looked up before converting here (${warnings?.length ?? "an older server"})`, async () => {
      answer = (url) => (url.includes("/derived") ? { key: KEY, valid: true, source_etag: "v1", warnings } : {});
      assert.equal(await ensureConverted(SCOPE, "models/frame.ifc", "glb"), KEY);
      assert.deepEqual(told("models/frame.ifc::glb"), warnings?.length ? warnings : undefined);
    });
  }

  it("and an upload names it, within what a request line takes", async () => {
    answer = () => ({ key: KEY });
    await storeDerived(SCOPE, "models/frame.ifc", "glb", OLD, { sourceEtag: "v1", warnings: lines });
    const sent = (query: string) => new URL(query, "http://x/").searchParams.getAll("warning");
    assert.deepEqual(sent(asked.at(-1)!.split(" ")[1]), lines);
    const long = warningsQuery(Array.from({ length: 20 }, (_, i) => `${i} é`.padEnd(400, "x")));
    assert.ok(long.length < 3200);
    assert.match(sent(`?${long}`).at(-1)!, /^and \d+ more/);
    assert.equal(sent(`?${warningsQuery(["\ud800"])}`).length, 1); // half a character does not stop the upload
  });
});

describe("what the page uploads names the version it read", () => {
  it("a conversion: the caller's version, else the server's, asked before the source is read", async () => {
    answer = () => ({ key: KEY, valid: false, source_etag: "v2" });
    assert.equal(await sourceVersion(SCOPE, "models/frame.ifc", "glb", "v1"), "v1");
    assert.equal(asked.length, 0);
    const sourceEtag = await sourceVersion(SCOPE, "models/frame.ifc", "glb");
    assert.equal(sourceEtag, "v2");
    await storeDerived(SCOPE, "models/frame.ifc", "glb", OLD, { sourceEtag });
    assert.match(asked.at(-1)!, /^PUT .*[?&]source_etag=v2/);
  });

  it("a load case combined in the browser", async () => {
    const deps = await defaultLocalEngineDeps({} as never);
    await deps.upload!(SCOPE, "deck.sin", "cases/7-a/fea.case.json", new ArrayBuffer(1), "v2");
    assert.match(asked.at(-1)!, /^POST .*&source_etag=v2$/);
  });

  it("a bake, file by file and whole", async () => {
    const target = feaApi.feaArtefactUploadTarget(SCOPE, "deck.sin", 'v"2');
    assert.match(target.url, /&source_etag=v%222$/);
    answer = () => ({ manifest_key: "k", count: 1 });
    await feaApi.uploadFeaArtefacts(SCOPE, "deck.rmed", "zip", "v2");
    assert.match(asked.at(-1)!, /&source_etag=v2$/);
  });
});

it("a gallery picture is asked for with the file it is of", async () => {
  answer = () => new Response("", { status: 404 }); // it shows an earlier version of the file
  assert.equal(await searchExportApi.blobObjectUrl(SCOPE, "out/A.thumb.png", "out/A #1.ifc"), null);
  assert.match(asked[0], /A\.thumb\.png\?of=out%2FA%20%231\.ifc$/);
});

it("the reader the browser's worker keeps open is kept for one version of the source", () => {
  const worker = fs.readFileSync(new URL("../../utils/pyodide/pyodide_worker.js", import.meta.url), "utf8");
  assert.match(worker, /set\("_wcs_session", job\.session \? job\.etag \|\| true : undefined\)/);
  assert.match(worker, /_wcs_kw\["session"\] = _wcs_session\n/);
});

describe("an FEA result opened again", () => {
  const manifest = async (etag: string): Promise<FeaManifest> =>
    fetchFeaManifest({
      fetcher: async () =>
        new Response(JSON.stringify({ version: 1, bake_version: 8, src: "deck.sin", fields: [] }), {
          headers: { "X-Fea-Source-Etag": etag },
        }),
      convertStatus: async () => assert.fail("no job"),
      apiBase: "",
      scope: SCOPE,
      sourceKey: "deck.sin",
    });

  /** An AFBL blob of one step of one value. */
  function blob(value: number): ArrayBuffer {
    const header = JSON.stringify({ name: "u", n_steps: 1, n_points: 1, n_components: 1, dtype: "float32", stride_bytes: 4 });
    const out = new ArrayBuffer(1028);
    const bytes = new Uint8Array(out);
    bytes.set(new TextEncoder().encode("AFBL"), 0);
    new DataView(out).setUint32(4, 1, true);
    new DataView(out).setUint32(8, header.length, true);
    bytes.set(new TextEncoder().encode(header), 12);
    new DataView(out).setFloat32(1024, value, true);
    return out;
  }

  it("reads its blobs once while the file is the same, and again after it was replaced", async () => {
    let stored = 1;
    let reads = 0;
    const field = { name_canonical: "u", blob: { url: "fea.u.bin", header_bytes: 1024, stride_bytes: 4 } } as never;
    const open = async (etag: string) => {
      noteOpenedBake(SCOPE, "deck.sin", await manifest(etag));
      const read = async () => {
        reads++;
        return blob(stored);
      };
      return (await fetchFieldBlob(read, field, `${SCOPE}::_derived/deck.sin.fea/`)).steps[0][0];
    };
    assert.deepEqual([await open("v1"), await open("v1"), reads], [1, 1, 1]);
    stored = 2;
    assert.deepEqual([await open("v2"), await open("v2"), reads], [2, 2, 2]);
  });

  it("keeps the strides it stored on disk apart, though the two manifests read the same", async () => {
    const id = async (etag: string) => feaSourceId(SCOPE, "deck.sin", await manifest(etag));
    assert.equal(await id("v1"), await id("v1"));
    assert.notEqual(await id("v1"), await id("v2"));
  });

  it("uses the stored bake only when the server says it is of the file as it is now", async () => {
    useWorkerAccessStore.setState({ policy: null, loaded: true });
    const stored = { version: 1, src: "deck.rmed", fields: [{ name_canonical: "u", steps: [{ value: 1 }] }] };
    answer = (url) => (url.includes("/derived?") ? { key: "k", valid: true, source_etag: "v1" } : stored);
    await resolveResultMeta(SCOPE, "deck.rmed");
    assert.ok(asked.some((a) => a.includes("target=fea_artefacts")));
    // Replaced: the stored manifest is still there, and is not read; a bake is started instead
    // (which has no Worker to run in here).
    asked.length = 0;
    answer = (url) => (url.includes("/derived?") ? { key: "k", valid: false, source_etag: "v2" } : stored);
    await assert.rejects(resolveResultMeta(SCOPE, "deck.rmed"));
    assert.ok(!asked.some((a) => a.includes("fea.manifest.json")), asked.join("\n"));
  });

  it("bakes a replaced file when it is opened, and draws the new bake's numbers in the same page", async () => {
    useWorkerAccessStore.setState({ policy: { enabled: true, allowed_capabilities: [], effective_all: true }, loaded: true });
    const name = "opened.rmed";
    let version = "v1";
    let baked = "v1";
    const drawn: number[] = [];
    const bakes: string[] = [];
    // The browser's bake comes first and has no Worker to run in here, so the worker makes it: `runOnWorker`.
    const fea = {
      transport: "rest",
      supports: () => true,
      fieldFetchers: () => ({ fetcher: async () => null, rangeFetcher: async () => null }),
      fetchManifest: async (_s: string, _k: string, o: { runOnWorker?: boolean }) => {
        if (o.runOnWorker) bakes.push((baked = version));
        return { ...(await manifest(baked)), fields: [] };
      },
    } as never;
    answer = (url) => (url.includes("/derived?") ? { key: "k", valid: baked === version, source_etag: version } : {});
    const field = { name_canonical: "u", blob: { url: "fea.u.bin", header_bytes: 1024, stride_bytes: 4 } } as never;
    const open = () =>
      loadFeaWithDefaults(
        async () => {
          const read = async () => blob(baked === "v1" ? 1 : 2);
          drawn.push((await fetchFieldBlob(read, field, `${SCOPE}::_derived/${name}.fea/`)).steps[0][0]);
        },
        name,
        fea,
      );
    await open();
    version = "v2";
    await open();
    await open();
    assert.deepEqual([drawn, bakes], [[1, 2, 2], ["v2"]]);
  });
});
