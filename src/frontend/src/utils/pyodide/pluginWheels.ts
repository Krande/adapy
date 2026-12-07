// What the Pyodide worker installs for a plugin, decided from
// `/wheels/plugin-wheels-manifest.json` alone -- pure, so it can be tested.
//
// The worker (pyodide_worker.js) is a classic worker that the dev server serves
// unbundled, so it cannot import anything. Everything that needs deciding is
// decided here, on the main thread, and handed to the worker in its messages:
// the Pyodide source and lock file at boot, and an install plan per plugin job.
//
// Manifest entry (all but `wheel` optional):
//   {
//     "wheel": "<plugin>-1.0-py3-none-any.whl",
//     "entrypoint": "pkg.module:run",        // plugin job callable
//     "register": "pkg.module:register",     // run once after install
//     "deps": ["adapy", "adacpp", "pandas"], // what the plugin imports in the browser (a heavy
//                                            // runtime stack -- LAZY_RUNTIME_DEPS -- only on first import)
//     "packages": [                          // dependency files baked next to the wheel,
//       {"name": "pandas", "file": "pandas-....whl", "sha256": "<hex>", "source": "pyodide"},
//       {"name": "openpyxl", "file": "openpyxl-....whl", "sha256": "<hex>", "source": "wheel"}
//     ],
//     "gate": "<plugin access gate>",        // prewarm only where this gate is open
//     "capabilities": ["<pool>"]             // the worker pools whose core jobs it serves here
//   }
// plus, once per manifest, an optional staged Pyodide runtime:
//   "pyodide": {"version": "0.29.4", "index_url": "/wheels/pyodide/"}
// and optional baked wheels for the worker's own stacks:
//   "runtime": {"trimesh": {"file": "trimesh-....whl", "sha256": "<hex>"}, "pyquaternion": {...},
//               "ifcopenshell": {"file": "ifcopenshell-...-pyodide_2025_0_wasm32.whl", "sha256": "<hex>",
//                                "depends": ["isodate", "lark"],          // baked runtime stacks, first
//                                "pyodide": ["shapely", "python-dateutil"], // lock packages, by name
//                                "packages": [{..., "source": "pyodide"}]}} // their baked lock files
//
// `source: "pyodide"` files are Pyodide's own packages (same file, same sha256 as
// its lock file). The worker loads them BY NAME with the lock pointed at the
// baked file, so Pyodide still resolves their dependencies and shared libraries
// and checks the hash. `source: "wheel"` files are other wheels, installed in
// the listed order with micropip (deps=False) after a sha256 check. Whatever a
// plugin lists in `deps` and nothing bakes comes from Pyodide's index or PyPI,
// as before: a deployment that bakes nothing behaves exactly as without this.

/** The Pyodide release the worker runs. 0.29.4: Python 3.13 + emscripten 4.0.9
 * + native wasm-EH, the ABI the adacpp wheel (cp313/pyodide_2025_0) and the
 * ifcopenshell wasm wheel target. Keep in lockstep with adacpp's
 * tools/build_wheel.py tags + pixi.toml. Build tooling that bakes Pyodide
 * packages reads this constant. */
export const PYODIDE_VERSION = "0.29.4";

export const DEFAULT_PYODIDE_INDEX_URL = `https://cdn.jsdelivr.net/pyodide/v${PYODIDE_VERSION}/full/`;

export const PLUGIN_WHEELS_DIR = "/wheels/";
export const PLUGIN_WHEELS_MANIFEST_URL = "/wheels/plugin-wheels-manifest.json";

export type BakedSource = "pyodide" | "wheel";

export interface BakedPackage {
    /** Normalised distribution name (PEP 503). */
    name: string;
    /** File name under /wheels/. */
    file: string;
    sha256?: string;
    source: BakedSource;
}

export interface PluginWheelEntry {
    wheel: string;
    entrypoint?: string;
    register?: string;
    deps?: string[];
    packages?: BakedPackage[];
    sha256?: string;
    gate?: string;
    /** The worker capabilities (pools) whose core jobs this wheel serves in the browser: a clash
     * checker or a connection spec it registers runs on that pool on a worker, and a browser run
     * of such a job installs this wheel first (`pluginsForCapability`). */
    capabilities?: string[];
}

export interface StagedPyodide {
    version?: string;
    index_url: string;
}

export interface PluginWheelsManifest {
    plugins: Record<string, PluginWheelEntry>;
    pyodide?: StagedPyodide;
    /** Baked wheels for the worker's own stacks (see BAKEABLE_RUNTIME_DEPS). */
    runtime?: Partial<Record<BakeableRuntimeDep, RuntimeWheel>>;
}

/** A baked runtime stack, and what it needs installed first: other baked runtime stacks
 * (`depends`, e.g. ifcopenshell's isodate and lark) and packages of Pyodide's lock loaded by
 * name (`pyodide`), whose files may be baked with it (`packages`, redirected by the lock). */
export interface RuntimeWheel extends BakedPackage {
    depends?: BakeableRuntimeDep[];
    pyodide?: string[];
    packages?: BakedPackage[];
}

/** Deps the worker installs through its own stacks rather than by name. */
export type RuntimeDep = "adapy" | "adacpp" | "ifcopenshell" | "trimesh" | "pyquaternion";

const RUNTIME_DEPS: Record<string, RuntimeDep> = {
    adapy: "adapy",
    "ada-py": "adapy",
    adacpp: "adacpp",
    "ada-cpp": "adacpp",
    // gmsh has no wheel of its own in the browser: the adacpp Pyodide wheel links
    // gmsh into its extension (one OCCT for both) and ships gmsh's Python API as
    // the top-level `gmsh` module. A plugin that meshes names `gmsh`, and gets the
    // adacpp stack; PyPI's gmsh is a native build Pyodide cannot load.
    gmsh: "adacpp",
    ifcopenshell: "ifcopenshell",
    trimesh: "trimesh",
    pyquaternion: "pyquaternion",
};

/** Runtime stacks too heavy to install before a plugin is known to use them. A plugin that
 * names one in `deps` gets it on demand: the worker installs it the first time the plugin's
 * code imports it (a job, or its register hook, that fails with `ModuleNotFoundError` for it
 * is run again once it is installed -- pyodide_worker.js withRuntimeDeps), never ahead of the
 * job and never in the background prewarm. ifcopenshell is tens of MB with its dependencies,
 * and most jobs of a plugin that lists it (a procedural model's compile) never import it. */
export const LAZY_RUNTIME_DEPS: ReadonlySet<RuntimeDep> = new Set<RuntimeDep>(["ifcopenshell"]);

/** Pyodide packages too heavy to load before a plugin is known to use them, each with the
 * packages Pyodide loads only for it. pandas (with numpy, python-dateutil, pytz, six) and scipy
 * are ~21 MB of wheels whose unpack and link hold the worker for a long time on a slow machine,
 * and a procedural model's compile imports neither (pm-engine reads Excel with pandas, and
 * simulates with scipy, inside the functions that do it). A plugin that names one gets it the
 * way it gets ifcopenshell: the job (or register hook) that fails with ModuleNotFoundError for
 * it has it loaded and runs again (pyodide_worker.js PYODIDE_PACKAGE_OF_MODULE, which must name
 * the same packages). A satellite stays eager when the plugin names it directly. */
export const LAZY_PYODIDE_PACKAGES: Readonly<Record<string, readonly string[]>> = {
    pandas: ["python-dateutil", "pytz", "six"],
    scipy: [],
};

/** Whether Pyodide package `name` waits for first use, for a plugin whose direct deps are
 * `direct` and whose packages (deps and baked) are `present` (normalised names): a lazy package
 * always does, a satellite of one the plugin has does unless the plugin names it directly. */
export function isLazyPyodidePackage(name: string, direct: ReadonlySet<string>, present: ReadonlySet<string>): boolean {
    const n = normalizeName(name);
    if (n in LAZY_PYODIDE_PACKAGES) return true;
    if (direct.has(n)) return false;
    return Object.entries(LAZY_PYODIDE_PACKAGES).some(([pkg, satellites]) => present.has(pkg) && satellites.includes(n));
}

/** The worker's stacks that are a single pure wheel, which a build may bake next
 * to the plugin wheels (manifest `runtime`: {"trimesh": {"file", "sha256"}}).
 * Baked, the worker installs that file (deps=False; numpy, their only
 * dependency, is loaded at boot) instead of asking PyPI at run time. */
export const BAKEABLE_RUNTIME_DEPS = ["trimesh", "pyquaternion", "et-xmlfile", "openpyxl", "isodate", "lark", "ifcopenshell"] as const;
export type BakeableRuntimeDep = (typeof BAKEABLE_RUNTIME_DEPS)[number];

/** Deps that are loaded from Pyodide's own index by name when nothing bakes them
 * (everything else unbaked goes through micropip, which also knows the index). */
const PYODIDE_INDEX_DEPS = new Set(["pydantic", "h5py", "sqlite3", "scipy", "pillow", "numpy"]);

/** PEP 503 name normalisation; Pyodide's lock keys use the same form. */
export function normalizeName(name: string): string {
    return String(name).trim().toLowerCase().replace(/[-_.]+/g, "-");
}

/** The distribution name a package file carries: the first `-` field of a wheel
 * (PEP 427) or of a Pyodide shared-library zip (`libopenblas-0.3.26.zip`). */
export function distNameOfFile(file: string): string {
    const base = String(file).split("/").pop() ?? "";
    return normalizeName(base.split("-")[0] ?? "");
}

const SAFE_FILE = /^[A-Za-z0-9][A-Za-z0-9._+-]*\.(whl|zip|tar)$/;
const SHA256 = /^[0-9a-f]{64}$/;

/** One `packages` item: a file name (installed as a wheel) or an object. Files
 * must be plain names under /wheels/ -- no paths, no URLs. */
export function parseBakedPackage(raw: unknown): BakedPackage {
    const obj = typeof raw === "string" ? {file: raw} : (raw as Record<string, unknown> | null);
    if (!obj || typeof obj !== "object") throw new Error(`baked package ${JSON.stringify(raw)} is not a file name or object`);
    const file = String(obj.file ?? "").trim();
    if (!SAFE_FILE.test(file)) throw new Error(`baked package file ${JSON.stringify(obj.file)} is not a plain file name`);
    const sha = obj.sha256 === undefined || obj.sha256 === null ? undefined : String(obj.sha256).trim().toLowerCase();
    if (sha !== undefined && !SHA256.test(sha)) throw new Error(`baked package ${file}: sha256 is not 64 hex digits`);
    const source: BakedSource = obj.source === "pyodide" ? "pyodide" : "wheel";
    if (source === "wheel" && !file.endsWith(".whl")) throw new Error(`baked package ${file}: only wheels install outside Pyodide's lock`);
    const name = normalizeName(typeof obj.name === "string" && obj.name.trim() ? obj.name : distNameOfFile(file));
    return {name, file, sha256: sha, source};
}

/** Validate a parsed manifest. Bad entries are dropped with a reason rather
 * than failing every plugin; a bad `packages` item drops only that item. */
export function parsePluginWheelsManifest(
    raw: unknown,
    warn: (msg: string) => void = () => {},
): PluginWheelsManifest {
    const out: PluginWheelsManifest = {plugins: {}};
    const doc = raw && typeof raw === "object" ? (raw as Record<string, unknown>) : {};
    const plugins = doc.plugins && typeof doc.plugins === "object" ? (doc.plugins as Record<string, unknown>) : {};
    for (const [id, value] of Object.entries(plugins)) {
        const e = value && typeof value === "object" ? (value as Record<string, unknown>) : null;
        if (!e || typeof e.wheel !== "string" || !e.wheel.trim()) {
            warn(`plugin-wheels-manifest: "${id}" has no wheel; ignored`);
            continue;
        }
        const entry: PluginWheelEntry = {wheel: e.wheel.trim()};
        if (typeof e.entrypoint === "string" && e.entrypoint) entry.entrypoint = e.entrypoint;
        if (typeof e.register === "string" && e.register) entry.register = e.register;
        if (typeof e.gate === "string" && e.gate.trim()) entry.gate = e.gate.trim().toLowerCase();
        const caps = typeof e.capabilities === "string" ? [e.capabilities] : Array.isArray(e.capabilities) ? e.capabilities : [];
        const capList = caps.filter((c): c is string => typeof c === "string" && !!c.trim()).map((c) => c.trim().toLowerCase());
        if (capList.length) entry.capabilities = [...new Set(capList)];
        if (typeof e.sha256 === "string" && SHA256.test(e.sha256.toLowerCase())) entry.sha256 = e.sha256.toLowerCase();
        if (Array.isArray(e.deps)) entry.deps = e.deps.filter((d): d is string => typeof d === "string" && !!d.trim());
        if (Array.isArray(e.packages)) {
            const pkgs: BakedPackage[] = [];
            for (const item of e.packages) {
                try {
                    pkgs.push(parseBakedPackage(item));
                } catch (err) {
                    warn(`plugin-wheels-manifest: "${id}": ${err instanceof Error ? err.message : String(err)}; ignored`);
                }
            }
            entry.packages = pkgs;
        }
        out.plugins[id] = entry;
    }
    const p = doc.pyodide && typeof doc.pyodide === "object" ? (doc.pyodide as Record<string, unknown>) : null;
    if (p && typeof p.index_url === "string" && p.index_url.trim()) {
        out.pyodide = {index_url: p.index_url.trim(), ...(typeof p.version === "string" ? {version: p.version} : {})};
    }
    const rt = doc.runtime && typeof doc.runtime === "object" ? (doc.runtime as Record<string, unknown>) : null;
    if (rt) {
        const runtime: Partial<Record<BakeableRuntimeDep, RuntimeWheel>> = {};
        const asBakeable = (n: unknown) => BAKEABLE_RUNTIME_DEPS.find((d) => d === normalizeName(String(n)));
        for (const [name, item] of Object.entries(rt)) {
            const dep = asBakeable(name);
            if (!dep) {
                warn(`plugin-wheels-manifest: runtime "${name}" is not a stack the worker can take baked; ignored`);
                continue;
            }
            try {
                const obj: Record<string, unknown> = typeof item === "string" ? {file: item} : ((item as Record<string, unknown>) ?? {});
                const pkg: RuntimeWheel = parseBakedPackage({file: obj?.file, sha256: obj?.sha256, source: "wheel"});
                if (pkg.name !== dep) throw new Error(`${pkg.file} is not a ${dep} wheel`);
                if (Array.isArray(obj.depends)) {
                    const depends = obj.depends.map(asBakeable).filter((d): d is BakeableRuntimeDep => !!d && d !== dep);
                    if (depends.length) pkg.depends = depends;
                }
                if (Array.isArray(obj.pyodide)) {
                    const names = obj.pyodide.filter((n): n is string => typeof n === "string" && !!n.trim()).map(normalizeName);
                    if (names.length) pkg.pyodide = names;
                }
                if (Array.isArray(obj.packages)) {
                    const pkgs = obj.packages
                        .map((p) => parseBakedPackage(p))
                        .filter((p) => p.source === "pyodide");
                    if (pkgs.length) pkg.packages = pkgs;
                }
                runtime[dep] = pkg;
            } catch (err) {
                warn(`plugin-wheels-manifest: runtime "${name}": ${err instanceof Error ? err.message : String(err)}; ignored`);
            }
        }
        if (Object.keys(runtime).length > 0) out.runtime = runtime;
    }
    return out;
}

/** A runtime wheel as the worker's boot config carries it. */
export interface BootRuntimeWheel {
    file: string;
    sha256?: string;
    /** Baked runtime stacks to install first. */
    depends?: string[];
    /** Pyodide lock packages to load by name first. */
    pyodide?: string[];
}

/** The baked runtime wheels the worker boots with: {name: {file, sha256?, depends?, pyodide?}}. */
export function bakedRuntimeWheels(manifest: PluginWheelsManifest): Record<string, BootRuntimeWheel> {
    const out: Record<string, BootRuntimeWheel> = {};
    for (const [name, pkg] of Object.entries(manifest.runtime ?? {})) {
        if (!pkg) continue;
        out[name] = {
            file: pkg.file,
            ...(pkg.sha256 ? {sha256: pkg.sha256} : {}),
            ...(pkg.depends?.length ? {depends: [...pkg.depends]} : {}),
            ...(pkg.pyodide?.length ? {pyodide: [...pkg.pyodide]} : {}),
        };
    }
    return out;
}

let cachedManifest: Promise<PluginWheelsManifest> | null = null;

/** Fetch and cache the manifest. `{plugins: {}}` when nothing is baked (a
 * standalone viewer answers 404) or it cannot be read. */
export function loadPluginWheelsManifest(
    fetchImpl: typeof fetch = fetch,
    forceReload = false,
): Promise<PluginWheelsManifest> {
    if (!cachedManifest || forceReload) {
        cachedManifest = (async () => {
            try {
                const resp = await fetchImpl(PLUGIN_WHEELS_MANIFEST_URL, {cache: "no-store"});
                if (!resp.ok) return {plugins: {}};
                return parsePluginWheelsManifest(await resp.json(), (m) => console.warn(m));
            } catch {
                return {plugins: {}};
            }
        })();
    }
    return cachedManifest;
}

/** What the worker does to make one plugin importable, in this order. */
export interface PluginInstallPlan {
    id: string;
    wheel: string;
    wheelSha256?: string;
    entrypoint?: string;
    register?: string;
    /** The worker's own stacks installed with the plugin (adapy runtime, adacpp, trimesh, ...). */
    runtime: RuntimeDep[];
    /** The worker's own stacks the plugin may import, installed only when it does
     * (LAZY_RUNTIME_DEPS: ifcopenshell). Informational for the worker, which installs any stack
     * it can provide on demand. */
    lazyRuntime: RuntimeDep[];
    /** Loaded by name from Pyodide's index; baked ones are redirected to /wheels/ by the lock. */
    pyodidePackages: string[];
    /** Pyodide packages the plugin may import, loaded only when it does (LAZY_PYODIDE_PACKAGES:
     * pandas, scipy, and the packages only they need). Informational for the worker, which
     * loads them on demand (pyodide_worker.js PYODIDE_PACKAGE_OF_MODULE). */
    lazyPyodidePackages: string[];
    /** Baked non-Pyodide wheels, installed in order with deps=False. */
    bakedWheels: BakedPackage[];
    /** Unbaked deps for micropip (Pyodide's index, then PyPI). */
    micropip: string[];
}

function planOne(id: string, entry: PluginWheelEntry, siblings: (dep: string) => boolean): {
    plan: PluginInstallPlan;
    siblingDeps: string[];
} {
    const baked = entry.packages ?? [];
    const bakedNames = new Set(baked.map((p) => p.name));
    const runtime: RuntimeDep[] = [];
    const lazyRuntime: RuntimeDep[] = [];
    const pyodidePackages: string[] = [];
    const lazyPyodidePackages: string[] = [];
    const micropip: string[] = [];
    const siblingDeps: string[] = [];
    const push = <T>(list: T[], v: T) => {
        if (!list.includes(v)) list.push(v);
    };
    const direct = new Set((entry.deps ?? []).map(normalizeName));
    const present = new Set([...direct, ...baked.map((p) => normalizeName(p.name))]);
    const isLazy = (name: string) => isLazyPyodidePackage(name, direct, present);
    for (const pkg of baked) {
        if (pkg.source === "pyodide") push(isLazy(pkg.name) ? lazyPyodidePackages : pyodidePackages, pkg.name);
    }
    for (const dep of entry.deps ?? []) {
        const n = normalizeName(dep);
        if (RUNTIME_DEPS[n]) push(LAZY_RUNTIME_DEPS.has(RUNTIME_DEPS[n]) ? lazyRuntime : runtime, RUNTIME_DEPS[n]);
        else if (siblings(dep)) push(siblingDeps, dep);
        else if (bakedNames.has(n)) continue;
        else if (isLazy(n)) push(lazyPyodidePackages, dep);
        else if (PYODIDE_INDEX_DEPS.has(n)) push(pyodidePackages, dep);
        else push(micropip, dep);
    }
    return {
        plan: {
            id,
            wheel: entry.wheel,
            ...(entry.sha256 ? {wheelSha256: entry.sha256} : {}),
            ...(entry.entrypoint ? {entrypoint: entry.entrypoint} : {}),
            ...(entry.register ? {register: entry.register} : {}),
            runtime,
            lazyRuntime,
            pyodidePackages,
            lazyPyodidePackages,
            bakedWheels: baked.filter((p) => p.source === "wheel"),
            micropip,
        },
        siblingDeps,
    };
}

/** The plans that make `pluginId` importable: plugins it depends on (other
 * manifest entries named in `deps`) first, itself last. */
export function planPluginInstall(manifest: PluginWheelsManifest, pluginId: string): PluginInstallPlan[] {
    const plugins = manifest.plugins ?? {};
    const out: PluginInstallPlan[] = [];
    const done = new Set<string>();
    const visit = (id: string, stack: string[]) => {
        if (done.has(id)) return;
        if (stack.includes(id)) throw new Error(`Circular plugin wheel dependency: ${[...stack, id].join(" -> ")}`);
        const entry = plugins[id];
        if (!entry) throw new Error(`No browser wheel registered in plugin-wheels-manifest.json for "${id}"`);
        const {plan, siblingDeps} = planOne(id, entry, (dep) => dep !== id && dep in plugins);
        for (const dep of siblingDeps) visit(dep, [...stack, id]);
        done.add(id);
        out.push(plan);
    };
    visit(pluginId, []);
    return out;
}

/** Plans for several plugins, each plugin once, dependencies first. */
export function planPluginsInstall(manifest: PluginWheelsManifest, pluginIds: readonly string[]): PluginInstallPlan[] {
    const seen = new Set<string>();
    const out: PluginInstallPlan[] = [];
    for (const id of pluginIds) {
        for (const plan of planPluginInstall(manifest, id)) {
            if (seen.has(plan.id)) continue;
            seen.add(plan.id);
            out.push(plan);
        }
    }
    return out;
}

/** The manifest plugins that serve `capability`'s core jobs in the browser (listed under the
 * capability's name, or naming it in their `capabilities`), in manifest order; none for a job
 * with no capability (core's own). */
export function pluginsForCapability(manifest: PluginWheelsManifest, capability: string | null | undefined): string[] {
    const cap = String(capability ?? "").trim().toLowerCase();
    if (!cap) return [];
    // A wheel listed under the capability's own name serves it too -- the convention an asset
    // builder's entry follows (its plugin id is its build capability).
    return Object.entries(manifest.plugins ?? {})
        .filter(([id, entry]) => normalizeName(id) === normalizeName(cap) || entry.capabilities?.includes(cap))
        .map(([id]) => id);
}

/** Every baked Pyodide package across the manifest (the plugins' and the runtime stacks'), once
 * per name. */
export function bakedPyodidePackages(manifest: PluginWheelsManifest): BakedPackage[] {
    const byName = new Map<string, BakedPackage>();
    const lists = [
        ...Object.values(manifest.plugins ?? {}).map((e) => e.packages ?? []),
        ...Object.values(manifest.runtime ?? {}).map((r) => r?.packages ?? []),
    ];
    for (const list of lists) {
        for (const pkg of list) {
            if (pkg.source === "pyodide" && !byName.has(pkg.name)) byName.set(pkg.name, pkg);
        }
    }
    return [...byName.values()];
}

export interface PyodideSource {
    /** Absolute index URL ending in "/". */
    indexURL: string;
    /** "runtime" (window.PYODIDE_INDEX_URL), "staged" (manifest), "default" (jsDelivr). */
    origin: "runtime" | "staged" | "default";
}

function absoluteDir(url: string, base: string): string {
    const abs = new URL(url, base).href;
    return abs.endsWith("/") ? abs : `${abs}/`;
}

/** Where Pyodide loads from: the deployment's runtime setting, else a runtime the
 * build staged next to the wheels (only for this worker's Pyodide version), else
 * jsDelivr. `pageUrl` resolves origin-relative values. */
export function resolvePyodideSource(
    runtimeIndexUrl: string | null | undefined,
    manifest: PluginWheelsManifest,
    pageUrl: string,
    warn: (msg: string) => void = () => {},
): PyodideSource {
    const configured = (runtimeIndexUrl ?? "").trim();
    if (configured) return {indexURL: absoluteDir(configured, pageUrl), origin: "runtime"};
    const staged = manifest.pyodide;
    if (staged?.index_url) {
        if (!staged.version || staged.version === PYODIDE_VERSION) {
            return {indexURL: absoluteDir(staged.index_url, pageUrl), origin: "staged"};
        }
        warn(`staged Pyodide ${staged.version} is not ${PYODIDE_VERSION}; loading Pyodide from ${DEFAULT_PYODIDE_INDEX_URL}`);
    }
    return {indexURL: DEFAULT_PYODIDE_INDEX_URL, origin: "default"};
}

interface LockPackage {
    file_name?: string;
    sha256?: string;
    [k: string]: unknown;
}

/** Pyodide's pyodide-lock.json, as far as the viewer reads it. */
export interface PyodideLock {
    packages?: Record<string, LockPackage>;
    [k: string]: unknown;
}

/** A staged runtime (resolvePyodideSource "staged") is used only when its lock file can be read:
 * the image build checks the files are there, but a deployment can still lack them (a proxy
 * rule, a partial copy), and without them the worker would not boot at all. Then Pyodide loads
 * from the CDN, as if nothing were staged. Any other source is returned as it is, unread.
 * `lock` is the staged lock when it was read (the boot reuses it), else null. */
export async function checkStagedPyodide(
    source: PyodideSource,
    readLock: (indexURL: string) => Promise<PyodideLock>,
    warn: (msg: string) => void = () => {},
): Promise<{source: PyodideSource; lock: PyodideLock | null}> {
    if (source.origin !== "staged") return {source, lock: null};
    try {
        return {source, lock: await readLock(source.indexURL)};
    } catch (err) {
        warn(
            `staged Pyodide at ${source.indexURL} not usable (${err instanceof Error ? err.message : String(err)}); ` +
                `loading Pyodide from ${DEFAULT_PYODIDE_INDEX_URL}`,
        );
        return {source: {indexURL: DEFAULT_PYODIDE_INDEX_URL, origin: "default"}, lock: null};
    }
}

export interface LockPatch<L> {
    lock: L;
    redirected: string[];
    skipped: Array<{name: string; reason: string}>;
}

/** Point Pyodide's lock file at the baked copies of its packages. A package is
 * redirected only when the lock names it with the same sha256 as the baked file
 * (so Pyodide's own integrity check still holds); anything else keeps loading
 * from the index. The input lock is not modified. */
export function patchPyodideLock<L extends {packages?: Record<string, LockPackage>}>(
    lock: L,
    baked: readonly BakedPackage[],
    wheelsBaseUrl: string,
): LockPatch<L> {
    const packages = {...(lock.packages ?? {})};
    const redirected: string[] = [];
    const skipped: Array<{name: string; reason: string}> = [];
    const base = wheelsBaseUrl.endsWith("/") ? wheelsBaseUrl : `${wheelsBaseUrl}/`;
    for (const pkg of baked) {
        if (pkg.source !== "pyodide") continue;
        const entry = packages[pkg.name];
        if (!entry) {
            skipped.push({name: pkg.name, reason: "not in Pyodide's lock file"});
            continue;
        }
        if (!pkg.sha256) {
            skipped.push({name: pkg.name, reason: "no sha256 in the manifest"});
            continue;
        }
        if (String(entry.sha256 ?? "").toLowerCase() !== pkg.sha256) {
            skipped.push({name: pkg.name, reason: "sha256 differs from Pyodide's lock file"});
            continue;
        }
        packages[pkg.name] = {...entry, file_name: `${base}${encodeURIComponent(pkg.file)}`};
        redirected.push(pkg.name);
    }
    return {lock: {...lock, packages}, redirected, skipped};
}

/** Which manifest plugins to install ahead of use: those enabled where the user
 * is, whose plugin-job execution order runs Pyodide before (or without) the
 * worker. Plugins they depend on come with them through their plans. */
export function selectPrewarmPlugins(
    manifest: PluginWheelsManifest,
    deps: {isEnabled: (id: string, entry: PluginWheelEntry) => boolean; order: (id: string) => readonly string[]},
): string[] {
    const out: string[] = [];
    for (const [id, entry] of Object.entries(manifest.plugins ?? {})) {
        if (!deps.isEnabled(id, entry)) continue;
        const order = deps.order(id);
        const py = order.indexOf("pyodide");
        if (py < 0) continue;
        const worker = order.indexOf("worker");
        if (worker >= 0 && worker < py) continue;
        out.push(id);
    }
    return out;
}
