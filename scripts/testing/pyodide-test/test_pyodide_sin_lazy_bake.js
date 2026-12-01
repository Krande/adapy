// The browser's lazy SIN bake under real Pyodide, through the WORKER'S OWN CODE: runFeaBakeStream
// and its host side (syncRangeFetch, syncArtefactUpload, ...) out of
// src/frontend/src/utils/pyodide/pyodide_worker.js, over a mock XMLHttpRequest that serves the
// deck's byte ranges and records every artefact POST (worker_fea_harness.js). So the Python cell,
// every Python <-> JS crossing and the upload path are the browser's.
//
//   1. the base bake: the mesh and the first stored case, the other cases listed on request, the
//      deck's record index shipped beside it;
//   2. one stored case on request, opened from that index (no scan of the source).
//
// Self-checks, then writes every POSTed file under <out>/base/ and <out>/case/ for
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
const {loadWorkerFeaBake} = require("./worker_fea_harness");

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

    const size = fs.statSync(deck).size;
    const keep = () => true;

    // ── the base bake ────────────────────────────────────────────────────────────
    let gets = 0;
    const base = loadWorkerFeaBake(py, {file: deck, keep, onGet: (lo, n) => (gets += n)});
    let t0 = Date.now();
    const summary = JSON.parse(await base.run({format: "fea", srcKey: "results/deck.sin"}));
    console.log(`base bake: ${summary.count} files, ${summary.bytes} B, ${((Date.now() - t0) / 1000).toFixed(1)}s, ` +
        `${(gets / size).toFixed(2)}x the source read`);
    const posts = base.posts;
    const names = posts.map((f) => f.name);
    if (names.length !== summary.count) fail(`summary says ${summary.count} files, ${names.length} POSTed`);
    if (!posts.every((p) => p.size === p.bytes.length)) fail("a POST body does not match its size");
    const manifests = base.messages
        .filter((m) => m.type === "fea-manifest")
        .map((m) => JSON.parse(Buffer.from(m.bytes).toString("utf8")));
    if (manifests.length < 3) fail(`expected preliminary manifests then the final one, got ${manifests.length}`);
    if (manifests[0].preliminary !== true) fail("the first manifest shipped is not preliminary");
    const firstManifest = names.indexOf("fea.manifest.json");
    const firstField = names.findIndex((n) => n.endsWith(".bin") && !/^fea\.(mesh|beam_solids|sin_index)\./.test(n));
    if (firstField < 0 || firstManifest > firstField) fail(`a manifest must ship before the first field: ${names.join(", ")}`);
    if (names[names.length - 2] !== "fea.manifest.json") fail(`the final manifest ships last but for its stamp: ${names.join(", ")}`);
    const final = manifests[manifests.length - 1];
    if (final.preliminary) fail("the last manifest is still preliminary");
    if (!Array.isArray(final.baked_steps) || final.baked_steps.length !== 1) fail(`baked_steps ${JSON.stringify(final.baked_steps)}`);
    const lazy = (final.combination_steps || []).filter((e) => e.stored);
    if (!lazy.length) fail("no stored case listed to bake on request");
    const combos = (final.combination_steps || []).filter((e) => !e.stored);
    if (!combos.length) fail("the deck's combinations are not listed");
    if (!final.source_index || !names.includes(final.source_index.url)) fail("the record index is not shipped and listed");
    const progress = base.messages.filter((m) => m.type === "progress");
    if (!progress.length || progress[progress.length - 1].message !== "done") fail("no progress reported");

    // ── one stored case on request, opened from the record index ──────────────────
    const entry = lazy[0];
    const indexFile = path.join(outDir, "index", final.source_index.url);
    fs.mkdirSync(path.dirname(indexFile), {recursive: true});
    fs.writeFileSync(indexFile, posts.filter((p) => p.name === final.source_index.url).pop().bytes);
    let caseGets = 0;
    const indexUrl = "http://host/index.bin";
    const one = loadWorkerFeaBake(py, {file: deck, files: {[indexUrl]: indexFile}, keep, onGet: (lo, n) => (caseGets += n)});
    t0 = Date.now();
    const caseOut = JSON.parse(
        await one.run({
            format: "fea_case",
            manifest: JSON.stringify(final),
            caseN: entry.n,
            srcKey: "results/deck.sin",
            indexUrl,
            indexSize: fs.statSync(indexFile).size,
        }),
    );
    console.log(`step ${entry.n} on request: ${one.posts.length} files, ${((Date.now() - t0) / 1000).toFixed(1)}s, ` +
        `${(caseGets / size).toFixed(2)}x the source read`);
    const prefix = `cases/${caseOut.case_dir}/`;
    if (caseOut.already_cached) fail("the case was reported cached");
    if (!one.posts.every((f) => f.name.startsWith(prefix))) fail(`case files outside ${prefix}`);
    if (one.posts[one.posts.length - 1].name !== prefix + "fea.case.json") fail("the overlay must ship last");
    if (caseOut.overlay.case.n !== entry.n || caseOut.overlay.case.recipe_hash !== entry.recipe_hash) fail("overlay of the wrong case");
    // (1 MB pages: on a deck of a few MB any read is the whole file; the Python test bounds it.)
    if (size > (64 << 20) && caseGets > 0.6 * size) fail(`the case opened from the index read ${(caseGets / size).toFixed(2)}x the source`);

    // ── the base bake again, opened from the server's record index ───────────────────
    // The source's OPFS copy gets only the ranges the index says the bake reads (the model tables
    // and the first stored case), downloaded first; the bake opens the SIN from the index.
    let indexedGets = 0;
    const indexed = loadWorkerFeaBake(py, {
        file: deck,
        files: {[indexUrl]: indexFile},
        keep,
        opfsDir: path.join(outDir, "opfs"),
        onGet: (lo, n) => (indexedGets += n),
    });
    t0 = Date.now();
    const again = JSON.parse(
        await indexed.run({
            format: "fea",
            srcKey: "results/deck.sin",
            cacheKey: "results/deck.sin",
            sourceIndex: {url: indexUrl},
        }),
    );
    const logsOf = (b) => b.messages.filter((m) => m.type === "log").map((m) => m.message);
    console.log(`base bake from the server's index: ${again.count} files, ${((Date.now() - t0) / 1000).toFixed(1)}s, ` +
        `${(indexedGets / size).toFixed(2)}x the source read\n  ${logsOf(indexed).filter((m) => m.startsWith("[fea]")).join("\n  ")}`);
    if (!logsOf(indexed).some((m) => /SIN record index: the server's \(\d+ bytes\), \d+ ranges/.test(m))) fail("the server's index was not used");
    if (!logsOf(indexed).some((m) => /opened from the record index: \d+ MB of the \d+ MB source downloaded first$/.test(m))) {
        fail("the planned ranges were not downloaded first");
    }
    const againFinal = indexed.messages
        .filter((m) => m.type === "fea-manifest")
        .map((m) => JSON.parse(Buffer.from(m.bytes).toString("utf8")))
        .pop();
    if (JSON.stringify(againFinal.baked_steps) !== JSON.stringify(final.baked_steps)) fail("the index-opened bake baked other steps");
    const fieldsOf = (m) => (m.fields || []).map((f) => f.name_canonical).sort().join(",");
    if (fieldsOf(againFinal) !== fieldsOf(final)) fail("the index-opened bake has other fields");
    for (const name of ["fea.mesh.glb"]) {
        const a = posts.filter((p) => p.name === name).pop();
        const b = indexed.posts.filter((p) => p.name === name).pop();
        if (!a || !b || Buffer.compare(a.bytes, b.bytes) !== 0) fail(`${name} differs when opened from the index`);
    }
    if (size > (64 << 20) && indexedGets > 0.6 * size) fail(`the base bake opened from the index read ${(indexedGets / size).toFixed(2)}x the source`);

    for (const [dir, files, strip] of [["base", posts, ""], ["case", one.posts, prefix]]) {
        const root = path.join(outDir, dir);
        fs.mkdirSync(root, {recursive: true});
        // The last copy of a name wins (the manifest is shipped several times).
        for (const f of files) fs.writeFileSync(path.join(root, strip ? f.name.slice(strip.length) : f.name), f.bytes);
    }
    fs.writeFileSync(path.join(outDir, "case.json"), JSON.stringify({n: entry.n, case_dir: caseOut.case_dir}));
    console.log(`OK -- lazy SIN bake under Pyodide through the worker's code: mesh + case ${final.baked_steps[0]} first, ` +
        `${lazy.length} stored case(s) and ${combos.length} combination(s) on request; step ${entry.n} baked on request ` +
        `from the record index. Files in ${outDir}`);
})().catch((e) => {
    console.error(e);
    process.exit(1);
});
