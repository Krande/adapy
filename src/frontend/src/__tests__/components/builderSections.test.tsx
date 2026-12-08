// Topology > Input's properties, core's part: the builder's pick is one layout (the item at 70:
// its space and structure as a parents line first, then its badge and name, its geometry and its
// groups), a structure on its own is the section at 74, and a plugin's section slots between them;
// the grid and snapping options are a Settings page a command opens; a shell hears of a failed
// compile.

import assert from "node:assert/strict";
import { test } from "node:test";

import type { ProceduralDoc } from "@/services/viewerApi";

await import("../fixtures/panelRealm");

const React = (await import("react")).default;
const { renderToStaticMarkup } = await import("react-dom/server");
const { AdaViewerProvider } = await import("@/state/AdaViewerContext");
const { ObjectInfoBody, CORE_PROPERTY_PROVIDERS } = await import("@/components/info_box_selected_object/ObjectInfoBoxComponent");
const { providersFor } = await import("@/plugins/propertyProviders");
const { useCellBuilderStore } = await import("@/state/cellBuilderStore");
const { registerBuilderRefs } = await import("@/plugins/builderRefs");
const { SETTINGS_SECTIONS } = await import("@/components/settings/settingsSections");
const { SettingsBody } = await import("@/components/settings/SettingsPanel");
const { setSettingsHost } = await import("@/components/settings/settingsTab");
const { CORE_COMMAND_IDS } = await import("@/layout/coreCommandIds");
const { registerCoreCommands } = await import("@/layout/coreCommands");
const { runCommand } = await import("@/layout/commands");
const { onCompileFailed, selectCompileFailure } = await import("@/state/cellbuilder/compileFailures");
type Snapshot = import("@/plugins/propertyProviders").SelectionSnapshot;

const st = () => useCellBuilderStore.getState();
// A server render reads the stores' initial state: render the builder store as it is now, then
// put its initial state back.
const pristine = { ...useCellBuilderStore.getInitialState() };
const inViewer = (el: React.ReactElement) => {
  Object.assign(useCellBuilderStore.getInitialState(), st());
  try {
    return renderToStaticMarkup(React.createElement(AdaViewerProvider, null, el));
  } finally {
    Object.assign(useCellBuilderStore.getInitialState(), pristine);
  }
};

const doc = {
  schema_version: "1.1",
  grid: {},
  blueprint: {},
  spaces: [{ NAME: "room", X: 0, Y: 0, Z: 0, DX: 4, DY: 4, DZ: 3, STRUCTURE_NAME: "Upper" }],
  equipments: [{ NAME: "pump", X: 1, Y: 1, Z: 0, LX: 1, LY: 1, LZ: 1, SPACE_NAME: "room" }],
  groups: [{ name: "Upper", blueprint: "plate" }],
} as unknown as ProceduralDoc;

const none: Snapshot = { kind: "none", name: null, meshName: null, count: 0, hasEntities: true, cellBuilderActive: true };

test("the builder's sections are the item at 70 and a lone structure at 74, and a plugin's slots between them", () => {
  const plugins = [
    { id: "after-item", order: 71, match: () => true, render: () => null },
    { id: "after-space", order: 73, match: () => true, render: () => null },
  ];
  const ids = (sel: Snapshot) =>
    providersFor(sel, CORE_PROPERTY_PROVIDERS, plugins)
      .map((p) => p.id)
      .filter((id) => id.startsWith("cellbuilder-") || id.startsWith("after-"));
  const ref: Snapshot = { ...none, kind: "ref", name: "r", count: 1, refOwner: "p", refKey: "k", structure: "Upper", space: "room" };
  // A pick's space and structure are its parents line, inside the item: no sections of their own.
  assert.deepEqual(ids(ref), ["cellbuilder-item", "after-item", "after-space"]);
  assert.deepEqual(ids({ ...ref, kind: "cell", space: undefined }), ["cellbuilder-item", "after-item", "after-space"]);
  assert.deepEqual(ids({ ...none, structure: "Upper" }), ["after-item", "after-space", "cellbuilder-structure"], "the active structure, nothing picked");
  assert.deepEqual(ids(none), ["after-item", "after-space"]);
});

/** Where `marker` first appears in `html`, or -1. */
const at = (html: string, marker: string) => html.indexOf(marker);

test("a picked equipment: where it is first (its space and structure), then its badge and name, its geometry, its groups", () => {
  st().open("m", "Model", 1, doc);
  try {
    const pump = Object.values(st().cells).find((c) => c.name === "pump")!;
    st().setSelection({ kind: "cell", cellId: pump.id });
    const html = inViewer(React.createElement(ObjectInfoBody));
    assert.ok(at(html, 'data-builder-section="item"') >= 0);
    assert.equal(at(html, 'data-builder-section="space"'), -1, "the space is the parents line, not a section");
    assert.equal(at(html, 'data-builder-section="structure"'), -1, "so is the structure");
    const order = [
      "data-property-parents",
      "data-property-header",
      'data-property-group="Geometry"', // Position, Size, Rotation° and COG, one grid
      'data-property-group="Placement"', // Location only now
      'data-property-group="Mass"',
      'data-property-group="Systems"',
    ];
    const where = order.map((m) => at(html, m));
    assert.ok(where.every((w, i) => w >= 0 && (i === 0 || w > where[i - 1])), `in order: ${where}`);
    assert.match(html, /data-property-parents="">.*title="Select space room">room<\/button>.*title="Select structure Upper">Upper<\/button>.*\[plate\]/);
    assert.match(html, /aria-label="Name of [^"]* pump"/, "renamed in place");
    assert.match(html, /aria-label="Position X"/);
    // Rotation° and COG now share the Geometry grid, not their own inline row/style.
    assert.match(html, /data-property-group="Geometry">[\s\S]*?Rotation°[\s\S]*?aria-label="Rotation° Z"[\s\S]*?COG[\s\S]*?aria-label="COG Z"/);
    assert.doesNotMatch(html, /aria-label="Rotation Z \(ROT_Z\)"/, "the old separate Rotation row is gone");
    // What the Model panel and the toolbar do is not repeated here.
    assert.doesNotMatch(html, />(Move|Rotate|Resize)<\/button>/, "no gizmo buttons");
    assert.doesNotMatch(html, /Include in build/, "no include toggle");
    assert.doesNotMatch(html, /<span class="font-semibold">Properties<\/span>/, "no nested Properties");
    // The space itself picked: no space in its parents line, its structure still there.
    const room = Object.values(st().cells).find((c) => c.name === "room")!;
    st().setSelection({ kind: "cell", cellId: room.id });
    const own = inViewer(React.createElement(ObjectInfoBody));
    assert.doesNotMatch(own, /title="Select space room"/);
    assert.match(own, /title="Select structure Upper"/);
    for (const g of ["Grid", "Beams", "Enclosed", "General"]) assert.match(own, new RegExp(`data-property-group="${g}"`), g);
    assert.match(own, /data-field="Create">[\s\S]*?aria-label="X \(GRID_X_CREATE\)"[\s\S]*?aria-label="Z \(GRID_Z_CREATE\)"/, "Grid X / Y / Z on one row");
    // Named views, in the viewer's own Alt+1..6 order (Top/Bottom/Front/Back/Left/Right).
    assert.match(
      own,
      /data-field="Exclude side">[\s\S]*?Exclude Top \(SE1\)[\s\S]*?Exclude Bottom \(SE0\)[\s\S]*?Exclude Front \(SE2\)[\s\S]*?Exclude Back \(SE3\)[\s\S]*?Exclude Left \(SE4\)[\s\S]*?Exclude Right \(SE5\)/,
      "Top Bottom Front Back Left Right, in that order",
    );
    // FUNCTION, GIRDER_AS_PLATE and DESCRIPTION, missing from the form before.
    assert.match(own, /data-field="Function">[\s\S]*?aria-label="Function \(FUNCTION\)"/);
    assert.match(own, /data-field="Girder as plate">[\s\S]*?aria-label="Girder as plate \(GIRDER_AS_PLATE\)"/);
    assert.match(own, /data-field="Description">[\s\S]*?aria-label="Description \(DESCRIPTION\)"/);
    // The built-in engine: Room / plated walls still offered.
    assert.match(own, /data-field="Room">/);
    assert.equal(at(own, 'data-builder-section="structure"'), -1);
    // Nothing picked: the active structure has its own view.
    st().setSelection(null);
    st().setActiveGroup("Upper");
    const idle = inViewer(React.createElement(ObjectInfoBody));
    assert.ok(idle.includes('data-builder-section="structure"'));
    assert.equal(idle.includes('data-builder-section="item"'), false);
    assert.match(idle, /aria-label="Name of structure Upper"/);
    assert.match(idle, /data-field="Blueprint"/);
    // 2026-12-03 review feedback: Include and Colour no longer repeat here -- the Model
    // panel's own checkbox (and swatch) are enough.
    assert.doesNotMatch(idle, /aria-label="Include structure Upper in build"/);
    assert.doesNotMatch(idle, /aria-label="Colour of group Upper"/);
  } finally {
    st().close();
  }
});

test("length/coordinate fields step by the builder's own grid step, non-length fields keep their own", () => {
  st().open("m", "Model", 1, doc);
  st().setGridStep(0.65);
  try {
    const pump = Object.values(st().cells).find((c) => c.name === "pump")!;
    st().setSelection({ kind: "cell", cellId: pump.id });
    const html = inViewer(React.createElement(ObjectInfoBody));
    // Position/Size (the Geometry grid) and COG: lengths, step the grid.
    assert.match(html, /step="0\.65"[^>]*aria-label="Position X"/);
    assert.match(html, /step="0\.65"[^>]*aria-label="Size X"/);
    assert.match(html, /step="0\.65"[^>]*aria-label="COG X"/);
    // Rotation is degrees, not a length: unaffected.
    assert.match(html, /step="15"[^>]*aria-label="Rotation° Z"/);
    // Mass (kg) is not a length: its own explicit step, unaffected.
    assert.match(html, /step="100"[^>]*aria-label="Dry \[kg\] \(massDry\)"/);

    const room = Object.values(st().cells).find((c) => c.name === "room")!;
    st().setSelection({ kind: "cell", cellId: room.id });
    const own = inViewer(React.createElement(ObjectInfoBody));
    assert.match(own, /step="0\.65"[^>]*aria-label="Position X"/);
    // Priority is unitless: its own explicit step, unaffected.
    assert.match(own, /step="1"[^>]*aria-label="Priority \(PRIORITY\)"/);

    // A structure's own Position (BuilderStructureSection, nothing picked): also a length.
    st().setSelection(null);
    st().setActiveGroup("Upper");
    const idle = inViewer(React.createElement(ObjectInfoBody));
    assert.match(idle, /step="0\.65"[^>]*aria-label="Structure Upper position X"/);

    // A picked face's "Extend by" (spaceGroups.tsx): also a length.
    st().setSelection({ kind: "face", cellId: room.id, faceIndex: 0 });
    const faced = inViewer(React.createElement(ObjectInfoBody));
    assert.match(faced, /step="0\.65"[^>]*aria-label="Extend by"/);
  } finally {
    st().close();
    st().setGridStep(0.1);
  }
});

test("gridStep 0 (no snap) falls back to a step of 0.1 for a length field, not step 0", () => {
  st().open("m", "Model", 1, doc);
  st().setGridStep(0);
  try {
    const pump = Object.values(st().cells).find((c) => c.name === "pump")!;
    st().setSelection({ kind: "cell", cellId: pump.id });
    const html = inViewer(React.createElement(ObjectInfoBody));
    assert.match(html, /step="0\.1"[^>]*aria-label="Position X"/);
  } finally {
    st().close();
    st().setGridStep(0.1);
  }
});

test("a field's label carries the engine's help for its column as a tooltip, the column named first", () => {
  st().open("m", "Model", 1, doc);
  const engines = st().engines;
  useCellBuilderStore.setState({
    engines: [{ id: "x", slug: st().selectedEngine, name: "x", description: "", revision: 0, field_help: { spaces: { GRID_X_CREATE: "Use in building X grid" } } }],
  });
  try {
    const room = Object.values(st().cells).find((c) => c.name === "room")!;
    st().setSelection({ kind: "cell", cellId: room.id });
    const html = inViewer(React.createElement(ObjectInfoBody));
    assert.match(html, /data-field="Create"><span class="[^"]*cursor-help[^"]*" title="GRID_X_CREATE — Use in building X grid">Create<\/span>/);
    assert.match(html, /<label class="inline-flex items-center gap-0.5" title="GRID_X_CREATE — Use in building X grid"><input type="checkbox"[^>]*aria-label="X \(GRID_X_CREATE\)"/);
  } finally {
    useCellBuilderStore.setState({ engines });
    st().close();
  }
});

// ── the space's Beams group: Directions (was Switch), Floor flip and Flip beams gated by the
// SELECTED engine's own field help, no engine named in core ────────────────────────────────

/** Opens `doc`, selects "room", renders its Properties panel with `fieldHelp` as the selected
 *  engine's field_help (merged over `{}` when a key is omitted), and returns the HTML. */
function beamsHtml(fieldHelp: Record<string, Record<string, string>>): string {
  st().open("m", "Model", 1, doc);
  useCellBuilderStore.setState({
    engines: [{ id: "x", slug: st().selectedEngine, name: "x", description: "", revision: 0, field_help: fieldHelp }],
  });
  const room = Object.values(st().cells).find((c) => c.name === "room")!;
  st().setSelection({ kind: "cell", cellId: room.id });
  return inViewer(React.createElement(ObjectInfoBody));
}

test("Beams/Directions: no engine field help at all -> the row is still there, under its new label, with the plain fallback text", () => {
  try {
    const html = beamsHtml({});
    assert.match(html, /data-field="Directions">/, "'Switch' is gone, 'Directions' is the row's label");
    assert.doesNotMatch(html, /data-field="Switch"/);
    assert.match(html, /aria-label="Walls: girders horizontal \(SWITCH_BM_DIR_VERTICAL\)"/);
    assert.match(html, /aria-label="Decks: girders along Y \(SWITCH_BM_DIR_HORIZONTAL\)"/);
    // Each checkbox carries its own per-column help now, not one borrowed from the first column.
    assert.doesNotMatch(html, /aria-label="vert\./, "the old short labels are gone");
    // FLIP_FLOOR and FB0 are both undeclared: no Floor row, no Flip beams row at all.
    assert.doesNotMatch(html, /data-field="Floor"/);
    assert.doesNotMatch(html, /data-field="Flip beams"/);
  } finally {
    st().close();
  }
});

test("Beams/Directions: the selected engine's own field labels win over the fallback text", () => {
  try {
    const html = beamsHtml({
      spaces: {},
      "spaces.labels": {
        SWITCH_BM_DIR_VERTICAL: "Walls: primary girders horizontal (default vertical)",
        SWITCH_BM_DIR_HORIZONTAL: "Decks: primary girders along Y (default along X)",
      },
    });
    assert.match(html, /aria-label="Walls: primary girders horizontal \(default vertical\) \(SWITCH_BM_DIR_VERTICAL\)"/);
    assert.match(html, /aria-label="Decks: primary girders along Y \(default along X\) \(SWITCH_BM_DIR_HORIZONTAL\)"/);
  } finally {
    st().close();
  }
});

test("Beams/Floor flip: shown only when the selected engine's field help lists FLIP_FLOOR for spaces", () => {
  try {
    assert.doesNotMatch(beamsHtml({}), /data-field="Floor"/, "no engine field help at all: hidden");
    st().close();
    const html = beamsHtml({ spaces: { FLIP_FLOOR: "Flip the floor's beam direction." } });
    assert.match(html, /data-field="Floor">[\s\S]*?aria-label="flip \(FLIP_FLOOR\)"/);
  } finally {
    st().close();
  }
});

test("Beams/Floor flip: hidden when the engine ALSO documents FB0, even though it still documents FLIP_FLOOR (FB0 replaces it; never show both)", () => {
  try {
    const html = beamsHtml({
      spaces: { FLIP_FLOOR: "Flip the floor's beam direction.", FB0: "Flip the beam direction on the bottom (-Z) side." },
    });
    assert.doesNotMatch(html, /data-field="Floor"/, "FB0 is described: the legacy single box never shows");
    assert.match(html, /data-field="Flip beams">/, "FB0's own row still shows");
  } finally {
    st().close();
  }
});

test("Beams/Flip beams: shown only when the selected engine's field help lists FB0 for spaces, same six sides and order as Exclude side, the picked face's side marked", () => {
  try {
    assert.doesNotMatch(beamsHtml({}), /data-field="Flip beams"/, "no FB0 in the field help at all: hidden");
    st().close();
    const html = beamsHtml({ spaces: { FB0: "Flip the beam direction on the bottom (-Z) side." } });
    assert.match(
      html,
      /data-field="Flip beams">[\s\S]*?aria-label="Top \(Z\) \(FB1\)"[\s\S]*?aria-label="Bottom \(-Z\) \(FB0\)"[\s\S]*?aria-label="Front \(-Y\) \(FB2\)"[\s\S]*?aria-label="Back \(Y\) \(FB3\)"[\s\S]*?aria-label="Left \(-X\) \(FB4\)"[\s\S]*?aria-label="Right \(X\) \(FB5\)"/,
      "Top/Bottom/Front/Back/Left/Right, same order as Exclude side's SE0..SE5",
    );
  } finally {
    st().close();
  }
});

test("Beams/Flip beams: a picked face's side is marked, the same way Exclude side marks it", () => {
  try {
    st().open("m", "Model", 1, doc);
    useCellBuilderStore.setState({
      engines: [{ id: "x", slug: st().selectedEngine, name: "x", description: "", revision: 0, field_help: { spaces: { FB0: "x" } } }],
    });
    const room = Object.values(st().cells).find((c) => c.name === "room")!;
    // faceIndex 4 is BOX_FACE_SIDES' +Z (se 1, "Top").
    st().setSelection({ kind: "face", cellId: room.id, faceIndex: 4 });
    const html = inViewer(React.createElement(ObjectInfoBody));
    assert.match(
      html,
      /data-field="Flip beams">[\s\S]*?<span class="rounded-sm bg-blue-900\/60 px-0\.5"><label[^>]*><input type="checkbox"[^>]*aria-label="Top \(Z\) \(FB1\)"/,
      "the Top checkbox (the picked face's own side) is highlighted",
    );
  } finally {
    st().close();
  }
});

test("builderSummary false leaves the summary out for a builder pick", () => {
  st().open("m", "Model", 1, doc);
  try {
    const pump = Object.values(st().cells).find((c) => c.name === "pump")!;
    st().setSelection({ kind: "cell", cellId: pump.id });
    assert.match(inViewer(React.createElement(ObjectInfoBody)), /aria-label="Unhide all"/, "classic: as before");
    const html = inViewer(React.createElement(ObjectInfoBody, { builderSummary: false }));
    assert.doesNotMatch(html, /aria-label="Unhide all"|aria-label="Hide selected"|Add mode/);
    assert.match(html, /data-builder-section="item"/);
  } finally {
    st().close();
  }
});

test("a picked ref: its kind and name, its box editable where it may move, its space and structure; a provider's own form replaces it", () => {
  st().open("m", "Model", 1, doc);
  const off = registerBuilderRefs({
    owner: "p",
    project: () => [
      { key: "k", name: "marker", kindLabel: "Marker", origin: [1, 1, 3], size: [1, 1, 0.02], space: "room", look: "face", edit: { move: true } },
    ],
    write: () => true,
  });
  try {
    st().setSelection({ kind: "ref", refId: "p:k" });
    const html = inViewer(React.createElement(ObjectInfoBody));
    assert.match(html, /data-builder-ref="p:k"/);
    assert.match(html, /data-property-header=""><span[^>]*>Marker<\/span>/, "its kind is the badge");
    assert.match(html, /<input[^>]*aria-label="Position X"/, "may move: its position is editable");
    assert.doesNotMatch(html, /<input[^>]*aria-label="Size X"/, "may not resize: its size is shown, not editable");
    assert.match(html, /title="Select space room"/);
    assert.match(html, /title="Select structure Upper"/, "its structure is its space's");
  } finally {
    off();
    st().close();
  }
  // `edit.form`: the provider draws it, core draws nothing for the item.
  st().open("m", "Model", 1, doc);
  const off2 = registerBuilderRefs({
    owner: "p",
    project: () => [{ key: "k", name: "marker", kindLabel: "Marker", origin: [1, 1, 3], size: [1, 1, 0.02], space: "room", edit: { form: true } }],
  });
  try {
    st().setSelection({ kind: "ref", refId: "p:k" });
    const html = inViewer(React.createElement(ObjectInfoBody));
    assert.doesNotMatch(html, /data-builder-ref="p:k"/);
    assert.doesNotMatch(html, /data-builder-section="item"/);
  } finally {
    off2();
    st().close();
  }
});

test("Settings has a Grid & snapping page, and core:builder-grid-settings opens it", () => {
  const page = SETTINGS_SECTIONS.find((s) => s.id === "grid");
  assert.ok(page, "registered");
  assert.equal(page!.title, "Grid & snapping");
  assert.equal(page!.available(), true);
  const html = inViewer(React.createElement(SettingsBody, { initialTab: "grid" }));
  for (const t of ["Grid step", "Snap distance", "Select", "Vertex snap", "Move equipment and openings with the space", "Drag faces to resize"]) {
    assert.match(html, new RegExp(t), t);
  }
  assert.equal(CORE_COMMAND_IDS.builderGridSettings, "core:builder-grid-settings");
  registerCoreCommands();
  const asked: (string | null)[] = [];
  const undo = setSettingsHost((tab) => asked.push(tab));
  try {
    assert.equal(runCommand(CORE_COMMAND_IDS.builderGridSettings), true);
    assert.deepEqual(asked, ["grid"]);
  } finally {
    undo();
  }
});

test("a failed compile is told once, and the selector has it", () => {
  const heard: string[] = [];
  const off = onCompileFailed((f) => heard.push(f.error ?? ""));
  try {
    useCellBuilderStore.setState({ compileJob: { jobId: "j", derivedKey: "d", status: "running" } });
    assert.equal(selectCompileFailure(st()), null);
    useCellBuilderStore.setState({ compileJob: { jobId: "j", derivedKey: "d", status: "error", error: "boom" } });
    useCellBuilderStore.setState({ gridStep: 0.3 });
    assert.deepEqual(heard, ["boom"], "once, not on a later change");
    assert.equal(selectCompileFailure(st())?.error, "boom");
  } finally {
    off();
    useCellBuilderStore.setState({ compileJob: null });
  }
});

test("core's Model panel lists a ref as a row of its own, under its space, with what it allows", async () => {
  const { ComponentList } = await import("@/components/viewer/cellbuilder/panel/ComponentList");
  const { useModelPanelViewStore } = await import("@/state/modelPanelViewStore");
  st().open("m", "Model", 1, doc);
  const off = registerBuilderRefs({
    owner: "p",
    project: () => [
      { key: "k", name: "marker", kindLabel: "Marker", origin: [1, 1, 3], size: [1, 1, 0.02], space: "room", include: false, edit: { remove: true } },
    ],
    remove: () => {},
  });
  const view = useModelPanelViewStore.getInitialState().view;
  Object.assign(useModelPanelViewStore.getInitialState(), { view: "tree" });
  try {
    const html = inViewer(React.createElement(ComponentList));
    const room = html.indexOf('data-component-group="cell:');
    const row = html.indexOf('data-ref-row="p:k"');
    assert.ok(room >= 0 && row > room, "under the space's row");
    assert.match(html, /aria-label="Include marker in build"/);
    assert.match(html, /aria-label="Delete marker"/);
    assert.match(html, /data-ref-row="p:k" data-include-state="excluded"/);
  } finally {
    Object.assign(useModelPanelViewStore.getInitialState(), { view });
    off();
    st().close();
  }
});

test("whether a builder pick is the panel's is the active mode's declared builder presence", async () => {
  const { setBuilderVisibilityHost } = await import("@/state/cellbuilder/builderVisibility");
  const M = await import("@/layout/shellModes");
  st().open("m", "Model", 1, doc);
  let shown = false;
  const release = setBuilderVisibilityHost({
    cellsShown: () => shown,
    selected: () => [],
    all: () => [],
    hide: () => {},
    unhide: () => {},
    unhideAll: () => {},
    showComplement: () => {},
    anyHidden: () => false,
  });
  const panel = () => inViewer(React.createElement(ObjectInfoBody));
  const isPick = (html: string) => /data-builder-section="item"/.test(html);
  try {
    const pump = Object.values(st().cells).find((c) => c.name === "pump")!;
    st().setSelection({ kind: "cell", cellId: pump.id });

    // Core's own UI has no modes: the pick is the panel's, whatever the builder draws (a compile
    // shows its model and hides the cells).
    M.setShellModes([]);
    assert.ok(isPick(panel()), "no modes: the pick stays with the cells hidden");

    // "away": the model is open behind the mode -- no section, no summary naming it.
    M.setShellModes([{ id: "away", label: "Away", order: 0, behaviour: { builder: "away" } }], "away");
    shown = true;
    const away = panel();
    assert.doesNotMatch(away, /data-builder-section/, "no builder section");
    assert.doesNotMatch(away, />pump</, "no summary naming it");
    assert.doesNotMatch(away, /Add mode/);

    // "compare" (and a mode that declares nothing): the pick follows whether the cells are drawn.
    for (const behaviour of [{ builder: "compare" as const }, undefined]) {
      M.setShellModes([{ id: "cmp", label: "Compare", order: 0, ...(behaviour ? { behaviour } : {}) }], "cmp");
      shown = false;
      assert.ok(!isPick(panel()), "cells hidden: not the panel's");
      shown = true;
      assert.ok(isPick(panel()), "cells drawn: the panel's");
    }

    // "edit": the model is worked on here; the pick is the panel's with the cells hidden too.
    M.setShellModes([{ id: "edit", label: "Edit", order: 0, behaviour: { builder: "edit" } }], "edit");
    shown = false;
    assert.ok(isPick(panel()), "edit: the pick stays after a compile hides the cells");
  } finally {
    M.setShellModes([]);
    release();
    st().close();
  }
});
