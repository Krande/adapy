// A panel's command in the palette: found by its (possibly shell-renamed) displayed title, by
// its own core title, and by a declared alias; a panel's own inner tab gets a command of its
// own, filtered by the tab's `available()`, and revealing it switches the tab through
// `revealPanel`'s `selectTab` side-channel. Dependency-free, like the modules under test.

import assert from "node:assert/strict";
import { beforeEach, test } from "node:test";

import type { PanelSpec } from "@/layout/panel";
import { basePanelTitle, isTopLevelPanel, listTopLevelPanels, registerPanel, resetPanelRegistry, setPanelOverrides } from "@/layout/registry";
import { bindingController, reveal, revealPanel, setPanelController } from "@/layout/reveal";
import { commandRank, listCommands } from "@/layout/commands";

const body = async () => ({ default: () => null });

function spec(id: string, extra: Partial<PanelSpec> = {}): PanelSpec {
  return { id, title: id, body, ...extra };
}

beforeEach(() => {
  resetPanelRegistry();
  setPanelController(null);
});

// ── basePanelTitle / isTopLevelPanel / listTopLevelPanels ──────────────────────────────────

test("basePanelTitle is the panel's OWN title, unaffected by a shell's override", () => {
  registerPanel(spec("core:tree", { title: "Selection tree" }), "core");
  assert.equal(basePanelTitle("core:tree"), "Selection tree");
  setPanelOverrides({ "core:tree": { title: "Outliner" } });
  assert.equal(basePanelTitle("core:tree"), "Selection tree", "the override changed the VIEW, not the registration");
  assert.equal(basePanelTitle("core:missing"), undefined);
});

test("isTopLevelPanel: no placement, or a placement with no parent anywhere, is top-level; one hosted inside another is not", () => {
  assert.equal(isTopLevelPanel({ placement: undefined }), true);
  assert.equal(isTopLevelPanel({ placement: { classic: { zone: "z" } } }), true);
  assert.equal(isTopLevelPanel({ placement: { classic: { zone: "z", parent: "core:host" } } }), false);
  // At least one preset without a parent still counts as top-level (a plugin's panel may be
  // hosted as a tab in one preset and stand alone in another).
  assert.equal(
    isTopLevelPanel({ placement: { classic: { zone: "z", parent: "core:host" }, docked: { zone: "z" } } }),
    true,
  );
});

test("listTopLevelPanels excludes a panel placed only as another's tab/section, env-filters like listPanels", () => {
  registerPanel(spec("core:a"), "core");
  registerPanel(spec("core:b", { placement: { classic: { zone: "z", parent: "core:a" } } }), "core");
  registerPanel(spec("core:c", { available: (env) => env.restMode === true }), "core");
  assert.deepEqual(listTopLevelPanels().map((p) => p.id), ["core:a", "core:c"]);
  assert.deepEqual(listTopLevelPanels({ restMode: true }).map((p) => p.id), ["core:a", "core:c"]);
  assert.deepEqual(listTopLevelPanels({ restMode: false }).map((p) => p.id), ["core:a"]);
});

// ── the palette's panel command: title, core title, aliases ────────────────────────────────

function panelCommand(id: string) {
  return listCommands().find((c) => c.id === `panel:${id}`);
}

test("a panel's command label follows a shell's override; its core title and declared aliases are still found", () => {
  registerPanel(spec("core:tree", { title: "Selection tree", aliases: ["outliner"] }), "core");
  setPanelOverrides({ "core:tree": { title: "Outliner" } });
  const cmd = panelCommand("core:tree")!;
  assert.equal(cmd.label, "Outliner", "the shell's own renamed title is what is shown");
  // Found by the shown title...
  assert.ok(commandRank("outliner", cmd) !== null, "the shell's own name");
  // ...AND by the panel's original core title, which a shell's rename must not hide.
  assert.ok(commandRank("selection", cmd) !== null, "the core's own name, even though a shell renamed it");
  assert.ok(commandRank("tree", cmd) !== null);
});

test("a declared alias is found even without any shell override at all", () => {
  registerPanel(spec("core:tree", { title: "Selection tree", aliases: ["outliner"] }), "core");
  const cmd = panelCommand("core:tree")!;
  assert.equal(cmd.label, "Selection tree");
  assert.ok(commandRank("outliner", cmd) !== null, "an alias works on core's own UI too, not only a renamed shell");
});

test("a panel with no aliases and no override keeps the old, minimal keywords (no regression)", () => {
  registerPanel(spec("core:plain", { title: "Plain" }), "core");
  const cmd = panelCommand("core:plain")!;
  assert.equal(cmd.keywords, undefined);
});

// ── per-tab commands ────────────────────────────────────────────────────────────────────────

test("a declared tab gets its own command, labelled '<tab> (<panel>)', found by its own aliases", () => {
  registerPanel(
    spec("core:tree", {
      title: "Selection tree",
      tabs: [
        { id: "files", label: "Scene" },
        { id: "assets", label: "Sources", aliases: ["storage browser"] },
      ],
    }),
    "core",
  );
  const sources = listCommands().find((c) => c.id === "panel:core:tree:tab:assets")!;
  assert.ok(sources, "Sources gets its own command");
  assert.equal(sources.label, "Sources (Selection tree)");
  assert.ok(commandRank("sources", sources) !== null);
  assert.ok(commandRank("storage browser", sources) !== null);
  const scene = listCommands().find((c) => c.id === "panel:core:tree:tab:files")!;
  assert.ok(scene, "every declared tab gets a command, not only the hard-to-find one");
});

test("a tab's available() gates its command; an unavailable tab gets none", () => {
  let on = false;
  registerPanel(
    spec("core:tree", {
      title: "Selection tree",
      tabs: [{ id: "assets", label: "Sources", available: () => on }],
    }),
    "core",
  );
  assert.equal(listCommands().find((c) => c.id === "panel:core:tree:tab:assets"), undefined);
  on = true;
  assert.ok(listCommands().find((c) => c.id === "panel:core:tree:tab:assets"));
});

test("a panel hosted inside another (not top-level) contributes no panel/tab commands of its own", () => {
  registerPanel(spec("core:host"), "core");
  registerPanel(
    spec("core:hosted", { placement: { classic: { zone: "z", parent: "core:host" } }, tabs: [{ id: "a", label: "A" }] }),
    "core",
  );
  assert.equal(panelCommand("core:hosted"), undefined);
  assert.equal(listCommands().find((c) => c.id === "panel:core:hosted:tab:a"), undefined);
});

// ── revealPanel: opens the panel, and switches its tab through selectTab ────────────────────

test("revealPanel opens the panel and calls its own selectTab with the requested tab id", () => {
  const opened: string[] = [];
  const selected: string[] = [];
  registerPanel(
    spec("core:tree", {
      binding: { isOpen: () => false, setOpen: (o) => opened.push(String(o)), subscribe: () => () => {} },
      tabs: [{ id: "assets", label: "Sources" }],
      selectTab: (id) => selected.push(id),
    }),
    "core",
  );
  assert.equal(revealPanel("core:tree", { tab: "assets" }), true);
  assert.deepEqual(opened, ["true"], "the panel itself opened");
  assert.deepEqual(selected, ["assets"]);
});

test("revealPanel with no tab option behaves exactly like reveal", () => {
  let openedWith: boolean | null = null;
  registerPanel(
    spec("core:a", { binding: { isOpen: () => false, setOpen: (o) => (openedWith = o), subscribe: () => () => {} } }),
    "core",
  );
  assert.equal(revealPanel("core:a"), true);
  assert.equal(openedWith, true);
});

test("revealPanel on a panel with no selectTab at all: the panel still opens, the tab request is a warned no-op", () => {
  let openedWith: boolean | null = null;
  registerPanel(
    spec("core:a", { binding: { isOpen: () => false, setOpen: (o) => (openedWith = o), subscribe: () => () => {} } }),
    "core",
  );
  assert.equal(revealPanel("core:a", { tab: "whatever" }), true);
  assert.equal(openedWith, true);
});

test("revealPanel: an unknown panel id behaves like reveal (false, warned, no throw)", () => {
  assert.equal(revealPanel("core:nope", { tab: "x" }), false);
});

test("revealPanel honours an installed layout PanelController, same as reveal -- a shell's own layout decides what 'show' means", () => {
  const selected: string[] = [];
  registerPanel(spec("core:tree", { tabs: [{ id: "assets", label: "Sources" }], selectTab: (id) => selected.push(id) }), "core");
  const seen: string[] = [];
  setPanelController({
    isOpen: () => false,
    reveal: (id) => (seen.push(id), true),
    hide: () => true,
  });
  try {
    assert.equal(revealPanel("core:tree", { tab: "assets" }), true);
    assert.deepEqual(seen, ["core:tree"]);
    assert.deepEqual(selected, ["assets"], "the tab switch runs regardless of which controller revealed the panel");
  } finally {
    setPanelController(null);
  }
});

// Sanity: reveal/bindingController themselves are unaffected by this file's additions.
test("plain reveal is untouched by revealPanel's addition", () => {
  let shown = false;
  registerPanel(
    spec("core:a", { binding: { isOpen: () => shown, setOpen: (o) => (shown = o), subscribe: () => () => {} } }),
    "core",
  );
  assert.equal(reveal("core:a"), true);
  assert.equal(shown, true);
  assert.equal(bindingController.isOpen("core:a"), true);
});
