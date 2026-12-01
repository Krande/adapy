// The browser SIN bake's record index (pyodide_worker.js buildNativeSinIndex): built by adacpp's
// `adacpp_sin` module over the source's local copy when the module loads and answers, and
// otherwise null -- the bake then walks the file in Pyodide as before. Run from the worker's own
// source, with stand-in modules.

import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import { describe, it } from "node:test";

const WORKER = path.resolve(import.meta.dirname, "../../utils/pyodide/pyodide_worker.js");
const src = fs.readFileSync(WORKER, "utf8").replace(/\r\n/g, "\n");

function declaration(head: string): string {
  const start = src.indexOf(head);
  assert.ok(start >= 0, head);
  return src.slice(start, src.indexOf("\n}\n", start) + 3);
}

type Read = (offset: number, length: number) => Uint8Array;
type Loader = () => Promise<unknown>;
const logged: string[] = [];
const buildNativeSinIndex = new Function(
  "log",
  `${declaration("async function buildNativeSinIndex(")}\nreturn buildNativeSinIndex;`,
)((m: string) => logged.push(m)) as (size: number, read: Read, load: Loader) => Promise<Uint8Array | null>;

const file = new Uint8Array(4096).map((_, i) => i & 0xff);
const read: Read = (o, n) => file.slice(o, o + n);

describe("the browser bake's native SIN record index", () => {
  it("is adacpp_sin's index, read through the local copy", async () => {
    const reads: Array<[number, number]> = [];
    const index = new Uint8Array([65, 83, 73, 88, 1]);
    const mod = {
      buildSinIndex(size: number, r: Read) {
        assert.equal(size, file.length);
        reads.push([0, 16]);
        assert.deepEqual(r(0, 16), file.slice(0, 16));
        return { ok: true, bytes: index };
      },
    };
    logged.length = 0;
    assert.equal(await buildNativeSinIndex(file.length, read, async () => mod), index);
    assert.equal(reads.length, 1);
    assert.match(logged.join("\n"), /^\[fea\] SIN record index: built natively \(adacpp_sin\), 5 bytes in \d+ ms$/);
  });

  it("is null, and the walk builds it, when the module does not load", async () => {
    logged.length = 0;
    assert.equal(await buildNativeSinIndex(file.length, read, () => Promise.reject(new Error("404"))), null);
    assert.match(logged.join("\n"), /^\[fea\] SIN record index: not built natively \(adacpp_sin did not load: Error: 404\); Pyodide builds it$/);
  });

  it("is null for a module without buildSinIndex (an older wasm base)", async () => {
    assert.equal(await buildNativeSinIndex(file.length, read, async () => ({ version: () => "0.49.0" })), null);
    assert.equal(await buildNativeSinIndex(file.length, read, async () => null), null);
  });

  it("is null when the module throws or refuses the file", async () => {
    const throws = { buildSinIndex: () => { throw new Error("read of 16 bytes returned 0"); } };
    assert.equal(await buildNativeSinIndex(file.length, read, async () => throws), null);
    const refuses = { buildSinIndex: () => ({ ok: false, error: "not a SIN" }) };
    assert.equal(await buildNativeSinIndex(file.length, read, async () => refuses), null);
    const empty = { buildSinIndex: () => ({ ok: true, bytes: new Uint8Array(0) }) };
    assert.equal(await buildNativeSinIndex(file.length, read, async () => empty), null);
    assert.ok(logged.some((m) => m.includes("not a SIN")));
  });

  it("the worker builds it from the local copy for a base bake of a .sin only, and hands it to Python", () => {
    assert.match(
      src,
      /if \(cache && job\.format !== "fea_case"\) \{[\s\S]*?await cache\.fill\([\s\S]*?if \(ext === "sin"\) \{[\s\S]*?await buildNativeSinIndex\(total, cache\.read\)/,
    );
    assert.match(src, /pyodide\.globals\.set\("_wcs_native_index", pyOpt\(nativeIndexPath\)\);/);
    assert.match(src, /if _wcs_fmt == "fea" and _wcs_opt\(globals\(\)\.get\("_wcs_native_index"\)\) is not None:/);
    assert.match(src, /const SIN_INDEX_WASM_URL = "\/wasm\/adacpp_sin\.js";/);
  });
});
