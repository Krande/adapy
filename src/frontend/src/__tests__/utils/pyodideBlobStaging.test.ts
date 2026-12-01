// Every blob a worker cell takes or hands back crosses between JS and Python through a MEMFS file
// (pyodide_worker.js stageBlob / takeBlob / takeStagedBlob), never as a converted typed array:
// to_py / to_js / toJs address the wasm heap with a signed 32-bit pointer and throw
// "RangeError: offset is out of bounds" once a long session's heap passes 2 GiB. The Python halves
// are run by tests/core/cadit/test_pyodide_worker_blob_shims.py; this checks the JS halves.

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
  unlink(p: string): void;
};
const helpers = new Function(
  [
    "let blobSeq = 0;",
    declaration("function stageBlob("),
    declaration("function takeBlob("),
    declaration("function blobPath("),
    declaration("function takeStagedBlob("),
    "return {stageBlob, takeBlob, blobPath, takeStagedBlob};",
  ].join("\n"),
)() as {
  stageBlob(fs: FakeFs, path: string, bytes: Uint8Array): number;
  takeBlob(fs: FakeFs, path: string): Uint8Array;
  blobPath(tag: string): string;
  takeStagedBlob(fs: FakeFs, path: string): Uint8Array;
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
    unlink: (p) => {
      if (!files.delete(p)) throw new Error(`ENOENT ${p}`);
    },
  };
}

describe("a worker cell's blob crossing", () => {
  it("stages a fetched blob at the path Python names, and answers its length", () => {
    const fs_ = memfs();
    const blob = new Uint8Array([0x1f, 0x8b, 0, 255, 7]);
    assert.equal(helpers.stageBlob(fs_, "/tmp/_pj_blob", blob), 5);
    assert.deepEqual(fs_.files.get("/tmp/_pj_blob"), blob);
  });

  it("reads back a file Python wrote", () => {
    const fs_ = memfs();
    fs_.writeFile("/tmp/_pj_blob", new Uint8Array([1, 2, 3]));
    assert.deepEqual(
      helpers.takeBlob(fs_, "/tmp/_pj_blob"),
      new Uint8Array([1, 2, 3]),
    );
  });

  it("reads a cell's answer back and removes its file", () => {
    const fs_ = memfs();
    fs_.writeFile("/tmp/_blob_wc_out_1", new Uint8Array([9, 8]));
    assert.deepEqual(
      helpers.takeStagedBlob(fs_, "/tmp/_blob_wc_out_1"),
      new Uint8Array([9, 8]),
    );
    assert.equal(fs_.files.size, 0);
  });

  it("gives each staged answer a path of its own", () => {
    const a = helpers.blobPath("wc_out");
    const b = helpers.blobPath("wc_out");
    assert.notEqual(a, b);
    assert.ok(a.startsWith("/tmp/"));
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
    assert.match(core, /takeStagedBlob\(pyodide\.FS, path\)/);
  });

  for (const fn of [
    "runPluginJob",
    "runCoreJob",
    "runProceduralIo",
    "compileProcedural",
    "runConversion",
    "runConversionStream",
  ]) {
    it(`${fn} converts no blob as a typed array`, () => {
      const body = declaration(`async function ${fn}(`);
      assert.doesNotMatch(body, /\.toJs\(/, "no answer converted with toJs");
      assert.doesNotMatch(
        body,
        /to_js\(/,
        "no blob converted to JS with to_js",
      );
      // A list of keys is a small control value; anything else is a blob.
      for (const m of body.matchAll(/(\w+)\([^()]*\)\.to_py\(\)/g)) {
        assert.match(m[1], /_list_keys$/, `blob converted with to_py: ${m[0]}`);
      }
    });
  }

  for (const fn of [
    "runProceduralIo",
    "compileProcedural",
    "runConversion",
    "runConversionStream",
  ]) {
    it(`${fn} answers its bytes through a staged file`, () => {
      const body = declaration(`async function ${fn}(`);
      assert.match(body, /\$\{BLOB_OUT_PY\}/);
      assert.match(body, /return takeStagedBlob\(pyodide\.FS, outPath\);/);
    });
  }
});
