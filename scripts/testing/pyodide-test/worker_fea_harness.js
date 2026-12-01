// The browser worker's FEA bake, run under node exactly as the worker runs it.
//
// Loads runFeaBakeStream and everything it calls on the host side -- syncRangeFetch,
// syncArtefactUpload, headContentLength, conversionProgress, pyOpt, PROGRESS_KW_PY -- out of
// src/frontend/src/utils/pyodide/pyodide_worker.js itself, and runs them against a real Pyodide
// with a mock XMLHttpRequest: Range GETs are served from a local file (as a presigned URL serves
// them), POSTs are recorded (as the artefact upload route receives them). So what is checked is
// the worker's own code, its Python cell and every Python <-> JS crossing on the way, not a
// stand-in for them.
//
//   const {loadWorkerFeaBake} = require("./worker_fea_harness");
//   const bake = loadWorkerFeaBake(pyodide, {file: "deck.SIN"});
//   const summary = JSON.parse(await bake.run({format: "fea", srcKey: "results/deck.sin"}));
//   bake.posts     -> [{name, size, bytes?}] every artefact POSTed, in order
//   bake.messages  -> what the worker posted to the page (progress, fea-manifest)

const fs = require("fs");
const path = require("path");

const WORKER = path.resolve(__dirname, "..", "..", "..", "src", "frontend", "src", "utils", "pyodide", "pyodide_worker.js");

/** The source text of a top-level declaration of the worker, up to its closing line. */
function declaration(src, head) {
    const start = src.indexOf(head);
    if (start < 0) throw new Error(`pyodide_worker.js has no ${JSON.stringify(head)}`);
    const end = head.startsWith("const PROGRESS")
        ? src.indexOf("`;\n", start) + 3
        : head.startsWith("const ") || head.startsWith("let ")
          ? src.indexOf(";\n", start) + 2
          : src.indexOf("\n}\n", start) + 3;
    if (end < 3) throw new Error(`cannot find the end of ${head}`);
    return src.slice(start, end);
}

/** A mock XMLHttpRequest class over ``file`` (Range GET / HEAD) recording POSTs into ``posts``. */
function mockXhr(file, posts, opts) {
    // The source at any URL, unless ``opts.files`` maps that URL to another file.
    const opened = new Map();
    const fileOf = (url) => {
        const f = (opts.files && opts.files[url]) || file;
        if (!opened.has(f)) opened.set(f, {fd: fs.openSync(f, "r"), size: fs.statSync(f).size, main: f === file});
        return opened.get(f);
    };
    return class MockXMLHttpRequest {
        constructor() {
            this.headers = {};
            this.status = 0;
            this.statusText = "";
            this.response = null;
        }
        open(method, url, async) {
            if (async !== false) throw new Error("the worker's XHRs are synchronous");
            this.method = method;
            this.url = String(url);
        }
        setRequestHeader(k, v) {
            this.headers[k.toLowerCase()] = String(v);
        }
        getResponseHeader(k) {
            return k.toLowerCase() === "content-length" ? String(fileOf(this.url).size) : null;
        }
        send(body) {
            if (this.method === "HEAD") {
                this.status = 200;
                return;
            }
            if (this.method === "GET") {
                const t0 = process.hrtime.bigint();
                const m = /^bytes=(\d+)-(\d+)$/.exec(this.headers.range || "");
                if (!m) throw new Error(`GET without a Range: ${this.url}`);
                const {fd, size, main} = fileOf(this.url);
                const lo = Number(m[1]);
                const hi = Math.min(Number(m[2]), size - 1);
                const buf = Buffer.allocUnsafe(Math.max(0, hi - lo + 1));
                const n = buf.length ? fs.readSync(fd, buf, 0, buf.length, lo) : 0;
                const out = new ArrayBuffer(n);
                new Uint8Array(out).set(buf.subarray(0, n));
                this.response = out;
                this.status = 206;
                if (main) opts.onGet?.(lo, n);
                opts.stats.getMs += Number(process.hrtime.bigint() - t0) / 1e6;
                opts.stats.gets += 1;
                return;
            }
            if (this.method === "POST") {
                const t0 = process.hrtime.bigint();
                const name = new URL(this.url, "http://host").searchParams.get("name");
                if (!(body instanceof Uint8Array)) throw new Error(`POST ${name}: body is ${Object.prototype.toString.call(body)}`);
                const rec = {name, size: body.length, t: Date.now()};
                if (opts.keep?.(name)) rec.bytes = Buffer.from(body);
                posts.push(rec);
                this.status = opts.conflict?.(name) ? 409 : 201;
                opts.stats.postMs += Number(process.hrtime.bigint() - t0) / 1e6;
                return;
            }
            throw new Error(`unexpected ${this.method} ${this.url}`);
        }
    };
}

/** A mock ``fetch`` over the same files as :func:`mockXhr`: Range GETs (the source's download
 * into its OPFS copy) and whole GETs (the record index). */
function mockFetch(file, opts) {
    const fileOf = (url) => (opts.files && opts.files[url]) || file;
    return async (url, init = {}) => {
        const f = fileOf(String(url));
        const size = fs.statSync(f).size;
        const range = (init.headers && (init.headers.Range || init.headers.range)) || "";
        const m = /^bytes=(\d+)-(\d+)$/.exec(range);
        const lo = m ? Number(m[1]) : 0;
        const hi = m ? Math.min(Number(m[2]), size - 1) : size - 1;
        const buf = Buffer.allocUnsafe(Math.max(0, hi - lo + 1));
        const fd = fs.openSync(f, "r");
        try {
            if (buf.length) fs.readSync(fd, buf, 0, buf.length, lo);
        } finally {
            fs.closeSync(fd);
        }
        if (f === file) opts.onGet?.(lo, buf.length);
        const out = new ArrayBuffer(buf.length);
        new Uint8Array(out).set(buf);
        return {ok: true, status: m ? 206 : 200, statusText: "", arrayBuffer: async () => out};
    };
}

/**
 * The worker's runFeaBakeStream bound to ``pyodide`` (adapy and its stack installed) and a
 * mock XHR over ``file``. ``keep(name)``: keep the bytes of the POSTs it says yes to
 * (manifests, overlays); ``conflict(name)``: answer 409 to those POSTs.
 */
function loadWorkerFeaBake(pyodide, {file, files, keep, conflict, onGet, opfsDir} = {}) {
    const src = fs.readFileSync(WORKER, "utf8").replace(/\r\n/g, "\n");
    const parts = [
        "const PROGRESS_KW_PY = `",
        "function pyOpt(",
        "function conversionProgress(",
        "function urlForLog(",
        "const SOURCE_URL_RENEW_MARGIN_MS",
        "const SOURCE_URL_MAX_RENEWALS",
        "const SOURCE_URL_REFUSED",
        "function renewableSourceUrl(",
        "const REFUSED_WHY",
        "function syncRangeFetch(",
        "function asyncRangeFetch(",
        // Kill: what the artefact upload checks before it ships a file.
        "const CANCELLED_BY_USER",
        "const cancelledJobs",
        "let interruptBuffer",
        "function killRequested(",
        "function syncArtefactUpload(",
        "function headContentLength(",
        "const SOURCE_CACHE_DIR = ",
        "const SOURCE_CACHE_PAGE = ",
        "const SOURCE_FILL_CHUNK",
        "const SOURCE_FILL_PARALLEL",
        "function sourceCacheName(",
        "async function readCacheMeta(",
        "async function writeCacheMeta(",
        "async function makeCacheRoom(",
        "async function openSourceCache(",
        "const pendingSourceUrls",
        "let nextRenewId",
        "function askPageForSourceUrl(",
        "function renewSourceUrlSync(",
        "function sourceUrlOf(",
        "async function sourceIndexPlan(",
        "async function runFeaBakeStream(",
    ].map((head) => declaration(src, head));
    const posts = [];
    const messages = [];
    // Time spent serving the worker's requests (the network, for a real bake).
    const stats = {getMs: 0, gets: 0, postMs: 0};
    const XMLHttpRequest = mockXhr(file, posts, {files, keep, conflict, onGet, stats});
    // Each message carries the wasm heap's size when it was posted (synchronously, from Python).
    const heapNow = () => (pyodide._module && pyodide._module.HEAP8 ? pyodide._module.HEAP8.length : 0);
    const self = {postMessage: (msg) => messages.push({...msg, t: Date.now(), heap: heapNow()}), navigator: opfsDir ? {storage: fsStorage(opfsDir)} : {}};
    const ensureStacks = async () => {};
    const ensureAdapyRuntime = async () => {};
    const log = (message) => self.postMessage({type: "log", message});
    // The native index builder is not here: the bake without a server index builds it in Pyodide.
    const buildNativeSinIndex = async () => null;
    const fetch = mockFetch(file, {files, onGet});
    const make = new Function(
        "pyodide",
        "self",
        "XMLHttpRequest",
        "ensureStacks",
        "ensureAdapyRuntime",
        "log",
        "buildNativeSinIndex",
        "fetch",
        `${parts.join("\n")}\nreturn {runFeaBakeStream};`,
    );
    const {runFeaBakeStream} = make(pyodide, self, XMLHttpRequest, ensureStacks, ensureAdapyRuntime, log, buildNativeSinIndex, fetch);
    const size = fs.statSync(file).size;
    let reqId = 1;
    return {
        posts,
        messages,
        stats,
        /** One bake as the worker's "convert" message would start it (streamed from a URL). */
        run: (job) =>
            runFeaBakeStream(reqId++, {
                stream: true,
                url: "http://host/source.sin",
                size,
                uploadUrl: "http://host/api/scopes/s/fea/artefact?source=results%2Fdeck.sin",
                ext: "sin",
                ...job,
            }),
    };
}

// ── an OPFS over a local directory (``opfsDir``), for the worker's source copy ───────────────
function fsStorage(rootDir, quota = 64e9) {
    fs.mkdirSync(rootDir, {recursive: true});
    const usage = (dir) => {
        let n = 0;
        for (const e of fs.readdirSync(dir, {withFileTypes: true})) {
            const p = path.join(dir, e.name);
            n += e.isDirectory() ? usage(p) : fs.statSync(p).size;
        }
        return n;
    };
    const fileHandle = (p) => ({
        kind: "file",
        async getFile() {
            return {text: async () => fs.readFileSync(p, "utf8")};
        },
        async createWritable() {
            const chunks = [];
            return {
                write: async (v) => void chunks.push(Buffer.from(v)),
                close: async () => fs.writeFileSync(p, Buffer.concat(chunks)),
            };
        },
        async createSyncAccessHandle() {
            const fd = fs.openSync(p, fs.existsSync(p) ? "r+" : "w+");
            return {
                read: (buf, {at}) => fs.readSync(fd, buf, 0, buf.length, at),
                write: (buf, {at}) => fs.writeSync(fd, buf, 0, buf.length, at),
                truncate: (n) => fs.ftruncateSync(fd, n),
                getSize: () => fs.fstatSync(fd).size,
                flush: () => fs.fsyncSync(fd),
                close: () => fs.closeSync(fd),
            };
        },
    });
    const dirHandle = (d) => ({
        kind: "directory",
        async getDirectoryHandle(name, {create} = {}) {
            const p = path.join(d, name);
            if (!fs.existsSync(p)) {
                if (!create) throw new Error("NotFoundError");
                fs.mkdirSync(p);
            }
            return dirHandle(p);
        },
        async getFileHandle(name, {create} = {}) {
            const p = path.join(d, name);
            if (!fs.existsSync(p)) {
                if (!create) throw new Error("NotFoundError");
                fs.writeFileSync(p, "");
            }
            return fileHandle(p);
        },
        async removeEntry(name) {
            fs.rmSync(path.join(d, name), {recursive: true, force: true});
        },
        async *entries() {
            for (const e of fs.readdirSync(d, {withFileTypes: true})) {
                const p = path.join(d, e.name);
                yield [e.name, e.isDirectory() ? dirHandle(p) : fileHandle(p)];
            }
        },
    });
    return {
        getDirectory: async () => dirHandle(rootDir),
        estimate: async () => ({quota, usage: usage(rootDir)}),
    };
}
module.exports = {loadWorkerFeaBake, fsStorage};
