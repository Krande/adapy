// What the Pyodide worker installs for a plugin (utils/pyodide/pluginWheels.ts):
// manifest parsing, the install plan (order and fallbacks), the lock file that
// points Pyodide at baked packages, where Pyodide loads from, and which plugins
// the background prewarm picks.
import assert from "node:assert/strict";
import {readFileSync} from "node:fs";
import {beforeEach, describe, it} from "node:test";

const W = await import("@/utils/pyodide/pluginWheels");
const R = await import("@/plugins/registry");
const A = await import("@/plugins/pluginAccess");
const P = await import("@/services/compute/pluginPrewarm");

const SHA_A = "a".repeat(64);
const SHA_B = "b".repeat(64);
const SHA_C = "c".repeat(64);

const MANIFEST = W.parsePluginWheelsManifest({
    plugins: {
        engine: {
            wheel: "engine_pkg-1.0.0-py3-none-any.whl",
            register: "engine_pkg.viewer:register",
            deps: ["adapy", "adacpp", "pandas", "openpyxl", "numpy", "scipy", "ifcopenshell", "pydantic", "rich"],
            packages: [
                {name: "python-dateutil", file: "python_dateutil-2.9.0.post0-py2.py3-none-any.whl", sha256: SHA_A, source: "pyodide"},
                {name: "pandas", file: "pandas-2.3.3-cp313-cp313-pyemscripten_2025_0_wasm32.whl", sha256: SHA_B, source: "pyodide"},
                {name: "scipy", file: "scipy-1.14.1-cp313-cp313-pyemscripten_2025_0_wasm32.whl", sha256: SHA_C, source: "pyodide"},
                {name: "et-xmlfile", file: "et_xmlfile-2.0.0-py3-none-any.whl", sha256: SHA_A, source: "wheel"},
                {name: "openpyxl", file: "openpyxl-3.1.5-py2.py3-none-any.whl", sha256: SHA_B, source: "wheel"},
            ],
        },
        surface: {wheel: "surface_pkg-2.0.0-py3-none-any.whl", deps: ["adapy", "pydantic"]},
        job: {
            wheel: "job_pkg-3.0.0-py3-none-any.whl",
            entrypoint: "job_pkg.run:main",
            deps: ["adapy", "surface", "typer"],
            gate: "Job-Gate",
        },
    },
});

describe("parsePluginWheelsManifest", () => {
    it("keeps valid entries and normalises names, gates and hashes", () => {
        const engine = MANIFEST.plugins.engine;
        assert.equal(engine.packages?.length, 5);
        assert.equal(engine.packages?.[0].name, "python-dateutil");
        assert.equal(MANIFEST.plugins.job.gate, "job-gate");
    });

    it("drops an entry without a wheel and a package that is a path, a URL or a bad hash", () => {
        const warnings: string[] = [];
        const m = W.parsePluginWheelsManifest(
            {
                plugins: {
                    nowheel: {deps: ["adapy"]},
                    p: {
                        wheel: "p-1-py3-none-any.whl",
                        packages: [
                            "../escape-1.0-py3-none-any.whl",
                            "https://example.invalid/x-1.0-py3-none-any.whl",
                            {file: "y-1.0-py3-none-any.whl", sha256: "nothex"},
                            {file: "libfoo-1.0.zip"},
                            "z_pkg-1.0-py3-none-any.whl",
                        ],
                    },
                },
            },
            (m) => warnings.push(m),
        );
        assert.deepEqual(Object.keys(m.plugins), ["p"]);
        // A plain string is a wheel installed outside the lock; its name comes from the file.
        assert.deepEqual(m.plugins.p.packages, [{name: "z-pkg", file: "z_pkg-1.0-py3-none-any.whl", sha256: undefined, source: "wheel"}]);
        assert.equal(warnings.length, 5);
    });

    it("takes baked wheels for the worker's pure-Python stacks, and nothing else, under runtime", () => {
        const warnings: string[] = [];
        const m = W.parsePluginWheelsManifest(
            {
                plugins: {},
                runtime: {
                    trimesh: {file: "trimesh-5.1.0-py3-none-any.whl", sha256: SHA_A},
                    pyquaternion: "pyquaternion-0.9.9-py3-none-any.whl",
                    adacpp: {file: "ada_cpp-1.0-cp313-cp313-pyodide_2025_0_wasm32.whl"},
                    Trimesh_: {file: "../trimesh-5.1.0-py3-none-any.whl"},
                },
            },
            (msg) => warnings.push(msg),
        );
        assert.deepEqual(W.bakedRuntimeWheels(m), {
            trimesh: {file: "trimesh-5.1.0-py3-none-any.whl", sha256: SHA_A},
            pyquaternion: {file: "pyquaternion-0.9.9-py3-none-any.whl"},
        });
        // adacpp is not a pure stack; a path is never a baked file.
        assert.equal(warnings.length, 2);
        // A wheel under the wrong name is refused.
        const wrong = W.parsePluginWheelsManifest({plugins: {}, runtime: {trimesh: "numpy-2.0-py3-none-any.whl"}});
        assert.equal(wrong.runtime, undefined);
        assert.deepEqual(W.bakedRuntimeWheels(W.parsePluginWheelsManifest({plugins: {}})), {});
    });

    it("takes a baked IFC stack: its wasm wheel, the stacks it depends on and its lock packages", () => {
        const IFC = "ifcopenshell-0.8.5-cp313-cp313-pyodide_2025_0_wasm32.whl";
        const SHAPELY = "shapely-2.0.7-cp313-cp313-pyemscripten_2025_0_wasm32.whl";
        const warnings: string[] = [];
        const m = W.parsePluginWheelsManifest(
            {
                plugins: {},
                runtime: {
                    isodate: {file: "isodate-0.7.2-py3-none-any.whl", sha256: SHA_A},
                    lark: {file: "lark-1.2.2-py3-none-any.whl", sha256: SHA_B},
                    ifcopenshell: {
                        file: IFC,
                        sha256: SHA_A,
                        depends: ["isodate", "Lark", "numpy", "ifcopenshell"],
                        pyodide: ["shapely", "python_dateutil"],
                        packages: [{name: "shapely", file: SHAPELY, sha256: SHA_B, source: "pyodide"}],
                    },
                },
            },
            (msg) => warnings.push(msg),
        );
        assert.deepEqual(warnings, []);
        // Only baked runtime stacks count as depends (numpy is not one; itself is dropped).
        assert.deepEqual(W.bakedRuntimeWheels(m).ifcopenshell, {
            file: IFC,
            sha256: SHA_A,
            depends: ["isodate", "lark"],
            pyodide: ["shapely", "python-dateutil"],
        });
        // Its lock files are redirected to /wheels/ like a plugin's.
        assert.deepEqual(W.bakedPyodidePackages(m), [{name: "shapely", file: SHAPELY, sha256: SHA_B, source: "pyodide"}]);
    });

    it("the worker installs a baked ifcopenshell without asking an index, else as before", () => {
        const src = readFileSync(new URL("../../utils/pyodide/pyodide_worker.js", import.meta.url), "utf8");
        const start = src.indexOf("async function installIfcopenshell(");
        const body = src.slice(start, src.indexOf("\n}\n", start));
        assert.match(body, /runtimeWheels\.ifcopenshell/);
        assert.match(body, /loadPackages\(baked\.pyodide\)/);
        assert.match(body, /installRuntimeWheel\(dep\)/);
        assert.match(body, /installBakedOnce\(baked\.file, baked\.sha256, "Installing ifcopenshell"\)/);
        assert.match(body, /micropip\.install\("\$\{IFC_WASM_WHEEL\}"\)/);
        assert.match(src, /await ensureTrimesh\(\);\s*await installIfcopenshell\(\);/);
    });

    it("reads nothing from a missing or malformed document", () => {
        assert.deepEqual(W.parsePluginWheelsManifest(null), {plugins: {}});
        assert.deepEqual(W.parsePluginWheelsManifest({plugins: 3}), {plugins: {}});
    });

    it("names a distribution after the first field of its file", () => {
        assert.equal(W.distNameOfFile("python_dateutil-2.9.0-py2.py3-none-any.whl"), "python-dateutil");
        assert.equal(W.distNameOfFile("libopenblas-0.3.26.zip"), "libopenblas");
        assert.equal(W.normalizeName("Typing_Extensions"), "typing-extensions");
    });
});

describe("planPluginInstall", () => {
    it("loads baked Pyodide packages by name, baked wheels in order, and leaves only the unbaked to micropip", () => {
        const [plan] = W.planPluginInstall(MANIFEST, "engine");
        assert.equal(plan.id, "engine");
        assert.deepEqual(plan.runtime, ["adapy", "adacpp"]);
        assert.deepEqual(plan.lazyRuntime, ["ifcopenshell"]);
        // Baked first (in the manifest's order), then index packages nothing baked; pandas, scipy
        // and what only pandas needs wait for first use.
        assert.deepEqual(plan.pyodidePackages, ["numpy", "pydantic"]);
        assert.deepEqual(plan.lazyPyodidePackages, ["python-dateutil", "pandas", "scipy"]);
        assert.deepEqual(plan.bakedWheels.map((p) => p.file), ["et_xmlfile-2.0.0-py3-none-any.whl", "openpyxl-3.1.5-py2.py3-none-any.whl"]);
        // openpyxl is baked, so only rich is left for micropip.
        assert.deepEqual(plan.micropip, ["rich"]);
        assert.equal(plan.register, "engine_pkg.viewer:register");
    });

    it("keeps today's behaviour when nothing is baked, pandas and scipy left for first use", () => {
        const m = W.parsePluginWheelsManifest({
            plugins: {x: {wheel: "x-1-py3-none-any.whl", deps: ["adapy", "pandas", "scipy", "Pillow"]}},
        });
        const [plan] = W.planPluginInstall(m, "x");
        assert.deepEqual(plan.runtime, ["adapy"]);
        assert.deepEqual(plan.pyodidePackages, ["Pillow"]);
        assert.deepEqual(plan.lazyPyodidePackages, ["pandas", "scipy"]);
        assert.deepEqual(plan.micropip, []);
        assert.deepEqual(plan.bakedWheels, []);
    });

    // An engine plugin's plan: a compile loaded six, python-dateutil, pytz, pandas, scipy, numpy
    // and pydantic up front, ~21 MB, and a slow machine's install of them outlasted the watchdog.
    it("leaves pandas, scipy and their satellites out of an engine's plan; a satellite named directly stays", () => {
        const pyodide = (name: string) => ({name, file: `${name}-1-py3-none-any.whl`, source: "pyodide" as const});
        const m = W.parsePluginWheelsManifest({
            plugins: {
                pm: {
                    wheel: "pm-1-py3-none-any.whl",
                    deps: ["adapy", "pandas", "numpy", "scipy", "pydantic"],
                    packages: ["six", "python-dateutil", "pytz", "pandas", "scipy"].map(pyodide),
                },
                tz: {wheel: "tz-1-py3-none-any.whl", deps: ["pandas", "pytz"], packages: [pyodide("pytz"), pyodide("six")]},
            },
        });
        const [pm] = W.planPluginInstall(m, "pm");
        assert.deepEqual(pm.pyodidePackages, ["numpy", "pydantic"]);
        assert.deepEqual(pm.lazyPyodidePackages, ["six", "python-dateutil", "pytz", "pandas", "scipy"]);
        const [tz] = W.planPluginInstall(m, "tz");
        assert.deepEqual(tz.pyodidePackages, ["pytz"], "named directly: eager");
        assert.deepEqual(tz.lazyPyodidePackages, ["six", "pandas"]);
        // Without pandas, six is nobody's satellite.
        assert.equal(W.isLazyPyodidePackage("six", new Set(), new Set(["six"])), false);
    });

    it("the worker loads on demand exactly the packages the plans leave out", () => {
        const worker = readFileSync(new URL("../../utils/pyodide/pyodide_worker.js", import.meta.url), "utf8");
        const decl = /const PYODIDE_PACKAGE_OF_MODULE = \{([^}]*)\}/.exec(worker);
        assert.ok(decl);
        const onDemand = [...decl[1].matchAll(/:\s*"([^"]+)"/g)].map((x) => x[1]).sort();
        const lazy = Object.entries(W.LAZY_PYODIDE_PACKAGES).flatMap(([k, v]) => [k, ...v]).sort();
        assert.deepEqual(onDemand, lazy);
    });

    it("never installs ifcopenshell ahead of use: it is a lazy runtime stack, whoever names it", () => {
        assert.deepEqual([...W.LAZY_RUNTIME_DEPS], ["ifcopenshell"]);
        const m = W.parsePluginWheelsManifest({
            plugins: {
                pm: {wheel: "pm-1-py3-none-any.whl", deps: ["adapy", "IfcOpenShell", "trimesh", "pyquaternion"]},
                plain: {wheel: "plain-1-py3-none-any.whl", deps: ["adapy"]},
            },
        });
        const [pm] = W.planPluginInstall(m, "pm");
        assert.deepEqual(pm.runtime, ["adapy", "trimesh", "pyquaternion"], "the light stacks still install with the plugin");
        assert.deepEqual(pm.lazyRuntime, ["ifcopenshell"]);
        assert.deepEqual(pm.micropip, [], "never through micropip either");
        assert.deepEqual(W.planPluginInstall(m, "plain")[0].lazyRuntime, []);
        // The prewarm's plans are the same plans: nothing in them installs ifcopenshell.
        for (const plan of W.planPluginsInstall(m, ["pm", "plain"])) assert.ok(!plan.runtime.includes("ifcopenshell"), plan.id);
    });

    it("takes gmsh from the adacpp wheel, never from micropip", () => {
        const m = W.parsePluginWheelsManifest({
            plugins: {mesh: {wheel: "mesh-1-py3-none-any.whl", deps: ["adapy", "gmsh", "trimesh"]}},
        });
        const [plan] = W.planPluginInstall(m, "mesh");
        assert.deepEqual(plan.runtime, ["adapy", "adacpp", "trimesh"]);
        assert.deepEqual(plan.micropip, []);
        // Named alongside adacpp, the stack is still installed once.
        const both = W.parsePluginWheelsManifest({plugins: {x: {wheel: "x-1-py3-none-any.whl", deps: ["adacpp", "gmsh"]}}});
        assert.deepEqual(W.planPluginInstall(both, "x")[0].runtime, ["adacpp"]);
    });

    it("installs the plugins a plugin depends on first", () => {
        const plans = W.planPluginInstall(MANIFEST, "job");
        assert.deepEqual(plans.map((p) => p.id), ["surface", "job"]);
        assert.deepEqual(plans[1].micropip, ["typer"]);
        assert.equal(plans[1].entrypoint, "job_pkg.run:main");
    });

    it("lists each plugin once across several", () => {
        const plans = W.planPluginsInstall(MANIFEST, ["job", "surface", "engine"]);
        assert.deepEqual(plans.map((p) => p.id), ["surface", "job", "engine"]);
    });

    it("refuses an unknown plugin and a dependency cycle", () => {
        assert.throws(() => W.planPluginInstall(MANIFEST, "ghost"), /No browser wheel/);
        const cyclic = W.parsePluginWheelsManifest({
            plugins: {a: {wheel: "a-1-py3-none-any.whl", deps: ["b"]}, b: {wheel: "b-1-py3-none-any.whl", deps: ["a"]}},
        });
        assert.throws(() => W.planPluginInstall(cyclic, "a"), /Circular plugin wheel dependency: a -> b -> a/);
    });
});

describe("patchPyodideLock", () => {
    const lock = {
        info: {python: "3.13.2"},
        packages: {
            "python-dateutil": {file_name: "python_dateutil-2.9.0.post0-py2.py3-none-any.whl", sha256: SHA_A, depends: ["six"]},
            pandas: {file_name: "pandas-2.3.3-cp313-cp313-pyemscripten_2025_0_wasm32.whl", sha256: SHA_B},
            scipy: {file_name: "scipy-1.14.1-cp313-cp313-pyemscripten_2025_0_wasm32.whl", sha256: SHA_A},
            numpy: {file_name: "numpy-2.2.5-cp313-cp313-pyemscripten_2025_0_wasm32.whl", sha256: SHA_C},
        },
    };

    it("points matching packages at /wheels/ and leaves the rest on the index", () => {
        const baked = W.bakedPyodidePackages(MANIFEST);
        const patch = W.patchPyodideLock(lock, baked, "https://viewer.example/wheels");
        assert.deepEqual(patch.redirected, ["python-dateutil", "pandas"]);
        assert.deepEqual(patch.skipped, [{name: "scipy", reason: "sha256 differs from Pyodide's lock file"}]);
        assert.equal(
            patch.lock.packages.pandas.file_name,
            "https://viewer.example/wheels/pandas-2.3.3-cp313-cp313-pyemscripten_2025_0_wasm32.whl",
        );
        // Dependencies and everything else in an entry are kept.
        assert.deepEqual(patch.lock.packages["python-dateutil"].depends, ["six"]);
        assert.equal(patch.lock.packages.numpy.file_name, lock.packages.numpy.file_name);
        assert.deepEqual(patch.lock.info, lock.info);
        // The input is not modified.
        assert.equal(lock.packages.pandas.file_name, "pandas-2.3.3-cp313-cp313-pyemscripten_2025_0_wasm32.whl");
    });

    it("skips a package the lock does not have or the manifest gives no hash for", () => {
        const patch = W.patchPyodideLock(
            lock,
            [
                {name: "ghost", file: "ghost-1-py3-none-any.whl", sha256: SHA_A, source: "pyodide"},
                {name: "numpy", file: "numpy-2.2.5-cp313-cp313-pyemscripten_2025_0_wasm32.whl", source: "pyodide"},
            ],
            "/wheels/",
        );
        assert.deepEqual(patch.redirected, []);
        assert.deepEqual(patch.skipped.map((s) => s.name), ["ghost", "numpy"]);
    });
});

describe("resolvePyodideSource", () => {
    const page = "https://viewer.example/app/index.html";

    it("prefers the deployment's setting, made absolute", () => {
        const s = W.resolvePyodideSource("/pyodide/full", {plugins: {}}, page);
        assert.deepEqual(s, {indexURL: "https://viewer.example/pyodide/full/", origin: "runtime"});
    });

    it("uses a runtime staged next to the wheels only for the worker's Pyodide version", () => {
        const staged = {plugins: {}, pyodide: {version: W.PYODIDE_VERSION, index_url: "/wheels/pyodide/"}};
        assert.deepEqual(W.resolvePyodideSource("", staged, page), {
            indexURL: "https://viewer.example/wheels/pyodide/",
            origin: "staged",
        });
        const warnings: string[] = [];
        const old = {plugins: {}, pyodide: {version: "0.1.0", index_url: "/wheels/pyodide/"}};
        assert.equal(W.resolvePyodideSource(null, old, page, (m) => warnings.push(m)).origin, "default");
        assert.equal(warnings.length, 1);
    });

    it("defaults to jsDelivr at the pinned version", () => {
        const s = W.resolvePyodideSource(undefined, {plugins: {}}, page);
        assert.equal(s.indexURL, `https://cdn.jsdelivr.net/pyodide/v${W.PYODIDE_VERSION}/full/`);
        assert.equal(s.origin, "default");
    });
});

describe("checkStagedPyodide", () => {
    const staged = {indexURL: "https://studio.example/wheels/pyodide/", origin: "staged" as const};

    it("uses a staged runtime whose lock file reads, and hands the lock on", async () => {
        const lock = {packages: {numpy: {file_name: "numpy.whl", sha256: "x"}}};
        const asked: string[] = [];
        const r = await W.checkStagedPyodide(staged, async (u) => (asked.push(u), lock));
        assert.deepEqual(r, {source: staged, lock});
        assert.deepEqual(asked, [staged.indexURL]);
    });

    it("falls back to the CDN when the staged runtime is missing", async () => {
        const warnings: string[] = [];
        const r = await W.checkStagedPyodide(staged, async () => Promise.reject(new Error("404 Not Found")), (m) => warnings.push(m));
        assert.deepEqual(r, {source: {indexURL: W.DEFAULT_PYODIDE_INDEX_URL, origin: "default"}, lock: null});
        assert.match(warnings[0], /staged Pyodide at https:\/\/studio\.example\/wheels\/pyodide\/ not usable \(404 Not Found\); loading Pyodide from https:\/\/cdn\.jsdelivr\.net\//);
    });

    it("reads nothing for a runtime or default source", async () => {
        const never = async () => assert.fail("read");
        for (const source of [{indexURL: "https://x/", origin: "runtime" as const}, {indexURL: W.DEFAULT_PYODIDE_INDEX_URL, origin: "default" as const}]) {
            assert.deepEqual(await W.checkStagedPyodide(source, never), {source, lock: null});
        }
    });
});

describe("selectPrewarmPlugins", () => {
    it("takes enabled plugins whose order runs Pyodide before the worker or without it", () => {
        const orders: Record<string, string[]> = {engine: ["pyodide", "worker"], surface: ["worker", "pyodide"], job: ["pyodide"]};
        const ids = W.selectPrewarmPlugins(MANIFEST, {isEnabled: () => true, order: (id) => orders[id]});
        assert.deepEqual(ids, ["engine", "job"]);
        const none = W.selectPrewarmPlugins(MANIFEST, {isEnabled: () => true, order: () => ["native", "worker"]});
        assert.deepEqual(none, []);
        const off = W.selectPrewarmPlugins(MANIFEST, {isEnabled: (id) => id !== "job", order: () => ["pyodide"]});
        assert.deepEqual(off, ["engine", "surface"]);
    });
});

describe("isManifestPluginEnabled", () => {
    beforeEach(() => {
        R.resetRegistry();
        A.resetPluginAccess();
    });

    it("follows a registered plugin's gate, else the entry's own gate, else is on", () => {
        R.registerPlugin({id: "surface", access: "scope"} as never);
        const surface = MANIFEST.plugins.surface;
        const job = MANIFEST.plugins.job;
        const engine = MANIFEST.plugins.engine;
        // Before the scope's answer every gate reads closed.
        assert.equal(P.isManifestPluginEnabled("surface", surface), false);
        assert.equal(P.isManifestPluginEnabled("job", job), false);
        assert.equal(P.isManifestPluginEnabled("engine", engine), true);
        A.setPluginAccess({scope: "shared", enforced: true, enabled: ["job-gate"]}, "shared");
        assert.equal(P.isManifestPluginEnabled("surface", surface), false);
        assert.equal(P.isManifestPluginEnabled("job", job), true);
        A.setPluginAccess({scope: "shared", enforced: true, enabled: ["surface"]}, "shared");
        assert.equal(P.isManifestPluginEnabled("surface", surface), true);
        R.disablePlugin("surface", "threw");
        assert.equal(P.isManifestPluginEnabled("surface", surface), false);
    });
});

describe("selectPrewarmStacks", () => {
    type Order = ReturnType<Parameters<typeof P.selectPrewarmStacks>[0]>;
    const policy = (orders: Record<string, Order>) => (op: string) => orders[op] ?? ["worker"];

    it("prewarms the stacks whose operation runs in Pyodide before the worker, in the prewarm's order", () => {
        const all = policy({procedural_compile: ["pyodide", "worker"], read: ["native", "pyodide", "worker"], fea_bake: ["pyodide"]});
        assert.deepEqual(P.selectPrewarmStacks(all), ["procedural", "sat", "fem"]);
    });

    it("skips the FEA stack when FEA bakes go to the worker first, and everything when nothing runs in the browser", () => {
        const noFea = policy({procedural_compile: ["pyodide", "worker"], read: ["pyodide", "worker"], fea_bake: ["worker", "pyodide"]});
        assert.deepEqual(P.selectPrewarmStacks(noFea), ["procedural", "sat"]);
        assert.deepEqual(P.selectPrewarmStacks(policy({})), []);
        assert.deepEqual(P.selectPrewarmStacks(policy({read: ["native", "worker"]})), [], "native is not Pyodide");
    });

    it("names only stacks the worker can prewarm", () => {
        const worker = readFileSync(new URL("../../utils/pyodide/pyodide_worker.js", import.meta.url), "utf8");
        const block = /const PREWARM_STACKS = \{([\s\S]*?)\n\};/.exec(worker);
        assert.ok(block);
        for (const [stack] of P.PREWARM_STACK_OPERATIONS) assert.match(block[1], new RegExp(`\\n\\s+${stack}: `), stack);
    });
});

describe("startPluginPrewarm", () => {
    it("waits for the server's execution policy before it looks at the manifest", async () => {
        const {useExecutionPolicyStore} = await import("@/state/executionPolicyStore");
        const g = globalThis as unknown as {fetch: typeof fetch};
        const previous = g.fetch;
        let fetched = 0;
        g.fetch = (async () => {
            fetched += 1;
            return {ok: false} as Response;
        }) as typeof fetch;
        useExecutionPolicyStore.setState({policy: null, loaded: false});
        const stop = P.startPluginPrewarm({idle: (cb) => cb()});
        try {
            // Before /api/me answers, the order in hand is the shared default: nothing is chosen by it.
            assert.equal(fetched, 0);
            useExecutionPolicyStore.getState().setPolicy({plugin_job: {"*": ["worker", "pyodide"]}});
            assert.equal(useExecutionPolicyStore.getState().loaded, true);
            assert.equal(fetched, 1);
        } finally {
            stop();
            g.fetch = previous;
            useExecutionPolicyStore.setState({policy: null, loaded: false});
        }
    });
});
