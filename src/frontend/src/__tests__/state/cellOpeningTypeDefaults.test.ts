// Cell/opening types are engine-scoped (mirroring the blueprint dropdown): the Builder passes
// the doc's selected engine to the catalog fetch and defaults the + Cell / + Opening picker to
// that engine's own first type, falling back to the adapy-default built-ins when the engine
// offers none of its own.

import assert from "node:assert/strict";
import { afterEach, test } from "node:test";

await import("../fixtures/panelRealm");

const { useCellBuilderStore } = await import("@/state/cellBuilderStore");
const { capabilities } = await import("@/services/capabilities");
const { stopAdvertisementWatch } = await import("@/state/cellbuilder/advertisementWatch");

type CellType = import("@/services/viewerApi").ProceduralCellTypeOption;
type OpeningType = import("@/services/viewerApi").ProceduralOpeningTypeOption;

const cellType = (slug: string, size: [number, number, number] = [5, 5, 3]): CellType =>
  ({ slug, name: slug, origin: "code", size, metadata: {} }) as CellType;
const openingType = (slug: string, size: [number, number, number] = [1, 1, 2]): OpeningType =>
  ({ slug, name: slug, origin: "code", subtype: "door", size }) as OpeningType;

// Each engine's cell/opening catalog, keyed by engine slug -- what the route would answer for
// ?engine=<slug> (that engine's own type first, then the adapy-default built-in "room"/"door").
const CELL_TYPES: Record<string, CellType[]> = {
  "adapy-default": [cellType("room", [5, 5, 3])],
  "tool-engine": [cellType("deck-space", [5.2, 5.2, 3.25]), cellType("room", [5, 5, 3])],
};
const OPENING_TYPES: Record<string, OpeningType[]> = {
  "adapy-default": [openingType("door")],
  "tool-engine": [openingType("deck-hatch", [0.8, 0.8, 0.3]), openingType("door")],
};

const calls: { kind: string; engine: string | undefined }[] = [];

function stubCatalogs(): void {
  calls.length = 0;
  const proc = capabilities.procedural as unknown as Record<string, unknown>;
  proc.listCatalog = async (_scope: string, kind: string, engine?: string) => {
    calls.push({ kind, engine });
    if (kind === "cellTypes") return CELL_TYPES[engine ?? "adapy-default"] ?? [];
    if (kind === "openingTypes") return OPENING_TYPES[engine ?? "adapy-default"] ?? [];
    if (kind === "engines") return [];
    return [];
  };
  proc.listBlueprints = async () => [];
  proc.resyncEquipmentTypes = async () => ({ created: [], updated: [], unchanged: [], skipped: [], changes: {} });
}

const settle = () => new Promise((r) => setTimeout(r, 20));
const state = () => useCellBuilderStore.getState();

afterEach(() => {
  // `open()` starts the advertisement watch; stop it before the next test opens its own
  // model, or its stale polls (against this test's stub, with this test's engine) race the
  // next test's -- see advertisementRefresh.test.ts for the same guard.
  stopAdvertisementWatch();
  state().close();
  // `open()` does not itself reset the cell/opening-type picker (unlike the blueprint, which
  // reconciles against doc.blueprint_name): clear it so one test's leftover pick cannot survive
  // into the next test's "no pick yet" fetch and quietly change what types[0] would otherwise
  // default to.
  useCellBuilderStore.setState({ cellTypes: [], selectedCellType: null, openingTypes: [], selectedOpeningType: null });
});

test("fetchCellTypes/fetchOpeningTypes pass the selected engine", async () => {
  stubCatalogs();
  state().open("m1", "new", 0, { spaces: [] } as never);
  await settle();
  const s = state();
  // The doc named no engine: the store's default (adapy-default) was passed.
  assert.ok(calls.some((c) => c.kind === "cellTypes" && c.engine === "adapy-default"));
  assert.ok(calls.some((c) => c.kind === "openingTypes" && c.engine === "adapy-default"));
  assert.equal(s.selectedCellType, "room");
  assert.equal(s.selectedOpeningType, "door");
});

test("a model opened on a non-default engine defaults its + Cell / + Opening picker to that engine's own first type", async () => {
  stubCatalogs();
  // The doc names its engine, so selectedEngine is "tool-engine" from the very first fetch --
  // no prior selection to preserve, so the fetch's own types[0] rule picks the default.
  state().open("m2", "new", 0, { spaces: [], engine: "tool-engine" } as never);
  await settle();

  const s = state();
  assert.ok(calls.some((c) => c.kind === "cellTypes" && c.engine === "tool-engine"));
  assert.ok(calls.some((c) => c.kind === "openingTypes" && c.engine === "tool-engine"));
  // The engine's OWN type sorts first in what the route returns, so it becomes the default --
  // not the adapy-default "room"/"door" that also comes back in the same (merged) list.
  assert.equal(s.cellTypes[0]?.slug, "deck-space");
  assert.equal(s.selectedCellType, "deck-space");
  assert.equal(s.openingTypes[0]?.slug, "deck-hatch");
  assert.equal(s.selectedOpeningType, "deck-hatch");
});

test("a selection still offered by the new engine's list survives a later engine switch", async () => {
  stubCatalogs();
  state().open("m3", "new", 0, { spaces: [] } as never);
  await settle();
  state().setSelectedCellType("room"); // the user's own pick, not just the fetched default

  state().setSelectedEngine("tool-engine");
  await settle();

  // "room" is still in tool-engine's (merged) list, so the user's pick is kept, not reset
  // to the engine's own default.
  assert.equal(state().selectedCellType, "room");
});

test("a selection the new engine no longer offers falls back to that engine's own first type", async () => {
  stubCatalogs();
  state().open("m4", "new", 0, { spaces: [], engine: "tool-engine" } as never);
  await settle();
  assert.equal(state().selectedCellType, "deck-space");

  // adapy-default's list has no "deck-space" -- the selection resets to its own default ("room").
  state().setSelectedEngine("adapy-default");
  await settle();
  assert.equal(state().selectedCellType, "room");
});
