// The browser's lazy SIN bake under real Pyodide: ada.cadit.wasm_convert.run_stream("fea", ...,
// upload=...) over a range fetcher -- the call the browser worker makes for a SIN streamed from a
// presigned URL -- then run_stream("fea_case", ...) for one stored case the bake left out, the
// call the viewer makes when that step is selected.
//
// Self-checks under Pyodide:
//   * only the first stored case is baked, the others are listed as `stored` entries of
//     combination_steps, the load combinations stay lazy;
//   * a preliminary manifest is shipped before any field blob, the final manifest last but
//     for its stamp;
//   * the step bake ships exactly `cases/<n>-<hash8>/` files, its overlay last;
//   * progress is reported throughout (the browser's inactivity timer lives on it).
//
// Then writes every shipped file under <out>/base/ and <out>/case/, for
// tests/core/fem/results/lazy_cases/test_browser_lazy_bake.py (ADA_WASM_SIN_LAZY_DIR) to hold
// byte for byte to the same calls on the native stack.
//
//   node test_pyodide_sin_lazy_bake.js <deck.SIN> <out dir>
//
// Wheels: $ADAPY_WHEEL (scripts/packaging/build_pyodide_adapy_wheel.py) or the newest .whl in
// ./dist_pyodide; $ADACPP_WHEEL (optional: the ada-cpp pyodide wheel the viewer installs).

const fs = require("fs");
const path = require("path");
const {loadPyodide} = require("pyodide");

const REPO = path.resolve(__dirname, "..", "..", "..");

function resolveWheel(envVar, dir, label, optional = false) {
    const explicit = process.env[envVar];
    if (explicit) {
        if (!fs.existsSync(explicit)) throw new Error(`${envVar}=${explicit} does not exist`);
        return explicit;
    }
    const wheels = fs.existsSync(dir) ? fs.readdirSync(dir).filter((f) => f.endsWith(".whl")).sort() : [];
    if (!wheels.length) {
        if (optional) return null;
        throw new Error(`No .whl in ${dir} for ${label}; build the wheel first or set ${envVar}`);
    }
    return path.join(dir, wheels[wheels.length - 1]);
}

function fail(msg) {
    console.error(`FAIL -- ${msg}`);
    process.exit(1);
}

(async () => {
    const [deck, outDir] = process.argv.slice(2);
    if (!deck || !outDir) throw new Error("usage: node test_pyodide_sin_lazy_bake.js <deck.SIN> <out dir>");
    const adapyWheel = resolveWheel("ADAPY_WHEEL", path.join(REPO, "dist_pyodide"), "adapy");
    const adacppWheel = resolveWheel("ADACPP_WHEEL", path.resolve(REPO, "..", "adacpp", "dist"), "adacpp", true);
    console.log(`deck: ${deck}\nadapy wheel: ${adapyWheel}\nadacpp wheel: ${adacppWheel ?? "(none)"}`);

    const py = await loadPyodide();
    py.FS.mkdirTree("/dist");
    const wheels = [adacppWheel, adapyWheel].filter(Boolean);
    for (const w of wheels) py.FS.writeFile("/dist/" + path.basename(w), fs.readFileSync(w));
    // The worker's FEM stack (pyodide_worker.js ensureFemStack).
    await py.loadPackage(["micropip", "numpy", "h5py", "Pillow", "pydantic", "sqlite3"]);
    const mp = py.pyimport("micropip");
    await mp.install(["trimesh", "pyquaternion"]);
    for (const w of wheels) await mp.install("emfs:/dist/" + path.basename(w), false);

    const fd = fs.openSync(deck, "r");
    const size = fs.statSync(deck).size;
    globalThis.hostRead = (offset, length) => {
        const buf = Buffer.allocUnsafe(length);
        const n = fs.readSync(fd, buf, 0, length, offset);
        return new Uint8Array(buf.buffer, buf.byteOffset, n);
    };
    let sink = [];
    globalThis.hostUpload = (name, bytes) => {
        sink.push({name: String(name), bytes: Buffer.from(bytes)});
        return true;
    };
    let progress = [];
    globalThis.hostProgress = (stage, fraction) => progress.push([String(stage), Number(fraction)]);
    py.globals.set("HOST_SIZE", size);
    py.runPython(`
import json
from js import hostRead, hostUpload, hostProgress
from pyodide.ffi import to_js
import ada.cadit.wasm_convert as wc

class JsRangeFetcher:
    def __init__(self, size):
        self._size = int(size)
    def size(self):
        return self._size
    def fetch(self, off, length):
        if length <= 0:
            return b""
        return bytes(hostRead(off, length).to_py())
    def close(self):
        pass

def _upload(name, data):
    return bool(hostUpload(name, to_js(data)))

def _progress(stage, fraction):
    hostProgress(str(stage), float(fraction))
`);

    // ── the base bake ────────────────────────────────────────────────────────────
    let t0 = Date.now();
    const summary = JSON.parse(
        py.runPython(`wc.run_stream("fea", "sin", "glb", JsRangeFetcher(HOST_SIZE), upload=_upload,
                     src_key="results/deck.sin", on_progress=_progress)`),
    );
    console.log(`base bake: ${summary.count} files, ${summary.bytes} B, ${((Date.now() - t0) / 1000).toFixed(1)}s`);
    const base = sink;
    const names = base.map((f) => f.name);
    const manifests = base.filter((f) => f.name === "fea.manifest.json").map((f) => JSON.parse(f.bytes.toString("utf8")));
    if (manifests.length < 3) fail(`expected preliminary manifests then the final one, got ${manifests.length}`);
    if (manifests[0].preliminary !== true) fail("the first manifest shipped is not preliminary");
    const firstManifest = names.indexOf("fea.manifest.json");
    const firstField = names.findIndex((n) => n.endsWith(".bin") && !/^fea\.(mesh|beam_solids)\./.test(n));
    if (firstField < 0 || firstManifest > firstField) fail(`a manifest must ship before the first field: ${names.join(", ")}`);
    if (names[names.length - 2] !== "fea.manifest.json") fail(`the final manifest ships last but for its stamp: ${names.join(", ")}`);
    const final = manifests[manifests.length - 1];
    if (final.preliminary) fail("the last manifest is still preliminary");
    if (!Array.isArray(final.baked_steps) || final.baked_steps.length !== 1) fail(`baked_steps ${JSON.stringify(final.baked_steps)}`);
    const lazy = (final.combination_steps || []).filter((e) => e.stored);
    if (!lazy.length) fail("no stored case listed to bake on request");
    if (!lazy.every((e) => e.needs_raw && e.n > final.baked_steps[0])) fail("stored entries malformed");
    const combos = (final.combination_steps || []).filter((e) => !e.stored);
    if (!combos.length) fail("the deck's combinations are not listed");
    if (!progress.length || progress[progress.length - 1][0] !== "done") fail("no progress reported");

    // ── one stored case on request ───────────────────────────────────────────────
    const entry = lazy[0];
    sink = [];
    progress = [];
    py.globals.set("MANIFEST", JSON.stringify(final));
    py.globals.set("CASE_N", entry.n);
    t0 = Date.now();
    const caseOut = JSON.parse(
        py.runPython(`wc.run_stream("fea_case", "sin", "glb", JsRangeFetcher(HOST_SIZE), upload=_upload,
                     manifest=MANIFEST, case=int(CASE_N), on_progress=_progress)`),
    );
    console.log(`step ${entry.n} on request: ${sink.length} files, ${((Date.now() - t0) / 1000).toFixed(1)}s`);
    const prefix = `cases/${caseOut.case_dir}/`;
    if (caseOut.already_cached) fail("the case was reported cached");
    if (!sink.every((f) => f.name.startsWith(prefix))) fail(`case files outside ${prefix}`);
    if (sink[sink.length - 1].name !== prefix + "fea.case.json") fail("the overlay must ship last");
    if (caseOut.overlay.case.n !== entry.n || caseOut.overlay.case.recipe_hash !== entry.recipe_hash) fail("overlay of the wrong case");
    if (!progress.some(([s]) => /baking step/.test(s))) fail("the step bake reported no progress");

    for (const [dir, files] of [["base", base], ["case", sink]]) {
        const root = path.join(outDir, dir);
        fs.mkdirSync(root, {recursive: true});
        // The last copy of a name wins (the manifest is shipped several times).
        for (const f of files) {
            const p = path.join(root, f.name.startsWith(prefix) ? f.name.slice(prefix.length) : f.name);
            fs.writeFileSync(p, f.bytes);
        }
    }
    fs.writeFileSync(path.join(outDir, "case.json"), JSON.stringify({n: entry.n, case_dir: caseOut.case_dir}));
    console.log(`OK -- lazy SIN bake under Pyodide: mesh + case ${final.baked_steps[0]} first, ${lazy.length} stored ` +
        `case(s) and ${combos.length} combination(s) on request; step ${entry.n} baked on request. Files in ${outDir}`);
})().catch((e) => {
    console.error(e);
    process.exit(1);
});
