// Number labels (what is labelled, how many, where) and colour by property
// (sources, the model colouring, the legend, reset), plus the commands and
// toolbars over them.

import assert from "node:assert/strict";
import { test } from "node:test";
import type * as THREE from "three";

await import("../fixtures/panelRealm");

const React = (await import("react")).default;
const { renderToStaticMarkup } = await import("react-dom/server");
const T3 = await import("three");
const C = await import("@/layout/commands");
const { CORE_COMMAND_IDS: ID } = await import("@/layout/coreCommandIds");
const { CORE_COMMAND_ICONS } = await import("@/layout/commandIcons");
const { registerCoreCommands } = await import("@/layout/coreCommands");
const T = await import("@/layout/ModeToolbars");
const D = await import("@/layout/desktop/desktopShell");
const { Mode } = await import("@/layout/modes");
const M = await import("@/layout/shellModes");
const { ColorByLegend } = await import("@/layout/ColorByLegend");
const { AdaViewerProvider } = await import("@/state/AdaViewerContext");
const { useFeaAnimationStore } = await import("@/state/feaAnimationStore");
const { useColorByStore } = await import("@/state/colorByStore");
const { useColorStore } = await import("@/state/colorLegendStore");
const { useLabelsStore } = await import("@/state/labelsStore");
const { loadedSourceGroups } = await import("@/state/modelState");
const { CustomBatchedMesh } = await import("@/utils/mesh_select/CustomBatchedMesh");
const L = await import("@/utils/scene/fea/numberLabels");
const CB = await import("@/utils/scene/colorBy");
const { useLineageStore } = await import("@/state/lineageStore");
const V = await import("@/viewer-core");
const { readFileSync } = await import("node:fs");

const html = (el: React.ReactElement) => renderToStaticMarkup(React.createElement(AdaViewerProvider, null, el));

/** Two triangles sharing an edge: elements E1 (nodes 0,1,2) and E2 (nodes 1,2,3). */
function mesh(): THREE.Mesh {
  const g = new T3.BufferGeometry();
  g.setAttribute("position", new T3.BufferAttribute(new Float32Array([-2, -1, 0, 2, -1, 0, 0, 1, 0, 3, 3, 0]), 3));
  g.setIndex([0, 1, 2, 1, 2, 3]);
  const m = new T3.Mesh(g) as THREE.Mesh & { drawRanges: Map<string, [number, number]>; hidden: Set<string>; isRangeHidden(id: string): boolean };
  m.drawRanges = new Map([["E1", [0, 3]], ["E2", [3, 3]]]);
  m.hidden = new Set();
  m.isRangeHidden = (id: string) => m.hidden.has(id);
  m.updateMatrixWorld();
  return m;
}

function camera(): THREE.PerspectiveCamera {
  const c = new T3.PerspectiveCamera(50, 1, 0.1, 100);
  c.position.set(0, 0, 12);
  c.lookAt(0, 0, 0);
  c.updateMatrixWorld();
  c.updateProjectionMatrix();
  return c;
}

const OPTS = { nodes: true, elements: false, cap: 100, scanCap: 100, width: 800, height: 600 };

test("node labels: each node once, numbered from 1 unless a table says otherwise", () => {
  const out = L.collectLabels(mesh(), camera(), OPTS);
  assert.deepEqual(out.map((l) => l.text).sort(), ["1", "2", "3", "4"]);
  assert.ok(out.every((l) => l.x >= 0 && l.x <= 800 && l.y >= 0 && l.y <= 600));
  const solver = [101, 102, 103, 104];
  const named = L.collectLabels(mesh(), camera(), { ...OPTS, nodeText: (i) => String(solver[i]) });
  assert.deepEqual(named.map((l) => l.text).sort(), ["101", "102", "103", "104"]);
});

test("element labels sit at the element's centre and show the number, not the key's letter", () => {
  const out = L.collectLabels(mesh(), camera(), { ...OPTS, nodes: false, elements: true });
  assert.deepEqual(out.map((l) => l.text).sort(), ["1", "2"]);
  assert.equal(L.elementText("E1234"), "1234");
  assert.equal(L.elementText("abc"), "abc");
});

test("a selection narrows the labels to its elements, and hidden elements get none", () => {
  const m = mesh() as ReturnType<typeof mesh> & { hidden: Set<string> };
  const only = L.collectLabels(m, camera(), { ...OPTS, nodes: false, elements: true, selected: new Set(["E2"]) });
  assert.deepEqual(only.map((l) => l.text), ["2"]);
  m.hidden.add("E1");
  const rest = L.collectLabels(m, camera(), { ...OPTS, nodes: false, elements: true });
  assert.deepEqual(rest.map((l) => l.text), ["2"]);
});

test("the count is capped and thinned on a screen grid, and what is off screen or behind is dropped", () => {
  assert.equal(L.collectLabels(mesh(), camera(), { ...OPTS, cap: 2 }).length, 2);
  // One huge cell: a single label wherever the points are.
  assert.equal(L.collectLabels(mesh(), camera(), { ...OPTS, cellW: 5000, cellH: 5000 }).length, 1);
  // Looking away from the model: nothing.
  const away = camera();
  away.lookAt(0, 0, 100);
  away.updateMatrixWorld();
  assert.deepEqual(L.collectLabels(mesh(), away, OPTS), []);
  // Nothing asked for, no view, no mesh.
  assert.deepEqual(L.collectLabels(mesh(), camera(), { ...OPTS, nodes: false }), []);
  assert.deepEqual(L.collectLabels(mesh(), camera(), { ...OPTS, width: 0 }), []);
  assert.deepEqual(L.collectLabels(null, camera(), OPTS), []);
});

test("a big mesh is sampled, not scanned: the pass costs at most scanCap elements", () => {
  const g = new T3.BufferGeometry();
  const n = 3000;
  const pos = new Float32Array(n * 9);
  const idx: number[] = [];
  const ranges = new Map<string, [number, number]>();
  for (let e = 0; e < n; e++) {
    for (let k = 0; k < 3; k++) {
      pos.set([(e % 60) * 0.1 - 3, Math.floor(e / 60) * 0.05 - 1.2, k * 0.01], e * 9 + k * 3);
      idx.push(e * 3 + k);
    }
    ranges.set(`E${e + 1}`, [e * 3, 3]);
  }
  g.setAttribute("position", new T3.BufferAttribute(pos, 3));
  g.setIndex(idx);
  const m = new T3.Mesh(g) as THREE.Mesh & { drawRanges: typeof ranges };
  m.drawRanges = ranges;
  m.updateMatrixWorld();
  const out = L.collectLabels(m, camera(), { ...OPTS, nodes: false, elements: true, scanCap: 100, cap: 1000 });
  assert.ok(out.length > 0 && out.length <= 100, `${out.length} labels from a scan of 100`);
});

test("label commands need a result, toggle the store, and have icons", () => {
  C.resetCommands();
  registerCoreCommands();
  useFeaAnimationStore.getState().reset();
  for (const id of [ID.labelsNodes, ID.labelsElements, ID.colorByNext, ID.colorByModel, ID.colorByReset]) {
    assert.ok(C.getCommand(id), `${id} is registered`);
    assert.ok(CORE_COMMAND_ICONS[id], `${id} has an icon`);
  }
  assert.equal(C.getCommand(ID.labelsNodes)!.disabledReason?.(), "No result is loaded");
  useFeaAnimationStore.getState().setSessionActive(true);
  assert.equal(C.getCommand(ID.labelsNodes)!.disabledReason?.(), null);
  assert.ok(C.runCommand(ID.labelsNodes));
  assert.equal(useLabelsStore.getState().nodes, true);
  assert.equal(C.getCommand(ID.labelsNodes)!.checked?.(), true);
  assert.ok(C.runCommand(ID.labelsElements));
  assert.equal(useLabelsStore.getState().elements, true);
  assert.ok(C.runCommand(ID.labelsNodes));
  assert.equal(useLabelsStore.getState().nodes, false);
  useLabelsStore.getState().setElements(false);
  useFeaAnimationStore.getState().reset();
  C.resetCommands();
});

/** A stand-in batched mesh that records the colours it is given. */
function stubMesh(ids: string[]) {
  const m = Object.create(CustomBatchedMesh.prototype) as InstanceType<typeof CustomBatchedMesh> & { painted?: Map<string, THREE.Color>; resets: number };
  Object.assign(m, { drawRanges: new Map(ids.map((i) => [i, [0, 3]])), resets: 0 });
  m.setRangeColors = ((c: Map<string, THREE.Color>) => void (m.painted = c)) as never;
  m.disableVertexColorsAndResetMaterial = (() => void m.resets++) as never;
  return m;
}

test("colour by model: each model its own colour, a legend, and a reset that reaches exactly those meshes", async () => {
  const a = stubMesh(["1", "2"]);
  const b = stubMesh(["7"]);
  const group = (m: unknown) => ({ traverse: (cb: (o: unknown) => void) => cb(m) }) as unknown as THREE.Group;
  loadedSourceGroups.clear();
  loadedSourceGroups.set("beta.glb", group(b));
  loadedSourceGroups.set("alpha.glb", group(a));
  assert.deepEqual(CB.colorBySources().map((s) => s.id), ["model"]);

  await CB.applyColorBy("model");
  const st = useColorByStore.getState();
  assert.equal(st.activeId, "model");
  assert.deepEqual(st.legend!.entries.map((e) => e.label), ["alpha.glb", "beta.glb"]);
  assert.notEqual(st.legend!.entries[0].color, st.legend!.entries[1].color);
  assert.deepEqual([...a.painted!.keys()], ["1", "2"]);
  assert.notDeepEqual(a.painted!.get("1"), b.painted!.get("7"));
  assert.match(html(React.createElement(ColorByLegend)), /^$/, "server render reads the initial store: nothing drawn");

  await CB.resetColorBy();
  assert.equal(useColorByStore.getState().activeId, null);
  assert.equal(useColorByStore.getState().legend, null);
  assert.equal(a.resets, 1);
  assert.equal(b.resets, 1);
  loadedSourceGroups.clear();
});

test("a registered source joins the picker and the cycle, and reset calls its own", async () => {
  CB.resetColorBySources();
  loadedSourceGroups.clear();
  const calls: string[] = [];
  CB.registerColorBySource(
    {
      id: "plug:kind",
      label: "Kind",
      apply: () => {
        calls.push("apply");
        return { title: "Kind", entries: [{ label: "Pipe", color: "rgb(1, 2, 3)" }] };
      },
      reset: () => void calls.push("reset"),
    },
    "test",
  );
  CB.registerColorBySource({ id: "plug:off", label: "Off", available: () => false, apply: () => {} }, "test");
  assert.deepEqual(CB.colorBySources().map((s) => s.id), ["plug:kind"]);
  assert.equal(CB.nextColorBySource(), "plug:kind");
  await CB.applyColorBy("plug:kind");
  assert.equal(useColorByStore.getState().legend!.entries[0].label, "Pipe");
  assert.equal(CB.nextColorBySource(), "plug:kind", "wraps");
  await CB.resetColorBy();
  assert.deepEqual(calls, ["apply", "reset"]);
  await assert.rejects(CB.applyColorBy("nope"), /Unknown colour source/);
  CB.resetColorBySources();
});

test("an FEA result's property fields are offered, and the others are not", () => {
  const fea = useFeaAnimationStore.getState();
  fea.reset();
  assert.deepEqual(CB.feaPropertyFields(), []);
  fea.setSessionActive(true);
  fea.setManifest({
    fields: [
      { name_canonical: "stress", category: "result" },
      { name_canonical: "section", category: "property", group_path: ["Properties", "Section"] },
      { name_canonical: "thickness", category: "property" },
    ],
  } as never);
  assert.deepEqual(CB.feaPropertyFields(), [
    { id: "fea:section", label: "Properties / Section" },
    { id: "fea:thickness", label: "thickness" },
  ]);
  assert.deepEqual(CB.colorBySources().map((s) => s.id), ["fea:section", "fea:thickness"]);
  fea.reset();
});

test("a mesh without results offers its property fields, and a reset leaves no result open", async () => {
  const fea = useFeaAnimationStore.getState();
  fea.reset();
  fea.setManifest({
    fields: [{ name_canonical: "props.material", category: "property", group_path: ["Properties", "MATERIAL"] }],
  } as never);
  assert.equal(useFeaAnimationStore.getState().sessionActive, false);
  assert.deepEqual(CB.feaPropertyFields(), [{ id: "fea:props.material", label: "Properties / MATERIAL" }]);

  // What the loader leaves after painting the property.
  fea.setSessionActive(true);
  fea.setFieldName("props.material");
  useColorByStore.getState().set({ activeId: "fea:props.material", previousField: null });
  await CB.resetColorBy();
  const after = useFeaAnimationStore.getState();
  assert.deepEqual([after.sessionActive, after.fieldName, after.resultColorsVisible], [false, null, false]);
  assert.equal(useColorStore.getState().showLegend, false);
  assert.equal(CB.feaPropertyFields().length, 1, "still offered");

  // The next result opened shows its colours again.
  fea.setManifest({ fields: [{ name_canonical: "stress", category: "result" }] } as never);
  assert.equal(useFeaAnimationStore.getState().resultColorsVisible, true);
  fea.reset();
});

test("an FEA result's property fields are withdrawn in a mode that shows no FEA mesh at all -- e.g. Topology Output", async () => {
  const { notifyActiveModeSceneColor, _resetSceneColorOwnerForTests } = await import("@/utils/scene/fea/modeSceneColor");
  _resetSceneColorOwnerForTests();
  const fea = useFeaAnimationStore.getState();
  fea.reset();
  fea.setSessionActive(true);
  fea.setManifest({
    fields: [{ name_canonical: "thickness", category: "property" }],
  } as never);
  assert.deepEqual(CB.feaPropertyFields(), [{ id: "fea:thickness", label: "thickness" }], "offered: no mode active yet");

  try {
    // Topology Output shows no FEA mesh at all (core's own default, `behaviour.feaMesh: false`,
    // `@/layout/modes.ts`'s CORE_MODES) and also declares `sceneColor: "own"` (desktopShell.ts):
    // entering it takes the scene colouring off `results` too, the same as a plugin's
    // `ownsSceneColor` mode -- both are reported together, as `ComposedLayout.tsx`'s mode-change
    // effect reports them.
    M.setShellModes([{ id: Mode.TopologyOutput, label: "Model", order: 0, behaviour: { feaMesh: false } }], Mode.TopologyOutput);
    notifyActiveModeSceneColor({ id: "topology-output", ownsSceneColor: true });
    assert.deepEqual(CB.feaPropertyFields(), [], "withdrawn: no FEA mesh here, whatever owns the scene colouring");
    assert.deepEqual(CB.colorBySources().map((s) => s.id), [], "and so out of the combined picker too");

    // Leaving it (back to a results-owned mode, e.g. FEM Results, which shows no mesh of its own
    // either but DOES show the FEA mesh) gives the FEA entries back.
    M.setShellModes([{ id: Mode.FemResults, label: "Results", order: 0 }], Mode.FemResults);
    notifyActiveModeSceneColor({ id: "fem-results" });
    assert.deepEqual(CB.feaPropertyFields(), [{ id: "fea:thickness", label: "thickness" }], "offered again: FEM Results shows the mesh");
  } finally {
    M.setShellModes([]);
  }

  _resetSceneColorOwnerForTests();
  fea.reset();
});

test("Fem > Model keeps offering an FEA result's property fields even while it owns the scene colouring: it shows the mesh too, just no result loaded yet", async () => {
  const { notifyActiveModeSceneColor, _resetSceneColorOwnerForTests } = await import("@/utils/scene/fea/modeSceneColor");
  _resetSceneColorOwnerForTests();
  const fea = useFeaAnimationStore.getState();
  fea.reset();
  fea.setSessionActive(true);
  fea.setManifest({
    fields: [{ name_canonical: "material", category: "property" }],
  } as never);

  try {
    // Fem > Model declares `ownsSceneColor: true` (it suspends a result field left on from
    // FEM Results) but says nothing about `feaMesh`, so it keeps core's default (true): unlike
    // Topology Output, it shows the FEA mesh itself, with or without a result loaded.
    M.setShellModes([{ id: Mode.FemModel, label: "Model", order: 0 }], Mode.FemModel);
    notifyActiveModeSceneColor({ id: "fem-model", ownsSceneColor: true });
    assert.notEqual(
      (await import("@/state/sceneColorOwnerStore")).useSceneColorOwnerStore.getState().activeOwner(),
      (await import("@/state/sceneColorOwnerStore")).RESULTS_OWNER,
      "sanity: the mode does own the scene colouring here",
    );
    assert.deepEqual(
      CB.feaPropertyFields(),
      [{ id: "fea:material", label: "material" }],
      "offered: Fem > Model shows the FEA mesh, scene-colour ownership notwithstanding",
    );
  } finally {
    M.setShellModes([]);
  }

  _resetSceneColorOwnerForTests();
  fea.reset();
});

test("desktopShell: Topology Output declares sceneColor: 'own' -- its own Material/Section/Thickness colouring, not an FEA result's", () => {
  const declared = D.desktopUiShellSpec().layout!.modes!.find((m) => m.id === Mode.TopologyOutput)!;
  assert.equal(M.modeOwnsSceneColor({ id: declared.id, label: declared.label ?? declared.id, order: 0, behaviour: declared.behaviour }), true);
});

// ── design (CAD) object-metadata properties: a loaded design GLB with no FEA result at all ──

test("design metadata properties are offered only for the ones at least one loaded model's metadata actually carries", () => {
  useLineageStore.getState().clear();
  assert.deepEqual(CB.designPropertyFields(), []);
  useLineageStore.getState().register({
    kind: "cad",
    fileName: "ship.glb",
    assemblyGuid: "a1",
    root: null,
    objectGuids: {},
    objectMetadata: {
      B1: { type: "Beam", material: { name: "S355" } }, // no section.name
      P1: { type: "Plate", thickness: 12 }, // no material at all
    },
  });
  assert.deepEqual(CB.designPropertyFields(), [
    { id: "design:material", label: "Material" },
    { id: "design:thickness", label: "Thickness" },
  ]);
  // An FEA lineage entry (no `cad` at all) contributes nothing.
  useLineageStore.getState().register({ kind: "fea", fileName: "ship.sin.glb", assemblyGuid: "a2", root: null, groups: [] });
  assert.deepEqual(CB.designPropertyFields().map((f) => f.id), ["design:material", "design:thickness"]);
  useLineageStore.getState().clear();
});

test("colorBySources: a design property is suffixed '(models)' only where an FEA field of the same label is ALSO offered", () => {
  useLineageStore.getState().clear();
  loadedSourceGroups.clear();
  const fea = useFeaAnimationStore.getState();
  fea.reset();
  useLineageStore.getState().register({
    kind: "cad",
    fileName: "ship.glb",
    assemblyGuid: "a1",
    root: null,
    objectGuids: {},
    objectMetadata: { B1: { material: { name: "S355" } }, P1: { thickness: 12 } },
  });
  try {
    // No FEA session at all: both design properties keep their plain, FEA-style labels.
    assert.deepEqual(CB.colorBySources(), [
      { id: "design:material", label: "Material" },
      { id: "design:thickness", label: "Thickness" },
    ]);
    // An FEA session offers "Material" under the SAME label as the design one: the design
    // entry is disambiguated; "Thickness" (FEA has none) is untouched.
    fea.setSessionActive(true);
    fea.setManifest({fields: [{name_canonical: "mat", category: "property", group_path: ["Material"]}]} as never);
    assert.deepEqual(CB.colorBySources(), [
      { id: "fea:mat", label: "Material" },
      { id: "design:material", label: "Material (models)" },
      { id: "design:thickness", label: "Thickness" },
    ]);
  } finally {
    fea.reset();
    useLineageStore.getState().clear();
    loadedSourceGroups.clear();
  }
});

test("colour by design material: per-object categorical colours from CAD metadata, alphabetical by value, never the FEA mesh; reset undoes it (shared with colour by model)", async () => {
  useLineageStore.getState().clear();
  loadedSourceGroups.clear();
  const group = (m: unknown) => ({ traverse: (cb: (o: unknown) => void) => cb(m) }) as unknown as THREE.Group;
  const hull = stubMesh(["B1", "B2", "B3"]);
  const deck = stubMesh(["P1"]);
  loadedSourceGroups.set("hull.glb", group(hull));
  loadedSourceGroups.set("deck.glb", group(deck));
  useLineageStore.getState().register({
    kind: "cad",
    fileName: "hull.glb",
    assemblyGuid: "a1",
    root: null,
    objectGuids: {},
    // S420 encountered first (B1) but must still rank AFTER S355 alphabetically.
    objectMetadata: { B1: { material: { name: "S420" } }, B2: { material: { name: "S355" } }, B3: {} },
  });
  useLineageStore.getState().register({
    kind: "cad",
    fileName: "deck.glb",
    assemblyGuid: "a2",
    root: null,
    objectGuids: {},
    objectMetadata: { P1: { material: { name: "S355" } } },
  });
  try {
    await CB.applyColorBy("design:material");
    const st = useColorByStore.getState();
    assert.equal(st.activeId, "design:material");
    assert.deepEqual(st.legend!.entries.map((e) => e.label), ["S355", "S420"], "alphabetical, not encounter order");
    assert.notEqual(st.legend!.entries[0].color, st.legend!.entries[1].color);
    // B2 (hull, S355) and P1 (deck, S355) share the SAME colour as each other, across models.
    assert.deepEqual(hull.painted!.get("B2"), deck.painted!.get("P1"));
    assert.notDeepEqual(hull.painted!.get("B1"), hull.painted!.get("B2"), "S420 vs S355");
    assert.ok(!hull.painted!.has("B3"), "no metadata value at all: left unpainted");

    await CB.resetColorBy();
    assert.equal(useColorByStore.getState().activeId, null);
    assert.equal(hull.resets, 1);
    assert.equal(deck.resets, 1);
  } finally {
    useLineageStore.getState().clear();
    loadedSourceGroups.clear();
  }
});

test("colour by design material resolves a compiled model's INTEGER draw-range ids through id_hierarchy before the metadata lookup", async () => {
  useLineageStore.getState().clear();
  loadedSourceGroups.clear();
  // A compiled procedural GLB's own draw-range ids are a plain running integer ("5", "6", ...),
  // nothing like the Beam/Plate display names `metadataByName` is keyed by -- `id_hierarchy`
  // (set on the loaded group's own userData, prepareLoadedModel.ts) is what resolves one to the
  // other; unlike the stub groups above (whose range ids already ARE the names, by construction).
  const group = (m: unknown, idHierarchy: Record<string, [string, string | number]>) =>
    ({ traverse: (cb: (o: unknown) => void) => cb(m), userData: { id_hierarchy: idHierarchy } }) as unknown as THREE.Group;
  const hull = stubMesh(["5", "6", "7"]);
  loadedSourceGroups.set("hull.glb", group(hull, {
    "5": ["Leg_07", "4"],
    "6": ["Floor_02_pl", "4"],
    "7": ["Unrelated_no_metadata", "4"],
  }));
  useLineageStore.getState().register({
    kind: "cad",
    fileName: "hull.glb",
    assemblyGuid: "a1",
    root: null,
    objectGuids: {},
    // Keyed by the DISPLAY NAME, never the draw-range id.
    objectMetadata: {
      Leg_07: { material: { name: "S420" } },
      Floor_02_pl: { material: { name: "S355" } },
    },
  });
  try {
    await CB.applyColorBy("design:material");
    const st = useColorByStore.getState();
    assert.deepEqual(st.legend!.entries.map((e) => e.label), ["S355", "S420"]);
    assert.ok(hull.painted!.has("5"), "range 5 (Leg_07) resolved and painted");
    assert.ok(hull.painted!.has("6"), "range 6 (Floor_02_pl) resolved and painted");
    assert.notDeepEqual(hull.painted!.get("5"), hull.painted!.get("6"), "S420 vs S355");
    assert.ok(!hull.painted!.has("7"), "range 7 resolves to a name with no metadata at all: left unpainted");
    await CB.resetColorBy();
  } finally {
    useLineageStore.getState().clear();
    loadedSourceGroups.clear();
  }
});

// Topology > Input's "Compare with output" (a plugin UI's own toggle) reuses design colour-by
// outright for the compiled output model sitting beside the cell builder's own editable cells --
// safe only because this painter is driven by `useLineageStore`'s registered CAD entries, never by
// walking the whole scene (or even all of `loadedSourceGroups`). The builder's own cells are drawn
// in their own three.js group (never loaded as a CAD/GLB asset, so never registered here) -- even
// one that happened to share a key with a loaded source, with no lineage entry of its own, is
// never reached.
test("colour by design material never reaches a mesh with no lineage entry, even one sitting in loadedSourceGroups (the cell builder's own layer)", async () => {
  useLineageStore.getState().clear();
  loadedSourceGroups.clear();
  const group = (m: unknown) => ({ traverse: (cb: (o: unknown) => void) => cb(m) }) as unknown as THREE.Group;
  const hull = stubMesh(["B1"]);
  const builderCells = stubMesh(["Cell1"]);
  loadedSourceGroups.set("hull.glb", group(hull));
  // Stands in for the cell builder's own scene group: present, but never registered with
  // useLineageStore (it was never loaded as a CAD/GLB asset) -- the one thing that matters here.
  loadedSourceGroups.set("__cellbuilder__", group(builderCells));
  useLineageStore.getState().register({
    kind: "cad",
    fileName: "hull.glb",
    assemblyGuid: "a1",
    root: null,
    objectGuids: {},
    objectMetadata: { B1: { material: { name: "S420" } } },
  });
  try {
    await CB.applyColorBy("design:material");
    assert.ok(hull.painted!.has("B1"), "the loaded design model IS painted");
    assert.equal(builderCells.painted, undefined, "the builder's own layer is never painted");
    await CB.resetColorBy();
    assert.equal(hull.resets, 1);
    assert.equal(builderCells.resets, 0, "nothing to undo there either");
  } finally {
    useLineageStore.getState().clear();
    loadedSourceGroups.clear();
  }
});

test("colour by design thickness: numeric, categorical by distinct value sorted ascending, not insertion order", async () => {
  useLineageStore.getState().clear();
  loadedSourceGroups.clear();
  const group = (m: unknown) => ({ traverse: (cb: (o: unknown) => void) => cb(m) }) as unknown as THREE.Group;
  const deck = stubMesh(["P1", "P2", "P3"]);
  loadedSourceGroups.set("deck.glb", group(deck));
  useLineageStore.getState().register({
    kind: "cad",
    fileName: "deck.glb",
    assemblyGuid: "a1",
    root: null,
    objectGuids: {},
    // Encountered 25, 8, 12 -- must still rank 8 < 12 < 25.
    objectMetadata: { P1: { thickness: 25 }, P2: { thickness: 8 }, P3: { thickness: 12 } },
  });
  try {
    await CB.applyColorBy("design:thickness");
    const st = useColorByStore.getState();
    assert.deepEqual(st.legend!.entries.map((e) => e.label), ["8", "12", "25"]);
    assert.deepEqual(deck.painted!.get("P2"), new T3.Color(...[...deck.painted!.get("P2")!.toArray()]), "sanity: a real THREE.Color");
    assert.notDeepEqual(deck.painted!.get("P2"), deck.painted!.get("P3"));
    await CB.resetColorBy();
  } finally {
    useLineageStore.getState().clear();
    loadedSourceGroups.clear();
  }
});

test("colour by design material never paints the FEA session's own mesh, even if it is also CAD-registered", async () => {
  useLineageStore.getState().clear();
  loadedSourceGroups.clear();
  const group = (m: unknown) => ({ traverse: (cb: (o: unknown) => void) => cb(m) }) as unknown as THREE.Group;
  const hull = stubMesh(["B1"]);
  loadedSourceGroups.set("hull.glb", group(hull));
  useLineageStore.getState().register({
    kind: "cad",
    fileName: "hull.glb",
    assemblyGuid: "a1",
    root: null,
    objectGuids: {},
    objectMetadata: { B1: { material: { name: "S355" } } },
  });
  const fea = useFeaAnimationStore.getState();
  fea.setMesh(hull as unknown as THREE.Mesh);
  try {
    await CB.applyColorBy("design:material");
    assert.equal(useColorByStore.getState().legend!.entries.length, 0, "the only candidate IS the FEA mesh: nothing to paint");
    assert.equal(hull.painted, undefined);
  } finally {
    fea.setMesh(null);
    await CB.resetColorBy();
    useLineageStore.getState().clear();
    loadedSourceGroups.clear();
  }
});

test("colour-by commands: reset needs something coloured, the model one needs two models", () => {
  C.resetCommands();
  registerCoreCommands();
  loadedSourceGroups.clear();
  useColorByStore.getState().set({ activeId: null, legend: null });
  assert.equal(C.getCommand(ID.colorByReset)!.disabledReason?.(), "Nothing is recoloured or coloured by property");
  assert.match(C.getCommand(ID.colorByModel)!.disabledReason?.() ?? "", /two or more/);
  useColorByStore.getState().set({ activeId: "model" });
  assert.equal(C.getCommand(ID.colorByReset)!.disabledReason?.(), null);
  assert.equal(C.getCommand(ID.colorByModel)!.checked?.(), true);
  useColorByStore.getState().set({ activeId: null });
  C.resetCommands();
});

test("the toolbars: representation carries the label switches, colorBy a picker and a reset", () => {
  C.resetCommands();
  registerCoreCommands();
  const rep = html(React.createElement(T.RepresentationToolbar));
  assert.match(rep, /data-command="core:labels-nodes"/);
  assert.match(rep, /data-command="core:labels-elements"/);
  const by = html(React.createElement(T.ColorByToolbar));
  assert.match(by, /data-mode-toolbar="colorBy"/);
  assert.match(by, /Nothing to colour by/);
  assert.match(by, /data-command="core:color-by-reset"/);
  assert.ok((M.CORE_MODE_TOOLBAR_IDS as readonly string[]).includes("colorBy"));
  C.resetCommands();
});

test("the Desktop UI uses them: toolbars on both modes, labels and the colour-by legend placed", () => {
  const spec = D.desktopUiShellSpec();
  const withoutColorBy = new Set<string>([Mode.TopologyInput, Mode.FemPartition, Mode.FemSetup]);
  for (const m of spec.layout!.modes!.filter((x) => !withoutColorBy.has(x.id))) assert.ok(m.toolbars!.includes("colorBy"), m.id);
  for (const m of spec.layout!.modes!.filter((x) => x.id === Mode.FemPartition || x.id === Mode.FemSetup)) {
    assert.ok(!m.toolbars!.includes("colorBy"), `${m.id} omits generic Colour by toolbar`);
  }
  assert.equal(spec.chrome!.overlays!.labels, true);
  assert.ok(spec.chrome!.overlays!.colorByLegend);
});

test("the facade publishes them, and the API version moved", () => {
  assert.equal(V.VIEWER_CORE_API_VERSION, V.PLUGIN_API_VERSION);
  // The scene entry cannot load outside a browser, so its exports are read from the source.
  const scene = readFileSync(new URL("../../viewer-core/scene.ts", import.meta.url), "utf8");
  for (const name of ["registerColorBySource", "applyColorBy", "resetColorBy", "useColorByStore", "useLabelsStore"]) {
    assert.match(scene, new RegExp(`\\b${name}\\b`), `${name} is exported`);
  }
  const facade = readFileSync(new URL("../../viewer-core/layout.ts", import.meta.url), "utf8");
  for (const [name, from] of [["NumberLabels", "NumberLabels"], ["ColorByLegend", "ColorByLegend"], ["ColorByToolbar", "ModeToolbars"]]) {
    assert.match(facade, new RegExp(`\\b${name}\\b[^;]*from "@/layout/${from}"`), `${name} is exported`);
  }
  const reg = readFileSync(new URL("../../plugins/registry.ts", import.meta.url), "utf8");
  // At least the release that added these; later additions move it on.
  const [maj, min] = /PLUGIN_API_VERSION = "([\d.]+)"/.exec(reg)![1].split(".").map(Number);
  assert.ok(maj > 1 || min >= 33);
});
