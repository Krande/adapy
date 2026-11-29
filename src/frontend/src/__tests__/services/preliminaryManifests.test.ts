// The browser bake's preliminary manifests reach the loader as the worker bake's poll
// hands them on: preliminary only, one at a time, collapsed to the latest.

import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import { describe, it } from "node:test";

import { isFinishedManifest, preliminaryManifestFeed } from "../../services/conversion/preliminaryManifests";

const enc = (o: unknown) => new TextEncoder().encode(JSON.stringify(o));

describe("preliminary manifests of a browser bake", () => {
  it("passes on preliminary manifests only, in order", async () => {
    const seen: number[] = [];
    const feed = preliminaryManifestFeed<{ preliminary?: boolean; n: number }>(async (m) => {
      seen.push(m.n);
    });
    feed.push(enc({ preliminary: true, n: 1 }));
    await feed.drain();
    feed.push(enc({ preliminary: true, n: 2 }));
    await feed.drain();
    feed.push(enc({ n: 3 })); // the final one: the caller reads it from storage
    await feed.drain();
    assert.deepEqual(seen, [1, 2]);
  });

  it("runs one load at a time and skips to the latest manifest", async () => {
    const seen: number[] = [];
    let release!: () => void;
    let gate = new Promise<void>((r) => (release = r));
    let active = 0;
    let maxActive = 0;
    const feed = preliminaryManifestFeed<{ preliminary?: boolean; n: number }>(async (m) => {
      active++;
      maxActive = Math.max(maxActive, active);
      seen.push(m.n);
      if (m.n === 1) await gate;
      active--;
    });
    feed.push(enc({ preliminary: true, n: 1 }));
    feed.push(enc({ preliminary: true, n: 2 }));
    feed.push(enc({ preliminary: true, n: 3 }));
    release();
    await feed.drain();
    assert.deepEqual(seen, [1, 3]);
    assert.equal(maxActive, 1);
    gate = Promise.resolve();
  });

  it("a failing load is logged and the next manifest still loads", async () => {
    const seen: number[] = [];
    const warned: string[] = [];
    const feed = preliminaryManifestFeed<{ preliminary?: boolean; n: number }>(
      async (m) => {
        seen.push(m.n);
        if (m.n === 1) throw new Error("boom");
      },
      (msg) => warned.push(msg),
    );
    feed.push(enc({ preliminary: true, n: 1 }));
    await feed.drain();
    feed.push(enc({ preliminary: true, n: 2 }));
    await feed.drain();
    assert.deepEqual(seen, [1, 2]);
    assert.equal(warned.length, 1);
  });

  it("a stored preliminary manifest is not a finished bake", () => {
    assert.equal(isFinishedManifest(enc({ version: 1, bake_version: 9, preliminary: true, fields: [] })), false);
    assert.equal(isFinishedManifest(enc({ version: 1, bake_version: 9, fields: [] })), true);
  });
});

describe("browser bake wiring", () => {
  const read = (rel: string) => fs.readFileSync(path.resolve(import.meta.dirname, "../..", rel), "utf8");

  it("the worker posts each uploaded manifest to the page for its request", () => {
    const src = read("utils/pyodide/pyodide_worker.js");
    assert.match(src, /name === "fea\.manifest\.json"[\s\S]*?type: "fea-manifest", reqId/);
    // A case another writer stored first is not an error: adapy stops shipping it.
    assert.match(src, /xhr\.status === 409 && String\(name\)\.startsWith\("cases\/"\)\) return false/);
  });

  it("the browser bake feeds the loader's onPartial, as the worker bake's poll does", () => {
    const load = read("utils/scene/fea/streaming/loadWithDefaults.ts");
    assert.match(load, /bakeInBrowserUnlessStored\(scope, sourceName, \(partial\) => loadPartial\(partial\)\)/);
    const pipe = read("services/conversion/pyodidePipeline.ts");
    assert.match(pipe, /onManifest: partials\?\.push/);
    assert.match(pipe, /await partials\?\.drain\(\)/);
  });

  it("artefacts are uploaded from their MEMFS path, never converted from Python bytes", () => {
    const src = read("utils/pyodide/pyodide_worker.js");
    assert.match(src, /pyodide\.globals\.set\("_wcs_upload", \(name, path\) => uploadOne\(String\(name\), pyodide\.FS\.readFile\(String\(path\)\)\)\)/);
    assert.match(src, /_upload\.takes_path = True/);
    assert.doesNotMatch(src, /_wcs_upload\(name, to_js\(data\)\)/);
  });

  it("a one-case bake hands the worker the base bake's record index", () => {
    const pipe = read("services/conversion/pyodidePipeline.ts");
    assert.match(pipe, /const si = manifest\.source_index;/);
    assert.match(pipe, /_derived\/\$\{clean\}\.fea\/\$\{si\.url\}/);
    const src = read("utils/pyodide/pyodide_worker.js");
    assert.match(src, /_wcs_kw\["index"\] = _JsRangeFetcher\(_wcs_index_fetch, _wcs_index_size\)/);
  });
});