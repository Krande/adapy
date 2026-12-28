// Pyodide IFC/STEP -> GLB conversion worker, embedded into the SPA bundle.
//
// Two conversion stacks coexist in one Pyodide instance:
//   - IFC → GLB:  ifcopenshell (wasm wheel) + trimesh
//   - STEP → GLB: adacpp (wasm wheel, OCCT-cross-compiled) via the
//                 adapy.cad CadBackend abstraction
//
// Each stack is lazy-loaded on first request — paying the install cost
// only for the formats the user actually converts. Dispatch happens in
// onmessage based on data.format ("ifc" | "step").
//
// The Pyodide-bootstrap strategy was prototyped in a standalone
// experiments/pyodide-converter PoC and then promoted to this worker;
// keeping the comment here so the genealogy of the bootstrap idiom
// (loadPyodide → micropip.install → import) is discoverable.

// Where Pyodide loads from (and its version) arrives in the first message, the
// boot config the main thread resolves in pyodide_converter.ts: PYODIDE_VERSION
// and the default index live in pluginWheels.ts, next to the deployment's
// PYODIDE_INDEX_URL and a Pyodide runtime the build may stage beside the wheels.
// So pyodide.js is loaded in bootstrap(), not at the top of this file.
//
// This file is a classic worker that the dev server serves unbundled, so it
// imports nothing: install decisions (which baked files, which index packages,
// which PyPI deps) are made on the main thread and arrive as plans.
const IFC_WASM_WHEEL =
    "https://ifcopenshell.github.io/wasm-wheels/ifcopenshell-0.8.5-cp313-cp313-pyodide_2025_0_wasm32.whl";

// adacpp wasm wheel + the pure-python adapy wheel are baked into the SPA
// dist by deploy/Dockerfile.viewer and served from the SPA root, so
// relative-to-origin URLs work in production and in dev (`pixi run
// wheel-pyodide` drops the adapy wheel into src/frontend/public/wheels).
//
// Each wheel keeps its PEP 427 filename (micropip parses it to validate
// name/version/platform tags before installing); a small manifest.json
// next to each resolves the filename so we don't hardcode the version.
const ADACPP_MANIFEST_URL = "/wheels/manifest.json"; // {"adacpp": "<file>.whl"}
const ADAPY_MANIFEST_URL = "/wheels/adapy-manifest.json"; // {"adapy": "<file>.whl"}

let pyodide = null;
let bootPromise = null;
let ifcStackPromise = null;
let stepStackPromise = null;
let satStackPromise = null;
let femStackPromise = null;
let meshStackPromise = null;
let proceduralStackPromise = null;
let trimeshPromise = null;
let pyquaternionPromise = null;
let adacppWheelPromise = null;
let adapyWheelPromise = null;
const pluginWheelPromises = new Map();

// Jobs first, background installs after. Pyodide loads one package set at a time (its package
// manager holds a lock), and every install shares the user's link: a plugin prewarm that starts
// installing scipy, pandas and ifcopenshell just before a job asks for h5py makes the job wait
// for all of it. So the background installs (prewarmPlugins) start nothing new while a job is
// in flight -- between plugins, and between the steps of one plugin's install -- unless a job
// itself asked for that plugin (it then waits on that very install, which must go on).
function createJobGate() {
    let active = 0;
    const claimed = new Set();
    let waiters = [];
    const wake = () => {
        const w = waiters;
        waiters = [];
        for (const resolve of w) resolve();
    };
    return {
        started() {
            active++;
        },
        ended() {
            active = Math.max(0, active - 1);
            if (active === 0) wake();
        },
        /** A job needs plugin `id`: its background install may go on. */
        claim(id) {
            claimed.add(id);
            wake();
        },
        active: () => active,
        /** Resolves when no job is in flight, or a job claimed plugin `id`. */
        async wait(id) {
            while (active > 0 && !(id && claimed.has(id))) {
                await new Promise((resolve) => waiters.push(resolve));
            }
        },
    };
}

const jobGate = createJobGate();

// The messages that are jobs (not boot, prewarm, or a reply to the worker): counted by jobGate.
const JOB_MESSAGE_TYPES = new Set([
    "convert",
    "procedural-compile",
    "run-procedural-engine",
    "run-procedural-io",
    "run-core-job",
    "run-plugin-job",
]);
// Kill (pyodide_converter.ts): the jobs the page cancelled, by reqId, and the interrupt buffer it
// shares when it can (Int32Array over a SharedArrayBuffer; 2 = SIGINT asked for).
const CANCELLED_BY_USER = "cancelled by user";
const cancelledJobs = new Set();
let interruptBuffer = null;

/** Has the page asked this job to stop? Read by the synchronous paths Python calls into (the
 *  artefact uploads), so a killed bake ships nothing more even before Python notices. */
function killRequested(reqId) {
    return cancelledJobs.has(reqId) || (!!interruptBuffer && Atomics.load(interruptBuffer, 0) === 2);
}

// Baked wheels for the pure-Python stacks (trimesh, pyquaternion), from the boot
// config: {name: {file, sha256?}}. A stack named here installs from /wheels/;
// otherwise micropip resolves it from Pyodide's index or PyPI, as before.
let runtimeWheels = {};

function log(message) {
    self.postMessage({type: "log", message});
}

// Every loadPackage goes through here. Pyodide reports each package it fetches and loads
// through these callbacks; left at their defaults the lines go to the worker's console only,
// and the main thread's job watchdog (jobWatchdog.ts), which counts posted messages, saw a
// healthy but slow cold install as silence and killed the worker after JOB_INACTIVITY_MS.
const LOAD_PACKAGE_LOGGING = {messageCallback: log, errorCallback: log};

// PHASES and the HEARTBEAT. Pyodide's own lines do not make a long install audible: one
// loadPackage posts "Loading pandas, pytz, scipy" when it starts and "Loaded ..." when it ends,
// and between the two a cold scipy on a busy machine can outlast the watchdog's window -- a CI
// run lost a healthy Excel export to exactly that (120 s on that one line, then killed). So
// the long steps run in a phase: the page is told which one ({type: "phase"}), and while any
// phase is open a timer posts {type: "heartbeat"} every HEARTBEAT_MS. The heartbeat is a timer
// on this worker's event loop, so it beats only while the step is at an await (a download, a
// wasm compile, micropip) and stops by itself when the loop is blocked -- a synchronous Python
// call, a tight loop, a hang. The page (jobWatchdog.ts) counts a beat as life only within the
// phase's budget, so a download that stalls for good is still caught.
const HEARTBEAT_MS = 10_000;
const openPhases = [];
let heartbeatTimer = null;

function currentPhase() {
    const p = openPhases[openPhases.length - 1];
    return p ? {kind: p.kind, label: p.label} : null;
}

function heartbeat() {
    const p = openPhases[openPhases.length - 1];
    if (!p) return;
    self.postMessage({type: "heartbeat", phase: {kind: p.kind, label: p.label}, elapsedMs: Math.round(performance.now() - p.t0)});
}

/** Run `step` as a phase of `kind` ("install": awaits downloads and installs; "import": a
 *  synchronous Python import, which cannot beat) named `label`, for the page's watchdog. */
async function inPhase(kind, label, step, extra = {}) {
    const entry = {...extra, kind, label, t0: performance.now()};
    openPhases.push(entry);
    self.postMessage({type: "phase", phase: currentPhase()});
    if (heartbeatTimer === null) heartbeatTimer = setInterval(heartbeat, HEARTBEAT_MS);
    try {
        return await step();
    } finally {
        // By identity: a prewarm's phases and a job's may interleave, not only nest.
        const i = openPhases.lastIndexOf(entry);
        if (i >= 0) openPhases.splice(i, 1);
        if (openPhases.length === 0 && heartbeatTimer !== null) {
            clearInterval(heartbeatTimer);
            heartbeatTimer = null;
        }
        self.postMessage({type: "phase", phase: currentPhase()});
    }
}

// PACKAGE DOWNLOADS. One loadPackage is two steps that Pyodide reports as one: it downloads
// every wheel (awaits: the heartbeat beats), then unpacks and links them (largely synchronous:
// scipy is thousands of files and ~100 shared libraries, so the heartbeat can fall silent for
// a long time on a slow machine). A user's pm-engine compile was killed after 120 s of silence
// in "Loading six, python-dateutil, pytz, pandas, scipy, numpy, pydantic" although the ingress
// log shows every wheel delivered in full 33 s into it -- the silence was the install, not the
// network. So package fetches are watched here: each finished (or failed) download posts a line
// with its size and what is still downloading -- progress for the watchdog, and the evidence a
// blocked or stalled download leaves in the message -- and once the last one is in, the install
// phase becomes an "import"-kind phase "Installing ..." (it cannot beat either), which gets the
// longer window of silence. A real hang there is still caught, and named for what it was.
//
// PREFETCH. The installs themselves run one after another (Pyodide's package lock, one Python),
// but their downloads need not: a stack's (or a prewarm's) files are fetched up front, a few at a
// time (prefetchFiles), while the installs before them unpack. The bytes are held here until the
// install asks for that URL -- Pyodide's loadPackage, micropip and stageBakedFile all fetch
// through self.fetch -- and handed over instead of a second download (a file the install asks
// for before its turn in the queue is started at once). A held file is checked against the
// integrity the asker passes (Pyodide passes the lock's sha256), and dropped for a real fetch if
// it does not match. The queue starts nothing new while a job runs (jobGate), unless that job asks.
const pendingDownloads = new Map();
let fetchWatched = false;
let innerFetch = null;
const PREFETCH_CONCURRENCY = 5;
const prefetched = new Map(); // absolute URL -> {file, started, start(): Promise<held>}
const prefetchQueue = [];
const consumedUrls = new Set();
let prefetchActive = 0;
let prefetchGateWaiting = false;
// Fetches the installs themselves are waiting on (not the prefetch's own).
let consumerFetches = 0;
let consumerReceived = false;

function urlOf(input) {
    return input && typeof input === "object" && typeof input.url === "string" ? input.url : String(input);
}

function absoluteUrl(input) {
    const base = (self.location && self.location.href) || "http://localhost/";
    try {
        return new URL(urlOf(input), base).href;
    } catch (_) {
        return urlOf(input);
    }
}

function packageFileOf(input) {
    const m = /\/([^/?#]+\.(?:whl|zip|tar|tar\.gz|tgz))(?:[?#]|$)/.exec(urlOf(input));
    return m ? decodeURIComponent(m[1]) : null;
}

// One download, reported: {ok, status, statusText, headers, body?}. A failed one is posted with
// its status (or error) and what is still downloading.
async function downloadReported(input, init, file) {
    const key = {};
    pendingDownloads.set(key, file);
    const t0 = performance.now();
    const secs = () => ((performance.now() - t0) / 1000).toFixed(1);
    try {
        const resp = await innerFetch(input, init);
        if (!resp.ok) {
            pendingDownloads.delete(key);
            log(`Download of ${file} failed: HTTP ${resp.status} ${resp.statusText || ""}`.trim() + ` after ${secs()} s${stillDownloading()}`);
            return {ok: false, response: resp};
        }
        const body = await resp.arrayBuffer();
        pendingDownloads.delete(key);
        log(`Downloaded ${file} (${(body.byteLength / 1e6).toFixed(1)} MB in ${secs()} s)${stillDownloading()}`);
        return {ok: true, status: resp.status, statusText: resp.statusText, headers: resp.headers, body};
    } catch (err) {
        pendingDownloads.delete(key);
        log(`Download of ${file} failed after ${secs()} s: ${(err && err.message) || err}${stillDownloading()}`);
        throw err;
    }
}

function pumpPrefetch() {
    for (let i = 0; prefetchActive < PREFETCH_CONCURRENCY && i < prefetchQueue.length; ) {
        const entry = prefetchQueue[i];
        if (entry.started) {
            prefetchQueue.splice(i, 1);
            continue;
        }
        if (!entry.foreground && typeof jobGate !== "undefined" && jobGate.active() > 0) {
            // A job runs: the background's files wait for it; the job's own go on.
            if (!prefetchGateWaiting) {
                prefetchGateWaiting = true;
                jobGate.wait().then(() => {
                    prefetchGateWaiting = false;
                    pumpPrefetch();
                });
            }
            i++;
            continue;
        }
        prefetchQueue.splice(i, 1);
        entry.start();
    }
}

/** Download `files` ([{url, file}]) ahead of their installs, PREFETCH_CONCURRENCY at a time, each
 *  URL once per worker; the install that later fetches one gets the held bytes. `foreground`:
 *  files a running job will install (they go on while it runs; the background's wait). */
function prefetchFiles(files, {foreground = false} = {}) {
    if (!innerFetch) return;
    for (const {url, file} of files) {
        const href = absoluteUrl(url);
        if (consumedUrls.has(href)) continue;
        const known = prefetched.get(href);
        if (known) {
            if (foreground) known.foreground = true;
            continue;
        }
        const entry = {file, started: false, held: null, foreground};
        entry.start = () => {
            if (!entry.started) {
                entry.started = true;
                prefetchActive++;
                entry.held = downloadReported(href, undefined, file);
                entry.held.catch(() => {}).finally(() => {
                    prefetchActive--;
                    pumpPrefetch();
                });
            }
            return entry.held;
        };
        prefetched.set(href, entry);
        prefetchQueue.push(entry);
    }
    pumpPrefetch();
}

async function integrityHolds(body, integrity) {
    const m = /sha256-([A-Za-z0-9+/=]+)/.exec(String(integrity || ""));
    if (!m) return true;
    const digest = new Uint8Array(await crypto.subtle.digest("SHA-256", body));
    let s = "";
    for (const b of digest) s += String.fromCharCode(b);
    return btoa(s) === m[1];
}

// The bytes a prefetch holds for `input`, handed over once (null: none, or not usable).
async function takePrefetched(input, init) {
    const href = absoluteUrl(input);
    const entry = prefetched.get(href);
    if (!entry) return null;
    prefetched.delete(href);
    consumedUrls.add(href);
    let held;
    try {
        held = await entry.start();
    } catch (_) {
        return null; // reported; the asker downloads it itself
    }
    if (!held.ok) return null;
    if (init && init.integrity && !(await integrityHolds(held.body, init.integrity))) {
        log(`Prefetched ${entry.file} does not match its integrity; downloading it again`);
        return null;
    }
    return new Response(held.body, {status: held.status, statusText: held.statusText, headers: held.headers});
}

function stillDownloading() {
    const rest = [...pendingDownloads.values()];
    return rest.length ? `; still downloading: ${rest.join(", ")}` : "";
}

// The innermost loadPackages phase is past its downloads: name it for its install.
function downloadsSettled() {
    const p = openPhases[openPhases.length - 1];
    if (!p || !p.packages || p.kind !== "install") return;
    p.kind = "import";
    p.label = `Installing ${p.packages.join(", ")} (downloads done)`;
    self.postMessage({type: "phase", phase: currentPhase()});
}

function watchPackageDownloads() {
    if (fetchWatched || typeof self.fetch !== "function") return;
    fetchWatched = true;
    innerFetch = self.fetch.bind(self);
    self.fetch = async (input, init) => {
        const file = packageFileOf(input);
        if (!file) return innerFetch(input, init);
        consumerFetches++;
        let ok = false;
        try {
            const held = await takePrefetched(input, init);
            if (held) {
                ok = true;
                return held;
            }
            // Downloaded here, by its asker: a prefetch planned after this (the plan reads the
            // lock first) must not fetch it a second time.
            consumedUrls.add(absoluteUrl(input));
            const got = await downloadReported(input, init, file);
            if (!got.ok) return got.response;
            ok = true;
            return new Response(got.body, {status: got.status, statusText: got.statusText, headers: got.headers});
        } finally {
            if (ok) consumerReceived = true;
            // The install's own downloads are in (the prefetch's other files may still come).
            if (--consumerFetches === 0 && consumerReceived) {
                consumerReceived = false;
                downloadsSettled();
            }
        }
    };
}

function loadPackages(names) {
    watchPackageDownloads();
    return inPhase("install", `Loading ${names.join(", ")}`, () => pyodide.loadPackage(names, LOAD_PACKAGE_LOGGING), {
        packages: names,
    });
}

// Posts a line when a long install step finishes, so the watchdog (and the progress bar)
// hear from the worker between the steps of a cold install, not only before each one. The
// step runs as a phase (inPhase), so the worker beats while it awaits.
async function logDone(label, step, kind = "install") {
    const t0 = performance.now();
    const out = await inPhase(kind, label, step);
    log(`${label} done in ${((performance.now() - t0) / 1000).toFixed(1)} s`);
    return out;
}

// A stack's first imports, run as an "import" phase: one synchronous Python call, during
// which the heartbeat cannot speak, so the watchdog gives it a longer window of silence.
function verifyImports(label, code) {
    log(`${label}…`);
    return inPhase("import", label, () => pyodide.runPythonAsync(code));
}

// config: {version, indexURL, lockFileContents?, runtimeWheels?} from the boot
// message. lockFileContents is Pyodide's own lock with baked packages pointed at
// /wheels/; Pyodide still resolves their dependencies and checks their sha256.
async function bootstrap(config, sharedInterrupt) {
    if (!config || !config.indexURL) {
        throw new Error("no Pyodide boot config in the first message");
    }
    if (sharedInterrupt) interruptBuffer = new Int32Array(sharedInterrupt);
    bootConfig = config;
    runtimeWheels = config.runtimeWheels && typeof config.runtimeWheels === "object" ? config.runtimeWheels : {};
    log(`Loading Pyodide v${config.version} from ${config.indexURL}…`);
    importScripts(`${config.indexURL}pyodide.js`);
    const options = {indexURL: config.indexURL};
    if (config.lockFileContents) {
        options.lockFileContents = config.lockFileContents;
        // Without a lock URL Pyodide has no base for the lock's relative file names.
        options.packageBaseUrl = config.indexURL;
    }
    pyodide = await loadPyodide(options);
    // Kill: the page writes 2 (SIGINT) here and Python raises KeyboardInterrupt between two
    // bytecodes (a cross-origin isolated page only: it needs memory shared with the page).
    if (interruptBuffer) pyodide.setInterruptBuffer(interruptBuffer);
    // Pillow is loaded here, before ANY `import ada` (and therefore before the
    // first `import trimesh` the real ada init triggers). trimesh decides
    // whether it has image/texture support at import time by probing for PIL;
    // if trimesh is first imported without Pillow present (e.g. a STEP cell
    // importing ada.cad), it caches "no PIL" and every later textured GLB
    // export (SAT/IFC) fails in trimesh._append_material. Loading Pillow up
    // front makes this order-independent across cells in the shared instance.
    log("Loading numpy + Pillow + micropip…");
    await loadPackages(["micropip", "numpy", "Pillow"]);
    self.postMessage({type: "ready"});
}

// One pure-Python stack: the wheel the build baked for it (deps=False; numpy,
// its only dependency, is loaded at boot), else micropip by name.
async function installRuntimeWheel(name) {
    const baked = runtimeWheels[name];
    if (baked && baked.file) {
        if (!bakedInstalls.has(baked.file)) log(`Installing baked ${baked.file}…`);
        await installBakedOnce(baked.file, baked.sha256, `Installing ${name}`);
        return;
    }
    log(`Installing ${name}…`);
    pyodide.globals.set("_pw_runtime_name", name);
    try {
        await logDone(`Installing ${name}`, () => pyodide.runPythonAsync(`
            import micropip
            await micropip.install(_pw_runtime_name)
        `));
    } finally {
        try { pyodide.globals.delete("_pw_runtime_name"); } catch (_) { /* fine */ }
    }
}

// Shared trimesh install — the IFC and mesh stacks both need it, so
// pay the install cost at most once.
async function ensureTrimesh() {
    if (!trimeshPromise) {
        trimeshPromise = installRuntimeWheel("trimesh");
        // A failed install (a dropped download) is tried again by the next job that needs it.
        trimeshPromise.catch(() => {
            trimeshPromise = null;
        });
    }
    return trimeshPromise;
}

// ifcopenshell's wasm wheel. Baked (the boot config's runtime table names it): its
// requirements first -- Pyodide lock packages by name (the lock points baked ones at
// /wheels/), then the baked runtime stacks it depends on (isodate, lark) -- and the wheel
// itself with deps=False, so nothing comes from ifcopenshell's index or PyPI. Otherwise
// from ifcopenshell's index, with micropip resolving its requirements, as before.
async function installIfcopenshell() {
    const baked = runtimeWheels.ifcopenshell;
    if (baked && baked.file) {
        if (Array.isArray(baked.pyodide) && baked.pyodide.length) await loadPackages(baked.pyodide);
        for (const dep of Array.isArray(baked.depends) ? baked.depends : []) await installRuntimeWheel(dep);
        if (!bakedInstalls.has(baked.file)) log(`Installing baked ${baked.file}…`);
        await installBakedOnce(baked.file, baked.sha256, "Installing ifcopenshell");
        return;
    }
    log("Installing ifcopenshell (WASM wheel)…");
    await logDone("Installing ifcopenshell", () => pyodide.runPythonAsync(`
        import micropip
        await micropip.install("${IFC_WASM_WHEEL}")
    `));
}

// Lazy IFC stack — only loaded when an IFC conversion is requested.
async function ensureIfcStack() {
    if (!ifcStackPromise) {
        ifcStackPromise = (async () => {
            await ensureTrimesh();
            await installIfcopenshell();
            await verifyImports("Verifying ifc imports", `
                import ifcopenshell
                import ifcopenshell.geom
                import trimesh
                print(f"ifcopenshell {ifcopenshell.version}, trimesh {trimesh.__version__}")
            `);
        })();
        ifcStackPromise.catch(() => {
            ifcStackPromise = null;
        });
    }
    return ifcStackPromise;
}

// Lazy mesh stack — trimesh only (obj/stl/ply/gltf/dae/off → glb).
async function ensureMeshStack() {
    if (!meshStackPromise) {
        meshStackPromise = (async () => {
            await ensureTrimesh();
            await pyodide.runPythonAsync(`import trimesh; print(f"trimesh {trimesh.__version__}")`);
        })();
    }
    return meshStackPromise;
}

// Shared pyquaternion install — adapy's core (vector_transforms) needs it
// for the SAT/FEM geometry paths (the CAD-only ada.cad path does not).
async function ensurePyquaternion() {
    if (!pyquaternionPromise) {
        pyquaternionPromise = installRuntimeWheel("pyquaternion");
        pyquaternionPromise.catch(() => {
            pyquaternionPromise = null;
        });
    }
    return pyquaternionPromise;
}

// Resolve a wheel filename via its manifest and stage it on the pyodide FS.
async function fetchWheelToFs(manifestUrl, key) {
    // no-store: the manifest is the indirection that changes when the wheel is
    // rebuilt/rebumped. A browser-cached manifest names a stale wheel (e.g. an
    // old emscripten-3.1.58 build), so micropip then installs an incompatible
    // wheel. Always resolve the filename fresh; the wheel itself is versioned
    // in its filename, so it stays safely cacheable.
    const mResp = await fetch(manifestUrl, {cache: "no-store"});
    if (!mResp.ok) {
        throw new Error(`${key} manifest fetch failed: ${mResp.status} ${mResp.statusText} (${manifestUrl})`);
    }
    const manifest = await mResp.json();
    const filename = manifest[key];
    if (!filename) {
        throw new Error(`${key} manifest missing "${key}" key: ${JSON.stringify(manifest)}`);
    }
    const wheelUrl = `/wheels/${filename}`;
    const wResp = await fetch(wheelUrl);
    if (!wResp.ok) {
        throw new Error(`${key} wheel fetch failed: ${wResp.status} ${wResp.statusText} (${wheelUrl})`);
    }
    pyodide.FS.mkdirTree("/wheels");
    const fsPath = `/wheels/${filename}`;
    pyodide.FS.writeFile(fsPath, new Uint8Array(await wResp.arrayBuffer()));
    return fsPath;
}

// Lazy adacpp wasm wheel install (the OCCT-backed CAD kernel).
async function ensureAdacppWheel() {
    if (!adacppWheelPromise) {
        adacppWheelPromise = (async () => {
            log("Fetching adacpp wasm wheel…");
            const fsPath = await inPhase("install", "Fetching adacpp wasm wheel", () => fetchWheelToFs(ADACPP_MANIFEST_URL, "adacpp"));
            pyodide.globals.set("_adacpp_wheel_emfs", `emfs:${fsPath}`);
            try {
                await logDone("Installing adacpp", () => pyodide.runPythonAsync(`
                    import micropip
                    await micropip.install(_adacpp_wheel_emfs)
                `));
            } finally {
                try {
                    pyodide.globals.delete("_adacpp_wheel_emfs");
                } catch (_) {
                    /* already gone — fine */
                }
            }
        })();
    }
    return adacppWheelPromise;
}

// Lazy adapy (pure-python) wheel install. deps=False: the wheel declares
// no deps; each stack provides the wasm-available ones itself
// (numpy/h5py/pydantic/Pillow via loadPackage; trimesh/pyquaternion baked or
// via micropip). Replaces the old hand-mounted 2-file source closure.
async function ensureAdapyWheel() {
    if (!adapyWheelPromise) {
        adapyWheelPromise = (async () => {
            log("Fetching adapy (pyodide) wheel…");
            const fsPath = await inPhase("install", "Fetching adapy (pyodide) wheel", () => fetchWheelToFs(ADAPY_MANIFEST_URL, "adapy"));
            pyodide.globals.set("_adapy_wheel_emfs", `emfs:${fsPath}`);
            try {
                await logDone("Installing adapy", () => pyodide.runPythonAsync(`
                    import micropip
                    await micropip.install(_adapy_wheel_emfs, deps=False)
                `));
            } finally {
                try {
                    pyodide.globals.delete("_adapy_wheel_emfs");
                } catch (_) {
                    /* already gone — fine */
                }
            }
        })();
    }
    return adapyWheelPromise;
}

// Fetch a file baked under /wheels/, check its sha256 when the plan names one,
// and stage it on the pyodide FS. Returns the emfs: URL micropip installs from.
async function stageBakedFile(file, sha256) {
    const url = `/wheels/${encodeURIComponent(file)}`;
    const resp = await fetch(url);
    if (!resp.ok) {
        throw new Error(`baked file fetch failed: ${resp.status} ${resp.statusText} (${url})`);
    }
    const bytes = new Uint8Array(await resp.arrayBuffer());
    if (sha256) {
        const digest = new Uint8Array(await crypto.subtle.digest("SHA-256", bytes));
        const hex = Array.from(digest, (b) => b.toString(16).padStart(2, "0")).join("");
        if (hex !== sha256) {
            throw new Error(`sha256 mismatch for ${file}: manifest ${sha256}, served ${hex}`);
        }
    }
    pyodide.FS.mkdirTree("/wheels");
    const fsPath = `/wheels/${file}`;
    pyodide.FS.writeFile(fsPath, bytes);
    return `emfs:${fsPath}`;
}

// Baked files installed (or being installed) in this worker, by file name: each is fetched and
// installed once per page. Several plugin plans bake the same file (sibling plugins of one
// engine each carry openpyxl and et-xmlfile, and the default engine's ensureOpenpyxl wants them too); without
// this each plan fetched it again -- a real download, since the prefetch hands a URL over once.
// A failed install is forgotten, so the next asker tries again.
const bakedInstalls = new Map();

function installBakedOnce(file, sha256, label = `Installing ${file}`) {
    let p = bakedInstalls.get(file);
    if (!p) {
        p = logDone(label, async () => micropipInstallNoDeps(await stageBakedFile(file, sha256)));
        bakedInstalls.set(file, p);
        p.catch(() => bakedInstalls.delete(file));
    }
    return p;
}

async function micropipInstallNoDeps(emfsUrl) {
    pyodide.globals.set("_pw_wheel_emfs", emfsUrl);
    try {
        await pyodide.runPythonAsync(`
            import micropip
            await micropip.install(_pw_wheel_emfs, deps=False)
        `);
    } finally {
        try { pyodide.globals.delete("_pw_wheel_emfs"); } catch (_) { /* fine */ }
    }
}

// The worker's own stacks a plugin may name in its deps.
async function ensureRuntimeDep(dep) {
    if (dep === "adapy") return ensureAdapyRuntime();
    if (dep === "adacpp") return ensureAdacppWheel();
    if (dep === "ifcopenshell") return ensureIfcStack();
    if (dep === "trimesh") return ensureTrimesh();
    if (dep === "pyquaternion") return ensurePyquaternion();
    if (LAZY_PYODIDE_PACKAGES.has(dep)) return loadPackages([dep]);
    throw new Error(`unknown runtime dependency "${dep}"`);
}

// Pyodide packages a plan leaves for first use (pluginWheels.ts LAZY_PYODIDE_PACKAGES, the same
// packages: pandas and scipy, and what only they need), by the top-level module that needs them.
// Loaded by name, so a baked one still comes from /wheels/ through the boot lock file.
const PYODIDE_PACKAGE_OF_MODULE = {
    pandas: "pandas",
    scipy: "scipy",
    dateutil: "python-dateutil",
    pytz: "pytz",
    six: "six",
};
const LAZY_PYODIDE_PACKAGES = new Set(Object.values(PYODIDE_PACKAGE_OF_MODULE));

// ON-DEMAND RUNTIME STACKS. A plugin's plan installs only its light stacks up front; a heavy one
// (ifcopenshell: pluginWheels.ts LAZY_RUNTIME_DEPS) is installed the first time the plugin's
// code imports it. Jobs -- and the register hook their install runs -- that fail with
// `ModuleNotFoundError` for a module one of these stacks provides get the stack installed and
// run again (withRuntimeDeps), so a procedural model's compile never pays for an IFC stack it
// does not use, and a job that does write IFC still works. By top-level module name:
const RUNTIME_DEP_OF_MODULE = {
    ifcopenshell: "ifcopenshell",
    trimesh: "trimesh",
    pyquaternion: "pyquaternion",
};

/** The runtime stack a failed job lacked: the first "No module named 'x'" in its error (the
 *  whole traceback, chained exceptions included) whose top-level module the worker can
 *  install. Null for anything else -- a module no stack provides is the job's own error. */
function missingRuntimeDep(err) {
    const text = String((err && (err.message || err)) || "");
    const re = /No module named ['"]([A-Za-z_][A-Za-z0-9_]*)/g;
    let m;
    while ((m = re.exec(text)) !== null) {
        const dep = RUNTIME_DEP_OF_MODULE[m[1]] || PYODIDE_PACKAGE_OF_MODULE[m[1]];
        if (dep) return dep;
    }
    return null;
}

/** Run `job`; when it fails for want of a stack the worker can provide (missingRuntimeDep),
 *  install it (`install(dep)`) and run the job again -- at most once per stack, and never for a
 *  job the page has cancelled (`stopped()`). The job must be safe to run twice: every job
 *  wrapped here hands its outputs back to the page only when it returns (a plugin job's writes
 *  are collected in memory, per run), so a failed first run has delivered nothing. */
async function withRuntimeDeps(job, {install, say = log, stopped = () => false}) {
    const installed = new Set();
    for (;;) {
        try {
            return await job();
        } catch (err) {
            const dep = missingRuntimeDep(err);
            if (!dep || installed.has(dep) || stopped()) throw err;
            installed.add(dep);
            say(`Installing ${dep} on demand (the job imports it); the job then runs again`);
            await install(dep);
        }
    }
}

// The on-demand install: the stack (in phases, so the job's watchdog hears its heartbeat), then
// a fresh look at sys.path for the modules it added.
async function installRuntimeDepOnDemand(dep) {
    await ensureRuntimeDep(dep);
    await pyodide.runPythonAsync("import importlib\nimportlib.invalidate_caches()");
}

// What withRuntimeDeps needs for job `reqId`: the job's progress line says what it installs.
function onDemandFor(reqId) {
    return {
        install: installRuntimeDepOnDemand,
        say: (message) => {
            log(message);
            self.postMessage({type: "progress", reqId, message, fraction: 0});
        },
        stopped: () => killRequested(reqId),
    };
}

// Install one plugin from its plan (pluginWheels.ts planPluginInstall), once per
// worker: a job and the background prewarm asking for the same plugin share the
// install. Order: the worker's stacks, Pyodide packages by name (baked ones come
// from /wheels/ through the boot lock file), baked wheels (deps=False, in order),
// unbaked deps through micropip (Pyodide's index, then PyPI), the plugin wheel
// itself (deps=False), then its register hook. The plan's `lazyRuntime` stacks (ifcopenshell)
// are not installed here, by a job or by the prewarm: the job that imports one gets it on
// demand (withRuntimeDeps), so no background install ever holds the link -- or Pyodide's
// package lock -- for an IFC stack while a job that needs none waits.
//
// `background` (the prewarm): between its steps the install waits while a job is in flight
// (jobGate), unless a job asks for this plugin -- which a job's own call says (claim).
function ensurePluginWheel(plan, {background = false} = {}) {
    const pluginId = plan.id;
    if (!background) jobGate.claim(pluginId);
    if (pluginWheelPromises.has(pluginId)) {
        // A job joining the prewarm's install of it: that install's files are the job's now.
        if (!background && jobGate.active() > 0) prefetchFor([], [plan]);
        return pluginWheelPromises.get(pluginId);
    }
    const turn = () => (background ? jobGate.wait(pluginId) : undefined);
    const p = (async () => {
        // Its files download while the steps below install them one by one.
        prefetchFor([], [plan], {background});
        for (const dep of plan.runtime || []) {
            await turn();
            await ensureRuntimeDep(dep);
        }
        const names = plan.pyodidePackages || [];
        if (names.length > 0) {
            await turn();
            log(`Loading Pyodide packages for ${pluginId}: ${names.join(", ")}…`);
            await logDone(`Loading Pyodide packages for ${pluginId}`, () => loadPackages(names));
        }
        for (const pkg of plan.bakedWheels || []) {
            await turn();
            if (!bakedInstalls.has(pkg.file)) log(`Installing baked ${pkg.file} for ${pluginId}…`);
            await installBakedOnce(pkg.file, pkg.sha256);
        }
        await turn();
        const micropipPkgs = plan.micropip || [];
        if (micropipPkgs.length > 0) {
            log(`Installing Python deps for ${pluginId}: ${micropipPkgs.join(", ")}…`);
            pyodide.globals.set("_pw_deps_json", JSON.stringify(micropipPkgs));
            try {
                await logDone(`Installing Python deps for ${pluginId}`, () => pyodide.runPythonAsync(`
                    import json, micropip
                    await micropip.install(json.loads(_pw_deps_json))
                `));
            } finally {
                try { pyodide.globals.delete("_pw_deps_json"); } catch (_) { /* fine */ }
            }
        }
        log(`Fetching plugin wheel ${plan.wheel}…`);
        await installBakedOnce(plan.wheel, plan.wheelSha256);
        if (plan.register) {
            pyodide.globals.set("_pw_register_spec", plan.register);
            try {
                // The plugin's first import (an engine plugin may pull in pandas, scipy, ...).
                await logDone(`Registering ${pluginId}`, () => pyodide.runPythonAsync(`
                    import importlib
                    _spec = _pw_register_spec
                    if ":" in _spec:
                        _mod_name, _fn_name = _spec.split(":", 1)
                        _mod = importlib.import_module(_mod_name)
                        getattr(_mod, _fn_name)()
                    else:
                        importlib.import_module(_spec)
                `), "import");
            } finally {
                try { pyodide.globals.delete("_pw_register_spec"); } catch (_) { /* fine */ }
            }
        }
        return plan;
    })();
    pluginWheelPromises.set(pluginId, p);
    p.catch(() => pluginWheelPromises.delete(pluginId));
    return p;
}

// Install a plugin's plans (the plugins it depends on first, itself last) and
// return its own plan.
async function ensurePluginPlans(pluginId, plans) {
    if (!Array.isArray(plans) || plans.length === 0) {
        throw new Error(`No browser wheel registered in plugin-wheels-manifest.json for "${pluginId}"`);
    }
    let own = null;
    for (const plan of plans) {
        const done = await ensurePluginWheel(plan);
        if (plan.id === pluginId) own = done;
    }
    if (!own) throw new Error(`install plans for "${pluginId}" do not include it`);
    return own;
}

// Background install of the plugins the main thread selected (enabled where the
// user is, Pyodide first in their execution order), one after another, and none
// started while a job is in flight (jobGate): a job that starts meanwhile is not
// starved. A failure is logged and the next plugin still installs; a job for the
// failed one retries the install.
async function prewarmPlugins(plans) {
    for (const plan of plans) {
        try {
            if (jobGate.active() > 0) log(`plugin ${plan.id} prewarm waits for the running job`);
            await jobGate.wait(plan.id);
            await ensurePluginWheel(plan, {background: true});
            log(`plugin ${plan.id} pre-installed`);
        } catch (err) {
            log(`plugin ${plan.id} prewarm failed: ${String((err && err.message) || err)}`);
        }
    }
}

// Synchronous blob GET / file listing helpers for BrowserStorageFacade.
function syncBlobGet(apiBase, scope, key, headers) {
    const url = `${apiBase}/scopes/${encodeURIComponent(scope)}/blobs/${encodeURIComponent(key)}`;
    const xhr = new XMLHttpRequest();
    xhr.open("GET", url, false);
    xhr.responseType = "arraybuffer";
    if (headers) for (const [k, v] of Object.entries(headers)) xhr.setRequestHeader(k, v);
    xhr.send();
    if (xhr.status !== 200) {
        throw new Error(`blob GET ${xhr.status} ${xhr.statusText} for ${key}`);
    }
    return new Uint8Array(xhr.response);
}

// A blob crosses between JS and Python through a MEMFS file, never as a converted typed array:
// that conversion (to_py / to_js) addresses the wasm heap with a signed 32-bit pointer, so once a
// long session's heap passes 2 GiB it throws "RangeError: offset is out of bounds" (or "Unknown
// typed array type") on a blob of any size -- the limit the FEA bake's range reads (viaMemfs) and
// uploads already avoid. stageBlob writes `bytes` at `path` for Python to read; takeBlob reads
// back a file Python wrote. MEMFS keeps a file's contents in a JS array, outside the heap.
function stageBlob(fs, path, bytes) {
    fs.writeFile(String(path), bytes);
    return bytes.length;
}

function takeBlob(fs, path) {
    return fs.readFile(String(path));
}

// A cell's answer (or input) staged at a path of its own: a cell's result is read back after an
// await, when another job's cell may already have run, so a fixed path could hand over its bytes.
let blobSeq = 0;
function blobPath(tag) {
    blobSeq += 1;
    return `/tmp/_blob_${tag}_${blobSeq}`;
}

// The file a cell wrote at `path`, read back (takeBlob) and removed.
function takeStagedBlob(fs, path) {
    try {
        return takeBlob(fs, path);
    } finally {
        try { fs.unlink(String(path)); } catch (_) { /* fine */ }
    }
}

// Prepended to a cell that answers bytes: `_blob_out(data, path)` writes them (a str as UTF-8,
// None as nothing) to the MEMFS path the JS half then reads with takeStagedBlob.
const BLOB_OUT_PY = `
def _blob_out(data, path):
    if data is None:
        data = b""
    elif isinstance(data, str):
        data = data.encode("utf-8")
    with open(path, "wb") as f:
        f.write(data)
    return path
`;

function syncListScopeKeys(apiBase, scope, headers) {
    const url = `${apiBase}/scopes/${encodeURIComponent(scope)}/files?include_derived=1`;
    const xhr = new XMLHttpRequest();
    xhr.open("GET", url, false);
    if (headers) for (const [k, v] of Object.entries(headers)) xhr.setRequestHeader(k, v);
    xhr.send();
    if (xhr.status !== 200) {
        return [];
    }
    try {
        const parsed = JSON.parse(xhr.responseText);
        const files = Array.isArray(parsed.files) ? parsed.files : [];
        const keys = [];
        for (const f of files) {
            if (f && typeof f.key === "string") keys.push(f.key);
            if (f && Array.isArray(f.derived)) {
                for (const d of f.derived) {
                    if (d && typeof d.key === "string") keys.push(d.key);
                }
            }
        }
        return keys;
    } catch (_) {
        return [];
    }
}

function guessContentType(key) {
    const lower = String(key || "").toLowerCase();
    if (lower.endsWith(".json")) return "application/json";
    if (lower.endsWith(".glb")) return "model/gltf-binary";
    if (lower.endsWith(".gltf")) return "model/gltf+json";
    if (lower.endsWith(".txt") || lower.endsWith(".log")) return "text/plain";
    if (lower.endsWith(".csv")) return "text/csv";
    return "application/octet-stream";
}

// Execute a plugin job_entrypoint in Pyodide against BrowserStorageFacade.
// All written outputs are collected in-memory and returned to the main thread
// for local OPFS/memory storage + optional explicit Publish to Scope.
async function runPluginJob(reqId, pluginId, plans, scope, options, authHeaders, apiBase, derivedPrefix, entrypointOverride) {
    await ensureAdapyRuntime();
    const entry = await ensurePluginPlans(pluginId, plans);
    const entrypoint = entrypointOverride || entry.entrypoint;
    if (!entrypoint) {
        throw new Error(`Plugin "${pluginId}" has no job entrypoint in plugin-wheels-manifest.json`);
    }
    const base = (apiBase || "/api").replace(/\/+$/, "");
    const written = new Map();
    // Blobs cross through MEMFS files (stageBlob / takeBlob), not as converted typed arrays.
    const jsGetBytes = (key, path) => {
        const bytes = written.has(key) ? written.get(key).bytes : syncBlobGet(base, scope, key, authHeaders);
        return stageBlob(pyodide.FS, path, bytes);
    };
    const jsListKeys = (prefix) => {
        const remote = syncListScopeKeys(base, scope, authHeaders);
        const all = new Set([...remote, ...written.keys()]);
        const p = String(prefix || "");
        return Array.from(all).filter((k) => !p || k.startsWith(p)).sort();
    };
    const jsPutPath = (key, path, contentEncoding) => {
        const copy = takeBlob(pyodide.FS, path);
        written.set(String(key), {
            key: String(key),
            bytes: copy,
            contentType: guessContentType(key),
            contentEncoding: contentEncoding || null,
        });
    };
    const jsProgress = (message, fraction) => {
        self.postMessage({
            type: "progress",
            reqId,
            message: String(message || ""),
            fraction: typeof fraction === "number" ? fraction : 0,
        });
    };

    pyodide.globals.set("_pj_entrypoint", entrypoint);
    pyodide.globals.set("_pj_scope_str", String(scope || "shared"));
    pyodide.globals.set("_pj_options_json", JSON.stringify(options || {}));
    pyodide.globals.set("_pj_derived_prefix", derivedPrefix || "");
    pyodide.globals.set("_pj_get_bytes", jsGetBytes);
    pyodide.globals.set("_pj_list_keys", jsListKeys);
    pyodide.globals.set("_pj_put_path", jsPutPath);
    pyodide.globals.set("_pj_on_progress", jsProgress);

    try {
        const summaryJson = await pyodide.runPythonAsync(`
import importlib, inspect, json, os, pathlib, threading
from dataclasses import dataclass

# Where a blob crosses to and from JS (stageBlob / takeBlob): a MEMFS file, not a typed array.
_PJ_STAGE = "/tmp/_pj_blob"

@dataclass(frozen=True)
class _BrowserScope:
    kind: str
    id: str | None = None
    def prefix(self) -> str:
        return f"{self.kind}:{self.id}" if self.id else self.kind

def _parse_scope(s: str) -> _BrowserScope:
    if ":" in s:
        kind, sid = s.split(":", 1)
        return _BrowserScope(kind=kind, id=sid or None)
    return _BrowserScope(kind=s or "shared", id=None)

class BrowserStorageFacade:
    """Synchronous StorageFacade matching worker._SyncStorageFacade for Pyodide."""
    def list_keys(self, prefix: str = "") -> list[str]:
        return list(_pj_list_keys(prefix).to_py())

    def get_bytes(self, key: str) -> bytes:
        _pj_get_bytes(key, _PJ_STAGE)
        try:
            return pathlib.Path(_PJ_STAGE).read_bytes()
        finally:
            os.unlink(_PJ_STAGE)

    def fetch_to_path(self, key: str, dest):
        p = pathlib.Path(dest)
        p.parent.mkdir(parents=True, exist_ok=True)
        _pj_get_bytes(key, os.path.abspath(p))
        return dest

    def provider_denial(self, key: str):
        return None

    def put_bytes(self, key: str, data: bytes, content_encoding: str | None = None, pre_compressed: bool = False) -> None:
        pathlib.Path(_PJ_STAGE).write_bytes(bytes(data))
        try:
            _pj_put_path(key, _PJ_STAGE, content_encoding)
        finally:
            os.unlink(_PJ_STAGE)

    def put_path(self, key: str, src, content_encoding: str | None = None, pre_compressed: bool = False) -> dict:
        path = os.path.abspath(src)
        _pj_put_path(key, path, content_encoding)
        return {"key": key, "size": os.path.getsize(path)}

_mod_name, _fn_name = _pj_entrypoint.split(":", 1)
_fn = getattr(importlib.import_module(_mod_name), _fn_name)
_opts = json.loads(_pj_options_json)
_scope = _parse_scope(_pj_scope_str)
_storage = BrowserStorageFacade()

def _on_prog(stage: str, frac: float = 0.0):
    _pj_on_progress(str(stage), float(frac))

_kwargs = {
    "storage": _storage,
    "scope": _scope,
    "on_progress": _on_prog,
    "derived_prefix": _pj_derived_prefix,
}
try:
    _sig = inspect.signature(_fn)
    if "cancel_event" in _sig.parameters or any(
        p.kind is inspect.Parameter.VAR_KEYWORD for p in _sig.parameters.values()
    ):
        _kwargs["cancel_event"] = threading.Event()
except (TypeError, ValueError):
    pass

_res = _fn(_opts, **_kwargs)
json.dumps(_res if isinstance(_res, dict) else {"result": _res})
`);
        const summary = JSON.parse(typeof summaryJson === "string" ? summaryJson : String(summaryJson));
        const localArtefacts = Array.from(written.values());
        return {summary, localArtefacts};
    } finally {
        for (const g of [
            "_pj_entrypoint",
            "_pj_scope_str",
            "_pj_options_json",
            "_pj_derived_prefix",
            "_pj_get_bytes",
            "_pj_list_keys",
            "_pj_put_path",
            "_pj_on_progress",
        ]) {
            try { pyodide.globals.delete(g); } catch (_) { /* fine */ }
        }
    }
}

// Run a procedural engine registered via plugin-wheels-manifest.json.
// plans: the engine's install plans when the manifest lists it, else null (a
// built-in engine). The plugin's register hook announces the engine (slug and
// entrypoint) in this adapy, so the compile dispatches by slug as on a worker.
async function runProceduralEngine(engineId, docJson, plans, lod) {
    await ensureProceduralStack();
    if (Array.isArray(plans) && plans.length > 0) {
        await ensurePluginPlans(engineId, plans);
    }
    return compileProcedural(docJson, engineId, null, lod);
}

// openpyxl for the default engine's workbook (a baked plugin's plan brings its own):
// a baked copy (with et-xmlfile, its one dependency) when the boot config names one,
// else micropip by name, which resolves et-xmlfile too.
let openpyxlPromise = null;
async function ensureOpenpyxl() {
    if (!openpyxlPromise) {
        openpyxlPromise = (async () => {
            try {
                await pyodide.runPythonAsync("import openpyxl");
                return;
            } catch (_) {
                /* not installed yet */
            }
            if (runtimeWheels.openpyxl && runtimeWheels["et-xmlfile"]) await installRuntimeWheel("et-xmlfile");
            await installRuntimeWheel("openpyxl");
        })();
        openpyxlPromise.catch(() => {
            openpyxlPromise = null;
        });
    }
    return openpyxlPromise;
}

// A procedural model's Excel export / import, relocation proposals or IFC/Genie
// export (ada.topo_model.wasm_io.run): the procedural stack, the engine's plugin when
// a baked wheel registers it (plans), openpyxl for a workbook, ifcopenshell for IFC.
// Returns bytes: the file, or the UTF-8 JSON answer of import_xlsx / propose_relocations.
//
// The Python call is one synchronous run (building the model, writing the XML, packing the
// workspace) that holds the event loop, so no heartbeat can speak for it: wasm_io.run reports
// each stage through _pio_progress (a "progress" message for the request), and the page's
// watchdog hears those. Without them a large model's export was silent for the whole run and
// was killed as hung after JOB_INACTIVITY_MS.
async function runProceduralIo(reqId, action, payloadJson, data, engineId, plans) {
    await ensureProceduralStack();
    if (Array.isArray(plans) && plans.length > 0) {
        await ensurePluginPlans(engineId, plans);
    }
    if (action === "export_xlsx" || action === "import_xlsx") await ensureOpenpyxl();
    let format = "";
    try {
        format = String(JSON.parse(payloadJson).format || "").toLowerCase();
    } catch (_) {
        /* the Python side reports a bad payload */
    }
    if (action === "export_model" && format === "ifc") await ensureIfcStack();
    // The workbook in and the file out cross through MEMFS files (stageBlob / takeStagedBlob).
    const inPath = blobPath("pio_in");
    const outPath = blobPath("pio_out");
    stageBlob(pyodide.FS, inPath, data ? new Uint8Array(data) : new Uint8Array(0));
    pyodide.globals.set("_pio_action", action);
    pyodide.globals.set("_pio_payload", payloadJson);
    pyodide.globals.set("_pio_in_path", inPath);
    pyodide.globals.set("_pio_out_path", outPath);
    pyodide.globals.set("_pio_progress", conversionProgress(reqId));
    try {
        await pyodide.runPythonAsync(`${PROGRESS_KW_PY}${BLOB_OUT_PY}
import ada.topo_model.wasm_io as _pio
with open(_pio_in_path, "rb") as _pio_f:
    _pio_bytes = _pio_f.read()
_blob_out(
    _pio.run(_pio_action, _pio_payload, _pio_bytes or None, **_wc_progress_kw(_pio.run, _pio_progress)),
    _pio_out_path,
)
`);
        return takeStagedBlob(pyodide.FS, outPath);
    } finally {
        try { pyodide.FS.unlink(inPath); } catch (_) { /* fine */ }
        try { pyodide.FS.unlink(outPath); } catch (_) { /* fine */ }
        for (const g of ["_pio_action", "_pio_payload", "_pio_in_path", "_pio_out_path", "_pio_progress", "_pio_bytes", "_pio_f"]) {
            try { pyodide.globals.delete(g); } catch (_) { /* fine */ }
        }
    }
}

// The stack a core job runs on (ada.comms.rest.wasm_jobs): adapy with adacpp's kernel and coal
// clash module (pydantic for the connection specs, Pillow for the GLB writer, sqlite3 for the
// readers that import it), ifcopenshell only for a job that reads or writes IFC.
let coreJobStackPromise = null;
async function ensureCoreJobStack() {
    // Its files download ahead of its installs (a job's too, joining an install under way).
    if (!coreJobStackPromise || jobGate.active() > 0) prefetchFor(["core"]);
    if (!coreJobStackPromise) {
        coreJobStackPromise = (async () => {
            await loadPackages(["pydantic", "Pillow", "sqlite3"]);
            await ensureTrimesh();
            await ensurePyquaternion();
            await ensureAdacppWheel();
            await ensureAdapyWheel();
            await pyodide.runPythonAsync(`
import ada.cad
ada.cad.select_backend(prefer="adacpp")
import ada.comms.rest.wasm_jobs
`);
        })();
        coreJobStackPromise.catch(() => {
            coreJobStackPromise = null;
        });
    }
    return coreJobStackPromise;
}

// Run a claimed core job (services/compute/coreJobs.ts): the worker handler's own work
// (ada.comms.rest.wasm_jobs.run) on the claim, reading the scope's blobs with synchronous GETs.
// plans: the plugin wheels serving the job's pool (their register hooks add a checker or a spec).
// Answers the status document and the outputs by name; the main thread stores them via the API.
async function runCoreJob(reqId, claimJson, plans, apiBase, authHeaders) {
    await ensureCoreJobStack();
    // ifcopenshell for a job that reads or writes IFC. A run's annotate / detail / subjects and a
    // node or group check name no source in the claim (they rebuild the members from what the
    // run or the manifests say), so they may read an IFC too.
    let claimKind = "";
    try {
        claimKind = String(JSON.parse(claimJson).kind || "");
    } catch (_) {
        /* the Python side reports a bad claim */
    }
    const readsUnnamedSources = ["clash_contacts", "clash_detail", "clash_detail_group", "clash_check_asset", "clash_check_group"];
    if (claimJson.toLowerCase().includes(".ifc") || readsUnnamedSources.includes(claimKind)) await ensureIfcStack();
    for (const plan of Array.isArray(plans) ? plans : []) await ensurePluginWheel(plan);
    const claim = JSON.parse(claimJson);
    const scope = String(claim.scope || "shared");
    const base = (apiBase || "/api").replace(/\/+$/, "");
    pyodide.globals.set("_cj_claim", claimJson);
    pyodide.globals.set("_cj_out_prefix", blobPath("cj_out"));
    // Through a MEMFS file (stageBlob), not as a converted typed array.
    pyodide.globals.set("_cj_get_bytes", (key, path) => stageBlob(pyodide.FS, path, syncBlobGet(base, scope, key, authHeaders)));
    pyodide.globals.set("_cj_list_keys", (prefix) => {
        const p = String(prefix || "");
        return syncListScopeKeys(base, scope, authHeaders).filter((k) => !p || k.startsWith(p)).sort();
    });
    pyodide.globals.set("_cj_progress", (stage, fraction) =>
        self.postMessage({type: "progress", reqId, message: String(stage || ""), fraction: typeof fraction === "number" ? fraction : 0}),
    );
    try {
        const status = await pyodide.runPythonAsync(`${BLOB_OUT_PY}
import os, pathlib

# Where a blob crosses from JS (stageBlob): a MEMFS file, not a typed array.
_CJ_STAGE = "/tmp/_cj_blob"

class _CoreJobStorage:
    """The synchronous facade a worker hands a handler, over the API's blob GETs."""

    def _stage(self, key, path):
        try:
            _cj_get_bytes(key, path)
        except Exception as exc:
            if "GET 404 " in str(exc):
                raise FileNotFoundError(key) from exc
            raise

    def get_bytes(self, key):
        self._stage(key, _CJ_STAGE)
        try:
            return pathlib.Path(_CJ_STAGE).read_bytes()
        finally:
            os.unlink(_CJ_STAGE)

    def list_keys(self, prefix=""):
        return list(_cj_list_keys(prefix).to_py())

    def get_many(self, keys):
        out = {}
        for key in keys:
            try:
                out[key] = self.get_bytes(key)
            except (FileNotFoundError, KeyError):
                out[key] = None
        return out

    def fetch_to_path(self, key, dest):
        p = pathlib.Path(dest)
        p.parent.mkdir(parents=True, exist_ok=True)
        self._stage(key, os.path.abspath(p))
        return dest

    def provider_denial(self, key):
        return None

import json as _cj_json
import ada.comms.rest.wasm_jobs as _wj
_cj_status, _cj_outputs = _wj.run_json(_cj_claim, _CoreJobStorage(), lambda s, f=0.0: _cj_progress(str(s), float(f)))
# Each output crosses back through a MEMFS file of its own (takeStagedBlob), by name.
_cj_written = _cj_json.dumps(
    [[str(_n), _blob_out(_v, f"{_cj_out_prefix}_{_i}")] for _i, (_n, _v) in enumerate((_cj_outputs or {}).items())]
)
_cj_status
`);
        const written = JSON.parse(String(pyodide.globals.get("_cj_written")));
        const outputs = written.map(([name, path]) => ({name: String(name), bytes: takeStagedBlob(pyodide.FS, path)}));
        return {status: String(status), outputs};
    } finally {
        for (const g of [
            "_cj_claim", "_cj_get_bytes", "_cj_list_keys", "_cj_progress", "_cj_status", "_cj_outputs",
            "_cj_out_prefix", "_cj_written",
        ]) {
            try { pyodide.globals.delete(g); } catch (_) { /* fine */ }
        }
    }
}

// Every cell dispatches through `import ada.cadit.wasm_convert`, so the adapy
// wheel is a precondition of all of them, not just the CAD formats. ada's
// __init__ is eager, hence trimesh + pyquaternion first (numpy comes from
// bootstrap). Kept outside the per-format stacks on purpose: formats that need
// no CAD kernel install only their own packages, and previously reached the
// dispatch import with no `ada` on sys.path.
async function ensureAdapyRuntime() {
    await ensureTrimesh();
    await ensurePyquaternion();
    await ensureAdapyWheel();
}

// Lazy STEP stack — adacpp kernel + adapy.cad, both from wheels.
async function ensureStepStack() {
    // Its files download ahead of its installs (a job's too, joining an install under way).
    if (!stepStackPromise || jobGate.active() > 0) prefetchFor(["step"]);
    if (!stepStackPromise) {
        stepStackPromise = (async () => {
            // The adapy wheel now ships the real ada/__init__.py, so importing
            // even ada.cad runs the full init, which eagerly imports trimesh +
            // pyquaternion (numpy is already loaded at bootstrap). Provide them
            // before the import or it raises ModuleNotFoundError.
            await ensureTrimesh();
            await ensurePyquaternion();
            await ensureAdacppWheel();
            await ensureAdapyWheel();
            await verifyImports("Verifying adapy.cad backend", `
                import ada.cad
                backend = ada.cad.select_backend(prefer="adacpp")
                print(f"step stack ready: backend={backend.name}")
            `);
        })();
    }
    return stepStackPromise;
}

// Lazy SAT stack — adapy's pure-python ACIS parser (ada.from_acis) builds
// ada.geom and tessellates through the adacpp backend; to_gltf needs
// trimesh (+ Pillow for material export) and the SAT parser needs pydantic.
async function ensureSatStack() {
    // Its files download ahead of its installs (a job's too, joining an install under way).
    if (!satStackPromise || jobGate.active() > 0) prefetchFor(["sat"]);
    if (!satStackPromise) {
        satStackPromise = (async () => {
            log("Installing SAT stack (pydantic + Pillow)…");
            await loadPackages(["pydantic", "Pillow"]);
            await ensureTrimesh();
            await ensurePyquaternion();
            await ensureAdacppWheel();
            await ensureAdapyWheel();
            await verifyImports("Verifying SAT stack", `
                import ada.cad
                ada.cad.select_backend(prefer="adacpp")
                import ada  # ada.from_acis resolved lazily by the pyodide init
                print("sat stack ready")
            `);
        })();
    }
    return satStackPromise;
}

// Lazy FEM stack — streaming FEA result bake (h5py for .rmed/.med; trimesh
// for the mesh GLB; Pillow for material export). adacpp is installed so the
// beam→solid sidecar can build; without it the bake still ships the main
// mesh + fields (beam-solids are skipped).
async function ensureFemStack() {
    // Its files download ahead of its installs (a job's too, joining an install under way).
    if (!femStackPromise || jobGate.active() > 0) prefetchFor(["fem"]);
    if (!femStackPromise) {
        femStackPromise = (async () => {
            // pydantic: ada's FEM-deck import path (ada.from_fem → concept
            // build) pulls it, same as the SAT stack — without it FEM-deck
            // cells fail with ModuleNotFoundError: pydantic.
            // sqlite3: reading ANY deck imports ada's FEA results package, whose
            // readers and stores import sqlite3 at module load; Pyodide unvendors
            // it from the standard library, so without it every FEM cell failed
            // with ModuleNotFoundError: sqlite3.
            log("Installing FEM stack (h5py + pydantic + Pillow + sqlite3)…");
            await loadPackages(["h5py", "pydantic", "Pillow", "sqlite3"]);
            await ensureTrimesh();
            await ensurePyquaternion();
            await ensureAdacppWheel();
            await ensureAdapyWheel();
            await verifyImports("Verifying FEM stack", `
                import ada.cad
                ada.cad.select_backend(prefer="adacpp")
                from ada.fem.results.artefacts import bake_fea_artefacts_from_source
                print("fem stack ready")
            `);
        })();
    }
    return femStackPromise;
}

// Lazy procedural stack — the built-in adapy procedural engine compiled fully
// in-browser (ada.topo_model.wasm_compile.compile_doc). Same set as the SAT
// stack (pydantic for the topology entities; trimesh for the GLB export;
// adacpp for the OCC-free libtess2 tessellation the compile streams through).
async function ensureProceduralStack() {
    // Its files download ahead of its installs (a job's too, joining an install under way).
    if (!proceduralStackPromise || jobGate.active() > 0) prefetchFor(["procedural"]);
    if (!proceduralStackPromise) {
        proceduralStackPromise = (async () => {
            log("Installing procedural stack (pydantic + trimesh + adacpp)…");
            await loadPackages(["pydantic", "Pillow"]);
            await ensureTrimesh();
            await ensurePyquaternion();
            await ensureAdacppWheel();
            await ensureAdapyWheel();
            await verifyImports("Verifying procedural stack", `
                import ada.cad
                ada.cad.select_backend(prefer="adacpp")
                import ada.topo_model.wasm_compile  # entrypoint resolved
                print("procedural stack ready")
            `);
        })();
    }
    return proceduralStackPromise;
}

// Compile a procedural doc (JSON string) to GLB bytes entirely in the browser.
// engine (optional slug) selects a non-default engine the browser's adapy knows. wheel
// (optional {entrypoint, deps, url}) is an EXTERNAL engine: micropip-install its
// deps + wheel, then dispatch to its module:callable entrypoint — the same
// ada.topo_model.engines resolution the server uses.
async function compileProcedural(docJson, engine, wheel, lod) {
    await ensureProceduralStack();
    let effectiveEngine = engine || null;
    if (wheel && wheel.url && wheel.entrypoint) {
        log("Installing external engine wheel…");
        pyodide.globals.set("_pc_wheel_url", wheel.url);
        pyodide.globals.set("_pc_wheel_deps_json", JSON.stringify(wheel.deps || []));
        try {
            await logDone("Installing external engine wheel", () => pyodide.runPythonAsync(`
import json, micropip
_deps = json.loads(_pc_wheel_deps_json)
if _deps:
    await micropip.install(_deps)
await micropip.install(_pc_wheel_url)
`));
        } finally {
            try { pyodide.globals.delete("_pc_wheel_url"); } catch (_) { /* fine */ }
            try { pyodide.globals.delete("_pc_wheel_deps_json"); } catch (_) { /* fine */ }
        }
        // Dispatch via the wheel's module:callable entrypoint (engines resolves ":").
        effectiveEngine = wheel.entrypoint;
    }
    pyodide.globals.set("_pc_doc", docJson);
    pyodide.globals.set("_pc_engine", pyOpt(effectiveEngine));
    pyodide.globals.set("_pc_lod", lod === "detail" ? "detail" : "sim");
    // The GLB crosses back through a MEMFS file (takeStagedBlob), not as a converted typed array.
    const outPath = blobPath("pc_out");
    pyodide.globals.set("_pc_out_path", outPath);
    try {
        await pyodide.runPythonAsync(`${BLOB_OUT_PY}
import ada.topo_model.wasm_compile as _pc
_blob_out(_pc.compile_doc(_pc_doc, engine=_pc_engine, lod=_pc_lod), _pc_out_path)
`);
        return takeStagedBlob(pyodide.FS, outPath);
    } finally {
        try { pyodide.FS.unlink(outPath); } catch (_) { /* fine */ }
        for (const g of ["_pc_doc", "_pc_engine", "_pc_lod", "_pc_out_path"]) {
            try { pyodide.globals.delete(g); } catch (_) { /* fine */ }
        }
    }
}

// ── stack selection (host-specific) + dispatch into adapy ─────────────────
// All conversion LOGIC lives in adapy (ada.cadit.wasm_convert), shipped in the
// pyodide wheel and shared verbatim with the node sweep driver — no duplicated
// Python here. The worker only installs the right packages/wheels for a cell,
// then calls wasm_convert.run.

async function ensureStacks(format, target) {
    // Invariant: adapy first, for every format. See ensureAdapyRuntime.
    await ensureAdapyRuntime();
    const tgt = (target || "glb").toLowerCase();
    if (format === "fea") return ensureFemStack();
    if (format === "fea_glb") return ensureFemStack(); // SIF/SIN result → single GLB
    if (format === "mesh") return ensureMeshStack();
    // ifc → glb goes through adapy (from_ifc + to_gltf, tessellated by adacpp) so the
    // GLB carries the scene hierarchy; it falls through to the SAT + IFC stacks below.
    if (format === "step" && tgt === "glb") return ensureStepStack(); // adacpp fast path
    if (format === "fem") {
        await ensureFemStack();
    } else {
        await ensureSatStack();
    }
    if (format === "ifc" || tgt === "ifc") await ensureIfcStack();
}

// A value for a Python global that may be absent. Pyodide turns a JS `null` into
// `pyodide.ffi.jsnull` -- not None -- and only `undefined` into None, so an absent value is
// handed over as `undefined` (`_wc_src_key=None`, never the string 'jsnull').
function pyOpt(v) {
    return v === null || v === undefined || v === "" ? undefined : v;
}

// A conversion's progress, as the page gets it: adapy's wasm_convert calls this with
// (stage, fraction) as it reads, tessellates and writes (already throttled and monotonic on
// the Python side, see ada.cadit.wasm_progress), and each call is posted as a "progress"
// message for the request -- the message a core job's progress travels as.
function conversionProgress(reqId) {
    return (stage, fraction) =>
        self.postMessage({
            type: "progress",
            reqId,
            message: String(stage || ""),
            fraction: typeof fraction === "number" ? fraction : 0,
        });
}

// Prepended to each conversion cell: the on_progress keyword for a wasm_convert entry that
// takes one. An adapy wheel from before progress reporting does not, and still converts
// (without the progress) instead of failing on an unknown keyword.
const PROGRESS_KW_PY = `
def _wc_progress_kw(fn, post):
    import inspect
    try:
        takes = "on_progress" in inspect.signature(fn).parameters
    except (TypeError, ValueError):
        takes = False
    return {"on_progress": lambda s, f: post(str(s), float(f))} if takes else {}
`;

// Run one conversion: install the stack, hand the bytes to adapy, return the
// output bytes (Uint8Array) for the caller to post back / upload.
// srcKey: the source's storage key, which an FEA bake records as its manifest's `src` (the
// staged file is /tmp/input.<ext>, whose stem would otherwise stand in for it).
async function runConversion(reqId, format, bytes, ext, target, srcKey) {
    await ensureStacks(format, target);
    const e = (ext || "bin").toLowerCase();
    const u8 = new Uint8Array(bytes);
    const inPath = `/tmp/input.${e}`;
    pyodide.FS.writeFile(inPath, u8);
    pyodide.globals.set("_wc_fmt", format);
    pyodide.globals.set("_wc_ext", e);
    pyodide.globals.set("_wc_target", (target || "glb").toLowerCase());
    pyodide.globals.set("_wc_src", inPath);
    pyodide.globals.set("_wc_src_key", pyOpt(srcKey));
    pyodide.globals.set("_wc_progress", conversionProgress(reqId));
    // The output crosses back through a MEMFS file (takeStagedBlob), not as a converted typed array.
    const outPath = blobPath("wc_out");
    pyodide.globals.set("_wc_out_path", outPath);
    try {
        await pyodide.runPythonAsync(`${PROGRESS_KW_PY}${BLOB_OUT_PY}
import ada.cadit.wasm_convert as _wc
_blob_out(
    _wc.run(_wc_fmt, _wc_ext, _wc_target, _wc_src, src_key=_wc_src_key, **_wc_progress_kw(_wc.run, _wc_progress)),
    _wc_out_path,
)
`);
        return takeStagedBlob(pyodide.FS, outPath);
    } finally {
        try { pyodide.FS.unlink(outPath); } catch (_) { /* fine */ }
        for (const g of ["_wc_fmt", "_wc_ext", "_wc_target", "_wc_src", "_wc_src_key", "_wc_progress", "_wc_out_path"]) {
            try { pyodide.globals.delete(g); } catch (_) { /* fine */ }
        }
    }
}

// What the conversion that just ran has to tell the user of its result (wasm_convert.last_warnings;
// an adapy wheel from before it says nothing).
function conversionWarnings() {
    return JSON.parse(
        pyodide.runPython(
            "import json, ada.cadit.wasm_convert as _wc\njson.dumps(getattr(_wc, 'last_warnings', list)())",
        ),
    );
}

// ── streaming source (range fetch) ────────────────────────────────────────
// For sources too large to stage in wasm memory (multi-GB SIN: the whole file
// would have to fit under the 4 GiB wasm32 ceiling, and >2 GiB can't even be
// one ArrayBuffer), the worker reads the source in ranges on demand instead of
// receiving its bytes. PagedByteSource.fetch is *synchronous* (called deep in
// the decoder), so the range read must be a SYNCHRONOUS XHR — allowed in a Web
// Worker — not async fetch(). This is the browser analogue of the node test's
// fs.readSync fetcher; in production `url` is a presigned / Range-capable URL.

// A URL for a message: without its query, which for a presigned URL is its signature.
function urlForLog(url) {
    const s = String(url);
    const q = s.indexOf("?");
    return q < 0 ? s : `${s.slice(0, q)}?…`;
}

// ── the source's download URL, renewed before (or when) it expires ─────────
// A presigned URL lives for a set time (15 min by default; the bake asks for longer), and a
// multi-GB source read over a slow link can outlast it. The store answers a request on an
// expired URL with an error that carries no CORS headers, so the browser does not even show
// it: a fetch() fails with "Failed to fetch", a synchronous XHR with a NetworkError -- never
// a readable 403. So a URL the host can renew is renewed shortly before it expires, and any
// failed or refused request on it (a network error, 400/401/403) renews it and is tried once
// more, before the read is called failed.
//
// `renew` comes from the host: `renewAsync()` asks the page for a fresh URL (the page holds a
// current login), `renewSync()` asks the API directly with the credentials the job was given
// (for the synchronous reads, which cannot wait for the page). Each answers {url,
// expiresInSeconds} or throws.

/** Renew this long before the URL's stated expiry. */
const SOURCE_URL_RENEW_MARGIN_MS = 120_000;
/** At most this many renewals per read of a source (a URL refused for another reason than
 *  its age is not renewed forever). */
const SOURCE_URL_MAX_RENEWALS = 24;
/** Statuses a presigned URL is refused with when it has expired (or its signature no longer
 *  holds): renewed and tried again. */
const SOURCE_URL_REFUSED = new Set([0, 400, 401, 403]);

function renewableSourceUrl(url, {expiresInSeconds, renewAsync, renewSync, now = () => Date.now(), say = log} = {}) {
    const src = {
        url: String(url),
        expiresAt: expiresInSeconds > 0 ? now() + expiresInSeconds * 1000 : null,
        renewals: 0,
        _pending: null,
        canRenew() {
            return !!(renewAsync || renewSync) && src.renewals < SOURCE_URL_MAX_RENEWALS;
        },
        due() {
            return src.expiresAt != null && now() > src.expiresAt - SOURCE_URL_RENEW_MARGIN_MS;
        },
        _take(fresh, why) {
            if (!fresh || !fresh.url) throw new Error("no URL in the renewal");
            src.url = String(fresh.url);
            src.expiresAt = fresh.expiresInSeconds > 0 ? now() + fresh.expiresInSeconds * 1000 : null;
            src.renewals++;
            say(`[fea] the source's download URL ${why}: renewed it (${src.renewals}) and reading on`);
        },
        /** Renew `stale` (the URL a failed read used) now, synchronously. True: read again. */
        renewSyncNow(stale, why) {
            if (src.url !== stale) return true; // another read renewed it meanwhile
            if (!src.canRenew() || !renewSync) return false;
            try {
                src._take(renewSync(), why);
                return true;
            } catch (err) {
                say(`[fea] the source's download URL ${why} and could not be renewed: ${String((err && err.message) || err)}`);
                return false;
            }
        },
        /** Renew `stale` now; concurrent callers share one renewal. True: read again. */
        async renewNow(stale, why) {
            if (src.url !== stale) return true;
            if (!src.canRenew()) return false;
            if (!src._pending) {
                src._pending = (async () => {
                    try {
                        src._take(renewAsync ? await renewAsync() : renewSync(), why);
                        return true;
                    } catch (err) {
                        say(`[fea] the source's download URL ${why} and could not be renewed: ${String((err && err.message) || err)}`);
                        return false;
                    } finally {
                        src._pending = null;
                    }
                })();
            }
            return src._pending;
        },
        /** The URL to read from now (renewed first when it is about to expire). */
        getSync() {
            if (src.due()) src.renewSyncNow(src.url, "is about to expire");
            return src.url;
        },
        async get() {
            if (src.due()) await src.renewNow(src.url, "is about to expire");
            return src.url;
        },
    };
    return src;
}

const REFUSED_WHY =
    "expired or was refused (an expired presigned URL is answered without CORS headers, so the browser reports a network or CORS error)";

function syncRangeFetch(source, headers) {
    const src = typeof source === "string" ? null : source;
    return (offset, length) => {
        for (let attempt = 0; ; attempt++) {
            const url = src ? src.getSync() : source;
            const xhr = new XMLHttpRequest();
            xhr.open("GET", url, false); // sync: PagedByteSource.fetch is synchronous
            xhr.responseType = "arraybuffer";
            xhr.setRequestHeader("Range", `bytes=${offset}-${offset + length - 1}`);
            if (headers) for (const [k, v] of Object.entries(headers)) xhr.setRequestHeader(k, v);
            let failure = null;
            try {
                xhr.send();
            } catch (err) {
                failure = err;
            }
            const status = failure ? 0 : xhr.status;
            if (status === 206 || status === 200) return new Uint8Array(xhr.response);
            if (attempt === 0 && src && SOURCE_URL_REFUSED.has(status) && src.renewSyncNow(url, REFUSED_WHY)) continue;
            const err = new Error(
                failure
                    ? `range fetch failed for ${urlForLog(url)}: ${String((failure && failure.message) || failure)}`
                    : `range fetch ${status} ${xhr.statusText} for ${urlForLog(url)}`,
            );
            err.sourceRefused = SOURCE_URL_REFUSED.has(status);
            throw err;
        }
    };
}

// The async counterpart: a range fetch the page awaits, for reads made before Python runs
// (the source's parallel download into its OPFS copy, SourceCache.fill).
function asyncRangeFetch(source, headers) {
    const src = typeof source === "string" ? null : source;
    return async (offset, length) => {
        for (let attempt = 0; ; attempt++) {
            const url = src ? await src.get() : source;
            const h = {Range: `bytes=${offset}-${offset + length - 1}`, ...(headers || {})};
            let r = null;
            let failure = null;
            try {
                r = await fetch(url, {headers: h});
            } catch (err) {
                failure = err; // "Failed to fetch": the network, or an expired URL (no CORS headers)
            }
            const status = r ? r.status : 0;
            // A server that ignores Range answers 200 with the whole object: not what was asked.
            if (r && (status === 206 || (status === 200 && offset === 0))) {
                const bytes = new Uint8Array(await r.arrayBuffer());
                return bytes.length > length ? bytes.subarray(0, length) : bytes;
            }
            if (attempt === 0 && src && SOURCE_URL_REFUSED.has(status) && (await src.renewNow(url, REFUSED_WHY))) continue;
            const err = new Error(
                failure
                    ? `range fetch failed for ${urlForLog(url)}: ${String((failure && failure.message) || failure)}`
                    : `range fetch ${status} ${r.statusText} for ${urlForLog(url)}`,
            );
            err.sourceRefused = SOURCE_URL_REFUSED.has(status);
            throw err;
        }
    };
}

// ── OPFS copy of a streamed source ─────────────────────────────────────────
// A large SIN is read in passes: the base bake's (every page, once), then one per case baked
// after it. Over the network each pass is the file again; with a copy in the Origin Private
// File System, only the first is. The copy is paged (1 MiB, PagedByteSource's page) and
// sparse: ``data`` holds the bytes at their offsets, ``pages`` one byte per page (1 = held).
// Every read is served from it where all its pages are held, else fetched and written in.
//
// Synchronous, as the reads are (PagedByteSource.fetch is called deep in the decoder): OPFS
// sync access handles, which a dedicated worker has. Opening is async (before Python runs).
//
// Identity: a copy is of one source, keyed by the source's storage key; it is checked at
// open against the source's size and its first and last page fetched afresh (the same
// head/tail identity the record index uses) and dropped when they differ -- a deck solved
// again under the same name -- and against the object's version (its ETag) when the host
// knows it. Quota: the copy is made only where the origin's free quota holds the rest of the
// file; other sources' copies are evicted, least recently used first, to make room. Anything
// failing (no OPFS, no sync handles, the quota, a write) leaves the read a plain network read.
//
// Resumable: ``meta.json`` is written as the copy is started, and the page map with every
// chunk the fill writes, so a download cut short -- a reload, a closed tab, a worker that was
// killed -- resumes where it stopped on the next open instead of starting over.

const SOURCE_CACHE_DIR = "adapy-source-cache-v1";
const SOURCE_CACHE_PAGE = 1 << 20;
// The source's download into its copy (SourceCache.fill): ranges of this many bytes, this many
// at once. 16 MiB x 4 took a 2.7 GB deck from a local store at ~570 MB/s, against ~120 MB/s
// (and 45 MB/s in a browser, writing its copy) for the 1 MiB pages read one at a time.
const SOURCE_FILL_CHUNK = 16 << 20;
const SOURCE_FILL_PARALLEL = 4;

function sourceCacheName(key) {
    return String(key).replace(/[^A-Za-z0-9._-]/g, (c) => `_${c.charCodeAt(0).toString(16)}_`).slice(0, 200);
}

async function readCacheMeta(dir) {
    try {
        const f = await (await dir.getFileHandle("meta.json")).getFile();
        return JSON.parse(await f.text());
    } catch (_) {
        return null;
    }
}

async function writeCacheMeta(dir, meta) {
    try {
        const h = await dir.getFileHandle("meta.json", {create: true});
        const w = await h.createWritable();
        await w.write(JSON.stringify(meta));
        await w.close();
    } catch (_) {
        /* the copy works without fresh metadata; it is only LRU bookkeeping */
    }
}

// Make ``need`` bytes of room: evict other sources' copies, least recently used first.
async function makeCacheRoom(storage, root, keepName, need) {
    const est = await storage.estimate();
    let free = (est.quota ?? 0) - (est.usage ?? 0);
    if (free >= need) return true;
    const others = [];
    for await (const [name, handle] of root.entries()) {
        if (name === keepName || handle.kind !== "directory") continue;
        const meta = await readCacheMeta(handle);
        others.push({name, lastAccess: meta?.lastAccess ?? 0, bytes: meta?.cachedBytes ?? 0});
    }
    others.sort((a, b) => a.lastAccess - b.lastAccess);
    for (const o of others) {
        if (free >= need) break;
        await root.removeEntry(o.name, {recursive: true});
        free += o.bytes;
    }
    return free >= need;
}

/**
 * The OPFS copy of source ``key`` (``size`` bytes), read through ``fetchRange(offset, length)``
 * where it does not hold a range. ``storage``: ``navigator.storage``. Null when there is no
 * usable OPFS (or no room). Returns ``{read, fill, stats, close}``: ``read`` is a drop-in range
 * fetcher; ``stats`` counts the bytes read from the network and from the copy. ``etag``: the
 * object's version as the store reports it. A copy made of another version is dropped, and so is
 * one where either version is not known: a file changed only in its middle looks the same here.
 */
async function openSourceCache(storage, key, size, fetchRange, {etag = null} = {}) {
    if (!storage || typeof storage.getDirectory !== "function" || !key || !(size > 0)) return null;
    try {
        const root = await (await storage.getDirectory()).getDirectoryHandle(SOURCE_CACHE_DIR, {create: true});
        const name = sourceCacheName(key);
        let dir = await root.getDirectoryHandle(name, {create: true});
        const nPages = Math.ceil(size / SOURCE_CACHE_PAGE);
        const lastStart = (nPages - 1) * SOURCE_CACHE_PAGE;
        const head = fetchRange(0, Math.min(SOURCE_CACHE_PAGE, size));
        const tail = fetchRange(lastStart, size - lastStart);
        let meta = await readCacheMeta(dir);
        const open = async () => {
            const data = await (await dir.getFileHandle("data", {create: true})).createSyncAccessHandle();
            const pagesH = await (await dir.getFileHandle("pages", {create: true})).createSyncAccessHandle();
            return {data, pagesH};
        };
        let handles = await open();
        const map = new Uint8Array(nPages);
        const same = (cachedPage, bytes, start) => {
            if (!cachedPage) return true;
            const got = new Uint8Array(bytes.length);
            handles.data.read(got, {at: start});
            for (let i = 0; i < got.length; i++) if (got[i] !== bytes[i]) return false;
            return true;
        };
        let valid = meta && meta.size === size && meta.page === SOURCE_CACHE_PAGE && Boolean(etag) && meta.etag === etag;
        if (valid) {
            handles.pagesH.read(map, {at: 0});
            valid = same(map[0], head, 0) && same(map[nPages - 1], tail, lastStart);
        }
        if (!valid) {
            // Another source (or another version of this one) under this key: start over.
            handles.data.close();
            handles.pagesH.close();
            await root.removeEntry(name, {recursive: true});
            dir = await root.getDirectoryHandle(name, {create: true});
            map.fill(0);
            meta = {key: String(key), size, page: SOURCE_CACHE_PAGE, etag: etag || null, cachedBytes: 0};
            if (!(await makeCacheRoom(storage, root, name, size))) {
                await root.removeEntry(name, {recursive: true});
                return null;
            }
            handles = await open();
            handles.pagesH.truncate(nPages);
            // Written now, not only at close: a copy whose download is cut short (a reload, a
            // killed worker: close never runs) is found again, and resumed, on the next open.
            await writeCacheMeta(dir, {...meta, lastAccess: Date.now()});
        } else {
            const held = map.reduce((a, v) => a + v, 0) * SOURCE_CACHE_PAGE;
            if (!(await makeCacheRoom(storage, root, name, Math.max(0, size - held)))) {
                // No room for the rest: read what is held, write nothing more.
                meta.readOnly = true;
            }
        }
        const stats = {networkBytes: head.length + tail.length, cacheBytes: 0, filledBytes: 0, writable: !meta.readOnly};
        const put = (offset, bytes) => {
            if (!stats.writable) return;
            try {
                handles.data.write(bytes, {at: offset});
                const p0 = Math.floor(offset / SOURCE_CACHE_PAGE);
                const p1 = Math.floor((offset + bytes.length - 1) / SOURCE_CACHE_PAGE);
                let changed = false;
                for (let p = p0; p <= p1; p++) {
                    const start = p * SOURCE_CACHE_PAGE;
                    const end = Math.min(size, start + SOURCE_CACHE_PAGE);
                    if (!map[p] && start >= offset && end <= offset + bytes.length) {
                        map[p] = 1;
                        changed = true;
                    }
                }
                if (changed) handles.pagesH.write(map.subarray(p0, p1 + 1), {at: p0});
            } catch (_) {
                stats.writable = false; // the quota, most likely: go on reading from the network
            }
        };
        put(0, head);
        put(lastStart, tail);
        const read = (offset, length) => {
            const p0 = Math.floor(offset / SOURCE_CACHE_PAGE);
            const p1 = Math.floor((offset + length - 1) / SOURCE_CACHE_PAGE);
            let held = true;
            for (let p = p0; p <= p1 && held; p++) held = map[p] === 1;
            if (held) {
                const buf = new Uint8Array(length);
                const n = handles.data.read(buf, {at: offset});
                if (n === length) {
                    stats.cacheBytes += length;
                    return buf;
                }
            }
            const bytes = fetchRange(offset, length);
            stats.networkBytes += bytes.length;
            put(offset, bytes);
            return bytes;
        };
        // Download every page the copy does not hold -- or, with ``ranges``, every page of those
        // ``[start, end)`` byte ranges it does not hold -- in large ranges a few at a time, before
        // the bake reads any. Opening a SIN without its record index (the walk over the records)
        // reads ~93% of the file, in an order no read-ahead can follow, one synchronous page at a
        // time; opened from the index, a base bake reads the model tables and one case, and the
        // index says where (sin_index.prefetch_ranges): those are the ``ranges``. Fetched in
        // parallel it is a fraction of the time, and every read after it is local. A failed fill
        // is not a failed bake: what it did not fetch is read as before. Answers ``{ok, error}``.
        const fill = async (
            fetchAsync,
            onProgress,
            {chunk = SOURCE_FILL_CHUNK, parallel = SOURCE_FILL_PARALLEL, ranges = null} = {},
        ) => {
            if (!stats.writable) return {ok: false, error: "the copy is read-only"};
            const step = Math.max(1, Math.floor(chunk / SOURCE_CACHE_PAGE)) * SOURCE_CACHE_PAGE;
            const spans = ranges ? ranges.map(([a, b]) => [Math.max(0, a), Math.min(size, b)]) : [[0, size]];
            const todo = [];
            for (const [a, b] of spans) {
                // Page-aligned chunks of the span; a chunk the copy holds whole is skipped.
                for (let start = Math.floor(a / SOURCE_CACHE_PAGE) * SOURCE_CACHE_PAGE; start < b; start += step) {
                    const end = Math.min(size, start + step, Math.ceil(b / SOURCE_CACHE_PAGE) * SOURCE_CACHE_PAGE);
                    const p0 = start / SOURCE_CACHE_PAGE;
                    const p1 = Math.floor((end - 1) / SOURCE_CACHE_PAGE);
                    let held = true;
                    for (let p = p0; p <= p1 && held; p++) held = map[p] === 1;
                    if (!held) todo.push([start, end]);
                }
            }
            const total = todo.reduce((a, [s, e]) => a + e - s, 0);
            stats.plannedBytes = total;
            let next = 0;
            let done = 0;
            const lane = async () => {
                while (next < todo.length && stats.writable) {
                    const [start, end] = todo[next++];
                    const bytes = await fetchAsync(start, end - start);
                    if (bytes.length !== end - start) throw new Error(`source fill: ${bytes.length} of ${end - start} bytes at ${start}`);
                    put(start, bytes);
                    // The page map is what a resumed download goes by: on disk with each chunk.
                    try {
                        handles.pagesH.flush();
                    } catch (_) {
                        /* flushed at close */
                    }
                    stats.networkBytes += bytes.length;
                    stats.filledBytes += bytes.length;
                    done += bytes.length;
                    onProgress?.(done, total);
                }
            };
            const t0 = Date.now();
            try {
                await Promise.all(Array.from({length: Math.min(parallel, todo.length)}, lane));
                stats.fillMs = Date.now() - t0;
                return {ok: true};
            } catch (err) {
                stats.fillMs = Date.now() - t0;
                const why = String((err && err.message) || err);
                if (err && err.sourceRefused) {
                    console.warn(
                        `[fea] source download into OPFS stopped: the source's download URL expired or was refused, and renewing it did not help (${why}); the bake reads the rest as it goes`,
                    );
                } else {
                    console.warn(`[fea] source download into OPFS stopped (${why}); the bake reads the rest as it goes`);
                }
                return {ok: false, error: why};
            }
        };
        const close = async () => {
            try {
                handles.data.flush();
                handles.pagesH.flush();
            } catch (_) {
                /* fine */
            }
            handles.data.close();
            handles.pagesH.close();
            const cachedBytes = map.reduce((a, v) => a + v, 0) * SOURCE_CACHE_PAGE;
            await writeCacheMeta(dir, {...meta, readOnly: undefined, cachedBytes, lastAccess: Date.now()});
        };
        return {read, fill, stats, close};
    } catch (err) {
        return null;
    }
}

// The SIN record index (fea.sin_index.bin) built by adacpp's `adacpp_sin` module, from the
// source's local copy, before Python opens the source. Python then opens the SIN from the index
// and ships it, so it skips the walk over the file that would otherwise build it in Pyodide.
// The module writes the bytes adapy's sin_index.build_index writes. Loaded like the other
// /wasm/adacpp_* modules (an ES module whose default export is the factory), once per worker.
const SIN_INDEX_WASM_URL = "/wasm/adacpp_sin.js";
let sinIndexModulePromise = null;

function loadSinIndexModule() {
    if (!sinIndexModulePromise) {
        // Made absolute against the origin: a worker started from a blob: URL cannot resolve a
        // root-relative specifier (utils/wasm/emscriptenLoader.ts resolveModuleUrl).
        const origin = self.location && self.location.origin;
        const url = origin && origin !== "null" ? `${origin}${SIN_INDEX_WASM_URL}` : SIN_INDEX_WASM_URL;
        sinIndexModulePromise = import(/* @vite-ignore */ url).then((mod) => (mod.default ?? mod)());
        // A failed load is not kept: the next bake tries again.
        sinIndexModulePromise.catch(() => {
            sinIndexModulePromise = null;
        });
    }
    return sinIndexModulePromise;
}

// The index bytes of a ``size``-byte SIN read through ``read(offset, length)`` (synchronous),
// or null when the module is missing, has no buildSinIndex, throws or refuses the file. A null
// is not an error: the bake then builds the index in Pyodide as before. Either way one line says
// which (the worker's console, and the job log): "[fea] SIN record index: built natively ..." or
// "[fea] SIN record index: not built natively (why); Pyodide builds it".
async function buildNativeSinIndex(size, read, loadModule = loadSinIndexModule) {
    const say = (m) => {
        console.info(m);
        log(m);
    };
    const fallback = (why) => {
        say(`[fea] SIN record index: not built natively (${why}); Pyodide builds it`);
        return null;
    };
    let mod;
    try {
        mod = await loadModule();
    } catch (err) {
        return fallback(`adacpp_sin did not load: ${err}`);
    }
    if (!mod || typeof mod.buildSinIndex !== "function") return fallback("adacpp_sin has no buildSinIndex");
    try {
        const t0 = Date.now();
        const r = mod.buildSinIndex(size, read);
        if (r && r.ok && r.bytes && r.bytes.length > 0) {
            say(`[fea] SIN record index: built natively (adacpp_sin), ${r.bytes.length} bytes in ${Date.now() - t0} ms`);
            return r.bytes;
        }
        return fallback(`adacpp_sin refused the source: ${r && r.error}`);
    } catch (err) {
        return fallback(`adacpp_sin failed: ${err}`);
    }
}

// Synchronous POST of one baked artefact file — the upload analogue of
// syncRangeFetch. PagedByteSource / the bake sink call into this synchronously
// from inside Python, so it must be a sync XHR (allowed in a Worker). `urlBase`
// already carries ?source=…; we append &name=… per file.
//
// Every manifest uploaded (the preliminary ones a bake ships mesh first, and the
// final one) is also posted to the page as a "fea-manifest" message for the
// request, so the page draws the model while the bake runs -- the browser's
// counterpart of the worker bake's manifest poll. A case file the server already
// holds (409: another viewer, or the server's own job, stored that case first)
// answers false, which tells adapy to stop shipping the case (first writer wins).
function syncArtefactUpload(urlBase, headers, reqId) {
    return (name, bytes) => {
        // Killed: nothing more is shipped (Python is being interrupted, or the worker terminated).
        if (killRequested(reqId)) throw new Error(CANCELLED_BY_USER);
        const sep = urlBase.includes("?") ? "&" : "?";
        const url = `${urlBase}${sep}name=${encodeURIComponent(name)}`;
        const xhr = new XMLHttpRequest();
        xhr.open("POST", url, false);
        xhr.setRequestHeader("Content-Type", "application/octet-stream");
        if (headers) for (const [k, v] of Object.entries(headers)) xhr.setRequestHeader(k, v);
        xhr.send(bytes);
        if (xhr.status === 409 && String(name).startsWith("cases/")) return false;
        if (xhr.status !== 201 && xhr.status !== 200) {
            throw new Error(`artefact upload ${xhr.status} ${xhr.statusText} for ${name}`);
        }
        if (name === "fea.manifest.json" && reqId !== undefined) {
            const copy = new Uint8Array(bytes);
            self.postMessage({type: "fea-manifest", reqId, bytes: copy}, [copy.buffer]);
        }
        return true;
    };
}

function headContentLength(url, headers) {
    const xhr = new XMLHttpRequest();
    xhr.open("HEAD", url, false);
    if (headers) for (const [k, v] of Object.entries(headers)) xhr.setRequestHeader(k, v);
    xhr.send();
    const len = xhr.getResponseHeader("Content-Length");
    if (len == null) throw new Error(`HEAD ${url} returned no Content-Length; pass size explicitly`);
    return parseInt(len, 10);
}

// Stream a conversion from a range-capable URL. Bridges the sync-XHR range
// reader into a Python fetcher (size()/fetch()) and calls adapy's
// wasm_convert.run_stream — no whole-file buffer crosses into wasm.
async function runConversionStream(reqId, format, ext, target, url, size, headers) {
    await ensureStacks(format, target);
    const total = typeof size === "number" && size > 0 ? size : headContentLength(url, headers);
    // Each range read and the output cross through MEMFS files (stageBlob / takeStagedBlob), not
    // as converted typed arrays. A range is written and read back within one synchronous call.
    const net = syncRangeFetch(url, headers);
    const outPath = blobPath("wcs_out");
    pyodide.globals.set("_wcs_fetch", (offset, length, path) => stageBlob(pyodide.FS, path, net(offset, length)));
    pyodide.globals.set("_wcs_size", total);
    pyodide.globals.set("_wcs_fmt", format);
    pyodide.globals.set("_wcs_ext", (ext || "bin").toLowerCase());
    pyodide.globals.set("_wcs_target", (target || "glb").toLowerCase());
    pyodide.globals.set("_wcs_progress", conversionProgress(reqId));
    pyodide.globals.set("_wcs_out_path", outPath);
    try {
        await pyodide.runPythonAsync(`${PROGRESS_KW_PY}${BLOB_OUT_PY}
import os
import ada.cadit.wasm_convert as _wc

class _JsRangeFetcher:
    """Range fetcher backed by the host's sync-XHR reader — the in-browser
    fetch path. adapy stays host-agnostic; the js bridge lives only here. The host
    writes each read to a MEMFS file and it is read back from there."""
    _PATH = "/tmp/_wcs_stream_range"
    def __init__(self, fetch, size):
        self._fetch = fetch
        self._size = int(size)
    def size(self):
        return self._size
    def fetch(self, offset, length):
        if length <= 0:
            return b""
        n = int(self._fetch(offset, length, self._PATH))
        try:
            with open(self._PATH, "rb") as f:
                data = f.read()
        finally:
            os.unlink(self._PATH)
        if len(data) != n:
            raise OSError(f"range read of {length} bytes at {offset}: {len(data)} staged, {n} fetched")
        return data
    def close(self):
        pass

_blob_out(
    _wc.run_stream(
        _wcs_fmt, _wcs_ext, _wcs_target, _JsRangeFetcher(_wcs_fetch, _wcs_size),
        **_wc_progress_kw(_wc.run_stream, _wcs_progress),
    ),
    _wcs_out_path,
)
`);
        return takeStagedBlob(pyodide.FS, outPath);
    } finally {
        try {
            pyodide.FS.unlink(outPath);
        } catch (_) {
            /* fine */
        }
        for (const g of ["_wcs_fetch", "_wcs_size", "_wcs_fmt", "_wcs_ext", "_wcs_target", "_wcs_progress", "_wcs_out_path"]) {
            try {
                pyodide.globals.delete(g);
            } catch (_) {
                /* fine */
            }
        }
    }
}

// ── a streamed bake's source URL and record index, from the job ────────────
// Renewals the page was asked for, by id: {resolve, reject}. The page answers a
// "renew-source-url" message with "source-url" (pyodide_converter.ts runFeaUploadJob).
const pendingSourceUrls = new Map();
let nextRenewId = 1;

function askPageForSourceUrl(reqId) {
    return new Promise((resolve, reject) => {
        const renewId = nextRenewId++;
        const timer = setTimeout(() => {
            pendingSourceUrls.delete(renewId);
            reject(new Error("the page did not answer"));
        }, 60_000);
        pendingSourceUrls.set(renewId, {
            resolve: (v) => {
                clearTimeout(timer);
                resolve(v);
            },
            reject: (e) => {
                clearTimeout(timer);
                reject(e);
            },
        });
        self.postMessage({type: "renew-source-url", reqId, renewId});
    });
}

// A fresh presigned URL straight from the API (`r`: {url, body, headers}, the download-url
// request the job was given), synchronously: for the reads that cannot wait for the page.
function renewSourceUrlSync(r) {
    const xhr = new XMLHttpRequest();
    xhr.open("POST", r.url, false);
    xhr.setRequestHeader("Content-Type", "application/json");
    if (r.headers) for (const [k, v] of Object.entries(r.headers)) xhr.setRequestHeader(k, v);
    xhr.send(JSON.stringify(r.body || {}));
    if (xhr.status !== 200) throw new Error(`download-url answered ${xhr.status} ${xhr.statusText}`);
    const j = JSON.parse(xhr.responseText);
    return {url: j.url, expiresInSeconds: j.expires_in_seconds};
}

// The job's source URL, renewable: by the page (`job.renewViaPage`), else by the API with the
// job's credentials (`job.urlRenewal`), or not at all (a URL that does not expire).
function sourceUrlOf(reqId, job) {
    const r = job.urlRenewal;
    return renewableSourceUrl(job.url, {
        expiresInSeconds: job.urlExpiresInSeconds,
        renewAsync: job.renewViaPage ? () => askPageForSourceUrl(reqId) : null,
        renewSync: r && r.url ? () => renewSourceUrlSync(r) : null,
    });
}

// The source's record index the server keeps (`si`: {url, headers?}, fea.sin_index.bin) on
// MEMFS, and from it the byte ranges a base bake opened from it reads
// (sin_index.prefetch_ranges, in Pyodide: the adapy runtime is the first thing the FEA stack
// installs). `{path, ranges}`, or null when there is none to use: the whole source is then
// downloaded and indexed here, as without one.
async function sourceIndexPlan(si, post) {
    const path = "/tmp/_wcs_native_index.bin";
    try {
        post("reading the record index", 0.02);
        const r = await fetch(si.url, {headers: si.headers || {}});
        if (!r.ok) throw new Error(`${r.status} ${r.statusText}`);
        const bytes = new Uint8Array(await r.arrayBuffer());
        await ensureAdapyRuntime();
        pyodide.FS.writeFile(path, bytes);
        pyodide.globals.set("_wcs_plan_index", path);
        try {
            const out = await pyodide.runPythonAsync(`
import json as _json
from ada.fem.formats.sesam.results.sin_index import prefetch_ranges as _prefetch_ranges
with open(_wcs_plan_index, "rb") as _f:
    _wcs_plan = _json.dumps(_prefetch_ranges(_f.read()))
_wcs_plan
`);
            const ranges = JSON.parse(String(out));
            log(`[fea] SIN record index: the server's (${bytes.length} bytes), ${ranges.length} ranges to download`);
            return {path, ranges};
        } finally {
            try {
                pyodide.globals.delete("_wcs_plan_index");
            } catch (_) {
                /* fine */
            }
        }
    } catch (err) {
        log(`[fea] SIN record index: the server's was not used (${String((err && err.message) || err)}); the whole source is downloaded`);
        try {
            pyodide.FS.unlink(path);
        } catch (_) {
            /* never written */
        }
        return null;
    }
}

// A FEA bake that ships each baked artefact file straight to the server as it
// lands (`job.uploadUrl`, one sync POST per file) — so the output tree is never
// held whole in wasm memory, and every manifest reaches the page as it is
// uploaded (see syncArtefactUpload). The source is range-streamed from `job.url`
// when `job.stream` (neither the source nor the tree is then held whole), else
// it is `job.bytes`, staged on MEMFS. `job.format`: "fea" (the bake: the mesh
// and the first stored case by default, the rest listed on request) or
// "fea_case" (one lazy case of the base bake `job.manifest`, number `job.caseN`,
// shipped under cases/<n>-<hash8>/). Returns the JSON summary string from
// wasm_convert, not a blob: the files are already uploaded.
//
// The source's download and the install of the FEA stack run side by side: both take minutes
// on a slow link and a cold browser, and the download is plain fetches into OPFS that need no
// Python. With `job.sourceIndex` (the source's record index, `fea.sin_index.bin`, kept on the
// server) a base bake downloads only the ranges the index says it reads, not the whole file.
async function runFeaBakeStream(reqId, job) {
    const stacks = ensureStacks("fea", "glb");
    stacks.catch(() => {}); // awaited below, where a failed install fails the bake
    const stream = !!job.stream;
    const ext = (job.ext || "sin").toLowerCase();
    let inPath = null;
    let cache = null;
    // The SIN record index (a MEMFS path) the bake opens the source from, if any: the one the
    // server keeps (job.sourceIndex), or the one adacpp_sin built from the source's local copy.
    let nativeIndexPath = null;
    // Each range read reaches Python through a MEMFS file, not as a converted Uint8Array:
    // that conversion (to_py) fails once a long session's wasm heap passes 2 GiB ("offset is
    // out of bounds", "Unknown typed array type"), the same limit the uploads avoid by path.
    const viaMemfs = (fetch) => (offset, length, path) => {
        const data = fetch(offset, length);
        pyodide.FS.writeFile(String(path), data);
        return data.length;
    };
    if (stream) {
        const src = sourceUrlOf(reqId, job);
        const total = typeof job.size === "number" && job.size > 0 ? job.size : headContentLength(src.getSync(), job.headers);
        const net = syncRangeFetch(src, job.headers);
        // The source's OPFS copy (job.cacheKey: its storage key): later passes over it -- the
        // cases baked after the base bake, a reload -- read it locally instead.
        cache = job.cacheKey
            ? await openSourceCache(self.navigator && self.navigator.storage, job.cacheKey, total, net, {etag: job.etag || null})
            : null;
        if (cache && job.format !== "fea_case") {
            // The base bake opens the source. From its record index it reads the model tables and
            // one case: those ranges are downloaded into the copy first. Without one it walks
            // nearly all of the file: the whole file is downloaded first. Either way in parallel,
            // and read locally from then on. A case bake reads only its own records (from the
            // record index) and is not filled.
            const post = conversionProgress(reqId);
            const fetchAsync = asyncRangeFetch(src, job.headers);
            const progress = (say) => {
                let lastPost = 0;
                return (done, all) => {
                    const now = Date.now();
                    if (done < all && now - lastPost < 250) return;
                    lastPost = now;
                    post(say(Math.round(done / 1e6), Math.round(all / 1e6)), 0.02);
                };
            };
            const planned = ext === "sin" && job.sourceIndex ? await sourceIndexPlan(job.sourceIndex, post) : null;
            if (planned) {
                nativeIndexPath = planned.path;
                const filled = await cache.fill(
                    fetchAsync,
                    progress((done, all) => `downloading the records the bake reads (${done} of ${all} MB of a ${Math.round(total / 1e6)} MB source)`),
                    {ranges: planned.ranges},
                );
                log(
                    `[fea] opened from the record index: ${Math.round((cache.stats.plannedBytes || 0) / 1e6)} MB of the ${Math.round(total / 1e6)} MB source downloaded first` +
                        (filled.ok ? "" : ` (stopped: ${filled.error})`),
                );
            } else {
                await cache.fill(fetchAsync, progress((done, all) => `downloading the source (${done} of ${all} MB)`));
                if (ext === "sin") {
                    // The record index from the local copy, natively: the base bake opens the SIN
                    // from it instead of walking the file in Pyodide. Without it (no module, a
                    // refusal), the walk builds it as before.
                    post("indexing the result records (native)", 0.03);
                    const index = await buildNativeSinIndex(total, cache.read);
                    if (index) {
                        nativeIndexPath = "/tmp/_wcs_native_index.bin";
                        pyodide.FS.writeFile(nativeIndexPath, index);
                    }
                }
            }
        }
        // A URL that is about to expire is renewed now, while the page can still answer: what
        // follows reads synchronously and can only renew it with the job's own credentials.
        if (src.due()) await src.renewNow(src.url, "is about to expire");
        try {
            await stacks;
        } catch (err) {
            // The copy's sync handles lock its files: release them, or the next bake cannot open it.
            if (cache) await cache.close();
            throw err;
        }
        pyodide.globals.set("_wcs_fetch", viaMemfs(cache ? cache.read : net));
        pyodide.globals.set("_wcs_size", total);
    } else {
        await stacks;
        inPath = `/tmp/input.${ext}`;
        pyodide.FS.writeFile(inPath, new Uint8Array(job.bytes));
    }
    pyodide.globals.set("_wcs_src", pyOpt(inPath));
    pyodide.globals.set("_wcs_fmt", job.format === "fea_case" ? "fea_case" : "fea");
    // Each artefact is shipped from its MEMFS path, read here on the JS side: handing its
    // bytes over from Python (to_js) is a conversion Pyodide refused for field blobs
    // ("Unknown typed array type 'Uint8Array'"), which failed a large bake on its first one.
    const uploadOne = syncArtefactUpload(job.uploadUrl, job.uploadHeaders, reqId);
    pyodide.globals.set("_wcs_upload", (name, path) => uploadOne(String(name), pyodide.FS.readFile(String(path))));
    pyodide.globals.set("_wcs_ext", ext);
    pyodide.globals.set("_wcs_src_key", pyOpt(job.srcKey));
    pyodide.globals.set("_wcs_manifest", typeof job.manifest === "string" ? job.manifest : undefined);
    pyodide.globals.set("_wcs_case", typeof job.caseN === "number" ? job.caseN : undefined);
    // Keep the source's reader open after this bake, and bake from the kept one (wasm_convert._SESSION).
    pyodide.globals.set("_wcs_session", job.session ? job.etag || true : undefined);
    pyodide.globals.set("_wcs_progress", conversionProgress(reqId));
    // A one-case bake: the source's persisted record index (the base bake's
    // fea.sin_index.bin), read over the same sync range reader.
    pyodide.globals.set("_wcs_native_index", pyOpt(nativeIndexPath));
    const hasIndex = !!job.indexUrl;
    pyodide.globals.set("_wcs_index_fetch", hasIndex ? viaMemfs(syncRangeFetch(job.indexUrl, job.indexHeaders)) : undefined);
    pyodide.globals.set(
        "_wcs_index_size",
        hasIndex ? (typeof job.indexSize === "number" && job.indexSize > 0 ? job.indexSize : headContentLength(job.indexUrl, job.indexHeaders)) : undefined,
    );
    try {
        const result = await pyodide.runPythonAsync(`${PROGRESS_KW_PY}
import ada.cadit.wasm_convert as _wc
from pyodide.ffi import to_js

class _JsRangeFetcher:
    """Range fetcher backed by the host's sync-XHR reader (or the source's OPFS copy); the
    host writes each read to a MEMFS file (viaMemfs) and it is read back from there."""
    _PATH = "/tmp/_wcs_range"
    def __init__(self, fetch, size):
        self._fetch = fetch
        self._size = int(size)
    def size(self):
        return self._size
    def fetch(self, offset, length):
        if length <= 0:
            return b""
        n = int(self._fetch(offset, length, self._PATH))
        with open(self._PATH, "rb") as f:
            data = f.read()
        if len(data) != n:
            raise OSError(f"range read of {length} bytes at {offset}: {len(data)} staged, {n} fetched")
        return data
    def close(self):
        pass

def _upload(name, path):
    # Ship one artefact via the host's sync POST, the host reading it from its MEMFS
    # path (no Python -> JS copy of the bytes). Any error raises through bake_artefacts
    # and aborts the bake rather than dropping a file silently; False: the server
    # already holds this case (first writer wins).
    return bool(_wcs_upload(name, path))

_upload.takes_path = True

def _wcs_opt(v):
    # A JS null arrives as pyodide's jsnull, not None (only undefined becomes None).
    return None if v is None or type(v).__name__ == "JsNull" else v

_wcs_src = _wcs_opt(_wcs_src)
_wcs_kw = {"upload": _upload, "src_key": _wcs_opt(_wcs_src_key)}
if _wcs_fmt == "fea_case":
    _wcs_kw.update(manifest=_wcs_opt(_wcs_manifest), case=int(_wcs_case))
if _wcs_src is None:
    if _wcs_fmt == "fea_case" and _wcs_opt(globals().get("_wcs_index_fetch")) is not None:
        _wcs_kw["index"] = _JsRangeFetcher(_wcs_index_fetch, _wcs_index_size)
    if _wcs_fmt == "fea" and _wcs_opt(globals().get("_wcs_native_index")) is not None:
        # adacpp_sin's index of the source: opened from it, and shipped (one that is not this
        # source's is refused there and the file walked as without one).
        with open(str(_wcs_native_index), "rb") as _wcs_f:
            _wcs_kw["index"] = _wcs_f.read()
    if _wcs_opt(globals().get("_wcs_session")):
        _wcs_kw["session"] = _wcs_session
    _wcs_out = _wc.run_stream(
        _wcs_fmt, _wcs_ext, "glb", _JsRangeFetcher(_wcs_fetch, _wcs_size), **_wcs_kw,
        **_wc_progress_kw(_wc.run_stream, _wcs_progress),
    )
else:
    _wcs_out = _wc.run(_wcs_fmt, _wcs_ext, "glb", _wcs_src, **_wcs_kw, **_wc_progress_kw(_wc.run, _wcs_progress))
_wcs_out
`);
        // run / run_stream return a Python str (json.dumps) → a JS string here.
        return typeof result === "string" ? result : String(result);
    } finally {
        if (cache) {
            await cache.close();
            // Where this pass read the source from: the network, or its OPFS copy.
            self.postMessage({type: "fea-source-cache", reqId, ...cache.stats});
        }
        for (const p of [inPath, nativeIndexPath]) {
            if (!p) continue;
            try {
                pyodide.FS.unlink(p);
            } catch (_) {
                /* fine */
            }
        }
        for (const g of [
            "_wcs_fetch", "_wcs_size", "_wcs_src", "_wcs_fmt", "_wcs_upload", "_wcs_ext", "_wcs_src_key",
            "_wcs_manifest", "_wcs_case", "_wcs_progress", "_wcs_index_fetch", "_wcs_index_size", "_wcs_session",
            "_wcs_native_index",
        ]) {
            try {
                pyodide.globals.delete(g);
            } catch (_) {
                /* fine */
            }
        }
    }
}

// The stacks a prewarm readies when its message names none: the CAD stack, and the FEA stack
// on top of it -- h5py and sqlite3 and the bake's imports are a few MB, and without them the
// first result file opened cold-installs them while the user waits.
const DEFAULT_PREWARM_STACKS = ["sat", "fem"];

const PREWARM_STACKS = {
    procedural: () => ensureProceduralStack(),
    sat: () => ensureSatStack(),
    fem: async () => {
        await ensureFemStack();
        // The native SIN record index builder a browser bake runs first (small; a failure is
        // the bake's to report, which then builds the index in Pyodide).
        await loadSinIndexModule().catch(() => {});
    },
    step: () => ensureStepStack(),
    ifc: () => ensureIfcStack(),
    mesh: () => ensureMeshStack(),
};

// A user's job comes first: between its stacks the prewarm waits while a job runs (jobGate), so a
// job posted mid-prewarm installs only what it needs and runs before the stacks still to come. A
// job that needs the stack the prewarm is in joins that install (every ensure* is one promise).
let prewarmStack = null;

async function prewarmStacks(names) {
    for (const name of names) {
        const ready = PREWARM_STACKS[name];
        if (!ready) {
            log(`prewarm: no stack "${name}"`);
            continue;
        }
        if (jobGate.active() > 0) log(`prewarm: the ${name} stack waits for the running job`);
        await jobGate.wait();
        prewarmStack = name;
        try {
            await logDone(`Pre-warmed the ${name} stack`, ready);
        } finally {
            prewarmStack = null;
        }
    }
}

// Prewarm messages run one after another (a plugins prewarm after the stacks one), not side by
// side on one link.
let prewarmChain = Promise.resolve();

// What each stack installs, for the prefetch (in its install order): Pyodide packages by name
// (with their lock closure), then the worker's pure-Python wheels and the adacpp and adapy
// wheels, which every stack here installs (ensureTrimesh ... ensureAdapyWheel).
const STACK_PYODIDE_PACKAGES = {
    procedural: ["pydantic", "Pillow"],
    sat: ["pydantic", "Pillow"],
    fem: ["h5py", "pydantic", "Pillow", "sqlite3"],
    step: [],
    core: ["pydantic", "Pillow", "sqlite3"],
};

let bootConfig = null;
let lockPromise = null;
const wheelManifestFiles = new Map();

function pyodideLock() {
    if (!lockPromise) {
        const c = bootConfig || {};
        lockPromise = (
            c.lockFileContents
                ? Promise.resolve(typeof c.lockFileContents === "string" ? JSON.parse(c.lockFileContents) : c.lockFileContents)
                : innerFetch(`${c.indexURL}pyodide-lock.json`).then((r) => (r.ok ? r.json() : null))
        ).catch(() => null);
    }
    return lockPromise;
}

const normalizePackage = (n) => String(n).toLowerCase().replace(/[-_.]+/g, "-");

// The lock files of `names` and everything they depend on, minus what Pyodide has loaded.
function lockFiles(lock, names) {
    const packages = {};
    for (const [k, p] of Object.entries((lock && lock.packages) || {})) packages[normalizePackage(k)] = p;
    const loaded = new Set(Object.keys((pyodide && pyodide.loadedPackages) || {}).map(normalizePackage));
    const seen = new Set();
    const out = [];
    const visit = (name) => {
        const n = normalizePackage(name);
        if (seen.has(n) || loaded.has(n)) return;
        seen.add(n);
        const p = packages[n];
        if (!p || !p.file_name) return;
        for (const d of p.depends || []) visit(d);
        out.push({url: new URL(p.file_name, bootConfig.indexURL).href, file: p.file_name.split("/").pop()});
    };
    for (const n of names) visit(n);
    return out;
}

function wheelFromManifest(manifestUrl, key) {
    if (!wheelManifestFiles.has(key)) {
        wheelManifestFiles.set(
            key,
            innerFetch(manifestUrl, {cache: "no-store"})
                .then((r) => (r.ok ? r.json() : {}))
                .then((m) => (m[key] ? [{url: `/wheels/${m[key]}`, file: m[key]}] : []))
                .catch(() => []),
        );
    }
    return wheelManifestFiles.get(key);
}

const bakedFile = (file) => ({url: `/wheels/${encodeURIComponent(file)}`, file});

/** The files `stacks` and the plugin `plans` install, in install order (prefetchFiles drops
 *  what is already held or installed). A baked file this worker has installed, or is installing,
 *  is left out: installBakedOnce will not ask for it again. */
async function plannedFiles(stacks, plans = []) {
    const lock = await pyodideLock();
    const out = [];
    const baked = (file) => {
        if (!bakedInstalls.has(file)) out.push(bakedFile(file));
    };
    const core = async () => {
        for (const name of ["trimesh", "pyquaternion"]) {
            const wheel = runtimeWheels[name];
            if (wheel && wheel.file) baked(wheel.file);
        }
        if (!adacppWheelPromise) out.push(...(await wheelFromManifest(ADACPP_MANIFEST_URL, "adacpp")));
        if (!adapyWheelPromise) out.push(...(await wheelFromManifest(ADAPY_MANIFEST_URL, "adapy")));
    };
    for (const stack of stacks) {
        if (!(stack in STACK_PYODIDE_PACKAGES)) continue;
        out.push(...lockFiles(lock, STACK_PYODIDE_PACKAGES[stack]));
        await core();
    }
    for (const plan of plans || []) {
        if ((plan.runtime || []).length) await core();
        out.push(...lockFiles(lock, plan.pyodidePackages || []));
        for (const pkg of plan.bakedWheels || []) baked(pkg.file);
        if (plan.wheel) baked(plan.wheel);
    }
    return out;
}

/** Start downloading what `stacks` and `plans` will install; never fails. A stack install
 *  started while a job runs is that job's (the prewarm starts none then): foreground. */
function prefetchFor(stacks, plans = [], {background = false} = {}) {
    if (!innerFetch || !bootConfig) return;
    const foreground = !background && jobGate.active() > 0;
    plannedFiles(stacks, plans).then(
        (files) => prefetchFiles(files, {foreground}),
        (err) => log(`prefetch skipped: ${String((err && err.message) || err)}`),
    );
}

// Every message: jobs are counted while they run (jobGate), so the background installs
// give way to them.
self.onmessage = (e) => {
    const isJob = !!(e.data && JOB_MESSAGE_TYPES.has(e.data.type));
    if (isJob) {
        jobGate.started();
        // Said, so the job's watchdog hears progress from the start: what it may wait behind.
        if (prewarmStack) log(`A job arrived during the background install of the ${prewarmStack} stack; the rest of the prewarm waits for it`);
    }
    const handled = handleMessage(e);
    if (isJob) {
        const end = () => {
            jobGate.ended();
            cancelledJobs.delete(e.data.reqId);
        };
        handled.then(end, end);
    }
    return handled;
};

async function handleMessage(e) {
    const data = e.data;
    if (data && data.type === "cancel") {
        // Kill from the page (pyodide_converter.ts watchCancel). Heard only while no Python runs:
        // a job at an await (an install, a fetch) stops at its next check; one inside Python is
        // stopped by the interrupt buffer, or by the page terminating this worker.
        cancelledJobs.add(data.reqId);
        return;
    }
    if (!bootPromise) {
        // The first message is the boot message (pyodide_converter.ts spawnWorker).
        bootPromise = bootstrap(data && data.pyodide, data && data.interruptBuffer).catch((err) => {
            self.postMessage({type: "error", message: `bootstrap failed: ${err}`});
            throw err;
        });
    }
    try {
        await bootPromise;
    } catch {
        return;
    }
    if (data && JOB_MESSAGE_TYPES.has(data.type) && cancelledJobs.has(data.reqId)) {
        // Killed before it started: it never runs.
        cancelledJobs.delete(data.reqId);
        self.postMessage({type: "error", reqId: data.reqId, message: CANCELLED_BY_USER});
        return;
    }

    if (data.type === "fea-close-session") {
        // The host is done with the source whose reader the last FEA bake kept open.
        try {
            pyodide.runPython("import ada.cadit.wasm_convert as _wc\n_wc.close_session()");
        } catch (_) {
            /* an older adapy wheel keeps none */
        }
        return;
    }

    if (data.type === "source-url") {
        // The page's answer to a "renew-source-url" (see askPageForSourceUrl).
        const pending = pendingSourceUrls.get(data.renewId);
        if (pending) {
            pendingSourceUrls.delete(data.renewId);
            if (data.url) pending.resolve({url: data.url, expiresInSeconds: data.expiresInSeconds});
            else pending.reject(new Error(data.error || "no URL"));
        }
        return;
    }

    if (data.type === "prewarm") {
        // Pre-load the stacks in the background when the engine is enabled, so the
        // first conversion after toggling on is instant instead of cold-loading on
        // file open: data.stacks, by default the CAD stack (adacpp + adapy + OCCT)
        // and the FEA stack (h5py, sqlite3, the bake's imports). IFC (ifcopenshell,
        // a large wheel) adds its extras lazily on first use.
        // data.plugins: install plans of plugins to pre-install once the core
        // stacks are warm (see prewarmPlugins).
        // data.stacks: the stacks this user's policy runs in the browser first (the page picks
        // them, pluginPrewarm.ts selectPrewarmStacks); a message without it gets the defaults.
        const stacks = Array.isArray(data.stacks) ? data.stacks : DEFAULT_PREWARM_STACKS;
        const plugins = Array.isArray(data.plugins) ? data.plugins : [];
        const run = async () => {
            // Every file the prewarm will install starts downloading now, a few at a time,
            // while the installs go one by one: the stacks it readies, and the plugins it has
            // not installed yet (a repeated prewarm message re-downloads nothing).
            prefetchFor(
                stacks.filter((s) => s in PREWARM_STACKS),
                plugins.filter((p) => p && !pluginWheelPromises.has(p.id)),
                {background: true},
            );
            try {
                await prewarmStacks(stacks);
                if (stacks.length > 0) self.postMessage({type: "log", message: "WASM engine pre-warmed"});
            } catch (err) {
                self.postMessage({type: "log", message: `prewarm failed: ${String(err.message || err)}`});
                return;
            }
            if (plugins.length > 0) await prewarmPlugins(plugins);
        };
        prewarmChain = prewarmChain.then(run, run);
        await prewarmChain;
        return;
    }

    if (data.type === "procedural-compile") {
        // Compile a procedural doc to GLB bytes in-browser (the built-in
        // adapy-default engine). data.doc is the cellbuilder commit JSON string.
        const reqId = data.reqId;
        try {
            const bytes = await compileProcedural(data.doc, data.engine, data.wheel);
            let heap = 0;
            try {
                heap = pyodide._module.HEAP8.length;
            } catch (_) {
                /* heap introspection unavailable */
            }
            self.postMessage({type: "result", reqId, bytes, heap}, [bytes.buffer]);
        } catch (err) {
            self.postMessage({type: "error", reqId, message: String(err.message || err)});
        }
        return;
    }

    if (data.type === "run-procedural-engine") {
        const reqId = data.reqId;
        try {
            const bytes = await withRuntimeDeps(
                () => runProceduralEngine(data.engineId, data.doc, data.plans, data.lod),
                onDemandFor(reqId),
            );
            let heap = 0;
            try {
                heap = pyodide._module.HEAP8.length;
            } catch (_) {
                /* heap introspection unavailable */
            }
            self.postMessage({type: "result", reqId, bytes, heap}, [bytes.buffer]);
        } catch (err) {
            self.postMessage({type: "error", reqId, message: String(err.message || err)});
        }
        return;
    }

    if (data.type === "run-procedural-io") {
        const reqId = data.reqId;
        try {
            const bytes = await withRuntimeDeps(
                () => runProceduralIo(reqId, data.action, data.payload, data.data, data.engineId, data.plans),
                onDemandFor(reqId),
            );
            let heap = 0;
            try {
                heap = pyodide._module.HEAP8.length;
            } catch (_) {
                /* heap introspection unavailable */
            }
            self.postMessage({type: "result", reqId, bytes, heap}, [bytes.buffer]);
        } catch (err) {
            self.postMessage({type: "error", reqId, message: String(err.message || err)});
        }
        return;
    }

    if (data.type === "run-core-job") {
        const reqId = data.reqId;
        try {
            const {status, outputs} = await withRuntimeDeps(
                () => runCoreJob(reqId, data.claim, data.plans, data.apiBase, data.authHeaders),
                onDemandFor(reqId),
            );
            let heap = 0;
            try {
                heap = pyodide._module.HEAP8.length;
            } catch (_) {
                /* heap introspection unavailable */
            }
            self.postMessage({type: "core-result", reqId, status, outputs, heap}, outputs.map((o) => o.bytes.buffer));
        } catch (err) {
            self.postMessage({type: "error", reqId, message: String(err.message || err)});
        }
        return;
    }

    if (data.type === "run-plugin-job") {
        const reqId = data.reqId;
        try {
            // A run that fails for want of a runtime stack (ifcopenshell for an IFC export) gets
            // it installed and runs again: its outputs are collected per run (runPluginJob's
            // `written`), so the failed run hands nothing back.
            const {summary, localArtefacts} = await withRuntimeDeps(
                () =>
                    runPluginJob(
                        reqId,
                        data.pluginId,
                        data.plans,
                        data.scope,
                        data.options,
                        data.authHeaders,
                        data.apiBase,
                        data.derivedPrefix,
                        data.entrypoint,
                    ),
                onDemandFor(reqId),
            );
            let heap = 0;
            try {
                heap = pyodide._module.HEAP8.length;
            } catch (_) {
                /* heap introspection unavailable */
            }
            const transfer = localArtefacts.map((a) => a.bytes.buffer);
            self.postMessage({type: "plugin-result", reqId, summary, localArtefacts, heap}, transfer);
        } catch (err) {
            self.postMessage({type: "error", reqId, message: String(err.message || err)});
        }
        return;
    }

    if (data.type === "convert") {
        const reqId = data.reqId;
        // Default to "ifc" so the existing IFC code paths keep working
        // without explicitly tagging the format.
        const format = (data.format || "ifc").toLowerCase();
        // Default to "glb" — the historical single-target behaviour.
        const target = (data.target || "glb").toLowerCase();
        try {
            // One entrypoint: adapy's wasm_convert.run / .run_stream handles
            // every (format, target) — fast paths included. fea returns a zip.
            // data.stream → read the source in ranges (huge SIN) instead of
            // receiving its whole-file bytes. data.uploadUrl (+ stream) → also
            // ship each baked artefact to the server as it lands, so the output
            // tree is never held whole; the JSON summary comes back as bytes.
            let bytes;
            let warnings = [];
            if (data.uploadUrl) {
                // An FEA bake (or one lazy case of it) shipped file by file, the
                // source range-streamed (data.stream) or buffered (data.bytes).
                const summary = await runFeaBakeStream(reqId, data);
                bytes = new TextEncoder().encode(summary);
            } else if (data.stream) {
                bytes = await runConversionStream(reqId, format, data.ext, target, data.url, data.size, data.headers);
            } else {
                bytes = await runConversion(reqId, format, data.bytes, data.ext, target, data.srcKey);
                warnings = conversionWarnings();
            }
            // Report the current wasm linear-memory size so the manager can
            // recycle this worker before it approaches the wasm32 ceiling
            // (pyodide never frees heap back to the OS).
            let heap = 0;
            try {
                heap = pyodide._module.HEAP8.length;
            } catch (_) {
                /* heap introspection unavailable — manager falls back to its timeout */
            }
            self.postMessage(
                {type: "result", reqId, bytes, heap, warnings},
                [bytes.buffer],
            );
        } catch (err) {
            self.postMessage({
                type: "error",
                reqId,
                message: String(err.message || err),
            });
        }
    }
}
