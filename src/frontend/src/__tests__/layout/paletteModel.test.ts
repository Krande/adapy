// The command palette's two variants, as data (`@/layout/paletteModel`), over core's real commands:
// A is today's list; B lists recents, Panels, the jobs and one entry per settings group on an empty
// query, keeps setting VALUES behind `>`, and says where else each command lives.

import assert from "node:assert/strict";
import { beforeEach, test } from "node:test";

await import("../fixtures/panelRealm");

const C = await import("@/layout/commands");
const M = await import("@/layout/paletteModel");
const V = await import("@/layout/paletteVariant");
const E = await import("@/layout/elements");
const { registerCoreCommands } = await import("@/layout/coreCommands");
const { registerPanel, resetPanelRegistry } = await import("@/layout/registry");
const { corePanelSpecs, CORE_PANEL_OWNER } = await import("@/layout/corePanels");

type Cmd = import("@/layout/commands").RegisteredCommand;
type Row = import("@/layout/paletteModel").PaletteRow;

beforeEach(() => {
  resetPanelRegistry();
  for (const spec of corePanelSpecs()) registerPanel(spec, CORE_PANEL_OWNER);
  C.resetCommands();
  C.clearRecentCommands();
  registerCoreCommands();
});

const all = (): Cmd[] => C.listCommands({ toggle: () => {}, isOpen: () => false });
const ctx = (extra: Partial<import("@/layout/paletteModel").PaletteContext> = {}) => ({ recent: C.recentCommandIds(), elements: E.listElements(), chord: C.commandChord, ...extra });
const commandsOf = (rows: readonly Row[]) => rows.filter((r): r is Extract<Row, { kind: "command" }> => r.kind === "command").map((r) => r.command);

test("core has setting values to hide (the audit's 35%)", () => {
  const settings = all().filter(M.isSettingValue);
  assert.ok(settings.length > 50, `${settings.length} setting values`);
  assert.ok(settings.some((c) => c.id.startsWith("core:option.")));
});

test("variant A is today's list: an empty query lists everything, setting values included", () => {
  const rows = M.flatRows(M.paletteSectionsA(all(), ""));
  assert.equal(rows.length, M.PALETTE_LIMIT);
  assert.ok(commandsOf(M.flatRows(M.paletteSectionsA(all(), "3d mouse"))).some(M.isSettingValue));
});

test("variant B: no setting value appears on an empty query", () => {
  C.registerCommand({ id: "demo:ran", label: "Ran before", run: () => {} }, "demo");
  assert.equal(C.runCommand("demo:ran", { source: "palette" }), true);
  // A setting run recently is still not shown as a value at the top level.
  const setting = all().find(M.isSettingValue)!;
  C.runListedCommand(setting, "palette");
  const sections = M.paletteSectionsB(all(), "", ctx());
  const rows = M.flatRows(sections);
  assert.deepEqual(commandsOf(rows).filter(M.isSettingValue).map((c) => c.id), []);
  const ids = sections.map((s) => s.id);
  assert.equal(ids[0], "recent");
  assert.deepEqual(sections[0].rows.map((r) => r.id), ["demo:ran"]);
  assert.ok(ids.includes("panels"));
  assert.ok(ids.includes("job:help"));
  assert.equal(ids[ids.length - 1], "settings");
  // One "Settings: <group>…" entry per group, each opening the `>` scope on it.
  const scopes = sections.find((s) => s.id === "settings")!.rows;
  assert.ok(scopes.every((r) => r.kind === "scope" && r.label === `Settings: ${r.group}…` && r.query === `> ${r.group}`));
  const groups = scopes.map((r) => (r as Extract<Row, { kind: "scope" }>).group);
  assert.equal(new Set(groups).size, groups.length);
  assert.ok(groups.includes("3D mouse"));
});

test("variant B: a query finds commands and settings groups, never a value; `>` lists the values", () => {
  const q = M.flatRows(M.paletteSectionsB(all(), "camera", ctx()));
  assert.deepEqual(commandsOf(q).filter(M.isSettingValue), []);
  assert.ok(q.some((r) => r.kind === "scope" && /camera/i.test(r.group)), "the group is offered");
  assert.ok(commandsOf(q).some((c) => c.id === "core:reset-camera"), "commands are still found");

  const scoped = M.paletteSectionsB(all(), "> 3d mouse", ctx());
  const values = M.flatRows(scoped);
  assert.ok(values.length > 0);
  assert.ok(values.every((r) => r.kind === "command" && M.isSettingValue(r.command)));
  assert.ok(scoped.every((s) => s.title.length > 0), "values are headed by their group");
  assert.equal(M.settingsScopeQuery("  >  camera "), "camera");
  assert.equal(M.settingsScopeQuery("camera"), null);
});

test("variant B: the Panels group is the panel elements, in their order", () => {
  const panels = M.paletteSectionsB(all(), "", ctx()).find((s) => s.id === "panels")!;
  const listed = panels.rows.map((r) => r.id.replace(/^panel:/, ""));
  const elements = E.panelElements().map((e) => e.id).filter((id) => listed.includes(id));
  assert.deepEqual(listed, elements);
  assert.ok(listed.includes("core:tree"));
});

test("a row says where else its command lives: key, top bar, rail, menu", () => {
  const fit = all().find((c) => c.id === "core:fit-all")!;
  const homes = M.commandHomes(fit, { chord: C.commandChord, railIds: new Set(["core:fit-all"]), menuIds: new Set(["core:fit-all"]) });
  assert.deepEqual(homes.map((h) => h.kind), ["key", "rail", "menu"]);
  const tree = all().find((c) => c.id === "panel:core:tree")!;
  assert.deepEqual(M.commandHomes(tree, { barIds: new Set(["panel:core:tree"]) }).map((h) => h.label), ["Top bar"]);
});

test("the variant is a setting, A until chosen; `?palette=` overrides it for the page", () => {
  V.resetPaletteVariant();
  assert.equal(V.paletteVariant(), "a");
  V.setPaletteVariant("b");
  assert.equal(V.paletteVariant(), "b");
  assert.equal(localStorage.getItem(V.PALETTE_VARIANT_STORAGE_KEY), "b");
  const loc = globalThis.location;
  try {
    Object.defineProperty(globalThis, "location", { value: new URL("http://localhost/?palette=a"), configurable: true });
    assert.equal(V.paletteVariant(), "a");
  } finally {
    Object.defineProperty(globalThis, "location", { value: loc, configurable: true });
  }
  V.resetPaletteVariant();
});
