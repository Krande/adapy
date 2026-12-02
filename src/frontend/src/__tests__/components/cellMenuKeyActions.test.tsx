// The builder's 3D right-click menu now also offers the actions that used to be
// keyboard-only: extrude a box cell's picked face (E) or extend a loft band (E), exclude/include
// the right-clicked panel of a loft band (Shift+X), toggle the info overlay (I), and duplicate
// the pick (Shift+D) -- enabled/disabled exactly as the key would act, the key shown as a hint.
//
// Mounted for real with react-dom/client over a minimal DOM (fixtures/miniDom), the same harness
// as cellMenuAdd.test.tsx. That harness cannot dispatch real DOM click events (no-op listeners),
// so this pins presence, labelling and the shortcut hint; the actions themselves
// (requestExtrude/clearExtrudeRequest/setLoftFaceExcluded/duplicateSelection/setInfoLabel) are
// unit-tested directly in state/selectionSlice.store.test.ts and their own slices.

import assert from "node:assert/strict";
import { test } from "node:test";

const dom = await import("../fixtures/miniDom");
await import("../fixtures/panelRealm");

const React = (await import("react")).default;
const { act } = await import("react");
const { createRoot } = await import("react-dom/client");
const { useCellBuilderStore } = await import("@/state/cellBuilderStore");
const CellBuilderContextMenu = (await import("@/components/viewer/CellBuilderContextMenu")).default;

const box = { origin: [0, 0, 0] as [number, number, number], size: [2, 2, 2] as [number, number, number] };
// A two-bay loft member (M1) with its one band cell (l1, bay 0) -- the shape `bandFaceIds` and
// the loft info panel already read elsewhere (see builderShortcutCompleteness.test.ts).
const loft = { member: "M1", bay: 0, bandCount: 1, cellName: "M1_bay0", excludeFaces: [] as string[],
  stationLo: { TYPE: "rectangle" as const }, stationHi: { TYPE: "rectangle" as const } };

function setup(loftExcluded: string[] = []) {
  useCellBuilderStore.setState({
    active: { modelId: "m", name: "demo/demo", revision: 1 },
    cells: {
      s1: { id: "s1", name: "S1", kind: "cell", ...box },
      e1: { id: "e1", name: "E1", kind: "equipment", ...box },
      l1: { id: "l1", name: "L1", kind: "loft", loft: { ...loft, excludeFaces: loftExcluded }, ...box },
    },
    groups: [],
    loftMembers: [{ NAME: "M1", STATIONS: [] }],
    infoLabel: false,
  } as never);
}

/** The menu's item labels (and whether each is present), opened on `cellId` at side `faceIndex`.
 *  Each entry is "<label><shortcut>" with no separator (the hint is a sibling element, not text
 *  the label joins with a space) -- `has`/`labelled` below match on the label PREFIX for that
 *  reason, same as the existing "Add door (-X side)" style exact matches would break on. */
async function labels(cellId: string, faceIndex?: number): Promise<string[]> {
  useCellBuilderStore.getState().openContextMenu(10, 10, cellId, faceIndex);
  const root = createRoot(dom.container() as unknown as Element);
  try {
    await act(async () => root.render(React.createElement(CellBuilderContextMenu)));
    return dom.miniDocument.querySelectorAll('[role="menuitem"]').map((b) => b.textContent);
  } finally {
    await act(async () => root.unmount());
    useCellBuilderStore.getState().closeContextMenu();
  }
}

/** Whether some item's label starts with `label` (the shortcut hint, if any, follows with no
 *  separator -- see `labels`'s note) -- and, matched, the full "label + hint" text. */
const has = (items: string[], label: string): boolean => items.some((l) => l.startsWith(label));

// --- Extrude / Extend (E) ---------------------------------------------------

test("a box cell right-clicked on a face offers Extrude face, hinting E", async () => {
  setup();
  const items = await labels("s1", 1);
  assert.ok(has(items, "Extrude face"), items.join(" | "));
  assert.ok(items.includes("Extrude faceE"), "the key hint follows the label");
});

test("a box cell right-clicked with no face under the pointer offers no Extrude -- E would be a no-op too", async () => {
  setup();
  const items = await labels("s1");
  assert.ok(!has(items, "Extrude"), items.join(" | "));
});

test("equipment offers no Extrude -- E does nothing for it either", async () => {
  setup();
  const items = await labels("e1", 1);
  assert.ok(!has(items, "Extrude"));
});

test("a loft band offers Extend regardless of which face was clicked (or none)", async () => {
  setup();
  assert.ok(has(await labels("l1"), "Extend"));
  assert.ok(has(await labels("l1", 0), "Extend"));
});

// --- exclude/include a loft panel (Shift+X) ---------------------------------

test("a loft band's right-clicked panel offers to exclude it when included", async () => {
  setup([]);
  const items = await labels("l1", 0);
  assert.ok(has(items, "Exclude this panel"), items.join(" | "));
  assert.ok(!has(items, "Include this panel"));
});

test("...and to include it once that panel is excluded", async () => {
  // bay0:edge0 is face index 0's member-relative id for a rectangle station (4 edges + 2 caps).
  setup(["bay0:edge0"]);
  const items = await labels("l1", 0);
  assert.ok(has(items, "Include this panel"), items.join(" | "));
  assert.ok(!has(items, "Exclude this panel"));
});

test("a loft band right-clicked with no face under the pointer offers no include/exclude item", async () => {
  setup();
  const items = await labels("l1");
  assert.ok(!has(items, "Exclude this panel") && !has(items, "Include this panel"));
});

test("a box cell never offers the loft panel item", async () => {
  setup();
  const items = await labels("s1", 0);
  assert.ok(!has(items, "Exclude this panel") && !has(items, "Include this panel"));
});

// --- Duplicate (Shift+D) -- offered for every kind, unlike Move/Resize/Rotate -----------------

test("Duplicate is offered for a space, equipment and a loft band alike", async () => {
  setup();
  for (const id of ["s1", "e1", "l1"]) {
    const items = await labels(id);
    assert.ok(has(items, "Duplicate"), `${id}: ${items.join(" | ")}`);
  }
});

// --- the info overlay toggle (I) -- a view setting, not tied to the picked target --------------

test("the info overlay item offers to show it when off, and to hide it once on", async () => {
  setup();
  useCellBuilderStore.setState({ infoLabel: false } as never);
  assert.ok(has(await labels("s1"), "Show info overlay"));
  useCellBuilderStore.setState({ infoLabel: true } as never);
  assert.ok(has(await labels("s1"), "Hide info overlay"));
});

// --- Mirror keeps working alongside the new items (it was already there) -----------------------

test("Mirror is still offered for a space (unaffected by the new items)", async () => {
  setup();
  assert.ok((await labels("s1")).includes("Mirror…"), "Mirror has no shortcut hint, so its text is unchanged");
});
