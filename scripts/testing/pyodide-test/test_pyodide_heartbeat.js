// The worker's install heartbeat (pyodide_worker.js inPhase) against a real Pyodide.
//
// The page's job watchdog (jobWatchdog.ts) kills a worker that posts nothing for its window. One
// loadPackage of a big set posts Pyodide's "Loading ..." line when it starts and "Loaded ..." when
// it ends, nothing between, so the worker runs its long steps in a phase whose timer beats while
// the step awaits. This checks, with the worker's own helpers loaded out of its source:
//   1. a real loadPackage beats while it runs (the event loop turns during Pyodide's installs);
//   2. a synchronous Python call does not beat (the loop is blocked: a hang stays silent);
//   3. the phase messages open and close around each step, and the beating stops after.
//
//   node test_pyodide_heartbeat.js

const fs = require("fs");
const path = require("path");
const {loadPyodide} = require("pyodide");

const WORKER = path.resolve(__dirname, "..", "..", "..", "src", "frontend", "src", "utils", "pyodide", "pyodide_worker.js");
const BEAT_MS = 25;

function workerHelpers(self, pyodide) {
    const src = fs.readFileSync(WORKER, "utf8").replace(/\r\n/g, "\n");
    const start = src.indexOf("function log(");
    const end = src.indexOf("\n}\n", src.indexOf("function verifyImports(", start)) + 3;
    let code = src.slice(start, end);
    if (!code.includes("const HEARTBEAT_MS = 10_000;")) throw new Error("pyodide_worker.js: no HEARTBEAT_MS");
    code = code.replace("const HEARTBEAT_MS = 10_000;", `const HEARTBEAT_MS = ${BEAT_MS};`);
    return new Function("self", "pyodide", `${code}\nreturn {loadPackages, inPhase, verifyImports};`)(self, pyodide);
}

function check(cond, msg) {
    if (!cond) throw new Error(`FAIL: ${msg}`);
    console.log(`ok: ${msg}`);
}

const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

(async () => {
    const pyodide = await loadPyodide();
    const posted = [];
    const self = {postMessage: (m) => posted.push({...m, t: Date.now()})};
    const w = workerHelpers(self, pyodide);

    // 1. A real loadPackage (numpy + h5py + pydantic and their dependencies).
    const t0 = Date.now();
    await w.loadPackages(["numpy", "h5py", "pydantic"]);
    const took = Date.now() - t0;
    const beats = posted.filter((m) => m.type === "heartbeat");
    const logs = posted.filter((m) => m.type === "log").map((m) => m.message);
    console.log(`loadPackage took ${took} ms, ${beats.length} heartbeat(s), lines: ${JSON.stringify(logs)}`);
    check(posted[0].type === "phase" && posted[0].phase.label === "Loading numpy, h5py, pydantic", "the install opens its phase");
    check(posted.at(-1).type === "phase" && posted.at(-1).phase === null, "and closes it");
    check(logs.some((l) => /^Loading /.test(l)) && logs.some((l) => /^Loaded /.test(l)), "Pyodide's own start and end lines are posted");
    // Pyodide yields to the event loop while it fetches and compiles, so the timer gets turns.
    check(beats.length >= Math.floor(took / BEAT_MS / 4), `it beats while the install awaits (${beats.length} in ${took} ms)`);
    check(beats.every((b) => b.phase.kind === "install"), "the beats name the install");

    // 2. A synchronous Python call holds the thread: no beats (one overdue tick may slip out).
    posted.length = 0;
    await w.verifyImports("Busy import", "import time\n_t = time.time()\nwhile time.time() - _t < 0.6: pass\n");
    const busyBeats = posted.filter((m) => m.type === "heartbeat").length;
    check(busyBeats <= 1, `a blocked event loop does not beat (${busyBeats} in 600 ms; a free one would give ~24)`);
    check(posted.some((m) => m.type === "phase" && m.phase && m.phase.kind === "import"), "the import phase is announced");

    // 3. Once every phase is closed the timer is gone.
    const n = posted.length;
    await sleep(BEAT_MS * 6);
    check(posted.length === n, "no beat after the last phase closed");

    console.log("PASS");
})().catch((err) => {
    console.error(err);
    process.exit(1);
});
