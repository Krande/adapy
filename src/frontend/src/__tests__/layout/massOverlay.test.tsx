// The mass-and-COG overview's "no mass data" messages (layout/MassOverlay.tsx) should say WHY the
// numbers are missing when the reason is a stale compile: a loaded CAD model whose GLB predates
// per-object mass/cog metadata (object_metadata.py) carries object_metadata entries with no
// `mass` at all, which `objectMassEntries()` (state/massStore.ts) then drops entirely -- the
// overlay reads back zero for every category, indistinguishable from an empty/unloaded model
// without this hint.

import assert from "node:assert/strict";
import { beforeEach, test } from "node:test";

const { setServerState } = await import("../fixtures/panelRealm");

const React = (await import("react")).default;
const { renderToStaticMarkup } = await import("react-dom/server");
const { default: MassOverlay } = await import("@/layout/MassOverlay");
const { useMassOverlayStore } = await import("@/state/massStore");
const { useLineageStore } = await import("@/state/lineageStore");
const { setActiveViewport } = await import("@/viewport/api/viewportApi");

/** A minimal lineage CAD entry -- just enough for massTakeoffNow's object_metadata scan (the
 *  same shape massStore.test.ts's own fakeCadEntry uses). */
function fakeCadEntry(assemblyGuid: string, metadataByName: Map<string, unknown>) {
  return {
    assemblyGuid,
    cad: { fileName: "model.glb", root: null, nameToGuid: new Map(), guidToName: new Map(), metadataByName },
    fea: [],
  };
}

const RECOMPILE_SELECTION = "Selection has no mass data — recompile the model to populate beam/plate mass metadata.";
const RECOMPILE_TABLE = "Model GLB has no beam/plate mass metadata — recompile to update.";

/** Server rendering (renderToStaticMarkup) reads a zustand store's INITIAL state, not whatever a
 *  bare `.setState()` left in the live one -- see fixtures/panelRealm's own `setServerState`. */
function setLineage(entries: ReadonlyMap<string, unknown>): void {
  setServerState(useLineageStore, { entries } as never);
}
/** The viewport on screen has these objects selected, and no name for any of them. */
function setSelection(...ids: string[]): void {
  setActiveViewport({
    selectionCount: () => ids.length,
    selection: () => ids.map((id) => ({ model: "m", id })),
    selectionToken: () => ids,
    onSelectionChange: () => () => {},
  } as never);
}

function render(): string {
  return renderToStaticMarkup(React.createElement(MassOverlay));
}

beforeEach(() => {
  setServerState(useMassOverlayStore, { enabled: true, included: {} });
  setLineage(new Map());
  setSelection();
});

test("no CAD loaded at all: no recompile hint", () => {
  const html = render();
  assert.doesNotMatch(html, /recompile/i);
  assert.ok(html.includes(">Mass<"), "renders the ordinary (unscoped) overlay");
});

test("a loaded model whose metadata already carries mass: no hint, even though the table is otherwise ordinary", () => {
  setLineage(new Map([["g1", fakeCadEntry("g1", new Map([["beam1", { mass: 10, cog: [1, 2, 3], type: "Beam" }]]))]]));
  const html = render();
  assert.doesNotMatch(html, /recompile/i);
});

test("a loaded model with object_metadata but none of it carries mass: the table-footer hint", () => {
  // object_metadata entries exist (not simply unloaded), but with no `mass` -- an older compile.
  setLineage(
    new Map([["g1", fakeCadEntry("g1", new Map([["beam1", { type: "Beam" }], ["plate1", { type: "Plate" }]]))]]),
  );
  const html = render();
  assert.ok(html.includes(RECOMPILE_TABLE), "the table-footer hint is shown");
  assert.ok(!html.includes(RECOMPILE_SELECTION), "not the emptySelection wording -- there is no selection here");
});

test("a selection that resolves to no names, on a model without mass metadata: the combined 'no mass data -- recompile' message", () => {
  setLineage(new Map([["g1", fakeCadEntry("g1", new Map([["beam1", { type: "Beam" }]]))]]));
  // hasActiveSelection() true, but nothing in the scene resolves it to a name -- massTakeoffNow's
  // own "scoped but empty" case (see massStore.test.ts).
  setSelection("range-1");
  const html = render();
  assert.ok(html.includes(RECOMPILE_SELECTION), "the emptySelection branch's own recompile wording");
  assert.ok(!html.includes(RECOMPILE_TABLE), "the table-footer wording belongs to the other branch, not shown here");
});

test("a selection that resolves to no names, on a model that DOES carry mass: the plain 'no mass data' message, no hint", () => {
  setLineage(new Map([["g1", fakeCadEntry("g1", new Map([["beam1", { mass: 10, cog: [1, 2, 3], type: "Beam" }]]))]]));
  setSelection("range-1");
  const html = render();
  assert.ok(html.includes("Selection has no mass data.<"), "the plain message, not the recompile wording");
  assert.doesNotMatch(html, /recompile/i);
});

function loadObjects(...objects: Record<string, unknown>[]): void {
  const metadata = new Map(objects.map((meta, i) => [`obj${i}`, meta]));
  setLineage(new Map([["g1", fakeCadEntry("g1", metadata)]]));
}

for (const [label, objects] of [
  ["shapes only", [{ type: "Shape" }, { type: "Shape" }]],
  ["welds only", [{ type: "weld" }]],
  ["untyped objects only", [{}]],
  ["curved plates only", [{ type: "PlateCurved" }]],
] as const) {
  test(`${label}, no mass: no hint, since a recompile cannot add any`, () => {
    loadObjects(...objects);
    assert.doesNotMatch(render(), /recompile/i);
    setSelection("range-1");
    assert.doesNotMatch(render(), /recompile/i, "nor in the empty-selection message");
  });
}

test("beams without mass beside a shape with one: the hint is still shown", () => {
  loadObjects({ type: "Beam" }, { type: "Shape", mass: 5, cog: [0, 0, 0] });
  assert.ok(render().includes(RECOMPILE_TABLE));
});

test("a plate with mass in one model suppresses the hint for a beam without in another", () => {
  setLineage(
    new Map([
      ["g1", fakeCadEntry("g1", new Map([["beam1", { type: "Beam" }]]))],
      ["g2", fakeCadEntry("g2", new Map([["plate1", { type: "Plate", mass: 1, cog: [0, 0, 0] }]]))],
    ]),
  );
  assert.doesNotMatch(render(), /recompile/i);
});

test("the overlay off renders nothing, whatever the lineage holds", () => {
  setServerState(useMassOverlayStore, { enabled: false, included: {} });
  setLineage(new Map([["g1", fakeCadEntry("g1", new Map([["beam1", { type: "Beam" }]]))]]));
  assert.equal(render(), "");
});
