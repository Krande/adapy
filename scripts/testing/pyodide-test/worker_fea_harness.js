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
    const end = head.startsWith("const ") ? src.indexOf("`;\n", start) + 3 : src.indexOf("\n}\n", start) + 3;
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
                return;
            }
            if (this.method === "POST") {
                const name = new URL(this.url, "http://host").searchParams.get("name");
                if (!(body instanceof Uint8Array)) throw new Error(`POST ${name}: body is ${Object.prototype.toString.call(body)}`);
                const rec = {name, size: body.length, t: Date.now()};
                if (opts.keep?.(name)) rec.bytes = Buffer.from(body);
                posts.push(rec);
                this.status = opts.conflict?.(name) ? 409 : 201;
                return;
            }
            throw new Error(`unexpected ${this.method} ${this.url}`);
        }
    };
}

/**
 * The worker's runFeaBakeStream bound to ``pyodide`` (adapy and its stack installed) and a
 * mock XHR over ``file``. ``keep(name)``: keep the bytes of the POSTs it says yes to
 * (manifests, overlays); ``conflict(name)``: answer 409 to those POSTs.
 */
function loadWorkerFeaBake(pyodide, {file, files, keep, conflict, onGet} = {}) {
    const src = fs.readFileSync(WORKER, "utf8").replace(/\r\n/g, "\n");
    const parts = [
        "const PROGRESS_KW_PY = `",
        "function pyOpt(",
        "function conversionProgress(",
        "function syncRangeFetch(",
        "function syncArtefactUpload(",
        "function headContentLength(",
        "async function runFeaBakeStream(",
    ].map((head) => declaration(src, head));
    const posts = [];
    const messages = [];
    const XMLHttpRequest = mockXhr(file, posts, {files, keep, conflict, onGet});
    const self = {postMessage: (msg) => messages.push({...msg, t: Date.now()})};
    const ensureStacks = async () => {};
    const make = new Function(
        "pyodide",
        "self",
        "XMLHttpRequest",
        "ensureStacks",
        `${parts.join("\n")}\nreturn {runFeaBakeStream};`,
    );
    const {runFeaBakeStream} = make(pyodide, self, XMLHttpRequest, ensureStacks);
    const size = fs.statSync(file).size;
    let reqId = 1;
    return {
        posts,
        messages,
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

module.exports = {loadWorkerFeaBake};
