// Runtime stacks on demand (pyodide_worker.js missingRuntimeDep, withRuntimeDeps): a job that
// imports a stack the worker did not install up front (ifcopenshell, lazy in every plugin plan)
// gets it installed and runs again -- run from the worker's own source.

import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import { describe, it } from "node:test";

const WORKER = path.resolve(import.meta.dirname, "../../utils/pyodide/pyodide_worker.js");
const src = fs.readFileSync(WORKER, "utf8").replace(/\r\n/g, "\n");

function declaration(head: string): string {
  const start = src.indexOf(head);
  assert.ok(start >= 0, head);
  const end = head.startsWith("const ") ? src.indexOf(";\n", start) + 2 : src.indexOf("\n}\n", start) + 3;
  return src.slice(start, end);
}

type OnDemand = { install: (dep: string) => Promise<void>; say?: (m: string) => void; stopped?: () => boolean };
const { missingRuntimeDep, withRuntimeDeps } = new Function(
  "log",
  [
    declaration("const RUNTIME_DEP_OF_MODULE"),
    declaration("const PYODIDE_PACKAGE_OF_MODULE"),
    declaration("function missingRuntimeDep("),
    declaration("async function withRuntimeDeps("),
    "return {missingRuntimeDep, withRuntimeDeps};",
  ].join("\n"),
)(() => {}) as {
  missingRuntimeDep: (err: unknown) => string | null;
  withRuntimeDeps: <T>(job: () => Promise<T>, opts: OnDemand) => Promise<T>;
};

// What Pyodide's PythonError carries: the whole traceback as its message.
const traceback = (last: string, chained = "") =>
  new Error(
    `Traceback (most recent call last):\n  File "/lib/python3.13/site-packages/plugin/export.py", line 12, in run\n` +
      `${chained}${last}\n`,
  );

describe("missingRuntimeDep", () => {
  it("names the stack for a module the worker can install, from a Python traceback", () => {
    assert.equal(missingRuntimeDep(traceback("ModuleNotFoundError: No module named 'ifcopenshell'")), "ifcopenshell");
    assert.equal(missingRuntimeDep(traceback("ModuleNotFoundError: No module named 'ifcopenshell.geom'")), "ifcopenshell");
    assert.equal(missingRuntimeDep(traceback("ModuleNotFoundError: No module named 'trimesh'")), "trimesh");
    assert.equal(missingRuntimeDep(traceback("ModuleNotFoundError: No module named 'pyquaternion'")), "pyquaternion");
    assert.equal(missingRuntimeDep("ModuleNotFoundError: No module named \"ifcopenshell\""), "ifcopenshell");
  });

  it("finds it in a chained exception the plugin raised over it", () => {
    const err = traceback(
      "RuntimeError: IFC export failed",
      "ModuleNotFoundError: No module named 'ifcopenshell'\n\nThe above exception was the direct cause of the following exception:\n\n",
    );
    assert.equal(missingRuntimeDep(err), "ifcopenshell");
  });

  // pandas and scipy are left out of every plugin plan until a job imports them (pluginWheels.ts
  // LAZY_PYODIDE_PACKAGES): the Pyodide package to load, by the module that was missing.
  it("names the Pyodide package for a lazy package's module", () => {
    assert.equal(missingRuntimeDep(traceback("ModuleNotFoundError: No module named 'pandas'")), "pandas");
    assert.equal(missingRuntimeDep(traceback("ModuleNotFoundError: No module named 'scipy.optimize'")), "scipy");
    assert.equal(missingRuntimeDep(traceback("ModuleNotFoundError: No module named 'dateutil'")), "python-dateutil");
  });

  it("loads a lazy Pyodide package by name, so a baked one still comes from /wheels/", () => {
    assert.match(declaration("async function ensureRuntimeDep("), /if \(LAZY_PYODIDE_PACKAGES\.has\(dep\)\) return loadPackages\(\[dep\]\);/);
    assert.match(src, /const LAZY_PYODIDE_PACKAGES = new Set\(Object\.values\(PYODIDE_PACKAGE_OF_MODULE\)\);/);
  });

  it("is null for any other failure: a module no stack provides, a plain error, nothing", () => {
    assert.equal(missingRuntimeDep(traceback("ModuleNotFoundError: No module named 'h5py'")), null);
    assert.equal(missingRuntimeDep(traceback("ModuleNotFoundError: No module named 'ifcopenshell_extra'")), null);
    assert.equal(missingRuntimeDep(traceback("ValueError: bad beam")), null);
    assert.equal(missingRuntimeDep(null), null);
    assert.equal(missingRuntimeDep(undefined), null);
  });

  it("knows only the stacks the worker installs on demand", () => {
    assert.match(declaration("const RUNTIME_DEP_OF_MODULE"), /ifcopenshell: "ifcopenshell",\s*trimesh: "trimesh",\s*pyquaternion: "pyquaternion",/);
    assert.match(declaration("async function installRuntimeDepOnDemand("), /await ensureRuntimeDep\(dep\);[\s\S]*invalidate_caches/);
  });
});

describe("withRuntimeDeps", () => {
  const missing = (mod: string) => traceback(`ModuleNotFoundError: No module named '${mod}'`);

  it("runs a job that needs nothing once, and installs nothing", async () => {
    const installs: string[] = [];
    let runs = 0;
    const out = await withRuntimeDeps(async () => (runs++, "glb"), { install: async (d) => void installs.push(d) });
    assert.equal(out, "glb");
    assert.equal(runs, 1);
    assert.deepEqual(installs, []);
  });

  it("installs the missing stack, says so, and runs the job again with a fresh run", async () => {
    const installs: string[] = [];
    const said: string[] = [];
    let installed = false;
    const runs: Array<Map<string, string>> = [];
    const job = async () => {
      // Each run collects its own outputs (runPluginJob's `written`): a failed run delivers nothing.
      const written = new Map<string, string>();
      runs.push(written);
      written.set("model.json", "partial");
      if (!installed) throw missing("ifcopenshell");
      written.set("model.ifc", "ifc");
      return [...written.keys()];
    };
    const out = await withRuntimeDeps(job, {
      install: async (d) => {
        installs.push(d);
        installed = true;
      },
      say: (m) => said.push(m),
    });
    assert.deepEqual(out, ["model.json", "model.ifc"]);
    assert.deepEqual(installs, ["ifcopenshell"]);
    assert.equal(runs.length, 2);
    assert.equal(said.length, 1);
    assert.match(said[0], /Installing ifcopenshell on demand/);
  });

  it("installs each stack at most once: a stack that does not help ends the job with its error", async () => {
    const installs: string[] = [];
    let runs = 0;
    await assert.rejects(
      withRuntimeDeps(
        async () => {
          runs++;
          throw missing("ifcopenshell");
        },
        { install: async (d) => void installs.push(d) },
      ),
      /No module named 'ifcopenshell'/,
    );
    assert.deepEqual(installs, ["ifcopenshell"]);
    assert.equal(runs, 2);
  });

  it("goes on to the next stack a job turns out to need", async () => {
    const have = new Set<string>();
    const installs: string[] = [];
    const out = await withRuntimeDeps(
      async () => {
        for (const m of ["ifcopenshell", "trimesh"]) if (!have.has(m)) throw missing(m);
        return "done";
      },
      {
        install: async (d) => {
          installs.push(d);
          have.add(d);
        },
      },
    );
    assert.equal(out, "done");
    assert.deepEqual(installs, ["ifcopenshell", "trimesh"]);
  });

  it("passes any other failure straight through, and never retries a cancelled job", async () => {
    const installs: string[] = [];
    await assert.rejects(
      withRuntimeDeps(async () => {
        throw new Error("ValueError: bad beam");
      }, { install: async (d) => void installs.push(d) }),
      /bad beam/,
    );
    await assert.rejects(
      withRuntimeDeps(async () => {
        throw missing("ifcopenshell");
      }, { install: async (d) => void installs.push(d), stopped: () => true }),
      /ifcopenshell/,
    );
    assert.deepEqual(installs, []);
  });

  it("a failed install fails the job with the install's error", async () => {
    await assert.rejects(
      withRuntimeDeps(async () => {
        throw missing("ifcopenshell");
      }, {
        install: async () => {
          throw new Error("baked file fetch failed: 404");
        },
      }),
      /baked file fetch failed/,
    );
  });
});

describe("the worker uses it", () => {
  const handler = (type: string) => {
    const start = src.indexOf(`if (data.type === "${type}") {`);
    assert.ok(start >= 0, type);
    return src.slice(start, src.indexOf("\n        return;\n    }\n", start));
  };

  it("wraps the plugin, procedural-engine, procedural-io and core jobs, with the job's progress and kill", () => {
    const calls: Record<string, string> = {
      "run-plugin-job": "runPluginJob(",
      "run-procedural-engine": "runProceduralEngine(",
      "run-procedural-io": "runProceduralIo(",
      "run-core-job": "runCoreJob(",
    };
    for (const [type, call] of Object.entries(calls)) {
      const h = handler(type);
      assert.match(h, /await withRuntimeDeps\(\s*\(\) =>/, type);
      assert.ok(h.includes(call), `${type} calls ${call}`);
      assert.match(h, /onDemandFor\(reqId\),\s*\);/, type);
    }
    const onDemand = declaration("function onDemandFor(");
    assert.match(onDemand, /self\.postMessage\(\{type: "progress", reqId, message, fraction: 0\}\)/);
    assert.match(onDemand, /stopped: \(\) => killRequested\(reqId\)/);
  });

  it("a plugin install (a job's or the prewarm's) installs only the plan's eager stacks", () => {
    const install = declaration("function ensurePluginWheel(");
    assert.match(install, /for \(const dep of plan\.runtime \|\| \[\]\) \{/);
    assert.doesNotMatch(install, /lazyRuntime/);
    assert.doesNotMatch(install, /ensureIfcStack/);
  });

  it("a failed stack install is tried again by the next job, not cached as failed", () => {
    for (const [fn, v] of [
      ["async function ensureIfcStack(", "ifcStackPromise"],
      ["async function ensureTrimesh(", "trimeshPromise"],
      ["async function ensurePyquaternion(", "pyquaternionPromise"],
    ]) {
      assert.match(declaration(fn), new RegExp(`${v}\\.catch\\(\\(\\) => \\{\\s*${v} = null;\\s*\\}\\);`), fn);
    }
  });
});

// The prewarm gives way to a user's job: between its stacks it waits while a job runs, so a job
// posted mid-prewarm installs what it needs and runs before the stacks still to come.
describe("prewarmStacks", () => {
  type Gate = { started(): void; ended(): void; active(): number };
  const make = () => {
    const events: string[] = [];
    const releases: Record<string, () => void> = {};
    const stackDone: Record<string, Promise<void>> = {};
    const PREWARM_STACKS: Record<string, () => Promise<void>> = {};
    for (const name of ["procedural", "sat", "fem"]) {
      PREWARM_STACKS[name] = () => {
        events.push(`start ${name}`);
        stackDone[name] ??= new Promise<void>((r) => (releases[name] = r));
        return stackDone[name].then(() => {
          events.push(`end ${name}`);
        });
      };
    }
    const w = new Function(
      "log",
      "logDone",
      "PREWARM_STACKS",
      [
        declaration("function createJobGate("),
        "const jobGate = createJobGate();",
        "let prewarmStack = null;",
        declaration("async function prewarmStacks("),
        "return {prewarmStacks, jobGate, current: () => prewarmStack};",
      ].join("\n"),
    )(
      (m: string) => events.push(`log ${m}`),
      (_label: string, step: () => Promise<unknown>) => step(),
      PREWARM_STACKS,
    ) as { prewarmStacks: (n: string[]) => Promise<void>; jobGate: Gate; current: () => string | null };
    return { w, events, releases, PREWARM_STACKS };
  };
  const tick = () => new Promise((r) => setTimeout(r, 0));

  it("a job posted mid-prewarm runs before the stacks still to come; the prewarm resumes after it", async () => {
    const { w, events, releases, PREWARM_STACKS } = make();
    const prewarm = w.prewarmStacks(["procedural", "sat", "fem"]);
    await tick();
    assert.equal(w.current(), "procedural");
    // A compile arrives: it needs the procedural stack (joins the install under way) and runs.
    w.jobGate.started();
    const job = (async () => {
      await PREWARM_STACKS.procedural();
      events.push("job ran");
    })();
    releases.procedural();
    await job;
    await tick();
    assert.ok(!events.includes("start sat"), "the sat stack waits for the job");
    assert.ok(events.some((e) => e === "log prewarm: the sat stack waits for the running job"));
    w.jobGate.ended();
    await tick();
    releases.sat();
    await tick();
    releases.fem();
    await prewarm;
    const order = events.filter((e) => !e.startsWith("log"));
    assert.deepEqual(order, ["start procedural", "start procedural", "end procedural", "end procedural", "job ran", "start sat", "end sat", "start fem", "end fem"]);
    assert.equal(w.current(), null);
  });
});
