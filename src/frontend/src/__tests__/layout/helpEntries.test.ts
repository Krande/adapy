// Every Help entry opens something, in core's own (classic) UI and in the Desktop UI: the palette's
// Help commands and the Desktop Help menu's items. The audit found Keyboard shortcuts and About
// closing the palette and doing nothing in classic, because only a composed shell mounted the
// dialog hosts; core's layout now mounts them in every UI.

import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { test } from "node:test";

await import("../fixtures/panelRealm");

const C = await import("@/layout/commands");
const { registerCoreCommands } = await import("@/layout/coreCommands");
const { registerPanel, resetPanelRegistry } = await import("@/layout/registry");
const { corePanelSpecs, CORE_PANEL_OWNER } = await import("@/layout/corePanels");
const { setPanelController } = await import("@/layout/reveal");
const { closeCoreDialog, currentCoreDialog } = await import("@/layout/coreDialogs");
const { desktopMenus, menuCommandIds } = await import("@/layout/desktop/desktopMenus");
const { paletteSectionsB } = await import("@/layout/paletteModel");
const E = await import("@/layout/elements");
const S = await import("@/components/options/ShortcutsModal");
const { useFeedbackConfig } = await import("@/utils/feedback/draftStore");

const flush = () => new Promise((r) => setTimeout(r, 0));

/** Run `id` as the palette or a menu would, and say what it opened (null: nothing). */
async function opened(id: string, all: ReturnType<typeof C.listCommands>, open: Set<string>): Promise<string | null> {
  closeCoreDialog();
  S.closeShortcutsDialog();
  open.clear();
  const c = all.find((x) => x.id === id);
  assert.ok(c, `${id} is offered`);
  assert.equal(c.disabledReason?.() ?? null, null, `${id} can run`);
  assert.equal(C.runListedCommand(c, "palette"), true, `${id} ran`);
  for (let i = 0; i < 5; i++) await flush(); // a dialog whose code is loaded on first use
  const dialog = currentCoreDialog();
  if (dialog) return `dialog:${dialog.kind}`;
  if (S.isShortcutsDialogOpen()) return "shortcuts";
  if (open.size) return `panel:${[...open].join(",")}`;
  return null;
}

test("every Help entry -- the palette's and the Desktop Help menu's -- opens something", async () => {
  // A connected server that offers feedback: every Help entry is offered and runnable.
  (globalThis.window as unknown as Record<string, unknown>).COMMS_MODE = "rest";
  useFeedbackConfig.setState({ config: { enabled: true } } as never);
  resetPanelRegistry();
  for (const spec of corePanelSpecs()) registerPanel(spec, CORE_PANEL_OWNER);
  C.resetCommands();
  registerCoreCommands();
  const open = new Set<string>();
  setPanelController({ isOpen: (id) => open.has(id), reveal: (id) => (open.add(id), true), hide: (id) => (open.delete(id), true) });
  const toggle = (id: string) => (open.has(id) ? open.delete(id) : open.add(id));
  const all = C.listCommands({ toggle, isOpen: (id) => open.has(id) });

  try {
    // The palette's Help (variant B's Help section; variant A finds the same commands by name).
    const help = paletteSectionsB(all, "", { recent: [], elements: E.listElements() }).find((s) => s.id === "job:help");
    assert.ok(help, "the palette has a Help section");
    const paletteHelp = help.rows.map((r) => r.id);
    for (const id of ["core:shortcuts", "core:about", "core:report-issue", "core:feedback"]) assert.ok(paletteHelp.includes(id), id);

    // The Desktop UI's Help menu.
    const menu = desktopMenus({ modes: [], workspaces: [], shells: [], themes: [] }).find((m) => m.label === "Help")!;
    const menuHelp = menuCommandIds([menu]);

    const results: Record<string, string | null> = {};
    for (const id of new Set([...paletteHelp, ...menuHelp])) results[id] = await opened(id, all, open);
    const nothing = Object.entries(results).filter(([, v]) => v === null).map(([k]) => k);
    assert.deepEqual(nothing, [], "Help entries that open nothing");
    assert.equal(results["core:shortcuts"], "shortcuts");
    assert.equal(results["core:about"], "dialog:about");
    assert.equal(results["core:feedback"], "dialog:feedback");
  } finally {
    setPanelController(null);
    closeCoreDialog();
    S.closeShortcutsDialog();
    delete (globalThis.window as unknown as Record<string, unknown>).COMMS_MODE;
    useFeedbackConfig.setState({ config: null } as never);
  }
});

test("core's layout draws the shortcuts dialog and every core dialog in every UI, classic included", () => {
  // The hosts that draw what those commands open. Before, classic (`spec` null) drew only the colour
  // dialog and no shortcuts dialog, so Help -> About / Keyboard shortcuts did nothing there.
  const src = readFileSync(new URL("../../layout/ComposedLayout.tsx", import.meta.url), "utf8");
  assert.match(src, /^\s*<ShortcutsDialogHost \/>$/m, "mounted unconditionally");
  assert.match(src, /^\s*<CoreDialogsHost \/>$/m, "mounted unconditionally, every kind");
  assert.doesNotMatch(src, /CoreDialogsHost only=/);
  assert.doesNotMatch(src, /spec && <ShortcutsDialogHost/);
});

test("a phone has a visible way into the palette: the classic top bar's search button", () => {
  const src = readFileSync(new URL("../../layout/presets/classic.tsx", import.meta.url), "utf8");
  const btn = src.slice(src.indexOf("export function PaletteButton()"), src.indexOf("function ClassicToolbar()"));
  assert.match(btn, /openCommandPalette\(\)/);
  assert.match(btn, /sm:hidden/, "a phone only: a wider screen has Ctrl+K");
  assert.match(btn, /aria-label="Search commands"/);
  const bar = src.slice(src.indexOf("function ClassicToolbar()"), src.indexOf("// The menu column."));
  assert.match(bar, /<PaletteButton \/>/);
});
