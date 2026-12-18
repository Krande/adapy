#!/usr/bin/env node
// Replay a recorded camera path in the WebGPU viewport and measure every frame, per camera distance.
//
// Not a test and not run in CI: it needs a running viewer with a collection of published models, a GPU and a
// Chromium-based browser that can run WebGPU. It drives that browser over the DevTools protocol (a port, not a
// pipe, so any Chromium build works, Vivaldi included), using nothing but Node's own fetch and WebSocket.
//
//   node scripts/profiling/native_camera_bench.cjs --recording rec.json --browser PATH \
//        [--url http://localhost:5173] --collection NAME [--provider web3d] [--runs 3] \
//        [--variants variants.json] [--out result.json] [--port 9333] [--profile DIR] [--vsync] [--headed]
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
// interval p50 / p95, GPU ms p50 / p95, CPU ms per frame, triangles and draw calls. Every variant runs with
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
    const a = { url: "http://localhost:5173", collection: null, provider: "web3d", runs: 3, port: 9333, vsync: false };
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
    // into the next call on this origin. Every call starts from the defaults.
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
    await page.evaluate(`(${loadAll}).click()`);
    await sleep(800);
    // With several providers it asks which: the one named.
    await page.evaluate(`(() => {
        const d = document.querySelector('[role=alertdialog][aria-label="Load all from"]');
        if (!d) return;
        const b = [...d.querySelectorAll("button")].find(b => b.textContent.trim().toLowerCase().startsWith(${JSON.stringify(a.provider.toLowerCase())}));
        if (!b) throw new Error("no provider ${a.provider} in the Load all choice");
        b.click();
    })()`);
    const t0 = Date.now();
    await page.waitFor(`window.__adaBench.status().bulkLoading`, 30000, "the load to start");
    await page.waitFor(`!window.__adaBench.status().bulkLoading`, 20 * 60000, "the load to end");
    const st = await page.evaluate(`window.__adaBench.status()`);
    console.error(`loaded ${st.models} models in ${((Date.now() - t0) / 1000).toFixed(0)} s, canvas ${st.canvas.join("x")}, pixelRatioCap ${st.settings.pixelRatioCap}`);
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
        return {
            frames: fs.length,
            fps: span > 0 ? r1((1000 * iv.length) / span) : null,
            intervalP50: r1(q(iv, 0.5)), intervalP95: r1(q(iv, 0.95)),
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
    return xs.length ? r1(q(xs, 0.5)) : null;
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
        try {
            const st = await loadCollection(page, a);
            // Three frames queued: the GPU never waits on the page, so fps (vsync off) is what a frame costs.
            // `--base` replaces it.
            const base = a.base ? JSON.parse(a.base) : { nativeFramesInFlight: 3, loadingScreen: "never" };
            await page.evaluate(`window.__adaBench.set(${JSON.stringify(base)})`);
            await page.front();
            // Warm-up: pipelines, culling's first passes, the GPU's clocks.
            const warm = { frames: slim.frames.slice(0, Math.min(slim.frames.length, 300)) };
            await page.evaluate(`window.__adaBench.replay(${JSON.stringify(warm)}).then(() => true)`, 120000);
            const out = { url: a.url, recording: path.basename(a.recording), vsync: a.vsync, models: st.models, canvas: st.canvas, variants: [] };
            for (const v of variants) {
                const runs = [];
                for (let i = 0; i < a.runs; i++) {
                    const settings = await page.evaluate(`window.__adaBench.set(${JSON.stringify({ ...base, ...v.set })})`);
                    await page.front();
                    await sleep(300);
                    const rec = await page.evaluate(`window.__adaBench.replay(${JSON.stringify(slim)})`, 10 * 60000);
                    // Fewer frames than the path is long at 30 fps: the window lost its frames part-way.
                    const expected = (slim.frames[slim.frames.length - 1].start - slim.frames[0].start) / 1000 * 30 * 0.3;
                    if (rec.frames.length < expected) console.error(`WARNING ${v.name} #${i + 1}: only ${rec.frames.length} frames -- was the window covered?`);
                    const s = summarize(rec);
                    runs.push(s);
                    console.error(`${v.name} #${i + 1}: all ${s.all.fps} fps gpu ${s.all.gpuP50} | near ${s.near.fps} fps gpu ${s.near.gpuP50} | mid ${s.mid.fps}/${s.mid.gpuP50} | far ${s.far.fps}/${s.far.gpuP50}`);
                    if (i === 0) v.settings = settings;
                }
                const med = {};
                for (const band of ["all", ...BANDS.map((b) => b[0])]) {
                    med[band] = {};
                    for (const key of Object.keys(runs[0][band])) med[band][key] = median(runs, band, key);
                }
                out.variants.push({ name: v.name, set: v.set, median: med, runs });
            }
            return out;
        } finally {
            page.close();
        }
    });
    console.log("variant".padEnd(28) + ["all", "near", "mid", "far"].map((b) => `${b} fps/gpu`.padStart(16)).join(""));
    for (const v of result.variants) {
        console.log(v.name.slice(0, 27).padEnd(28) + ["all", "near", "mid", "far"].map((b) => `${v.median[b].fps ?? "–"}/${v.median[b].gpuP50 ?? "–"}`.padStart(16)).join(""));
    }
    if (a.out) fs.writeFileSync(a.out, JSON.stringify(result, null, 1));
}

main().then(() => process.exit(0), (e) => {
    console.error(String((e && e.stack) || e));
    process.exit(1);
});
