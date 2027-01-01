// A published model's bytes come straight from the object store, and through the API server where
// that does not work. Driven end to end against two local HTTP servers -- one stands in for the
// API, one for the store -- with the real delivery deps, loader, link request and probe, and the
// three.js-free viewport taking the bytes. The three.js loader is run on the same reads below.
import assert from "node:assert/strict";
import {createServer, type IncomingMessage, type Server, type ServerResponse} from "node:http";
import type {AddressInfo} from "node:net";
import {gzipSync} from "node:zlib";
import {after, before, beforeEach, test} from "node:test";

await import("../fixtures/panelRealm");
const {assetSourceName, loadGroupModel, loadNode, loadPrepared, LoadCancelled, prepareNode} = await import("@/assets/delivery");
const {realDeliveryDeps} = await import("@/components/asset_browser/assetsTab/delivery");
const {loadGLTF} = await import("@/components/viewer/sceneHelpers/asyncModelLoader");
const {clearModelJournal, loadedModelJournal, replayModelJournal} = await import("@/components/viewer/sceneHelpers/loadedModelJournal");
const {makePluginContextStandalone} = await import("@/plugins/context");
const {capabilities} = await import("@/services/capabilities");
const {filesApi} = await import("@/services/api/files");
const {useModelState} = await import("@/state/modelState");
const {useStatsStore} = await import("@/state/statsStore");
const {resetDirectStoreProbe, PROBE_GRACE_MS} = await import("@/utils/scene/directStoreProbe");
const {prefetchedModelCount, prefetchModel} = await import("@/utils/scene/modelPrefetch");
const {downloadStoredModel, readStoredBlob} = await import("@/utils/scene/storedBlob");
const {useNativeViewport} = await import("@/viewport/native/nativeModel");
type LoadNodeDeps = import("@/assets/delivery").LoadNodeDeps;
type NodeRef = import("@/assets/delivery").NodeRef;

const SCOPE = "user:me";
const REF: NodeRef = {provider: "prov", collection: "coll", subject: "s1", revision: "r1"};
const MESH_KEY = "assets/coll/s1/r1/mesh.glb";
const BUILD_DIR = "_derived/assets/prov/coll/s1/r1/f";

/** The smallest GLB with a scene. */
function tinyGlb(): Buffer {
    let json = JSON.stringify({asset: {version: "2.0"}, scene: 0, scenes: [{nodes: [0]}], nodes: [{name: "n"}]});
    while (json.length % 4) json += " ";
    const head = Buffer.alloc(20);
    head.write("glTF", 0);
    head.writeUInt32LE(2, 4);
    head.writeUInt32LE(20 + json.length, 8);
    head.writeUInt32LE(json.length, 12);
    head.write("JSON", 16);
    return Buffer.concat([head, Buffer.from(json)]);
}
const GLB = tinyGlb();

type StoreMode = "ok" | "hang" | "refuse" | "cut" | "unlabelled";
let storeMode: StoreMode = "ok";
/** What the link route answers: a link, or this status. */
let linkStatus = 200;
let blobStatus = 200;
let apiCalls: string[] = [];
let storeCalls: {path: string; headers: IncomingMessage["headers"]}[] = [];
/** Loads (not the probe) that reached the store, and those that went through the blob route. */
const viaServer = () => apiCalls.filter((c) => c.startsWith("GET")).length;
const linksAsked = () => apiCalls.filter((c) => c.startsWith("POST")).length;

let api: Server;
let store: Server;
const urlOf = (s: Server) => `http://127.0.0.1:${(s.address() as AddressInfo).port}`;

function serveStore(req: IncomingMessage, res: ServerResponse): void {
    storeCalls.push({path: req.url!, headers: req.headers});
    if (storeMode === "hang") return;
    if (storeMode === "refuse") return void res.writeHead(403).end();
    if (storeMode === "unlabelled") return void res.end(gzipSync(GLB));
    // The probe is the first request and only reads the headers; the body breaks off either way.
    if (storeMode === "cut") {
        res.writeHead(200, {"Content-Length": GLB.length});
        res.write(GLB.subarray(0, 10));
        return void setTimeout(() => res.destroy(), 20);
    }
    res.end(GLB);
}

function serveApi(req: IncomingMessage, res: ServerResponse): void {
    apiCalls.push(`${req.method} ${req.url}`);
    if (req.method === "POST") {
        let body = "";
        req.on("data", (d) => (body += d));
        req.on("end", () => {
            if (linkStatus !== 200) {
                return void res.writeHead(linkStatus, {"Content-Type": "application/json"}).end(JSON.stringify({detail: "not for you"}));
            }
            const {key} = JSON.parse(body);
            res.end(JSON.stringify({url: `${urlOf(store)}/${key}?sig=1`, key, method: "GET", expires_in_seconds: 900, size: GLB.length}));
        });
        return;
    }
    if (blobStatus !== 200) return void res.writeHead(blobStatus).end();
    res.end(GLB);
}

const g = globalThis as Record<string, unknown>;
const saved: Record<string, unknown> = {};
before(async () => {
    // three.js' FileLoader reports progress with one; Node has none.
    g.ProgressEvent ??= class extends Event {
        constructor(type: string, init: object) {
            super(type);
            Object.assign(this, init);
        }
    };
    api = createServer(serveApi);
    store = createServer(serveStore);
    await Promise.all([api, store].map((s) => new Promise<void>((r) => s.listen(0, "127.0.0.1", r))));
    (g.window as Record<string, unknown>).API_BASE = `${urlOf(api)}/api`;
    const files = capabilities.files as unknown as Record<string, unknown>;
    for (const k of ["requestDownloadUrl", "blobUrl"]) saved[k] = files[k];
    files.requestDownloadUrl = (scope: string, key: string) => filesApi.requestDownloadUrl(scope, key);
    files.blobUrl = (scope: string, key: string) => filesApi.blobUrl(scope, key);
});
after(() => {
    Object.assign(capabilities.files, saved);
    for (const s of [api, store]) {
        s.closeAllConnections();
        s.close();
    }
});
beforeEach(() => {
    storeMode = "ok";
    linkStatus = blobStatus = 200;
    apiCalls = [];
    storeCalls = [];
    resetDirectStoreProbe();
    clearModelJournal();
    useModelState.getState().clearLoadedSources();
    useNativeViewport.setState({state: "active", model: null});
});

function deps(over: Partial<LoadNodeDeps> = {}): LoadNodeDeps {
    const real = realDeliveryDeps((n) => useModelState.getState().loadedSourceNames.has(n));
    const summary = {
        schema: "ada.assets/build@1",
        ok: true,
        glb_key: `${BUILD_DIR}/model.glb`,
        counts: {members: 1},
    };
    return {
        ...real,
        browserBuild: undefined,
        api: {
            ...real.api,
            buildAssetNode: async (_scope, body) => {
                const node = (body as {nodes?: string[]}).nodes ? "group-1" : "s1";
                return {
                    ...REF,
                    node,
                    ...(node === "group-1" ? {nodes: ["a", "b"]} : {}),
                    derived_key: `${BUILD_DIR}/summary.json`,
                    capability: "cap",
                    fingerprint: "f",
                    job_id: null,
                    cached: true,
                    summary: {
                        ...summary,
                        provenance: {...REF, node, fingerprint: "f", built_at: "2026-01-01T00:00:00Z"},
                        parts: ["a", "b"].map((n) => ({node: n, glb_key: `${BUILD_DIR}/${n}/model.glb`})),
                    },
                } as never;
            },
        },
        ...over,
    };
}
const mesh = {kind: "mesh", url: MESH_KEY, headers: {}, sourceUpAxis: "z", revision: "r1", provider: "prov"} as const;
const build = {kind: "build", capability: "cap", options: {}, fingerprintInputs: [], revision: "r1", provider: "prov"} as const;
const shown = () => useNativeViewport.getState().model;
const isShown = () => assert.deepEqual(Buffer.from(shown()!.bytes), GLB, "the model reached the viewport whole");

// --- (1) by a link, nothing through the server -----------------------------------------------------

for (const [what, load, key] of [
    ["a published mesh", () => loadNode(deps(), SCOPE, REF, mesh, "Mesh"), MESH_KEY],
    ["a built model", () => loadNode(deps(), SCOPE, REF, build, "Built"), `${BUILD_DIR}/model.glb`],
    ["a group", () => loadGroupModel(deps(), SCOPE, REF, "cap", [{node: "a"}, {node: "b"}], "Group"), `${BUILD_DIR}/model.glb`],
] as const) {
    test(`${what} is read from the store by a link, no byte through the blob route`, async () => {
        const done = await load();
        isShown();
        assert.equal(viaServer(), 0);
        assert.equal(linksAsked(), 1);
        assert.equal(storeCalls.at(-1)!.path, `/${key}?sig=1`);
        assert.equal(storeCalls.at(-1)!.headers.authorization, undefined);
        assert.ok(useModelState.getState().loadedSourceNames.has(done.sourceName));
    });
}

// --- (2) through the server where that does not work -----------------------------------------------

test("a store that never answers holds the first load up for the grace only, and the next ones not at all", async () => {
    storeMode = "hang";
    const began = performance.now();
    await loadNode(deps(), SCOPE, REF, mesh);
    const first = performance.now() - began;
    isShown();
    assert.equal(viaServer(), 1);
    assert.ok(first < PROBE_GRACE_MS + 1000, `the first load took ${first} ms`);
    // The grace runs from the probe's start: the next load does not wait it out again.
    const again = performance.now();
    await loadNode(deps(), SCOPE, {...REF, subject: "s2"}, mesh);
    assert.ok(performance.now() - again < PROBE_GRACE_MS, "the second load does not wait");
    assert.equal(viaServer(), 2);
    assert.equal(storeCalls.length, 1, "only the probe went to the store");
});

test("a store known to be unreachable is not asked for a link again", async () => {
    const files = capabilities.files as unknown as {requestDownloadUrl: unknown};
    const real = files.requestDownloadUrl;
    // Nothing listens there: the probe fails at once.
    files.requestDownloadUrl = async () => ({url: "http://127.0.0.1:1/x"});
    try {
        await loadNode(deps(), SCOPE, REF, mesh);
    } finally {
        files.requestDownloadUrl = real;
    }
    await loadNode(deps(), SCOPE, {...REF, subject: "s2"}, mesh);
    assert.equal(linksAsked(), 0);
    assert.equal(viaServer(), 2);
});

for (const status of [503, 500]) {
    test(`a server that gives no link (${status}) serves the model itself`, async () => {
        linkStatus = status;
        await loadNode(deps(), SCOPE, REF, mesh);
        isShown();
        assert.equal(viaServer(), 1);
        assert.equal(storeCalls.length, 0);
    });
}

for (const [mode, what] of [["cut", "breaks off midway"], ["refuse", "is refused by the store (ended)"], ["unlabelled", "hands over bytes still compressed"]] as const) {
    test(`a link that ${what} falls back to the server, once`, async () => {
        storeMode = mode;
        await loadNode(deps(), SCOPE, REF, mesh);
        isShown();
        assert.equal(viaServer(), 1);
        assert.equal(linksAsked(), 1);
        // And when the server cannot serve it either, that is the error, with no further try.
        apiCalls = [];
        blobStatus = 500;
        await assert.rejects(loadNode(deps(), SCOPE, {...REF, subject: "s2"}, mesh), /loading the model failed: 500/);
        assert.equal(viaServer(), 1);
    });
}

test("the server refusing the link is the answer: the blob route is not asked, nothing is loaded", async () => {
    for (const status of [401, 403, 404, 410]) {
        linkStatus = status;
        await assert.rejects(loadNode(deps(), SCOPE, REF, mesh), new RegExp(`^Error: loading the model failed: ${status} .*not for you`));
    }
    assert.equal(viaServer(), 0);
    assert.equal(shown(), null);
    assert.equal(useModelState.getState().loadedSourceNames.size, 0);
});

// --- a model downloaded ahead of its turn ----------------------------------------------------------

test("a model downloaded ahead comes by a link too, and its load asks for nothing more", async () => {
    const d = deps();
    const p = await prepareNode(d, SCOPE, REF, mesh);
    await prefetchModel(p.url, {download: () => downloadStoredModel(p.stored!.scope, p.stored!.key)});
    const asked = [apiCalls.length, storeCalls.length];
    await loadPrepared(d, REF, Promise.resolve(p));
    isShown();
    assert.equal(viaServer(), 0);
    assert.deepEqual([apiCalls.length, storeCalls.length], asked);
    assert.equal(prefetchedModelCount(), 0);
});

test("downloading ahead falls back like a load, and ends when it is cancelled", async () => {
    storeMode = "unlabelled";
    assert.deepEqual(Buffer.from(await downloadStoredModel(SCOPE, MESH_KEY)), GLB);
    assert.equal(viaServer(), 1);
    const ctrl = new AbortController();
    ctrl.abort();
    await assert.rejects(downloadStoredModel(SCOPE, MESH_KEY, ctrl.signal), {name: "AbortError"});
    assert.equal(viaServer(), 1);
});

// --- what the URL way gave, still given ------------------------------------------------------------

test("name, placement, up axis and the recorded place are what they were; no take-off is asked for", async () => {
    let takeOffs = 0;
    const {fetchModelStats} = useStatsStore.getState();
    useStatsStore.setState({fetchModelStats: async () => void takeOffs++});
    try {
        const asset = await loadNode(deps(), SCOPE, REF, build, "Built");
        assert.equal(asset.glbKey, `${BUILD_DIR}/model.glb`);
        assert.equal(asset.label, "Built");
        const viaLink = loadedModelJournal().entries[0];
        const viewed = {...shown()!, bytes: null, seq: 0, takePrepared: null};

        // The same model as a plugin's `loadModelFromUrl` loads it.
        useModelState.getState().clearLoadedSources();
        await makePluginContextStandalone("assets").scene.loadModelFromUrl("assets", `${urlOf(store)}/x.glb`, {
            sourceName: assetSourceName(REF),
            displayName: "Built",
        });
        const viaUrl = loadedModelJournal().entries[0];
        assert.deepEqual({...shown()!, bytes: null, seq: 0, takePrepared: null}, viewed);
        for (const k of ["sourceName", "displayName", "placement", "sourceUpAxis", "translate", "posable", "autoFitOverride"] as const) {
            assert.deepEqual(viaLink[k], viaUrl[k], k);
        }
        assert.equal((await loadNode(deps(), SCOPE, REF, mesh)).glbKey, undefined);
        assert.equal(takeOffs, 0);
    } finally {
        useStatsStore.setState({fetchModelStats});
    }
});

test("a mesh published y-up is still told to the loader", async () => {
    await loadNode(deps(), SCOPE, REF, {...mesh, sourceUpAxis: "y"});
    assert.equal(loadedModelJournal().entries[0].sourceUpAxis, "y");
});

test("a switch of renderer loads the model again by a new link, a cancelled operation notwithstanding", async () => {
    const ctrl = new AbortController();
    await loadNode(deps({signal: ctrl.signal}), SCOPE, REF, mesh);
    ctrl.abort();
    useNativeViewport.setState({model: null});
    await replayModelJournal([...loadedModelJournal().entries], () => true);
    isShown();
    assert.equal(linksAsked(), 2);
    assert.equal(viaServer(), 0);
});

test("a load cancelled while its link is asked for reads nothing and shows nothing", async () => {
    const ctrl = new AbortController();
    const loading = loadNode(deps({signal: ctrl.signal}), SCOPE, REF, mesh);
    const files = capabilities.files as unknown as {requestDownloadUrl: (s: string, k: string) => Promise<unknown>};
    const real = files.requestDownloadUrl;
    files.requestDownloadUrl = async (s, k) => {
        const link = await real(s, k);
        ctrl.abort();
        return link;
    };
    try {
        await assert.rejects(loading, LoadCancelled);
    } finally {
        files.requestDownloadUrl = real;
    }
    assert.equal(viaServer(), 0);
    assert.equal(shown(), null);
});

// --- the three.js renderer's loader on the same reads ----------------------------------------------

test("the three.js loader reads by the link, and through the server when the link breaks off", async () => {
    const reasons: string[] = [];
    const read = () =>
        readStoredBlob(SCOPE, MESH_KEY, ({url, headers}) => loadGLTF(url, undefined, headers), {onFallback: (r) => reasons.push(r)});
    assert.equal((await read())!.scene.children[0].name, "n");
    assert.equal(viaServer(), 0);
    for (const mode of ["cut", "refuse", "unlabelled"] as const) {
        storeMode = mode;
        assert.equal((await read())!.scene.children[0].name, "n");
    }
    assert.equal(viaServer(), 3);
    assert.deepEqual(reasons, Array(3).fill("direct_load_failed"));
});

// --- (4) a provider's own URL ----------------------------------------------------------------------

test("a provider's absolute URL is fetched as given, with its headers, and no link is asked for", async () => {
    const url = `${urlOf(store)}/own/model.glb?token=a%2Fb&x=1`;
    await loadNode(deps(), SCOPE, REF, {...mesh, url, headers: {Authorization: "Bearer theirs", "X-Own": "1"}});
    isShown();
    assert.deepEqual(apiCalls, []);
    assert.equal(storeCalls.length, 1);
    assert.equal(storeCalls[0].path, "/own/model.glb?token=a%2Fb&x=1");
    assert.equal(storeCalls[0].headers.authorization, "Bearer theirs");
    assert.equal(storeCalls[0].headers["x-own"], "1");
});
