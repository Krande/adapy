// The element contract (`@/layout/elements`): a spec is checked where it is written, compiles to the
// registries that already exist and is released with them, and ONE list -- core's elements -- builds
// the classic top bar, the Desktop UI's rail and the palette's Panels group.

import assert from "node:assert/strict";
import { beforeEach, test } from "node:test";

await import("../fixtures/panelRealm");

const React = (await import("react")).default;
const E = await import("@/layout/elements");
const { CORE_ELEMENTS } = await import("@/layout/coreElements");
const { getPanel, listToolbarPanels, registerPanel, resetPanelRegistry } = await import("@/layout/registry");
const { overlaysAt } = await import("@/layout/viewportOverlays");
const { RAIL_SEPARATOR } = await import("@/layout/toolRailModel");
const D = await import("@/layout/desktop/desktopShell");
const { corePanelSpecs, CORE_PANEL_OWNER } = await import("@/layout/corePanels");
const { CLASSIC_TOOLBAR } = await import("@/layout/presets/classicRules");
const C = await import("@/layout/commands");
const { paletteSectionsB } = await import("@/layout/paletteModel");
const P = await import("@/plugins/registry");

const body = async () => ({ default: () => null });

beforeEach(() => {
  E.resetElements();
  resetPanelRegistry();
});

const registerCore = () => {
  for (const spec of corePanelSpecs()) registerPanel(spec, CORE_PANEL_OWNER);
};

// ── The contract ──────────────────────────────────────────────────────────────────────────

test("defineElement accepts a valid spec unchanged and throws, naming the problem, on an invalid one", () => {
  const ok = E.defineElement({
    id: "demo:count",
    title: "Selection count",
    job: "status",
    variants: { chip: { placements: ["corner"], render: () => null }, panel: { placements: ["dock"], body } },
    defaults: { variant: "chip" },
    reads: ["selection"],
  });
  assert.equal(ok.id, "demo:count");
  assert.throws(() => E.defineElement({ ...ok, job: "nonsense" as never }), /unknown job/);
  assert.throws(() => E.defineElement({ ...ok, defaults: { variant: "nope" } }), /default variant/);
  assert.throws(() => E.defineElement({ ...ok, variants: { x: { placements: ["dock"], body, command: "a" } }, defaults: { variant: "x" } }), /exactly one/);
  assert.throws(() => E.defineElement({ ...ok, variants: { x: { placements: [], command: "a" } }, defaults: { variant: "x" } }), /no placements/);
  assert.throws(() => E.defineElement({ ...ok, reads: ["weather" as never] }), /unknown topic/);
  assert.throws(() => E.defineElement({ ...ok, mobile: { variant: "sheet" } }), /mobile variant/);
});

test("an element compiles to a panel (body) and a HUD (corner render), and takes them away again", () => {
  const spec = E.defineElement({
    id: "demo:count",
    title: "Selection count",
    job: "status",
    hint: "How many objects are selected",
    variants: { chip: { placements: ["corner"], render: () => React.createElement("span", null, "3"), anchor: "bottom-right" }, panel: { placements: ["dock", "float"], body } },
    defaults: { variant: "chip" },
  });
  assert.equal(E.registerElement(spec, "demo"), true);
  const panel = getPanel("demo:count");
  assert.equal(panel?.title, "Selection count");
  assert.equal(panel?.owner, "demo");
  assert.deepEqual(overlaysAt("bottom-right").map((o) => o.id), ["demo:count:chip"]);
  assert.deepEqual(E.compiledOf("demo:count"), { panels: ["demo:count"], overlays: ["demo:count:chip"] });
  assert.equal(E.getElement("demo:count")?.owner, "demo");
  assert.equal(E.elementCommandId(spec), "panel:demo:count", "the chip has no command; the panel variant does");

  E.unregisterElement("demo:count");
  assert.equal(getPanel("demo:count"), undefined);
  assert.deepEqual(overlaysAt("bottom-right"), []);
  assert.equal(E.getElement("demo:count"), undefined);
});

test("an element id stays with its owner, and core's ids cannot be taken", () => {
  const spec = { id: "demo:x", title: "X", job: "tools" as const, variants: { b: { placements: ["rail" as const], command: "demo:x" } }, defaults: { variant: "b" } };
  assert.equal(E.registerElement(spec, "demo"), true);
  assert.equal(E.registerElement({ ...spec, title: "Y" }, "other"), false);
  assert.equal(E.getElement("demo:x")?.title, "X");
  assert.equal(E.registerElement({ ...spec, title: "Z" }, "demo"), true, "its owner replaces it");
  assert.equal(E.getElement("demo:x")?.title, "Z");
  assert.equal(E.registerElement({ ...spec, id: "core:tree" }, "demo"), false);
  assert.equal(E.registerElement({ ...spec, job: "nope" as never }, "demo"), false, "an invalid spec is refused, not thrown");
});

test("a plugin's elements register under the plugin, namespaced, and go with it", () => {
  P.resetRegistry();
  P.registerPlugin({
    id: "demo-el",
    elements: [{ id: "count", title: "Count", job: "status", variants: { panel: { placements: ["dock"], body } }, defaults: { variant: "panel" } }],
  });
  assert.equal(E.getElement("demo-el:count")?.owner, "demo-el");
  assert.equal(getPanel("demo-el:count")?.owner, "demo-el");
  P.resetRegistry();
  assert.equal(E.getElement("demo-el:count"), undefined);
});

test("every core element is valid, uniquely named, and drives a command or panel that exists", () => {
  registerCore();
  const ids = CORE_ELEMENTS.map((e) => e.id);
  assert.equal(new Set(ids).size, ids.length);
  for (const el of CORE_ELEMENTS) {
    assert.deepEqual(E.elementProblems(el), [], el.id);
    for (const v of Object.values(el.variants)) if (v.panel) assert.ok(getPanel(v.panel), `${el.id}: panel ${v.panel} is registered`);
  }
});

// ── One list, three surfaces ──────────────────────────────────────────────────────────────

/** The classic top bar's toggles, as `ClassicToolbar` / `PanelToggles` pick them (the status menu is not a toggle). */
function classicTopBarToggles(): string[] {
  const bar = new Set(E.classicBarIds());
  return listToolbarPanels()
    .filter((p) => p.owner === CORE_PANEL_OWNER && bar.has(p.id))
    .filter((p) => !CLASSIC_TOOLBAR[p.id]?.statusMenu)
    .map((p) => p.id);
}

/** The Desktop UI's rail, its panel toggles. */
const desktopRailPanels = () => D.DESKTOP_RAIL_TOOLS.filter((t) => t.startsWith("panel:")).map((t) => t.slice("panel:".length));

/** The palette's (variant B) Panels group, with every command offered. */
function palettePanels(): string[] {
  const all = CORE_ELEMENTS.flatMap((e) => {
    const id = E.elementCommandId(e);
    return id ? [{ id, label: e.title, owner: "core", run() {} }] : [];
  });
  const sections = paletteSectionsB(all, "", { recent: [], elements: E.listElements() });
  const panels = sections.find((s) => s.id === "panels");
  return (panels?.rows ?? []).map((r) => r.id.slice("panel:".length));
}

test("the classic top bar, the Desktop rail and the palette's Panels group are built from the same element ids", () => {
  registerCore();
  const elements = E.panelElements(CORE_ELEMENTS).map((e) => e.id);
  assert.ok(elements.length >= 10, "the classic top bar's panels are elements");
  const bar = classicTopBarToggles();
  const rail = desktopRailPanels();
  const palette = palettePanels();
  // The rail and the palette keep the list's order; the top bar keeps its own (`toolbar.order`).
  assert.deepEqual(rail, elements);
  assert.deepEqual(palette, elements);
  assert.deepEqual([...bar].sort(), [...elements].sort());
});

test("a panel dropped from the list leaves all three surfaces", () => {
  registerCore();
  const without = CORE_ELEMENTS.filter((e) => e.id !== "core:scene");
  assert.ok(!E.classicBarIds(without).includes("core:scene"));
  assert.ok(!E.railToolsOf(without).includes("panel:core:scene"));
  assert.ok(!E.panelElements(without).some((e) => e.id === "core:scene"));
});

test("the Desktop rail is the elements placed on a rail, a line wherever the job changes", () => {
  const rail = E.railToolsOf(CORE_ELEMENTS);
  assert.deepEqual(D.DESKTOP_RAIL_TOOLS, rail);
  assert.equal(rail[0], "core:open-file");
  assert.equal(rail[1], "panel:core:storage", "Storage right after Open");
  // The tools the rail had before it was derived are all still on it.
  for (const id of ["core:fit-all", "core:fit-selection", "core:reset-camera", "core:view.isometric", "core:hide-selected", "core:hide-others", "core:show-all", "core:measure", "core:select-all", "core:clear-selection", "core:select-parent", "core:select-child", "core:select-prev-sibling", "core:select-next-sibling", "core:edges", "core:color-legend", "core:data-dock", "core:fea-clear-isolation", "core:undo", "core:redo"]) {
    assert.ok(rail.includes(id), id);
  }
  // A separator between jobs, never two in a row or at an end.
  assert.notEqual(rail[0], RAIL_SEPARATOR);
  assert.notEqual(rail[rail.length - 1], RAIL_SEPARATOR);
  for (let i = 1; i < rail.length; i++) assert.ok(!(rail[i] === RAIL_SEPARATOR && rail[i - 1] === RAIL_SEPARATOR));
  const jobOf = (cmd: string) => E.elementOfCommand(cmd, CORE_ELEMENTS)!.job;
  for (let i = 1; i < rail.length; i++) {
    if (rail[i] === RAIL_SEPARATOR || rail[i - 1] === RAIL_SEPARATOR) continue;
    assert.equal(jobOf(rail[i]), jobOf(rail[i - 1]), `no line between ${rail[i - 1]} and ${rail[i]}: same job`);
  }
});

test("the connection menu is on the classic bar but is not a panel to dock (not on the rail, not in Panels)", () => {
  assert.ok(E.classicBarIds(CORE_ELEMENTS).includes("core:ws-status"));
  assert.ok(!E.railToolsOf(CORE_ELEMENTS).includes("panel:core:ws-status"));
  assert.ok(!E.panelElements(CORE_ELEMENTS).some((e) => e.id === "core:ws-status"));
});

// ── Runs: where from ──────────────────────────────────────────────────────────────────────

test("a command run records its source, and recents put it first", () => {
  C.resetCommands();
  C.clearRecentCommands();
  const runs: { id: string; source: string }[] = [];
  const off = C.subscribeCommandRuns((r) => runs.push({ id: r.id, source: r.source }));
  let n = 0;
  C.registerCommand({ id: "demo:a", label: "A", run: () => n++ }, "demo");
  C.registerCommand({ id: "demo:b", label: "B", run: () => n++, disabledReason: () => "never" }, "demo");
  assert.equal(C.runCommand("demo:a", { source: "rail" }), true);
  assert.equal(C.runCommand("demo:b", { source: "palette" }), false, "a refused run is not recorded");
  assert.equal(C.runListedCommand({ id: "panel:demo", run: () => n++ }, "palette"), true, "an unregistered (panel) command runs and is recorded");
  assert.equal(C.runCommand("demo:a"), true);
  off();
  assert.equal(n, 3);
  assert.deepEqual(runs, [
    { id: "demo:a", source: "rail" },
    { id: "panel:demo", source: "palette" },
    { id: "demo:a", source: "api" },
  ]);
  assert.deepEqual(C.recentCommandIds(), ["demo:a", "panel:demo"]);
  C.resetCommands();
});

test("a command's kind and job: its own, else guessed", () => {
  assert.equal(C.commandKind({ id: "panel:core:tree" }), "navigate");
  assert.equal(C.commandKind({ id: "mode:results" }), "navigate");
  assert.equal(C.commandKind({ id: "x", checked: () => true }), "toggle");
  assert.equal(C.commandKind({ id: "x" }), "action");
  assert.equal(C.commandKind({ id: "x", kind: "setting" }), "setting");
  assert.equal(C.commandJob({ id: "x", group: "Help" }), "help");
  assert.equal(C.commandJob({ id: "x", group: "Section" }), "cut-measure");
  assert.equal(C.commandJob({ id: "x", group: "Who knows" }), "tools");
  assert.equal(C.commandJob({ id: "x", group: "Who knows", job: "files" }), "files");
});
