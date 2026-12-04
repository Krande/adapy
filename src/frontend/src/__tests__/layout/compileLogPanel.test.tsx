// Core's Compile log panel (`core:compile-log`): registered by core, fed by core's compile job state
// (the builder's store), found with Ctrl+K in the classic UI, opened in a window of its own and
// dockable from there, and what its body draws for each state of the last compile.

import assert from "node:assert/strict";
import { test } from "node:test";

const { setServerState } = await import("../fixtures/panelRealm");

const React = (await import("react")).default;
const { renderToStaticMarkup } = await import("react-dom/server");
const { CORE_PANEL_IDS, CORE_PANEL_OWNER, registerCorePanels } = await import("@/layout/corePanels");
const { getPanel, isPanelAvailable, listToolbarPanels } = await import("@/layout/registry");
const { listCommands } = await import("@/layout/commands");
const { hide, isPanelOpen, reveal } = await import("@/layout/reveal");
const { layoutStore } = await import("@/layout/layoutStore");
const { VIEWPORT_NODE } = await import("@/layout/splitTree");
const P = await import("@/layout/presets/classicPlace");
const { floatActions } = await import("@/layout/presets/classicUndock");
const { CLASSIC_PANEL_COMPONENTS, CLASSIC_PANEL_CONTENTS } = await import("@/layout/classicBodies");
const { useCellBuilderStore } = await import("@/state/cellBuilderStore");
const { useCompileLogPanelStore } = await import("@/state/compileLogPanelStore");
const { default: CompileLogPanel, CompileLogBody, compileStatusText } = await import("@/components/compile/CompileLogPanel");

registerCorePanels();
const ID = CORE_PANEL_IDS.compileLog;
const freshLayout = () => layoutStore.setState({ prefs: { v: 1, docs: {} } });
const page = globalThis as unknown as { window: { innerWidth?: number; innerHeight?: number } };
Object.assign(page.window, { innerWidth: 1280, innerHeight: 800 });

test("the Compile log is a core panel, in Ctrl+K as \"Compile log\", with no top-bar button", () => {
  const p = getPanel(ID)!;
  assert.equal(p.owner, CORE_PANEL_OWNER);
  assert.equal(p.title, "Compile log");
  assert.ok(isPanelAvailable(p, {}));
  assert.ok(!listToolbarPanels().some((t) => t.id === ID));
  assert.ok(CLASSIC_PANEL_COMPONENTS[ID] && CLASSIC_PANEL_CONTENTS[ID], "a classic card and a frameless content");
  const cmd = listCommands().find((c) => c.id === `panel:${ID}`);
  assert.ok(cmd, "a palette command");
  assert.equal(cmd.label, "Compile log");

  // Bound to its own flag.
  assert.equal(isPanelOpen(ID), false, "off by default");
  reveal(ID);
  assert.equal(useCompileLogPanelStore.getState().panelOpen, true);
  hide(ID);
  assert.equal(useCompileLogPanelStore.getState().panelOpen, false);
});

test("in the classic UI it opens in a window of its own, and docks beside the view like any panel", () => {
  freshLayout();
  const p = getPanel(ID)!;
  assert.ok(P.startsFloated(p) && P.canFloat(p) && P.canDock(p));
  P.adoptDockedPanels();
  const f = P.classicDoc().floats[ID];
  assert.ok(f, "given a window");
  assert.deepEqual([f.x, f.y, f.w, f.h], [1280 - 560 - 12, 120, 560, 360]);
  assert.equal(P.shownPlace(P.classicDoc(), ID, true, false), "float");
  assert.ok(floatActions(p, P.classicDoc()).some((a) => a.id === "dock"));
  P.dockAt(ID, { node: VIEWPORT_NODE, edge: "bottom" });
  assert.equal(P.placeOf(P.classicDoc(), ID), "grid");
  freshLayout();
});

test("the body draws the state of the last compile and the engine's messages", () => {
  const before = { ...useCellBuilderStore.getState() };
  try {
    let html = renderToStaticMarkup(<CompileLogBody />);
    assert.match(html, /data-compile-status="none"/);
    assert.match(html, /No compile has run in this session/);
    assert.match(html, /No log yet/);

    setServerState(useCellBuilderStore, { compileJob: { jobId: "j1", derivedKey: "k", status: "running" }, compileLog: null });
    assert.match(renderToStaticMarkup(<CompileLogBody />), /Compiling…/);

    setServerState(useCellBuilderStore, {
      compileJob: { jobId: "j1", derivedKey: "k", status: "error", error: "cell 3 has no floor" },
      compileLog: "WARNING: wall 2 is short\nERROR: cell 3 has no floor",
      compileLogRunId: "abcdef1234567890",
      compileLogIsCurrentRun: true,
    });
    html = renderToStaticMarkup(<CompileLogBody />);
    assert.match(html, /data-compile-status="error"/);
    assert.match(html, /The last compile failed: cell 3 has no floor/);
    assert.match(html, /data-compile-log=""[\s\S]*WARNING: wall 2 is short[\s\S]*ERROR: cell 3 has no floor/);
    assert.match(html, /run abcdef12/);
    assert.match(html, /max-h-none/, "it fills the room its host gives it");

    // The classic card: nothing while closed, the log while open.
    assert.equal(renderToStaticMarkup(<CompileLogPanel />), "");
    setServerState(useCompileLogPanelStore, { panelOpen: true });
    assert.match(renderToStaticMarkup(<CompileLogPanel />), /cell 3 has no floor/);
    setServerState(useCompileLogPanelStore, { panelOpen: false });
  } finally {
    setServerState(useCellBuilderStore, {
      compileJob: before.compileJob,
      compileLog: before.compileLog,
      compileLogRunId: before.compileLogRunId,
      compileLogIsCurrentRun: before.compileLogIsCurrentRun,
    });
  }
});

test("each compile state has its line", () => {
  assert.equal(compileStatusText({ jobId: null, derivedKey: "", status: "cached" }).tone, "ok");
  assert.equal(compileStatusText({ jobId: null, derivedKey: "", status: "queued" }).text, "Compile queued…");
  assert.equal(compileStatusText({ jobId: null, derivedKey: "", status: "error" }).text, "The last compile failed.");
});
