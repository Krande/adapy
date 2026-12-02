// D1: `currentCompiledResult()` / `subscribeCompiledResult(cb)` answer "what is Output actually
// showing" from ONE seam, covering every way a compiled result gets there -- a worker compile, a
// GLB loaded by key (a Storage row, an Excel-run startup model), or a browser build -- unlike
// `compileJob`, which only ever reflects the last IN-VIEWER compile and so misses the other two.

import assert from "node:assert/strict";
import { test } from "node:test";

import type { ProceduralDoc } from "@/services/viewerApi";

await import("../fixtures/panelRealm");

const { useCellBuilderStore } = await import("@/state/cellBuilderStore");
const { currentCompiledResult, subscribeCompiledResult } = await import("@/state/cellbuilder/compiledResult");

const st = () => useCellBuilderStore.getState();

// `open()` does not reset `resultSourceName`/`detailSourceName` (nor their `*Origin` siblings)
// itself -- only `hideResult`/`hideDetail` (and `close()`, which calls them) do -- so a result
// left loaded by an earlier test in this file would otherwise bleed into the next one's "null
// while no result is loaded" expectations.
function freshModel(): void {
  st().open("m", "Model", 1, doc);
  st().hideResult();
  st().hideDetail();
}

const doc: ProceduralDoc = {
  schema_version: "1.1",
  grid: {},
  blueprint: {},
  spaces: [{ NAME: "deck", X: 0, Y: 0, Z: 0, DX: 5, DY: 5, DZ: 3 }],
  equipments: [],
} as unknown as ProceduralDoc;

test("null while no result is loaded for the active model", () => {
  freshModel();
  assert.equal(currentCompiledResult(), null);
});

test("a worker compile (or a Storage-row / Excel-run startup model handed straight to viewResult): storageKey is its server key, local is false", () => {
  freshModel();
  useCellBuilderStore.setState({
    resultSourceName: "procedural:Model",
    resultOrigin: { storageKey: "blob/abc123.glb", local: false },
  } as never);
  assert.deepEqual(currentCompiledResult(), {
    sourceName: "procedural:Model",
    storageKey: "blob/abc123.glb",
    local: false,
  });
});

test("a browser build: local is true and storageKey is null, never a stale empty string", () => {
  freshModel();
  useCellBuilderStore.setState({
    resultSourceName: "procedural:Model",
    resultOrigin: { storageKey: null, local: true },
    compileJob: { jobId: null, derivedKey: "", status: "done" },
  } as never);
  assert.deepEqual(currentCompiledResult(), {
    sourceName: "procedural:Model",
    storageKey: null,
    local: true,
  });
});

test("the SIMULATION result wins over DETAIL while both are loaded; DETAIL answers once simulation is hidden", () => {
  freshModel();
  useCellBuilderStore.setState({
    resultSourceName: "procedural:Model",
    resultOrigin: { storageKey: "sim-key", local: false },
    detailSourceName: "procedural-detail:Model",
    detailResultOrigin: { storageKey: "detail-key", local: false },
  } as never);
  assert.equal(currentCompiledResult()?.storageKey, "sim-key");

  useCellBuilderStore.setState({ resultSourceName: null, resultOrigin: null } as never);
  assert.equal(currentCompiledResult()?.storageKey, "detail-key");
});

test("hideResult/hideDetail clear the origin together with the source name", () => {
  freshModel();
  useCellBuilderStore.setState({
    resultSourceName: "procedural:Model",
    resultOrigin: { storageKey: "sim-key", local: false },
  } as never);
  st().hideResult();
  assert.equal(currentCompiledResult(), null);
});

test("closing the model clears any compiled result (hideResult/hideDetail run on close())", () => {
  freshModel();
  useCellBuilderStore.setState({
    resultSourceName: "procedural:Model",
    resultOrigin: { storageKey: "sim-key", local: false },
  } as never);
  st().close();
  assert.equal(currentCompiledResult(), null);
});

test("subscribeCompiledResult fires once a result loads, not on an unrelated store update", () => {
  freshModel();
  const seen: Array<ReturnType<typeof currentCompiledResult>> = [];
  const unsub = subscribeCompiledResult((r) => seen.push(r));
  try {
    // Unrelated update: no call.
    useCellBuilderStore.setState({ dirty: true } as never);
    assert.equal(seen.length, 0, "an unrelated field change does not notify");

    useCellBuilderStore.setState({
      resultSourceName: "procedural:Model",
      resultOrigin: { storageKey: "sim-key", local: false },
    } as never);
    assert.equal(seen.length, 1);
    assert.deepEqual(seen[0], { sourceName: "procedural:Model", storageKey: "sim-key", local: false });

    st().hideResult();
    assert.equal(seen.length, 2);
    assert.equal(seen[1], null);
  } finally {
    unsub();
  }
});
