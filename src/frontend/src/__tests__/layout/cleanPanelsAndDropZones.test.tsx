// Clean panels (`layout/cleanPanels`) and the drop-zone geometry (`layout/dockDrag`):
//
//   * the setting is the user's, off by default, kept with their layout prefs;
//   * a header's actions become its right-click menu's items and palette commands, and running one
//     does what the button did (float, back to the column, move, minimise, close);
//   * clean headers draw no action buttons, and keep the right-click menu;
//   * an edge zone is a fraction of the TARGET node, clamped in px, and the view's top and bottom
//     zones are no longer a quarter of its height;
//   * a title-bar drag reports nothing until it passes the threshold.

import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { test } from "node:test";

const { setServerState } = await import("../fixtures/panelRealm");

const React = (await import("react")).default;
const { renderToStaticMarkup } = await import("react-dom/server");
const C = await import("@/layout/cleanPanels");
const { layoutStore, migrateLayoutPrefs } = await import("@/layout/layoutStore");
const D = await import("@/layout/dockDrag");
const { edgeZoneCss } = await import("@/layout/presets/classicGrid");
const { pastDragThreshold } = await import("@/components/ui/FloatingWindow");
const { PanelFrame, PanelHeaderActions, PanelHeaderActionsProvider } = await import("@/components/ui/PanelFrame");
const { CORE_PANEL_IDS, registerCorePanels } = await import("@/layout/corePanels");
const { getPanel } = await import("@/layout/registry");
const { listCommands } = await import("@/layout/commands");
const P = await import("@/layout/presets/classicPlace");
const { columnActions, floatActions } = await import("@/layout/presets/classicUndock");

registerCorePanels();
const page = globalThis as unknown as { window: { innerWidth?: number; innerHeight?: number } };
Object.assign(page.window, { innerWidth: 1280, innerHeight: 800 });
// Moving a panel focuses it on the next frame: there are no frames (nor focus) here.
const g = globalThis as unknown as { requestAnimationFrame?: (cb: () => void) => unknown };
g.requestAnimationFrame ??= () => 0;
const freshLayout = () => layoutStore.setState({ prefs: { v: 1, docs: {} } });

// ---------------------------------------------------------------------------- the setting

test("clean panels is off by default, the user's to turn on, and kept with the layout prefs", () => {
  freshLayout();
  assert.equal(C.cleanPanelsOn(), false);
  C.setCleanPanels(true);
  assert.equal(C.cleanPanelsOn(), true);
  assert.equal(layoutStore.getState().prefs.cleanPanels, true);
  // Saved and loaded again.
  assert.equal(migrateLayoutPrefs(JSON.parse(JSON.stringify(layoutStore.getState().prefs))).cleanPanels, true);
  assert.equal(migrateLayoutPrefs({ v: 1, docs: {}, cleanPanels: "yes" }).cleanPanels, undefined, "only a real true counts");
  C.setCleanPanels(false);
  assert.equal("cleanPanels" in layoutStore.getState().prefs, false, "off leaves nothing behind");
  freshLayout();
});

test("Ctrl+K and Options offer the setting", () => {
  const src = readFileSync(new URL("../../layout/optionCommands.ts", import.meta.url), "utf8");
  assert.match(src, /id: "clean-panels", title: "Clean panels"/);
  const opt = readFileSync(new URL("../../components/options/LayoutOptions.tsx", import.meta.url), "utf8");
  assert.match(opt, /data-testid="clean-panels"/);
});

// ---------------------------------------------------------------------------- the menu's actions

test("a header's actions are its right-click menu: each action, a menu as a submenu, a toggle marked, then Close", () => {
  let ran = "";
  const items = C.panelMenuItems(
    [
      { id: "float", label: "Float in a window", run: () => (ran = "float") },
      { id: "move", label: "Move", run: () => {}, menu: [{ id: "right", label: "Right of the view", run: () => (ran = "right") }] },
      { id: "pin", label: "Unpin", run: () => {}, pressed: true },
      { id: "popout", label: "Pop out", run: () => {}, disabled: true },
    ],
    () => (ran = "close"),
  );
  assert.deepEqual(items.map((i) => i.id), ["float", "move", "pin", "popout", "close"]);
  assert.ok(Array.isArray(items[1].items), "Move is a submenu");
  assert.equal(items[2].current, true);
  assert.equal(items[3].disabled, true);
  items[0].run();
  assert.equal(ran, "float");
  items[4].run();
  assert.equal(ran, "close");

  // And the palette's commands: one per runnable item, a submenu's items each, nothing disabled.
  const entries = C.panelActionEntries("core:console", "Console", items);
  assert.deepEqual(entries.map((e) => e.label), ["Float in a window: Console", "Move: Right of the view (Console)", "Unpin: Console", "Close: Console"]);
  entries[1].run();
  assert.equal(ran, "right");
});

test("the menu's actions do what the buttons did: float, back home, minimise, move into the grid", () => {
  freshLayout();
  const id = CORE_PANEL_IDS.scene;
  const panel = getPanel(id)!;
  // In the column: Float, and Move.
  let items = C.panelMenuItems(columnActions(panel, P.classicDoc()));
  assert.deepEqual(items.map((i) => i.id).slice(0, 2), ["float", "move"]);
  items.find((i) => i.id === "float")!.run();
  assert.equal(P.placeOf(P.classicDoc(), id), "float");
  // In its window: back to the column, Minimise, Move.
  items = C.panelMenuItems(floatActions(panel, P.classicDoc()), () => {});
  assert.deepEqual(items.map((i) => i.id).slice(0, 3), ["dock", "minimise", "move"]);
  items.find((i) => i.id === "minimise")!.run();
  assert.ok(P.classicDoc().minimised.includes(id));
  P.floatOut(id);
  items = C.panelMenuItems(floatActions(panel, P.classicDoc()), () => {});
  const move = items.find((i) => i.id === "move")!;
  const targets = typeof move.items === "function" ? move.items() : move.items!;
  const right = targets.find((t) => /right/i.test(t.label) && !t.items);
  assert.ok(right, `a "right of the view" target among ${targets.map((t) => t.label).join(", ")}`);
  right.run();
  assert.equal(P.placeOf(P.classicDoc(), id), "grid");
  items = C.panelMenuItems(floatActions(panel, P.classicDoc()));
  freshLayout();
});

// ---------------------------------------------------------------------------- clean headers

const actions = [{ id: "float", label: "Float in a window", run: () => {} }];

test("a clean header draws its title and no buttons; normal mode keeps them", () => {
  freshLayout();
  const frame = (host: "float" | "dock") =>
    renderToStaticMarkup(
      <PanelFrame panelId="t:x" title="Example" host={{ kind: host, zone: "z" }} actions={actions} onClose={() => {}}>
        <p>body</p>
      </PanelFrame>,
    );
  const header = () =>
    renderToStaticMarkup(
      <PanelHeaderActionsProvider actions={actions} panelId="t:x">
        <div>
          <span>Title</span>
          <PanelHeaderActions />
        </div>
      </PanelHeaderActionsProvider>,
    );
  for (const host of ["float", "dock"] as const) {
    const html = frame(host);
    assert.match(html, /aria-label="Float in a window"/, `${host}: normal mode has the button`);
    assert.match(html, /aria-label="Close panel"/);
    if (host === "float") assert.match(html, /data-panel-header-menu=""/, "and the right-click menu");
  }
  assert.match(header(), /aria-label="Float in a window"/);

  setServerState(layoutStore, { prefs: { v: 1, docs: {}, cleanPanels: true } });
  try {
    for (const host of ["float", "dock"] as const) {
      const html = frame(host);
      assert.match(html, /Example/);
      assert.doesNotMatch(html, /aria-label="Float in a window"/, `${host}: clean, no action buttons`);
      assert.doesNotMatch(html, /aria-label="Close panel"/, `${host}: not even close`);
      if (host === "float") assert.match(html, /data-panel-header-menu=""/, "the right-click menu stays");
      assert.match(html, /body/);
    }
    assert.doesNotMatch(header(), /aria-label="Float in a window"/);
    assert.match(header(), /<span hidden="">/, "the anchor the menu is put on the header row from");
  } finally {
    setServerState(layoutStore, { prefs: { v: 1, docs: {} } });
  }
});

test("a header's actions reach the palette through the command registry", () => {
  // The registry hands itself over when it loads; what the hook registers is `panelActionEntries`.
  let registered: string[] = [];
  C.setPanelActionCommandSink({
    registerCommand: (spec) => registered.push(spec.label),
    unregisterCommand: () => {},
  });
  const e = C.panelActionEntries("t:x", "Example", C.panelMenuItems(actions, () => {}));
  assert.deepEqual(e.map((x) => x.id), ["panel-action:t:x:float", "panel-action:t:x:close"]);
  registered = [];
  // And the real registry: a command registered there is listed in Ctrl+K.
  return import("@/layout/commands").then((m) => {
    m.registerCommand({ id: "panel-action:t:x:float", label: "Float in a window: Example", group: "Panel actions", run() {} }, C.PANEL_ACTION_COMMANDS_OWNER);
    assert.ok(listCommands().some((c) => c.label === "Float in a window: Example" && c.group === "Panel actions"));
    m.unregisterCommand("panel-action:t:x:float");
    // Hand the real registry back.
    C.setPanelActionCommandSink({ registerCommand: m.registerCommand, unregisterCommand: m.unregisterCommand });
  });
});

// ---------------------------------------------------------------------------- drop-zone geometry

test("an edge zone is a fraction of the target, clamped in px", () => {
  // The view: a fifth of it, 32 to 96 px.
  assert.equal(D.edgeZoneDepth(1600, "edges"), 96, "a wide view: capped at 96 px, not 400");
  assert.equal(D.edgeZoneDepth(900, "edges"), 96, "a tall view: 96 px, not the quarter (225 px) it was");
  assert.equal(D.edgeZoneDepth(300, "edges"), 60);
  assert.equal(D.edgeZoneDepth(100, "edges"), 32, "a small view keeps a zone you can hit");
  assert.equal(D.edgeZoneDepth(40, "edges"), 20, "never more than half");
  // A group: a quarter of it, 24 to 120 px, at most 40 %.
  assert.equal(D.edgeZoneDepth(400, "all"), 100);
  assert.equal(D.edgeZoneDepth(1000, "all"), 120);
  assert.equal(D.edgeZoneDepth(80, "all"), 24);
  assert.equal(D.edgeZoneDepth(50, "all"), 20, "a centre is always left");
  // The CSS the zones are drawn with is the same rule.
  assert.equal(edgeZoneCss("edges"), "min(max(20%, 32px), 96px, 50%)");
  assert.equal(edgeZoneCss("all"), "min(max(25%, 24px), 120px, 40%)");
});

test("where a pointer drops in a node: the zone it is in, the deeper one in a corner, else the centre or nothing", () => {
  const W = 1600;
  const H = 900;
  // The view only splits; its middle floats a window.
  assert.equal(D.dropEdgeIn(800, 50, W, H, "edges"), "top");
  assert.equal(D.dropEdgeIn(800, 120, W, H, "edges"), null, "120 px down is past the top zone now (it was 225 px deep)");
  assert.equal(D.dropEdgeIn(800, H - 50, W, H, "edges"), "bottom");
  assert.equal(D.dropEdgeIn(800, H - 120, W, H, "edges"), null);
  assert.equal(D.dropEdgeIn(40, 450, W, H, "edges"), "left");
  assert.equal(D.dropEdgeIn(W - 40, 450, W, H, "edges"), "right");
  assert.equal(D.dropEdgeIn(800, 450, W, H, "edges"), null);
  // A corner: the zone the pointer is deeper inside, relative to its depth.
  assert.equal(D.dropEdgeIn(10, 60, W, H, "edges"), "left");
  assert.equal(D.dropEdgeIn(60, 10, W, H, "edges"), "top");
  // A group: edges, else its centre (stack as a tab).
  assert.equal(D.dropEdgeIn(20, 150, 400, 300, "all"), "left");
  assert.equal(D.dropEdgeIn(380, 150, 400, 300, "all"), "right");
  assert.equal(D.dropEdgeIn(200, 20, 400, 300, "all"), "top");
  assert.equal(D.dropEdgeIn(200, 280, 400, 300, "all"), "bottom");
  assert.equal(D.dropEdgeIn(200, 150, 400, 300, "all"), "center");
  assert.equal(D.dropEdgeIn(120, 150, 400, 300, "all"), "center", "a quarter in is the centre (it split at 30 % before)");
  // Nothing to drop on.
  assert.equal(D.dropEdgeIn(0, 0, 0, 100, "all"), null);
});

test("the hit test uses the node's size in px", () => {
  const el = (attrs: Record<string, string>, rect: { left: number; top: number; width: number; height: number }) => {
    const self = {
      getAttribute: (n: string) => attrs[n] ?? null,
      getBoundingClientRect: () => rect,
      closest: (sel: string) => (sel === `[${D.DROP_ATTR}]` ? self : null),
    };
    return self;
  };
  const view = el({ [D.DROP_ATTR]: "grid:viewport", [D.DROP_EDGES_ATTR]: "edges" }, { left: 100, top: 50, width: 1600, height: 900 });
  assert.deepEqual(D.dropTargetAt([view], 900, 50 + 90), { zone: "grid:viewport", index: null, edge: "top" });
  assert.equal(D.dropTargetAt([view], 900, 50 + 150), null);
});

test("a title-bar drag starts docking only past the threshold", () => {
  assert.equal(D.DOCK_DRAG_THRESHOLD_PX, 5);
  assert.equal(pastDragThreshold({ x: 10, y: 10 }, { x: 12, y: 13 }), false);
  assert.equal(pastDragThreshold({ x: 10, y: 10 }, { x: 13, y: 14 }), true);
});
