// Core's mode toolbars: the commands behind them, the toolbars' markup, the
// `toolbars` a mode names, and the Desktop UI's use of them.

import assert from "node:assert/strict";
import { test } from "node:test";

const { setServerState } = await import("../fixtures/panelRealm");

const React = (await import("react")).default;
const { renderToStaticMarkup } = await import("react-dom/server");
const C = await import("@/layout/commands");
const M = await import("@/layout/shellModes");
const D = await import("@/layout/desktop/desktopShell");
const { Mode } = await import("@/layout/modes");
const { CORE_COMMAND_IDS: ID } = await import("@/layout/coreCommandIds");
const { CORE_COMMAND_ICONS } = await import("@/layout/commandIcons");
const { registerCoreCommands } = await import("@/layout/coreCommands");
const T = await import("@/layout/ModeToolbars");
const S = await import("@/utils/scene/sectionOffset");
const { formatSectionPosition } = await import("@/layout/SectionPositionInput");
const { ShellModeToolbar } = await import("@/layout/ShellModeSwitcher");
const { AdaViewerProvider } = await import("@/state/AdaViewerContext");
const { useSectionStore } = await import("@/state/sectionStore");
const { useFeaAnimationStore } = await import("@/state/feaAnimationStore");
const { useModelState } = await import("@/state/modelState");
const { setActiveViewport } = await import("@/viewport/api/viewportApi");
const P = await import("@/utils/scene/fea/playbackActions");
const V = await import("@/viewer-core");
const { readFileSync } = await import("node:fs");
const { useTopologyViewStore } = await import("@/state/topologyViewStore");

const html = (el: React.ReactElement) => renderToStaticMarkup(React.createElement(AdaViewerProvider, null, el));
const run = (id: string) => assert.ok(C.runCommand(id), `${id} ran`);

function setup(): void {
  C.resetCommands();
  registerCoreCommands();
  useSectionStore.getState().clearAll();
  useFeaAnimationStore.getState().reset();
}

const NEW_COMMANDS = [
  ID.playPause, ID.stopResults, ID.stepBack, ID.stepForward,
  ID.sectionX, ID.sectionY, ID.sectionZ, ID.sectionToggle, ID.sectionFlip, ID.sectionGizmo, ID.sectionCaps, ID.sectionClear,
  ID.feaToggleUndeformed, ID.feaToggleElementEdges, ID.feaToggleResultColors,
];

test("every toolbar command is registered, with an icon", () => {
  setup();
  for (const id of NEW_COMMANDS) {
    assert.ok(C.getCommand(id), `${id} is registered`);
    assert.ok(CORE_COMMAND_ICONS[id], `${id} has an icon`);
  }
  C.resetCommands();
});

test("playback commands are refused without a result, and drive the store with one", async () => {
  setup();
  for (const id of [ID.playPause, ID.stopResults, ID.stepBack, ID.stepForward]) {
    assert.equal(C.getCommand(id)!.disabledReason?.(), "No result is loaded");
  }
  const applied: number[] = [];
  const s = useFeaAnimationStore.getState();
  s.setSessionActive(true);
  s.setNSteps(3);
  s.setApplyStep(async (i) => void applied.push(i));
  assert.equal(C.getCommand(ID.playPause)!.disabledReason?.(), null);

  P.stepResults(1);
  assert.equal(useFeaAnimationStore.getState().stepIndex, 1);
  P.stepResults(-2); // wraps round the start
  assert.equal(useFeaAnimationStore.getState().stepIndex, 2);
  P.stepResults(1); // and the end
  assert.equal(useFeaAnimationStore.getState().stepIndex, 0);
  assert.deepEqual(applied, [1, 2, 0]);

  P.setResultStep(99); // clamped
  assert.equal(useFeaAnimationStore.getState().stepIndex, 2);

  P.togglePlayResults();
  assert.equal(useFeaAnimationStore.getState().isPlaying, true);
  assert.equal(C.getCommand(ID.playPause)!.checked?.(), true);
  P.togglePlayResults();
  assert.equal(useFeaAnimationStore.getState().isPlaying, false);

  P.setResultScale(NaN); // an edit in progress changes nothing
  P.setResultScale(5);
  assert.equal(useFeaAnimationStore.getState().scaleFactor, 5);
  assert.equal(useFeaAnimationStore.getState().scaleFactorAuto, false);

  P.stopResults();
  assert.equal(useFeaAnimationStore.getState().factor, 0);
  assert.equal(useFeaAnimationStore.getState().isPlaying, false);
  // The command runs the same action once its module has loaded.
  run(ID.stepForward);
  await new Promise((r) => setTimeout(r, 20));
  assert.equal(useFeaAnimationStore.getState().stepIndex, 0, "the step after the last wraps to the first");
  C.resetCommands();
});

test("the step slider's visibility follows the SESSION's result, never the live colour-by field", async () => {
  setup();
  // renderToStaticMarkup reads a zustand store's INITIAL snapshot, not its live one -- the
  // other tests in this file that render a loaded toolbar (`setServerState`'s own doc comment,
  // `../fixtures/panelRealm.ts`) mirror every patch into it the same way.
  const set = (patch: Partial<import("@/state/feaAnimationStore").FeaAnimationState>) =>
    setServerState(useFeaAnimationStore, patch);

  // No session at all: no slider.
  assert.doesNotMatch(html(React.createElement(T.PlaybackToolbar)), /aria-label="Result step"/, "no session yet");

  // A multi-step result manifest, with one "property" field (a colour-by material/section/
  // thickness colouring, always a single step) alongside the real multi-step one.
  const manifest = {
    fields: [
      { category: "property", n_steps: 1 },
      { category: "displacement", n_steps: 5 },
    ],
  } as unknown as import("@/services/viewerApi").FeaManifest;
  set({ sessionActive: true, manifest, nSteps: 5 }); // the live field: the real, multi-step one is on screen right now
  assert.match(html(React.createElement(T.PlaybackToolbar)), /aria-label="Result step"/, "shown: the session has a multi-step result");

  // Colour by the property field: the LIVE field collapses to one step (as a property field
  // always does), but the slider must stay visible -- the session's result still has 5 -- and
  // disable itself instead of vanishing.
  set({ nSteps: 1 });
  const propertyPicked = html(React.createElement(T.PlaybackToolbar));
  assert.match(propertyPicked, /aria-label="Result step"/, "still shown: picking a property colour-by must not hide it");
  assert.match(propertyPicked, /disabled=""[^>]*aria-label="Result step"/, "disabled while nothing to step through right now");

  // Back to the real field: enabled again.
  set({ nSteps: 5 });
  assert.doesNotMatch(
    html(React.createElement(T.PlaybackToolbar)),
    /disabled=""[^>]*aria-label="Result step"/,
    "re-enabled once a steppable field is shown again",
  );

  // A session whose only fields are single-step (no real multi-step result at all): never shown,
  // whatever `nSteps` a property field's own paint happens to leave behind.
  set({ manifest: { fields: [{ category: "property", n_steps: 1 }] } as unknown as import("@/services/viewerApi").FeaManifest, nSteps: 1 });
  assert.doesNotMatch(html(React.createElement(T.PlaybackToolbar)), /aria-label="Result step"/, "no real multi-step result in this session");

  useFeaAnimationStore.getState().reset();
  set({ sessionActive: false, manifest: null, nSteps: 0 });
  C.resetCommands();
});

test("section commands add, switch, flip and clear the plane the toolbar edits", (t) => {
  setup();
  t.after(setActiveViewport({
    kind: "three", unavailable: () => null, modelBounds: () => [0, 0, 0, 1, 1, 1], onModelBoundsChange: () => () => {},
    captureState: () => ({ selected: 0 }), restoreState: () => {},
    stateChange: () => ({ selection: false, visibility: false, hidden: 0, shown: 0, after: () => ({ selected: 0 }) }),
  } as never));
  const planes = () => useSectionStore.getState().planes;
  assert.equal(C.getCommand(ID.sectionFlip)!.disabledReason?.(), "No section plane");
  run(ID.sectionX);
  assert.equal(planes().length, 1);
  assert.deepEqual(planes()[0].normal, [1, 0, 0]);
  run(ID.sectionToggle);
  assert.equal(planes()[0].enabled, false);
  assert.equal(C.getCommand(ID.sectionToggle)!.checked?.(), false);
  run(ID.sectionToggle);
  assert.equal(C.getCommand(ID.sectionToggle)!.checked?.(), true);
  run(ID.sectionFlip);
  assert.deepEqual(planes()[0].normal, [-1, -0, -0]);
  // The gizmo (outline and drag arrow) hides and shows; the cut stays.
  const gizmo = C.getCommand(ID.sectionGizmo)!;
  assert.equal(gizmo.disabledReason?.(), null);
  assert.equal(gizmo.checked?.(), true);
  run(ID.sectionGizmo);
  assert.equal(useSectionStore.getState().gizmoVisible, false);
  assert.equal(gizmo.checked?.(), false);
  assert.equal(planes()[0].enabled, true);
  run(ID.sectionGizmo);
  assert.equal(useSectionStore.getState().gizmoVisible, true);
  // Section cut cap fill defaults ON and toggles cleanly.
  const caps = C.getCommand(ID.sectionCaps)!;
  assert.equal(caps.disabledReason?.(), null);
  assert.equal(caps.checked?.(), true);
  run(ID.sectionCaps);
  assert.equal(useSectionStore.getState().capsVisible, false);
  assert.equal(caps.checked?.(), false);
  run(ID.sectionCaps);
  assert.equal(useSectionStore.getState().capsVisible, true);
  run(ID.sectionClear);
  assert.equal(planes().length, 0);
  assert.equal(C.getCommand(ID.sectionGizmo)!.disabledReason?.(), "No section plane");
  assert.equal(C.getCommand(ID.sectionCaps)!.disabledReason?.(), "No section plane");
  run(ID.sectionToggle); // with none, the first press adds a Z plane
  assert.deepEqual(planes()[0].normal, [0, 0, 1]);
  useSectionStore.getState().clearAll();
  C.resetCommands();
});

test("representation commands flip the result's view switches, and need a result", () => {
  setup();
  assert.equal(C.getCommand(ID.feaToggleUndeformed)!.disabledReason?.(), "No result is loaded");
  useFeaAnimationStore.getState().setSessionActive(true);
  assert.equal(C.getCommand(ID.feaToggleUndeformed)!.disabledReason?.(), null);
  run(ID.feaToggleUndeformed);
  assert.equal(useFeaAnimationStore.getState().showUndeformed, true);
  assert.equal(C.getCommand(ID.feaToggleUndeformed)!.checked?.(), true);
  run(ID.feaToggleElementEdges);
  assert.equal(useFeaAnimationStore.getState().elementEdgesVisible, false);
  run(ID.feaToggleResultColors);
  assert.equal(useFeaAnimationStore.getState().resultColorsVisible, false);
  C.resetCommands();
});

test("the toolbars render their controls, and a button for a missing command is left out", () => {
  setup();
  // (Server rendering reads a store's initial state, so what depends on a loaded result or a plane is tested below.)
  const playback = html(React.createElement(T.PlaybackToolbar));
  assert.match(playback, /data-mode-toolbar="playback"/);
  assert.match(playback, /data-command="core:results-play-pause"/);
  assert.match(playback, /aria-label="Play results"/);
  const section = html(React.createElement(T.SectionToolbar));
  assert.match(section, /data-mode-toolbar="section"/);
  assert.match(section, /data-command="core:section\.x"/);
  assert.match(section, /data-command="core:section-gizmo"/, "the gizmo switch, in every shell that places the strip");
  const rep = html(React.createElement(T.RepresentationToolbar));
  assert.match(rep, /data-command="core:edges"/);
  assert.match(rep, /data-command="core:fea-toggle-undeformed"/);

  C.resetCommands(); // nothing registered: no buttons, no throw
  assert.doesNotMatch(html(React.createElement(T.RepresentationToolbar)), /data-command/);
});

test("the offset slider spans the model along the plane's axis, padded, either way it faces", () => {
  const box = [0, -5, 10, 10, 5, 30] as const;
  assert.deepEqual(S.sectionAxis(undefined, box), { axis: 2, sign: 1, position: 0, lo: 8, hi: 32 });
  assert.deepEqual(S.sectionAxis({ normal: [0, 1, 0], constant: -2 }, box), { axis: 1, sign: 1, position: 2, lo: -6, hi: 6 });
  // Flipped (core:section-flip negates both): the same plane at y = 2, the same position and range.
  assert.deepEqual(S.sectionAxis({ normal: [0, -1, 0], constant: 2 }, box), { axis: 1, sign: -1, position: 2, lo: -6, hi: 6 });
  assert.deepEqual(S.sectionAxis(undefined, null), { axis: 2, sign: 1, position: 0, lo: -1, hi: 1 });
});

test("the section controls show model coordinates, while the store keeps the world's", () => {
  // The viewport placed the model 45 m up and 100 m east: world = model + offset.
  const offset = [100, 0, 45] as const;
  const world = [100, -5, 55, 110, 5, 75] as const; // the model's box in the world: z 10..30 in its own frame
  const plane = { normal: [0, 0, 1], constant: -57 }; // world z = 57, model z = 12
  const at = S.sectionAxis(plane, world, offset);
  assert.equal(at.position, 12);
  assert.deepEqual([at.lo, at.hi], [8, 32], "the model's own extent, padded");
  // Typing z = 20 puts the plane at world z = 65.
  assert.equal(S.sectionConstant(at, 20, offset), -65);
  const flipped = { normal: [0, 0, -1], constant: 57 };
  const back = S.sectionAxis(flipped, world, offset);
  assert.equal(back.position, 12, "flipped: the same number");
  assert.deepEqual([back.lo, back.hi], [at.lo, at.hi], "and the same range");
  assert.equal(S.sectionConstant(back, 20, offset), 65, "the flipped plane moved to model z = 20 too");
  // No offset published: the world is the model's frame.
  assert.equal(S.sectionAxis(plane, world).position, 57);
  assert.equal(formatSectionPosition(12.34567), "12.346");
  assert.equal(formatSectionPosition(-0), "0");
});
test("a mode names core toolbars; ShellModeToolbar draws them in order, skipping unknown ids", () => {
  setup();
  M.setShellModes([
    { id: "a", label: "A", order: 0, toolbars: ["section", "nope", "playback"] },
    { id: "b", label: "B", order: 1 },
  ], "a");
  const out = html(React.createElement(ShellModeToolbar));
  assert.ok(out.indexOf('data-mode-toolbar="section"') >= 0);
  assert.ok(out.indexOf('data-mode-toolbar="section"') < out.indexOf('data-mode-toolbar="playback"'));
  assert.doesNotMatch(out, /representation/);
  M.setShellMode("b");
  // No toolbars: the region stays (it holds the room), with nothing in it; bare, nothing at all.
  assert.doesNotMatch(html(React.createElement(ShellModeToolbar)), /data-mode-toolbar="/);
  assert.equal(html(React.createElement(ShellModeToolbar, { region: false })), "");
  M.setShellModes([]);
  C.resetCommands();
});

test("the Desktop UI's modes name core toolbars that exist", () => {
  const modes = D.desktopUiShellSpec().layout!.modes!;
  const named = modes.flatMap((m) => m.toolbars ?? []);
  assert.ok(named.includes("playback") && named.includes("section") && named.includes("representation"));
  for (const id of named) assert.ok((M.CORE_MODE_TOOLBAR_IDS as readonly string[]).includes(id), id);
  assert.deepEqual(modes.find((m) => m.id === Mode.FemResults)!.toolbars, ["playback", "representation", "colorBy", "view", "mass"]);
});

test("a plugin's own mode can ask for core's ready-made toolbars too (PluginModeSpec.toolbars, 1.48.0)", async () => {
  const { registerPlugin } = await import("@/plugins/registry");
  const { shellModes } = await import("@/layout/ComposedLayout");
  registerPlugin({
    id: "toolbars-seam-test",
    version: "1.0.0",
    coreApiRange: ">=1.48 <2.0",
    modes: [{ id: "toolbars-seam-test-mode", label: "T", toolbars: ["view"] }],
  });
  // A shell with at least one of its own modes, so `shellModes` merges the plugins' in too
  // (`shellModes`'s own early return: no modes of its own means no plugin modes either).
  const own = shellModes({ id: "s", label: "S", layout: { modes: [{ id: Mode.TopologyOutput }] } } as never);
  const plugin = own.find((m) => m.id === "toolbars-seam-test-mode")!;
  assert.deepEqual(plugin.toolbars, ["view"], "the plugin's own toolbars list reaches the merged ShellMode, same as a shell's own mode's");
});

test("the facade publishes the toolbars, and the API version moved with them", () => {
  assert.equal(V.VIEWER_CORE_API_VERSION, V.PLUGIN_API_VERSION);
  assert.deepEqual([...V.CORE_MODE_TOOLBAR_IDS], ["playback", "section", "representation", "colorBy", "view", "build", "mass"]);
  // The layout entry imports every panel (and their styles), so its exports are read from the source.
  const facade = readFileSync(new URL("../../viewer-core/layout.ts", import.meta.url), "utf8");
  for (const name of ["PlaybackToolbar", "SectionToolbar", "RepresentationToolbar", "ViewToolbar", "MassToolbar", "CoreModeToolbars", "CommandButton"]) {
    assert.match(facade, new RegExp(`\\b${name}\\b[^;]*from "@/layout/ModeToolbars"`), `${name} is exported`);
  }
});

test("the View toolbar picks Default/Transparent through setTopologyViewMode, and Topology Output places it", async () => {
  setup();
  useTopologyViewStore.setState({ mode: "default" });
  try {
    const out = html(React.createElement(T.ViewToolbar));
    assert.match(out, /data-mode-toolbar="view"/);
    assert.match(out, /<option[^>]*value="default"[^>]*>Default</);
    assert.match(out, /<option[^>]*value="transparent"[^>]*>Transparent</);

    assert.ok(C.getCommand(ID.topologyTransparentView), "a palette/menu command exists too");
    assert.equal(C.getCommand(ID.topologyTransparentView)!.checked?.(), false);
    // The command's run() loads utils/scene/topologyTransparentView.ts by dynamic import (same
    // code-splitting reason ID.edges does); let that microtask settle before reading the store.
    run(ID.topologyTransparentView);
    await new Promise((r) => setTimeout(r, 20));
    assert.equal(useTopologyViewStore.getState().mode, "transparent");
    assert.equal(C.getCommand(ID.topologyTransparentView)!.checked?.(), true);
    run(ID.topologyTransparentView);
    await new Promise((r) => setTimeout(r, 20));
    assert.equal(useTopologyViewStore.getState().mode, "default");
  } finally {
    useTopologyViewStore.setState({ mode: "default" });
    C.resetCommands();
  }

  const topologyOutput = D.desktopUiShellSpec().layout!.modes!.find((m) => m.id === Mode.TopologyOutput)!;
  assert.ok(topologyOutput.toolbars!.includes("view"), "Topology Output places the View toolbar");
});

test("the Mass toolbar toggles the overlay through ID.massOverlay, and both Topology Output and Fem > Model/Results place it", async () => {
  setup();
  const { useMassOverlayStore } = await import("@/state/massStore");
  useMassOverlayStore.setState({ enabled: false, included: {} });
  try {
    const out = html(React.createElement(T.MassToolbar));
    assert.match(out, /data-mode-toolbar="mass"/);
    assert.match(out, />Mass</, "the button shows its own label, it has no icon");

    assert.ok(C.getCommand(ID.massOverlay), "a palette/menu command exists too");
    assert.equal(C.getCommand(ID.massOverlay)!.checked?.(), false);
    run(ID.massOverlay);
    assert.equal(useMassOverlayStore.getState().enabled, true);
    assert.equal(C.getCommand(ID.massOverlay)!.checked?.(), true);
    run(ID.massOverlay);
    assert.equal(useMassOverlayStore.getState().enabled, false);
  } finally {
    useMassOverlayStore.setState({ enabled: false, included: {} });
    C.resetCommands();
  }

  const topologyOutput = D.desktopUiShellSpec().layout!.modes!.find((m) => m.id === Mode.TopologyOutput)!;
  const femResults = D.desktopUiShellSpec().layout!.modes!.find((m) => m.id === Mode.FemResults)!;
  assert.ok(topologyOutput.toolbars!.includes("mass"), "Topology Output places the Mass toolbar");
  assert.ok(femResults.toolbars!.includes("mass"), "Fem > Model/Results share one mode and toolbar (simPanelTabs.ts), so this covers both tabs");
});
