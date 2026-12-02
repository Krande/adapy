// The Model panel (core's component list) drawn in its two views over a two-structure
// model: the View option, the group rows with their counts and INCLUDE marks, the item
// rows dimmed by their effective include state, and the per-row actions kept.

import assert from "node:assert/strict";
import { test } from "node:test";

const { setServerState } = await import("../fixtures/panelRealm");

const React = (await import("react")).default;
const { renderToStaticMarkup } = await import("react-dom/server");
const { ComponentList, ComponentListBody } = await import("@/components/viewer/cellbuilder/panel/ComponentList");
const { useCellBuilderStore } = await import("@/state/cellBuilderStore");
const { useModelPanelViewStore } = await import("@/state/modelPanelViewStore");

type Doc = import("@/services/viewerApi").ProceduralDoc;

const doc: Doc = {
  schema_version: "1.1",
  grid: {},
  blueprint: {},
  spaces: [
    { NAME: "deckA", X: 0, Y: 0, Z: 0, DX: 10, DY: 10, DZ: 4, STRUCTURE_NAME: "Topside" },
    { NAME: "leg", X: 0, Y: 0, Z: -30, DX: 4, DY: 4, DZ: 30, STRUCTURE_NAME: "Jacket" },
  ],
  equipments: [
    { NAME: "pump", SPACE_NAME: "deckA", SPACE_LOC: "ROOF", X: 1, Y: 1, Z: 0, LX: 1, LY: 1, LZ: 1, DESCRIPTION: "pump" },
    { NAME: "tank", INCLUDE: false, SPACE_NAME: "deckA", SPACE_LOC: "FLOOR", X: 5, Y: 5, Z: 0, LX: 2, LY: 2, LZ: 2 },
    { NAME: "buoy", X: -20, Y: -20, Z: 0, LX: 1, LY: 1, LZ: 1, GLOBAL_COORDS: true },
  ],
  openings: [{ NAME: "door", SPACE_NAME: "deckA", SUBTYPE: "door", USE_GLOBAL_COORDS: true, X: 2, Y: 0, Z: 0, DX: 1, DY: 0.2, DZ: 2 }],
  groups: [
    { name: "Topside", blueprint: "steel_stru" },
    { name: "Jacket", blueprint: "jacket", include: false },
  ],
};

// Server rendering reads a store's INITIAL snapshot: load the doc, then mirror what it
// set (and the view option, below) into that snapshot with setServerState.
useCellBuilderStore.getState().loadFromDoc(doc);
{
  const s = useCellBuilderStore.getState();
  setServerState(useCellBuilderStore, { cells: s.cells, groups: s.groups, loftMembers: s.loftMembers, active: { modelId: "m-1", name: "Model A", revision: 2 } });
}
const setView = (view: import("@/utils/cellbuilder/modelTree").ModelView) => {
  useModelPanelViewStore.getState().setView(view);
  setServerState(useModelPanelViewStore, { view });
};
const fold = (key: string, collapsed: boolean) => {
  useModelPanelViewStore.getState().setCollapsed(key, collapsed);
  setServerState(useModelPanelViewStore, { collapsed: useModelPanelViewStore.getState().collapsed });
};

const render = (el: React.ReactElement) => renderToStaticMarkup(el);
const list = () => render(React.createElement(ComponentList));
const rows = (html: string) => [...html.matchAll(/data-component-row="[^"]+"[^>]*>/g)].length;
const groupsOf = (html: string) => [...html.matchAll(/data-component-group="([^"]+)" data-group-kind="([^"]+)" data-include-mark="([^"]+)"/g)].map((m) => `${m[2]}:${m[1].split(":")[1]}=${m[3]}`);
const rowState = (html: string, name: string) => {
  const id = Object.values(useCellBuilderStore.getState().cells).find((c) => c.name === name)?.id;
  return new RegExp(`data-component-row="${id}" data-include-state="([a-z-]+)"`).exec(html)?.[1];
};

test("flat (the default): every component, no group rows, the View option on top", () => {
  setView("flat");
  const html = list();
  assert.match(html, /data-model-view-active="flat"/);
  assert.match(html, /aria-label="Model view"/);
  assert.match(html, /<option[^>]*value="flat"[^>]*>Flat</);
  assert.match(html, /<option[^>]*value="tree"[^>]*>Structure tree</);
  assert.doesNotMatch(html, /By structure/, "the one grouped view is the structure tree");
  assert.equal(rows(html), 6);
  assert.deepEqual(groupsOf(html), []);
  // The per-row actions are still there.
  assert.match(html, /title="Delete"/);
  assert.match(html, /<option[^>]*value="window"/);
  assert.match(html, /<span class="text-gray-400 truncate">pump<\/span>/, "the equipment type");
  assert.match(html, />roof</, "SPACE_LOC as a label");
});

test("rows carry their effective include state and dim when not built; the checkbox is the own flag", () => {
  setView("flat");
  const html = list();
  assert.equal(rowState(html, "deckA"), "included");
  assert.equal(rowState(html, "tank"), "excluded");
  assert.equal(rowState(html, "leg"), "excluded-by-structure", "the Jacket is left out");
  assert.match(html, /aria-label="Include tank in build"[^>]*aria-checked="false"/);
  assert.match(html, /aria-label="Include leg in build"[^>]*aria-checked="true"/, "its own flag stays true");
  assert.match(html, /title="Left out of the build with its structure"/);
  assert.match(html, /title="Left out of the build \(INCLUDE = false\)"/);
  // I4: "leg" is ticked but excluded BY ITS STRUCTURE -- its checkbox greys out like its name,
  // so the row does not read as plainly built. "tank" is unticked on its OWN flag: a plain,
  // unchecked checkbox already says so, so it is not additionally dimmed.
  assert.match(html, /class="[^"]*opacity-50[^"]*"[^>]*aria-label="Include leg in build"/, "excluded-by-structure dims the checkbox too");
  assert.doesNotMatch(
    html,
    /class="[^"]*opacity-50[^"]*"[^>]*aria-label="Include tank in build"/,
    "a plain excluded (own flag off) checkbox is not also dimmed",
  );
});

test("I3: a plugin's setCellIncludeRule excludes equipment/an opening in the Model panel the same way an excluded ref already dims (I4)", async () => {
  const {setCellIncludeRule} = await import("@/utils/cellbuilder/include");
  setView("flat");
  try {
    setCellIncludeRule((cell) => cell.name === "pump" || cell.name === "door");
    const html = list();
    assert.equal(rowState(html, "pump"), "excluded-by-parent");
    assert.equal(rowState(html, "door"), "excluded-by-parent");
    assert.equal(rowState(html, "buoy"), "included", "the rule excludes by name, not every cell");
    // Its own flag is untouched (ticked); the name/swatch dims (stateClass) and the checkbox
    // dims too (I4's checkboxDimmed), same as "excluded-by-structure" above.
    assert.match(html, /aria-label="Include pump in build"[^>]*aria-checked="true"/);
    assert.match(html, /class="[^"]*opacity-50[^"]*"[^>]*aria-label="Include pump in build"/);
    assert.match(html, /title="Left out of the build by something else \(its own flag is untouched\)"/);
  } finally {
    setCellIncludeRule(null);
  }
});

test("the structure tree: structure -> space -> its equipment and openings; a space's mark is its own flag, not a cascade", () => {
  setView("tree");
  const html = list();
  const deckA = Object.values(useCellBuilderStore.getState().cells).find((c) => c.name === "deckA")!.id;
  assert.deepEqual(groupsOf(html), [
    "structure:Topside=on",
    // deckA's own INCLUDE is absent (= included); the tank placed in it is INCLUDE:false, but
    // that no longer shows as "mixed" here -- the checkbox is the space's OWN flag alone.
    `cell:${deckA}=on`,
    "structure:Jacket=off",
    `cell:${Object.values(useCellBuilderStore.getState().cells).find((c) => c.name === "leg")!.id}=on`,
    "none:=on",
    "unassigned:=on",
  ]);
  assert.match(html, /aria-label="Include space deckA in build"[^>]*aria-checked="true"/);
  assert.match(html, />deckA<\/span><span class="text-gray-400">\(4\)</, "the space and the three things in it");
  assert.match(html, />Unassigned<\/span><span class="text-gray-400">\(1\)</);
  assert.match(html, /aria-label="Include structure Jacket in build"[^>]*aria-checked="false"/);
  assert.match(html, /aria-label="Frame Topside"/);
  // Depth shows as indentation, one INDENT_STEP (24px) per level: the structure at 2px, its
  // space at 26px, the pump in the space at 50px -- each name one step in from its parent's.
  assert.match(html, /data-component-group="structure:Topside"[^>]*><div[^>]*padding-left:2px/);
  assert.match(html, new RegExp(`data-component-group="cell:${deckA}"[^>]*><div[^>]*padding-left:26px`));
  assert.match(html, /data-component-row="[^"]+" data-include-state="included"[^>]*padding-left:50px/);
  assert.equal(rows(html), 4, "spaces are group rows here, the other four are items");
});

test("unticking a space's own flag leaves its children's own checkbox checked; they draw excluded-by-space", () => {
  setView("tree");
  const deckA = Object.values(useCellBuilderStore.getState().cells).find((c) => c.name === "deckA")!.id;
  const pump = Object.values(useCellBuilderStore.getState().cells).find((c) => c.name === "pump")!.id;
  useCellBuilderStore.getState().setCellsIncluded([deckA], false);
  setServerState(useCellBuilderStore, { cells: useCellBuilderStore.getState().cells });
  try {
    const html = list();
    assert.match(html, /aria-label="Include space deckA in build"[^>]*aria-checked="false"/, "the space's own flag");
    assert.match(html, /data-component-group="cell:[^"]+" data-group-kind="cell" data-include-mark="off"/);
    assert.match(
      html,
      new RegExp(`data-component-row="${pump}" data-include-state="excluded-by-space"`),
      "drawn left out with its space",
    );
    assert.match(
      html,
      /aria-label="Include pump in build"[^>]*aria-checked="true"/,
      "the pump's own INCLUDE is untouched -- the space checkbox no longer cascades",
    );
  } finally {
    useCellBuilderStore.getState().setCellsIncluded([deckA], true);
    setServerState(useCellBuilderStore, { cells: useCellBuilderStore.getState().cells });
  }
});

test("a folded group row hides its children; the choice of view is remembered in this browser", () => {
  setView("tree");
  fold("structure:Topside", true);
  const html = list();
  assert.match(html, /aria-label="Expand Topside"/);
  assert.equal(rows(html), 1, "the Topside's rows are folded away; the buoy stays");
  fold("structure:Topside", false);
  assert.equal(rows(list()), 4);
  // Kept by the store's `persist` (versioned); the view only, the folded rows are this session's.
  assert.deepEqual(JSON.parse(globalThis.localStorage.getItem("ada:model-panel-view") ?? "null"), { state: { view: "tree" }, version: 1 });
  setView("flat");
  assert.deepEqual(JSON.parse(globalThis.localStorage.getItem("ada:model-panel-view") ?? "null")?.state, { view: "flat" });
});

test("the panel body carries the count and the View option in its header", () => {
  const html = render(React.createElement(ComponentListBody));
  assert.match(html, /data-component-list-panel=""/);
  assert.match(html, />6 components</);
  assert.equal((html.match(/aria-label="Model view"/g) ?? []).length, 1, "once, in the header");
});

test("a view kept the old way (the bare id, before the store was versioned) still opens in it", async () => {
  globalThis.localStorage.setItem("ada:model-panel-view", "tree");
  await useModelPanelViewStore.persist.rehydrate();
  assert.equal(useModelPanelViewStore.getState().view, "tree");
  globalThis.localStorage.setItem("ada:model-panel-view", "structure"); // an older name of the tree
  await useModelPanelViewStore.persist.rehydrate();
  assert.equal(useModelPanelViewStore.getState().view, "tree");
  globalThis.localStorage.setItem("ada:model-panel-view", "garbage");
  await useModelPanelViewStore.persist.rehydrate();
  assert.equal(useModelPanelViewStore.getState().view, "flat");
});
