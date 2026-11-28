// The browser's lazy SIN bake under real Pyodide, through the WORKER'S OWN Python cell
// (runFeaBakeStream in src/frontend/src/utils/pyodide/pyodide_worker.js, extracted from its source
// and run here with its globals set the way the worker sets them): the streamed bake
// (run_stream("fea", ..., upload=...) over a range fetcher, as for a SIN streamed from a presigned
// URL), then run_stream("fea_case", ...) for one stored case the bake left out, the call the viewer
// makes when that step is selected. The base bake hands the cell raw JS nulls for its absent values
// (no staged source, no key), which Pyodide turns into jsnull and not None: the cell must still take
// the streamed path.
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

    // The worker's FEA bake cell, its progress-keyword helper and its pyOpt, from the worker source.
    const worker = fs.readFileSync(path.join(REPO, "src/frontend/src/utils/pyodide/pyodide_worker.js"), "utf8").replace(/\r\n/g, "\n");
    const kwStart = worker.indexOf("const PROGRESS_KW_PY = `") + "const PROGRESS_KW_PY = `".length;
    const PROGRESS_KW_PY = worker.slice(kwStart, worker.indexOf("`;", kwStart));
    const cellHead = "runPythonAsync(`${PROGRESS_KW_PY}\nimport ada.cadit.wasm_convert as _wc\nfrom pyodide.ffi import to_js\n";
    const cellStart = worker.indexOf(cellHead);
    if (cellStart < 0) fail("the worker's FEA bake cell was not found");
    const bodyStart = cellStart + "runPythonAsync(`${PROGRESS_KW_PY}".length;
    const CELL = PROGRESS_KW_PY + worker.slice(bodyStart, worker.indexOf("`);", bodyStart));
    const pyOptSrc = worker.match(/function pyOpt\(v\) \{[\s\S]*?\n\}/);
    if (!pyOptSrc) fail("the worker's pyOpt was not found");
    const pyOpt = new Function(`${pyOptSrc[0]}; return pyOpt;`)();

    let sink = [];
    const upload = (name, bytes) => {
        sink.push({name: String(name), bytes: Buffer.from(bytes)});
        return true;
    };
    let progress = [];
    const onProgress = (stage, fraction) => progress.push([String(stage), Number(fraction)]);
    const fetch = (offset, length) => {
        const buf = Buffer.allocUnsafe(length);
        const n = fs.readSync(fd, buf, 0, length, offset);
        return new Uint8Array(buf.buffer, buf.byteOffset, n);
    };
    const runCell = (globals) => {
        for (const [k, v] of Object.entries(globals)) py.globals.set(k, v);
        try {
            const out = py.runPython(CELL);
            return typeof out === "string" ? out : String(out);
        } finally {
            for (const k of Object.keys(globals)) py.globals.delete(k);
        }
    };
    const common = {_wcs_fetch: fetch, _wcs_size: size, _wcs_upload: upload, _wcs_ext: "sin", _wcs_progress: onProgress};

    // ── the base bake: raw JS nulls for the absent values, as a careless caller would pass them ──
    let t0 = Date.now();
    const summary = JSON.parse(
        runCell({...common, _wcs_src: null, _wcs_fmt: "fea", _wcs_src_key: null, _wcs_manifest: null, _wcs_case: null}),
    );
    console.log(`base bake: ${summary.count} files, ${summary.bytes} B, ${((Date.now() - t0) / 1000).toFixed(1)}s`);
    const base = sink;
    const names = base.map((f) => f.name);
    if (names.length !== summary.count) fail(`summary says ${summary.count} files, ${names.length} shipped`);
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

    t0 = Date.now();
    // As the worker sets them: pyOpt for what may be absent.
    const caseOut = JSON.parse(
        runCell({
            ...common,
            _wcs_src: pyOpt(null),
            _wcs_fmt: "fea_case",
            _wcs_src_key: pyOpt("results/deck.sin"),
            _wcs_manifest: JSON.stringify(final),
            _wcs_case: entry.n,
        }),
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
