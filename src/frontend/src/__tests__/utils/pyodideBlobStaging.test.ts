// A storage shim's blob crosses between JS and Python through a MEMFS file (pyodide_worker.js
// stageBlob / takeBlob), never as a converted typed array: to_py / to_js address the wasm heap
// with a signed 32-bit pointer and throw "RangeError: offset is out of bounds" once a long
// session's heap passes 2 GiB. The Python halves are run by
// tests/core/cadit/test_pyodide_worker_blob_shims.py; this checks the JS halves.

import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import { describe, it } from "node:test";

const WORKER = path.resolve(
  import.meta.dirname,
  "../../utils/pyodide/pyodide_worker.js",
);
const src = fs.readFileSync(WORKER, "utf8").replace(/\r\n/g, "\n");

function declaration(head: string): string {
  const start = src.indexOf(head);
  assert.ok(start >= 0, head);
  return src.slice(start, src.indexOf("\n}\n", start) + 3);
}

type FakeFs = {
  files: Map<string, Uint8Array>;
  writeFile(p: string, d: Uint8Array): void;
  readFile(p: string): Uint8Array;
};
const { stageBlob, takeBlob } = new Function(
  `${declaration("function stageBlob(")}\n${declaration("function takeBlob(")}\nreturn {stageBlob, takeBlob};`,
)() as {
  stageBlob(fs: FakeFs, path: string, bytes: Uint8Array): number;
  takeBlob(fs: FakeFs, path: string): Uint8Array;
};

function memfs(): FakeFs {
  const files = new Map<string, Uint8Array>();
  return {
    files,
    writeFile: (p, d) => void files.set(p, new Uint8Array(d)),
    readFile: (p) => {
      const d = files.get(p);
      if (!d) throw new Error(`ENOENT ${p}`);
      return new Uint8Array(d);
    },
  };
}

describe("a storage shim's blob crossing", () => {
  it("stages a fetched blob at the path Python names, and answers its length", () => {
    const fs_ = memfs();
    const blob = new Uint8Array([0x1f, 0x8b, 0, 255, 7]);
    assert.equal(stageBlob(fs_, "/tmp/_pj_blob", blob), 5);
    assert.deepEqual(fs_.files.get("/tmp/_pj_blob"), blob);
  });

  it("reads back a file Python wrote", () => {
    const fs_ = memfs();
    fs_.writeFile("/tmp/_pj_blob", new Uint8Array([1, 2, 3]));
    assert.deepEqual(takeBlob(fs_, "/tmp/_pj_blob"), new Uint8Array([1, 2, 3]));
  });

  it("is how the plugin-job and core-job facades move every blob", () => {
    const plugin = declaration("async function runPluginJob(");
    assert.match(plugin, /stageBlob\(pyodide\.FS, path, bytes\)/);
    assert.match(plugin, /takeBlob\(pyodide\.FS, path\)/);
    const core = declaration("async function runCoreJob(");
    assert.match(
      core,
      /"_cj_get_bytes", \(key, path\) => stageBlob\(pyodide\.FS, path,/,
    );
    for (const cell of [plugin, core]) {
      assert.doesNotMatch(
        cell,
        /_(pj|cj)_get_bytes\(key\)\.to_py\(\)/,
        "no blob converted as a typed array",
      );
      assert.doesNotMatch(
        cell,
        /to_js\(raw\)/,
        "no blob converted as a typed array",
      );
    }
  });
});
