// The palette, mounted for real (fixtures/miniDom), in variant B: an empty query is headed by its
// sections (Panels, the jobs, Settings) with no setting value in it, a "Settings: …" entry opens
// the `>` scope in place, and each row says where else its command lives. Variant A stays today's.

import assert from "node:assert/strict";
import { test } from "node:test";

const dom = await import("../fixtures/miniDom");
await import("../fixtures/panelRealm");

const React = (await import("react")).default;
const { act } = await import("react");
const { createRoot } = await import("react-dom/client");
const U = await import("@/plugins/uiShells");
const P = await import("@/layout/CommandPalette");
const C = await import("@/layout/commands");
const V = await import("@/layout/paletteVariant");
const { registerCoreCommands } = await import("@/layout/coreCommands");
const { registerPanel, resetPanelRegistry } = await import("@/layout/registry");
const { corePanelSpecs, CORE_PANEL_OWNER } = await import("@/layout/corePanels");

const flush = () =>
  act(async () => {
    for (let i = 0; i < 5; i++) await new Promise((r) => setTimeout(r, 0));
  });

const q = (sel: string) => dom.miniDocument.querySelectorAll(sel);
const attr = (sel: string, name: string) => q(sel).map((e) => e.getAttribute(name));
/** A drawn element's React props (miniDom has no events of its own). */
const props = (el: object) => (el as Record<string, Record<string, (e?: unknown) => void>>)[Object.keys(el).find((k) => k.startsWith("__reactProps$"))!];

test("variant B: sections on an empty query, no setting values, a settings group opens the scope", async () => {
  U.resetUiShells();
  dom.setLocation("http://localhost/");
  U.registerUiShell({ id: U.CORE_UI_SHELL_ID, label: "Classic", load: () => Promise.resolve({ default: () => null }) }, "core");
  resetPanelRegistry();
  for (const spec of corePanelSpecs()) registerPanel(spec, CORE_PANEL_OWNER);
  C.resetCommands();
  registerCoreCommands();
  V.setPaletteVariant("b");
  const root = createRoot(dom.container() as unknown as Element);
  try {
    await act(async () => root.render(React.createElement(P.CorePaletteHost)));
    await flush();
    await act(async () => P.openCommandPalette());
    await flush();
    const dialog = q('[aria-label="Command palette"]').find((e) => e.getAttribute("role") === "dialog");
    assert.ok(dialog);
    assert.equal(dialog.getAttribute("data-palette-variant"), "b");
    const sections = attr("[data-palette-section]", "data-palette-section");
    assert.ok(sections.includes("panels"), `sections: ${sections.join(", ")}`);
    assert.ok(sections.includes("job:help"));
    assert.ok(sections.includes("settings"));
    const rows = attr("[data-palette-row]", "data-palette-row") as string[];
    const settingIds = new Set(C.listCommands().filter((c) => C.commandKind(c) === "setting").map((c) => c.id));
    assert.deepEqual(rows.filter((id) => settingIds.has(id)), [], "no setting value on an empty query");
    assert.ok(rows.includes("panel:core:tree"));
    // Classic: the top bar's panels say so.
    assert.ok(q('[data-palette-home="bar"]').length > 0, "a row says it is on the top bar");

    // Choosing "Settings: 3D mouse…" puts "> 3D mouse" in the field and lists that group's values.
    const scope = q('[data-palette-row="scope:3D mouse"]')[0];
    assert.ok(scope, "the 3D mouse settings group");
    await act(async () => props(scope).onClick());
    await flush();
    const input = q('[aria-label="Command"]').find((e) => e.tagName === "INPUT")!;
    assert.match(String(props(input).value), /^> 3D mouse/);
    const scoped = attr("[data-palette-row]", "data-palette-row") as string[];
    assert.ok(scoped.length > 0 && scoped.every((id) => settingIds.has(id)), "only values inside the scope");
  } finally {
    await act(async () => P.closeCommandPalette());
    await act(async () => root.unmount());
    V.resetPaletteVariant();
    U.resetUiShells();
  }
});

test("variant A (the default) is today's list, headed by nothing", async () => {
  V.resetPaletteVariant();
  U.resetUiShells();
  U.registerUiShell({ id: U.CORE_UI_SHELL_ID, label: "Classic", load: () => Promise.resolve({ default: () => null }) }, "core");
  C.resetCommands();
  registerCoreCommands();
  const root = createRoot(dom.container() as unknown as Element);
  try {
    await act(async () => root.render(React.createElement(P.CorePaletteHost)));
    await flush();
    await act(async () => P.openCommandPalette());
    await flush();
    const dialog = q('[aria-label="Command palette"]').find((e) => e.getAttribute("role") === "dialog");
    assert.equal(dialog?.getAttribute("data-palette-variant"), "a");
    assert.equal(q("[data-palette-section]").length, 0);
    assert.equal(q("[data-palette-row]").length, 50);
    // The palette offers the variants themselves, as settings.
    assert.ok(C.getCommand(P.paletteVariantCommandId("b")));
    assert.equal(C.commandKind(C.getCommand(P.paletteVariantCommandId("b"))!), "setting");
  } finally {
    await act(async () => P.closeCommandPalette());
    await act(async () => root.unmount());
    U.resetUiShells();
  }
});
