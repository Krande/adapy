// In a composed shell, reveal()/revealPanel() for a panel the active mode's document does not
// place (core's own, almost always -- Sources' host panel, Attribute search, ...) used to only
// flip its binding: nothing appeared, since nothing in the document said where to draw it. The
// palette's own "Sources (Selection tree)" / "Attribute search" commands (see panelCommands.test.ts)
// did nothing visible in such a shell, even though they worked fine in core's own UI.
//
// dockForReveal (classicPlace.tsx) docks a panel into the served shell's current document
// before the rest of reveal runs, reusing adoptDockedPanels' own per-panel placement rule
// (dockTargetFor) -- the group its dock maps to, else that dock's edge, else (no dock declared
// at all) the right edge of the view. Idempotent, and a no-op in core's own (non-composed) UI.

import assert from "node:assert/strict";
import { afterEach, beforeEach, test } from "node:test";

import type { GridNode } from "@/layout/splitTree";

await import("../fixtures/panelRealm");

const { registerPanel, resetPanelRegistry, getPanel } = await import("@/layout/registry");
const { emptyLayoutDoc, dockInGridDoc, floatPanel, openPanel, isInGrid, whereOpen } = await import("@/layout/reducers");
const { VIEWPORT_NODE, findNode, groupOf } = await import("@/layout/splitTree");
const { CLASSIC_PRESET_ID } = await import("@/layout/layout");
const P = await import("@/layout/presets/classicPlace");
const { CLASSIC_ZONE_DEFS } = await import("@/layout/presets/classicRules");
const { createLayoutController } = await import("@/layout/controller");
const { setPanelController, reveal, revealPanel, isPanelOpen } = await import("@/layout/reveal");
const { layoutStore } = await import("@/layout/layoutStore");
const { CORE_PANEL_IDS, registerCorePanels } = await import("@/layout/corePanels");

const body = () => Promise.resolve({ default: () => null });
const content = body;

/** A dockable panel: closed binding by default, no placement for DOCKED (no dock) unless given. */
function spec(id: string, extra: Record<string, unknown> = {}) {
  const b = { value: false, isOpen: () => b.value, setOpen: (v: boolean) => (b.value = v), subscribe: () => () => {} };
  return { id, title: id, body, content, binding: b, ...extra } as never;
}

const doc = () => emptyLayoutDoc(CLASSIC_PRESET_ID, [], "test");

beforeEach(() => resetPanelRegistry());
afterEach(() => {
  P.setClassicShell(null);
  layoutStore.setState({ prefs: { v: 1, docs: {} } });
  resetPanelRegistry();
});

// ── dockForReveal, as a pure function over a fake document ─────────────────────────────────

test("core's own (non-composed) UI: dockForReveal is a no-op", () => {
  registerPanel(spec("x:a"), "x");
  const d = doc();
  assert.equal(P.dockForReveal(d, "x:a"), d);
});

test("a panel already placed somewhere -- the grid, a float, or a zone -- is left exactly as it is", () => {
  P.setClassicShell({ id: "s" });
  registerPanel(spec("x:a"), "x");
  const gridded = dockInGridDoc(doc(), "x:a", { node: VIEWPORT_NODE, edge: "right" });
  assert.equal(P.dockForReveal(gridded, "x:a"), gridded, "already in the grid");
  const floated = floatPanel(doc(), "x:a", { x: 0, y: 0, w: 100, h: 100 });
  assert.equal(P.dockForReveal(floated, "x:a"), floated, "already floating");
  const zoned = openPanel(doc(), "x:a", { zone: "col" });
  assert.equal(P.dockForReveal(zoned, "x:a"), zoned, "already in a zone");
});

/** The grid's own two root-level children, in order, once it has been wrapped by exactly one
 *  split (dockInGrid's own shape for a lone dock against an all-viewport grid): `["viewport",
 *  "group"]` for an edge inserted AFTER the viewport (right/bottom), `["group", "viewport"]`
 *  for one inserted BEFORE it (left/top) -- `splitTree.ts`'s own `before(edge)` rule. */
function rootOrder(grid: GridNode): string[] {
  const split = grid as { kind: string; children: { kind: string }[] };
  assert.equal(split.kind, "split");
  return split.children.map((c) => c.kind);
}

test("a panel with no dock declared at all (core's own, almost always) docks at the right edge", () => {
  P.setClassicShell({ id: "s" });
  registerPanel(spec("x:a"), "x");
  const next = P.dockForReveal(doc(), "x:a");
  assert.ok(isInGrid(next, "x:a"));
  assert.deepEqual(rootOrder(next.grid as GridNode), ["viewport", "group"], "the new group is AFTER the viewport: the right edge");
  assert.equal((next.grid as { dir?: string }).dir, "row");
});

test("a dock mapped to a group that still exists in the grid docks there (center)", () => {
  registerPanel(spec("x:seed"), "x");
  registerPanel(spec("x:a", { placement: { docked: { zone: "left" } } }), "x");
  const seeded = dockInGridDoc(doc(), "x:seed", { node: VIEWPORT_NODE, edge: "left" });
  const seedGroup = groupOf(seeded.grid as GridNode, "x:seed")!;
  P.setClassicShell({ id: "s", docks: { left: seedGroup.id } });
  const next = P.dockForReveal(seeded, "x:a");
  const group = groupOf(next.grid as GridNode, "x:a");
  assert.equal(group?.id, seedGroup.id, "docked into the mapped group, not a new one");
  assert.deepEqual(group?.panels, ["x:seed", "x:a"]);
  assert.ok(findNode(next.grid as GridNode, seedGroup.id));
});

test("a dock mapped to no group (or one that no longer exists) falls back to that dock's own edge", () => {
  P.setClassicShell({ id: "s", docks: { left: "gone" } });
  registerPanel(spec("x:a", { placement: { docked: { zone: "left" } } }), "x");
  const next = P.dockForReveal(doc(), "x:a");
  assert.ok(isInGrid(next, "x:a"));
  // "left" is one of DOCK_EDGE's own edges -- inserted BEFORE the viewport, unlike the
  // no-dock-at-all default (right, AFTER it).
  assert.deepEqual(rootOrder(next.grid as GridNode), ["group", "viewport"]);
  assert.equal((next.grid as { dir?: string }).dir, "row");
});

test("a dock the shell's arrangement does not even mention, and that DOCK_EDGE has no entry for, falls back to the right edge", () => {
  P.setClassicShell({ id: "s" }); // no docks at all
  registerPanel(spec("x:a", { placement: { docked: { zone: "top" } } }), "x");
  const next = P.dockForReveal(doc(), "x:a");
  assert.ok(isInGrid(next, "x:a"));
  assert.deepEqual(rootOrder(next.grid as GridNode), ["viewport", "group"], "'top' is not one of DOCK_EDGE's own edges: the right-edge default");
});

test("a float or overlay dock is left alone -- never forced into the grid", () => {
  P.setClassicShell({ id: "s" });
  registerPanel(spec("x:float", { placement: { docked: { zone: "float" } } }), "x");
  registerPanel(spec("x:overlay", { placement: { docked: { zone: "overlay" } } }), "x");
  const d = doc();
  assert.equal(P.dockForReveal(d, "x:float"), d);
  assert.equal(P.dockForReveal(d, "x:overlay"), d);
});

test("a panel that opted out of docking, or has no frameless content, is left alone", () => {
  P.setClassicShell({ id: "s" });
  registerPanel(spec("x:nodock", { capabilities: { dockable: false } }), "x");
  registerPanel({ id: "x:noContent", title: "x:noContent", body } as never, "x");
  const d = doc();
  assert.equal(P.dockForReveal(d, "x:nodock"), d);
  assert.equal(P.dockForReveal(d, "x:noContent"), d);
});

test("an unknown panel id is left alone", () => {
  P.setClassicShell({ id: "s" });
  const d = doc();
  assert.equal(P.dockForReveal(d, "x:nope"), d);
});

// ── end to end: reveal() through the real controller, the real core panels ─────────────────

function controller() {
  return createLayoutController({ preset: CLASSIC_PRESET_ID, zones: CLASSIC_ZONE_DEFS, store: layoutStore, context: P.classicContext?.() ?? "default" });
}

test("core's own UI: revealing the Selection tree panel never touches the layout document (today's behaviour, unchanged)", () => {
  registerCorePanels();
  setPanelController(controller());
  try {
    assert.equal(reveal(CORE_PANEL_IDS.tree), true);
    assert.equal(isPanelOpen(CORE_PANEL_IDS.tree), true);
    assert.equal(whereOpen(P.classicDoc(), CORE_PANEL_IDS.tree), null, "no composed shell: still no document placement at all");
  } finally {
    setPanelController(null);
  }
});

test("a composed shell whose mode never placed the Selection tree panel: revealing it docks it (right edge) AND opens it", () => {
  registerCorePanels();
  P.setClassicShell({ id: "s" });
  setPanelController(controller());
  try {
    assert.equal(whereOpen(P.classicDoc(), CORE_PANEL_IDS.tree), null, "not placed yet");
    assert.equal(reveal(CORE_PANEL_IDS.tree), true);
    assert.equal(isPanelOpen(CORE_PANEL_IDS.tree), true, "its binding is open");
    assert.equal(whereOpen(P.classicDoc(), CORE_PANEL_IDS.tree), "grid", "and now it is somewhere to actually show it");
    const group = groupOf(P.classicDoc().grid as GridNode, CORE_PANEL_IDS.tree)!;
    assert.equal(group.active, CORE_PANEL_IDS.tree, "its tab is the active one");
    assert.ok(!group.collapsed);
  } finally {
    setPanelController(null);
  }
});

test("idempotent: revealing an already-docked panel again does not move or duplicate it", () => {
  registerCorePanels();
  P.setClassicShell({ id: "s" });
  setPanelController(controller());
  try {
    reveal(CORE_PANEL_IDS.tree);
    const after1 = P.classicDoc().grid;
    reveal(CORE_PANEL_IDS.tree);
    assert.deepEqual(P.classicDoc().grid, after1, "the grid shape is unchanged the second time");
  } finally {
    setPanelController(null);
  }
});

test("idempotent with a shell that already docked the panel itself: reveal finds it there, brings it to front, never re-docks", () => {
  registerCorePanels();
  P.setClassicShell({ id: "s" });
  // The shell's own View menu (or adoptDockedPanels) already put it at the LEFT edge, collapsed,
  // on another tab -- not reveal's own right-edge default.
  P.updateClassic((d) => dockInGridDoc(d, CORE_PANEL_IDS.tree, { node: VIEWPORT_NODE, edge: "left" }));
  P.updateClassic((d) => dockInGridDoc(d, CORE_PANEL_IDS.storage, { node: groupOf(d.grid as GridNode, CORE_PANEL_IDS.tree)!.id, edge: "center" }));
  setPanelController(controller());
  try {
    assert.equal(reveal(CORE_PANEL_IDS.tree), true);
    const group = groupOf(P.classicDoc().grid as GridNode, CORE_PANEL_IDS.tree)!;
    assert.equal(group.active, CORE_PANEL_IDS.tree, "brought to the front");
    assert.ok(!group.collapsed);
    assert.ok(groupOf(P.classicDoc().grid as GridNode, CORE_PANEL_IDS.storage), "its stack-mate stayed in the same group, not moved");
  } finally {
    setPanelController(null);
  }
});

test("the full reported journey: revealPanel({tab:'assets'}) in a composed shell docks the Selection tree panel AND switches it to Sources", async () => {
  const { useAssetBrowserStore } = await import("@/state/assetBrowserStore");
  const win = globalThis.window as unknown as { COMMS_MODE?: string };
  const wasMode = win.COMMS_MODE;
  win.COMMS_MODE = "rest";
  registerCorePanels();
  P.setClassicShell({ id: "s" });
  setPanelController(controller());
  useAssetBrowserStore.setState({ tab: "files" });
  try {
    assert.equal(revealPanel(CORE_PANEL_IDS.tree, { tab: "assets" }), true);
    assert.equal(isPanelOpen(CORE_PANEL_IDS.tree), true);
    assert.equal(whereOpen(P.classicDoc(), CORE_PANEL_IDS.tree), "grid", "docked where the shell's mode never placed it");
    assert.equal(useAssetBrowserStore.getState().tab, "assets", "and switched straight to Sources");
  } finally {
    setPanelController(null);
    useAssetBrowserStore.setState({ tab: "files" });
    win.COMMS_MODE = wasMode;
  }
});
