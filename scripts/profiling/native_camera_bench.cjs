#!/usr/bin/env node
// Replay a recorded camera path in the WebGPU viewport and measure every frame, per camera distance.
//
// Not a test and not run in CI: it needs a running viewer with a collection of published models, a GPU and a
// Chromium-based browser that can run WebGPU. It drives that browser over the DevTools protocol (a port, not a
// pipe, so any Chromium build works, Vivaldi included), using nothing but Node's own fetch and WebSocket.
//
//   node scripts/profiling/native_camera_bench.cjs --recording rec.json --browser PATH \
//        [--url http://localhost:5173] --collection NAME [--provider NAME] [--runs 3] \
//        [--variants variants.json] [--plan plan.json] [--base-file base.json] [--out result.json] \
//        [--port 9333] [--profile DIR] [--vsync] [--headed]
//
// `--plan` is a JSON list of steps {label, url, runs, offset, variants}, done in order in one call: to compare
// two builds, alternate their dev servers (A, B, A, B) so both are measured in the same stretch of time. A
// step's `offset` ([x, y, z]) pins the scene frame before the load. It matters: the frame's offset is otherwise
// set by whichever model lands first, the recorded camera is in scene coordinates, and so two loads can replay
// the same path through different parts of the model -- several times apart in fps. Give every step the offset
// the recording was made at. `--base-file` holds the settings every variant starts from; name every setting
// the comparison depends on, since a build's defaults may differ.
//
// The recording is a frame recording downloaded from the stats panel (Record, then Download): its frames carry
// the camera each was drawn with, and the replay puts the camera back there at the same times (idle stretches
// squeezed). `--variants` is a JSON list of {name, set} where `set` holds Performance settings (`usePerfStore`
// fields, e.g. {"nativeEdgesShown": false}); each variant is replayed `--runs` times on ONE load of the
// collection. Without it there is one variant, "as is".
//
// The browser is started once (with its own profile, so it never touches anyone's own browser) and left
// running for the next call: headless unless --headed (a window covered by others gets no animation frames),
// and with vsync and the frame-rate limit off unless --vsync, so fps is what the frame costs, not the
// display's refresh. Calls take turns on a lock file next to the profile: the GPU is shared,
// and two replays at once would measure each other.
//
// What it prints, per variant and per camera-distance band of the path (near / mid / far): frames, fps,
// interval p50 / p95 / p99 (in the result file), GPU ms p50 / p95, CPU ms per frame, triangles and draw calls. Every variant runs with
// three frames allowed in flight (`--base '{"nativeFramesInFlight":3,"loadingScreen":"never"}'` is the default):
// with vsync off the GPU is then never idle, and fps is the measure of what a frame costs. "GPU ms" is the time
// from submit to the queue reporting done, which includes the frames queued ahead -- not a cost to compare
// between sessions. Compare two builds by alternating them (A, B, A, B): other work on the GPU (a browser
// someone is using) moves every number in a session.

"use strict";
const fs = require("fs");
const path = require("path");
const os = require("os");
const { spawn } = require("child_process");

function args() {
    const a = { url: "http://localhost:5173", collection: null, provider: null, runs: 3, port: 9333, vsync: false };
    const argv = process.argv.slice(2);
    for (let i = 0; i < argv.length; i++) {
        const k = argv[i].replace(/^--/, "");
        if (k === "vsync") a.vsync = true;
        else if (k === "headed") a.headed = true;
        else a[k] = argv[++i];
    }
    a.runs = Number(a.runs);
    a.port = Number(a.port);
    a.profile = a.profile || path.join(os.tmpdir(), "ada-native-bench-profile");
    if (!a.recording) throw new Error("--recording is required");
    if (!a.collection) throw new Error("--collection is required");
    return a;
}

const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
const T = (p, ms, what) => Promise.race([p, new Promise((_, rej) => setTimeout(() => rej(new Error("timeout: " + what)), ms))]);

// --- the browser --------------------------------------------------------------------------------------------

async function cdpUp(port) {
    try {
        await T(fetch(`http://127.0.0.1:${port}/json/version`), 2000, "version");
        return true;
    } catch {
        return false;
    }
}

async function ensureBrowser(a) {
    if (await cdpUp(a.port)) return;
    if (!a.browser) throw new Error(`no browser on port ${a.port}: pass --browser PATH to start one`);
    fs.mkdirSync(a.profile, { recursive: true });
    const flags = [
        `--user-data-dir=${a.profile}`, `--remote-debugging-port=${a.port}`, "--no-first-run", "--no-default-browser-check",
        "--enable-unsafe-webgpu", "--ignore-gpu-blocklist", "--disable-background-timer-throttling",
        "--disable-renderer-backgrounding", "--disable-backgrounding-occluded-windows", "--window-size=1920,1080",
    ];
    if (!a.vsync) flags.push("--disable-gpu-vsync", "--disable-frame-rate-limit");
    // Headless by default: a window can be covered by others, and then gets no animation frames at all.
    // Headless Chromium still runs WebGPU on the real GPU (a secure origin, e.g. localhost, is needed).
    if (!a.headed) flags.unshift("--headless=new", "--enable-gpu");
    const child = spawn(a.browser, [...flags, "about:blank"], { detached: true, stdio: "ignore" });
    child.unref();
    fs.writeFileSync(path.join(a.profile, "..", "ada-native-bench.pid"), String(child.pid));
    for (let i = 0; i < 60 && !(await cdpUp(a.port)); i++) await sleep(500);
    if (!(await cdpUp(a.port))) throw new Error("the browser did not open its DevTools port");
}

async function openPage(port) {
    const list = await (await fetch(`http://127.0.0.1:${port}/json/list`)).json();
    const t = list.find((x) => x.type === "page" && !/^(chrome-extension|devtools|chrome):/.test(x.url));
    if (!t) throw new Error("no page in the browser");
    const ws = new WebSocket(t.webSocketDebuggerUrl);
    let id = 0;
    const pending = new Map();
    ws.onmessage = (m) => {
        const d = JSON.parse(m.data);
        if (d.id && pending.has(d.id)) {
            pending.get(d.id)(d);
            pending.delete(d.id);
        }
    };
    await T(new Promise((r, j) => { ws.onopen = r; ws.onerror = j; }), 5000, "page socket");
    const send = (method, params = {}, ms = 30000) =>
        T(new Promise((r) => { const i = ++id; pending.set(i, r); ws.send(JSON.stringify({ id: i, method, params })); }), ms, method);
    // A window behind others gets no animation frames at all (the page still says "visible"), and the replay
    // and the viewport both run on them: brought to the front, and told it has focus, before each replay.
    // Headless there is no window to cover, and a build may not answer these: each is tried briefly.
    const front = async () => {
        await send("Page.bringToFront", {}, 3000).catch(() => {});
        await send("Emulation.setFocusEmulationEnabled", { enabled: true }, 3000).catch(() => {});
    };
    const evaluate = async (expr, ms = 30000) => {
        const d = await send("Runtime.evaluate", { expression: expr, awaitPromise: true, returnByValue: true }, ms);
        const ex = d.result && d.result.exceptionDetails;
        if (ex) throw new Error("in the page: " + String((ex.exception && ex.exception.description) || ex.text).slice(0, 500));
        return d.result && d.result.result ? d.result.result.value : undefined;
    };
    const waitFor = async (expr, ms, what) => {
        const until = Date.now() + ms;
        for (;;) {
            if (await evaluate(expr).catch(() => false)) return;
            if (Date.now() > until) throw new Error("timeout: " + what);
            await sleep(500);
        }
    };
    return { send, evaluate, waitFor, front, close: () => ws.close() };
}

// --- taking turns on the GPU ----------------------------------------------------------------------------------

function alive(pid) {
    try {
        process.kill(pid, 0);
        return true;
    } catch {
        return false;
    }
}

async function withLock(dir, fn) {
    const file = path.join(dir, "..", "ada-native-bench.lock");
    for (let waited = 0; ; waited++) {
        try {
            fs.writeFileSync(file, String(process.pid), { flag: "wx" });
            break;
        } catch {
            const holder = Number(fs.readFileSync(file, "utf8") || 0);
            if (holder && !alive(holder)) {
                fs.rmSync(file, { force: true });
                continue;
            }
            if (waited % 30 === 0) console.error(`waiting for the GPU: another bench (pid ${holder}) is running`);
            await sleep(2000);
        }
    }
    try {
        return await fn();
    } finally {
        fs.rmSync(file, { force: true });
    }
}

// --- loading the collection -----------------------------------------------------------------------------------

async function loadCollection(page, a) {
    const url = `${a.url}${a.url.includes("?") ? "&" : "?"}renderer=native`;
    // A restored scene would load whatever the profile last had: the bench loads its own.
    await page.front();
    await page.send("Page.navigate", { url });
    await page.waitFor(`document.readyState === "complete"`, 60000, "page");
    // The Performance settings persist in the page's storage ("ada-perf"): a variant's settings would carry over
    // into the next load on this origin. Every load starts from the defaults.
    await page.evaluate(`Object.keys(localStorage).filter(k => k.startsWith("ada.sceneRestore") || k === "ada-perf").forEach(k => localStorage.removeItem(k))`);
    await page.send("Page.navigate", { url });
    await page.waitFor(`document.documentElement.dataset.nativeViewport === "active" && !!window.__adaBench`, 120000, "the WebGPU viewport and its bench hook");
    const text = (t) => `[...document.querySelectorAll("button,[role=tab],div,span")].find(e => e.textContent.trim() === ${JSON.stringify(t)})`;
    await page.evaluate(`document.querySelector('[title^="Show selection tree"]')?.click()`);
    await page.waitFor(`!!(${text("Sources")})`, 30000, "the Sources tab");
    await page.evaluate(`(${text("Sources")}).click()`);
    await page.waitFor(`[...document.querySelectorAll("select")].some(s => s.getAttribute("aria-label") === "Collection")`, 30000, "the collection picker");
    await page.evaluate(`(() => {
        const s = [...document.querySelectorAll("select")].find(s => s.getAttribute("aria-label") === "Collection");
        const o = [...s.options].find(o => o.textContent.trim() === ${JSON.stringify(a.collection)});
        if (!o) throw new Error("no collection ${a.collection}");
        if (s.value !== o.value) { const set = Object.getOwnPropertyDescriptor(HTMLSelectElement.prototype, "value").set; set.call(s, o.value); s.dispatchEvent(new Event("change", {bubbles: true})); }
    })()`);
    const loadAll = `[...document.querySelectorAll("button")].find(b => b.textContent.trim() === "Load all" && !b.disabled)`;
    await page.waitFor(`!!(${loadAll})`, 60000, "Load all");
    // A fixed scene frame (`offset` of a plan step): held by a pin, every model placed joins it.
    if (Array.isArray(a.pinOffset))
        await page.evaluate(`import("/state/sceneFrameStore.ts").then((m) => { m.pinSceneFrame("bench", {offset: ${JSON.stringify(a.pinOffset)}}); return true; })`);
    await page.evaluate(`(${loadAll}).click()`);
    await sleep(800);
    // With several providers it asks which: the one named by --provider.
    const provider = String(a.provider || "");
    await page.evaluate(`(() => {
        const d = document.querySelector('[role=alertdialog][aria-label="Load all from"]');
        if (!d) return;
        if (!${JSON.stringify(provider)}) throw new Error("several providers hold this collection: pass --provider NAME");
        const b = [...d.querySelectorAll("button")].find(b => b.textContent.trim().toLowerCase().startsWith(${JSON.stringify(provider.toLowerCase())}));
        if (!b) throw new Error("no provider ${provider} in the Load all choice");
        b.click();
    })()`);
    const t0 = Date.now();
    await page.waitFor(`window.__adaBench.status().bulkLoading`, 30000, "the load to start");
    await page.waitFor(`!window.__adaBench.status().bulkLoading`, 20 * 60000, "the load to end");
    const st = await page.evaluate(`window.__adaBench.status()`);
    console.error(`loaded ${st.models} models in ${((Date.now() - t0) / 1000).toFixed(0)} s, canvas ${st.canvas.join("x")}`);
    return st;
}

// --- the numbers ----------------------------------------------------------------------------------------------

const q = (xs, p) => (xs.length ? xs.slice().sort((a, b) => a - b)[Math.min(xs.length - 1, Math.floor(p * xs.length))] : null);
const r1 = (v) => (v === null || v === undefined ? null : Math.round(v * 10) / 10);
const BANDS = [["near", 0, 30], ["mid", 30, 100], ["far", 100, Infinity]];

function summarize(rec) {
    const frames = rec.frames.filter((f) => Array.isArray(f.camera));
    const dist = (f) => Math.hypot(f.camera[0] - f.camera[3], f.camera[1] - f.camera[4], f.camera[2] - f.camera[5]);
    const band = (fs) => {
        const iv = fs.map((f) => f.intervalMs).filter((v) => typeof v === "number" && !Number.isNaN(v));
        const gpu = fs.map((f) => f.gpuMs).filter((v) => typeof v === "number");
        const span = iv.reduce((a, b) => a + b, 0);
        const cpu = fs.map((f) => f.prepareMs + f.flushMs + f.effectsMs + f.renderMs + f.listenersMs);
        const tris = fs.map((f) => f.stats && f.stats.trianglesDrawn).filter((v) => typeof v === "number");
        const draws = fs.map((f) => f.stats && f.stats.drawCalls).filter((v) => typeof v === "number");
        // GPU pass times (timestamp queries), each GPU frame once: mean ms per pass ("pass_<name>"), and the
        // span from the first pass start to the last pass end. Exact to 1 us; the browser may quantize them.
        const timed = fs.filter((f) => f.gpuPass && f.gpuPass.ms);
        const passes = {};
        for (const f of timed) for (const [k, v] of Object.entries(f.gpuPass.ms)) (passes[k] = passes[k] || []).push(v);
        const mean = (xs) => (xs.length ? Math.round((xs.reduce((a, b) => a + b, 0) / xs.length) * 1000) / 1000 : null);
        const passMeans = {};
        for (const [k, xs] of Object.entries(passes)) passMeans[`pass_${k}`] = mean(xs);
        const sums = timed.map((f) => Object.values(f.gpuPass.ms).reduce((a, b) => a + b, 0));
        const lineVerts = fs.map((f) => f.stats && f.stats.lineVerticesDrawn).filter((v) => typeof v === "number");
        // Share of pass times on a 100 us grid: near 1 means the browser quantizes timestamps.
        const all = Object.values(passes).flat();
        return {
            timedFrames: timed.length,
            quant100us: all.length ? Math.round((all.filter((v) => Math.abs(v * 10 - Math.round(v * 10)) < 2e-3).length / all.length) * 1000) / 1000 : null,
            ...passMeans,
            pass_sum: mean(sums),
            pass_span: mean(timed.map((f) => f.gpuPass.spanMs)),
            trisMean: tris.length ? Math.round(tris.reduce((a, b) => a + b, 0) / tris.length) : null,
            lineVertsMean: lineVerts.length ? Math.round(lineVerts.reduce((a, b) => a + b, 0) / lineVerts.length) : null,
            frames: fs.length,
            fps: span > 0 ? r1((1000 * iv.length) / span) : null,
            intervalP50: r1(q(iv, 0.5)), intervalP95: r1(q(iv, 0.95)), intervalP99: r1(q(iv, 0.99)),
            gpuP50: r1(q(gpu, 0.5)), gpuP95: r1(q(gpu, 0.95)),
            cpuMean: cpu.length ? Math.round((cpu.reduce((a, b) => a + b, 0) / cpu.length) * 100) / 100 : null,
            tris: q(tris, 0.5), draws: q(draws, 0.5),
        };
    };
    const out = { all: band(frames) };
    for (const [name, lo, hi] of BANDS) out[name] = band(frames.filter((f) => dist(f) >= lo && dist(f) < hi));
    return out;
}

function median(runs, band, key) {
    const xs = runs.map((r) => r[band] && r[band][key]).filter((v) => typeof v === "number");
    if (!xs.length) return null;
    return key.startsWith("pass_") ? Math.round(q(xs, 0.5) * 1000) / 1000 : r1(q(xs, 0.5));
}

// --- the bench ------------------------------------------------------------------------------------------------

async function main() {
    const a = args();
    const recording = JSON.parse(fs.readFileSync(a.recording, "utf8"));
    const slim = { frames: recording.frames.map((f) => ({ start: f.start, camera: f.camera })) };
    const variants = a.variants ? JSON.parse(fs.readFileSync(a.variants, "utf8")) : [{ name: "as is", set: {} }];
    await ensureBrowser(a);
    const result = await withLock(a.profile, async () => {
        const page = await openPage(a.port);
        // `--plan FILE`: a list of {label, url, runs, variants} done in order under ONE turn on the GPU (A, B, A, B
        // in the same time window); without it, the one url with --variants / --runs.
        const plan = a.plan ? JSON.parse(fs.readFileSync(a.plan, "utf8")) : [{ label: "", url: a.url, runs: a.runs, variants }];
        const all = { recording: path.basename(a.recording), vsync: a.vsync, steps: [], variants: [] };
        try {
          for (const step of plan) {
            let st = await loadCollection(page, { ...a, url: step.url, pinOffset: step.offset });
            // The scene frame's offset is set by whichever model lands first, and the replayed camera is in scene
            // coordinates: a different offset is a different view of the model. `offset` in a step loads again
            // until the frame is that one.
            const offsetNow = () => page.evaluate(`import("/state/sceneFrameStore.ts").then((m) => m.sceneOffset())`).catch(() => null);
            if (Array.isArray(step.offset)) {
                for (let k = 0; k < 8; k++) {
                    const o = await offsetNow();
                    if (Array.isArray(o) && o.every((v, i) => Math.abs(v - step.offset[i]) < 0.5)) break;
                    console.error(`[${step.label}] offset ${JSON.stringify(o)} is not the one asked for: loading again`);
                    if (k === 7) throw new Error("the scene offset asked for never came");
                    st = await loadCollection(page, { ...a, url: step.url, pinOffset: step.offset });
                }
            }
            // Three frames queued: the GPU never waits on the page, so fps (vsync off) is what a frame costs.
            // `--base` replaces it.
            const base = a["base-file"] ? JSON.parse(fs.readFileSync(a["base-file"], "utf8"))
                : a.base ? JSON.parse(a.base) : { nativeFramesInFlight: 3, loadingScreen: "never" };
            await page.evaluate(`window.__adaBench.set(${JSON.stringify(base)})`);
            await page.front();
            // Warm-up: pipelines, culling's first passes, the GPU's clocks.
            const warm = { frames: slim.frames.slice(0, Math.min(slim.frames.length, 300)) };
            await page.evaluate(`window.__adaBench.replay(${JSON.stringify(warm)}).then(() => true)`, 120000);
            const after = await page.evaluate(`window.__adaBench.status()`);
            // The scene frame's offset (set by the first model placed): the replayed camera is in scene coordinates.
            const offset = await page.evaluate(`import("/state/sceneFrameStore.ts").then((m) => m.sceneOffset()).catch((e) => String(e))`).catch((e) => String(e));
            console.error(`[${step.label}] ${step.url}: canvas after base ${after.canvas.join("x")}, scene offset ${JSON.stringify(offset)}`);
            const out = { label: step.label, url: step.url, models: st.models, canvas: after.canvas, sceneOffset: offset, variants: [] };
            for (const v0 of step.variants) {
                const v = { ...v0, name: step.label ? `${step.label}:${v0.name}` : v0.name };
                const runs = [];
                for (let i = 0; i < (step.runs ?? a.runs); i++) {
                    const settings = await page.evaluate(`window.__adaBench.set(${JSON.stringify({ ...base, ...v.set })})`);
                    await page.front();
                    await sleep(300);
                    const rec = await page.evaluate(`window.__adaBench.replay(${JSON.stringify(slim)})`, 10 * 60000);
                    // Fewer frames than the path is long at 30 fps: the window lost its frames part-way.
                    const expected = (slim.frames[slim.frames.length - 1].start - slim.frames[0].start) / 1000 * 30 * 0.3;
                    if (rec.frames.length < expected) console.error(`WARNING ${v.name} #${i + 1}: only ${rec.frames.length} frames -- was the window covered?`);
                    const s = summarize(rec);
                    runs.push(s);
                    console.error(`${v.name} #${i + 1}: all ${s.all.fps} fps gpu ${s.all.gpuP50} | near ${s.near.fps} fps gpu ${s.near.gpuP50} | mid ${s.mid.fps}/${s.mid.gpuP50} | far ${s.far.fps}/${s.far.gpuP50}` + (s.all.pass_sum !== null ? ` | pass ms all ${s.all.pass_sum} near ${s.near.pass_sum} (${s.all.timedFrames} timed)` : ""));
                    // Each run keeps the settings and the canvas it ran with: what to check a comparison against.
                    s.settings = settings;
                    s.canvas = (await page.evaluate(`window.__adaBench.status()`)).canvas;
                    if (i === 0) v.settings = settings;
                }
                const med = {};
                for (const band of ["all", ...BANDS.map((b) => b[0])]) {
                    med[band] = {};
                    for (const key of Object.keys(runs[0][band])) med[band][key] = median(runs, band, key);
                }
                out.variants.push({ name: v.name, set: v.set, median: med, runs });
                all.variants.push({ name: v.name, url: step.url, set: v.set, median: med, runs });
            }
            all.steps.push(out);
            if (a.out) fs.writeFileSync(a.out, JSON.stringify(all, null, 1));
          }
          return all;
        } finally {
            page.close();
        }
    });
    console.log("variant".padEnd(28) + ["all", "near", "mid", "far"].map((b) => `${b} fps/gpu`.padStart(16)).join(""));
    for (const v of result.variants) {
        console.log(v.name.slice(0, 27).padEnd(28) + ["all", "near", "mid", "far"].map((b) => `${v.median[b].fps ?? "–"}/${v.median[b].gpuP50 ?? "–"}`.padStart(16)).join(""));
    }
    // GPU ms per pass (timestamp queries), per band: the median over runs of each run's mean.
    for (const v of result.variants) {
        const keys = new Set();
        for (const b of ["all", "near", "mid", "far"]) for (const k of Object.keys(v.median[b])) if (k.startsWith("pass_")) keys.add(k);
        if (!keys.size) continue;
        console.log(`\n${v.name}: GPU ms per pass (mean per frame; timed frames ${["all", "near", "mid", "far"].map((b) => v.median[b].timedFrames).join("/")})`);
        console.log("pass".padEnd(22) + ["all", "near", "mid", "far"].map((b) => b.padStart(10)).join(""));
        for (const k of keys) console.log(k.slice(5).padEnd(22) + ["all", "near", "mid", "far"].map((b) => String(v.median[b][k] ?? "–").padStart(10)).join(""));
        console.log("tris drawn (mean)".padEnd(22) + ["all", "near", "mid", "far"].map((b) => String(v.median[b].trisMean ?? "–").padStart(10)).join(""));
        console.log("line verts (mean)".padEnd(22) + ["all", "near", "mid", "far"].map((b) => String(v.median[b].lineVertsMean ?? "–").padStart(10)).join(""));
    }
    if (a.out) fs.writeFileSync(a.out, JSON.stringify(result, null, 1));
}

main().then(() => process.exit(0), (e) => {
    console.error(String((e && e.stack) || e));
    process.exit(1);
});
