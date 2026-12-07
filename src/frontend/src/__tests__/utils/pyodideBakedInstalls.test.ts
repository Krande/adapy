// A baked file is fetched and installed once per page (pyodide_worker.js installBakedOnce):
// several plugin plans bake the same file (sibling plugins of one engine each carry openpyxl and
// et-xmlfile, and the default engine's ensureOpenpyxl wants them too), and the prefetch leaves out
// what is installed already (plannedFiles) -- run from the worker's own source.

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

type Plan = { id: string; runtime?: string[]; pyodidePackages?: string[]; bakedWheels?: { file: string }[]; wheel?: string };

function load(stageBakedFile: (file: string, sha?: string) => Promise<string>) {
  const installed: string[] = [];
  const api = new Function(
    "stageBakedFile",
    "micropipInstallNoDeps",
    "logDone",
    "pyodideLock",
    "lockFiles",
    "wheelFromManifest",
    "runtimeWheels",
    [
      "let adacppWheelPromise = 1, adapyWheelPromise = 1;",
      declaration("const bakedInstalls"),
      declaration("function installBakedOnce("),
      declaration("const bakedFile ="),
      declaration("async function plannedFiles("),
      "return {installBakedOnce, plannedFiles, bakedInstalls};",
    ].join("\n"),
  )(
    stageBakedFile,
    async (emfs: string) => {
      installed.push(emfs);
    },
    (_label: string, step: () => Promise<unknown>) => step(),
    async () => ({ packages: {} }),
    () => [],
    async () => [],
    { trimesh: { file: "trimesh-4.whl" } },
  ) as {
    installBakedOnce: (file: string, sha?: string) => Promise<void>;
    plannedFiles: (stacks: string[], plans?: Plan[]) => Promise<{ file: string }[]>;
  };
  return { ...api, installed };
}

const OPENPYXL = "openpyxl-3.1.5-py2.py3-none-any.whl";
const ET = "et_xmlfile-2.0.0-py3-none-any.whl";
const enginePlan = (id: string): Plan => ({ id, bakedWheels: [{ file: ET }, { file: OPENPYXL }], wheel: `${id}-1.0-py3-none-any.whl` });

describe("installBakedOnce", () => {
  it("fetches and installs a file four plans bake once, however the asks overlap", async () => {
    const fetched: string[] = [];
    const w = load(async (file) => {
      fetched.push(file);
      await new Promise((r) => setTimeout(r, 5));
      return `emfs:/wheels/${file}`;
    });
    // Two asks while the first is still in flight, then two after it is done.
    await Promise.all([w.installBakedOnce(OPENPYXL), w.installBakedOnce(OPENPYXL)]);
    await w.installBakedOnce(OPENPYXL);
    await w.installBakedOnce(OPENPYXL);
    assert.deepEqual(fetched, [OPENPYXL]);
    assert.deepEqual(w.installed, [`emfs:/wheels/${OPENPYXL}`]);
  });

  it("forgets a failed install, so the next asker tries again", async () => {
    let calls = 0;
    const w = load(async (file) => {
      calls += 1;
      if (calls === 1) throw new Error("dropped download");
      return `emfs:/wheels/${file}`;
    });
    await assert.rejects(w.installBakedOnce(OPENPYXL), /dropped download/);
    await w.installBakedOnce(OPENPYXL);
    assert.equal(calls, 2);
    assert.deepEqual(w.installed, [`emfs:/wheels/${OPENPYXL}`]);
  });
});

describe("plannedFiles", () => {
  it("leaves out the baked files this worker has installed, or is installing", async () => {
    const w = load(async (file) => `emfs:/wheels/${file}`);
    const plans = ["engine", "engine-export"].map(enginePlan);
    const before = (await w.plannedFiles([], plans)).map((f) => f.file);
    assert.ok(before.includes(OPENPYXL));
    await w.installBakedOnce(OPENPYXL);
    await w.installBakedOnce(ET);
    const after = (await w.plannedFiles([], plans)).map((f) => f.file);
    assert.deepEqual(after, ["engine-1.0-py3-none-any.whl", "engine-export-1.0-py3-none-any.whl"]);
  });
});
