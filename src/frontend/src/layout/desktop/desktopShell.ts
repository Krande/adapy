// The built-in "Desktop" UI: a composed shell core ships next to the classic UI.
//
// A desktop-style menu bar in place of the classic top bar of buttons, docked
// panels around the 3D view (the tree on the left, the selected object and the
// scene on the right, results under the view), a status bar, and the command
// palette. Everything here is configuration of core's composed layout
// (`docs/UI_SHELLS.md`, "Everything a composed shell can configure"); the chrome
// draws core's commands (`CORE_COMMAND_IDS`, `panel:<id>`, `mode:<id>`).
//
// Registered by core at startup (`@/plugins` `loadPlugins`), so every build
// carries it; the classic UI stays the default. Kept free of heavy imports so the
// registration (and its tests) costs no scene or store code: the chrome loads
// only when this shell is the active one.

import { CORE_COMMAND_IDS, cameraViewCommandId } from "../coreCommandIds";
import { CORE_PANEL_IDS } from "../corePanelIds";
import { RAIL_SEPARATOR } from "../toolRailModel";
import { SHELL_BAR } from "../statusItems";
import { Mode } from "../modes";
import type { GridNode } from "../splitTree";
import { getUiShell, registerUiShell, type UiShellSpec } from "@/plugins/uiShells";

/** The Desktop UI's shell id: what `?ui=` takes and the switcher stores. */
export const DESKTOP_UI_SHELL_ID = "desktop";

/** The menu bar's and the status bar's look: core's window tokens, the classic colours where unset. */
export const DESKTOP_BAR = SHELL_BAR;

/** The owner the shell registers under: core. */
const OWNER = "core";

/** The side docks: px widths a window resize leaves alone, which their dividers change within bounds. */
const LEFT = { px: 300, min: 200, max: 560 };
const RIGHT = { px: 340, min: 240, max: 640 };
/** The results dock under the view. */
const BOTTOM = { px: 260, min: 140, max: 640 };

/** Group ids, for `docks` and the tests. */
export const DESKTOP_GROUPS = {
  left: "left",
  rightTop: "right-top",
  rightBottom: "right-bottom",
  bottom: "bottom",
} as const;

const { tree, storage, objectInfo, scene, simulation, feaTable, cellbuilder, componentList, equipmentAdmin, systemAdmin, partition, partitionQuery, feaSetup } = CORE_PANEL_IDS;

/** The view and the results dock under it; collapsed to a strip of icons in the Model mode. */
function centre(bottomCollapsed: boolean): GridNode {
  return {
    kind: "split",
    id: "s-centre",
    dir: "col",
    sizes: [0.72, 0.28],
    children: [
      { kind: "viewport" },
      {
        kind: "group",
        id: DESKTOP_GROUPS.bottom,
        panels: [simulation, feaTable],
        active: simulation,
        fixed: BOTTOM,
        ...(bottomCollapsed ? { collapsed: true } : {}),
      },
    ],
  };
}

/** The tree and storage on the left, the view (results under it), the selection and the scene on the right. */
function desktopGrid(bottomCollapsed: boolean): GridNode {
  return {
    kind: "split",
    id: "s-main",
    dir: "row",
    sizes: [0.2, 0.55, 0.25],
    children: [
      { kind: "group", id: DESKTOP_GROUPS.left, panels: [tree, storage], active: tree, fixed: LEFT },
      centre(bottomCollapsed),
      {
        kind: "split",
        id: "s-right",
        dir: "col",
        sizes: [0.55, 0.45],
        fixed: RIGHT,
        children: [
          { kind: "group", id: DESKTOP_GROUPS.rightTop, panels: [objectInfo], active: objectInfo },
          { kind: "group", id: DESKTOP_GROUPS.rightBottom, panels: [scene], active: scene, arrangement: "auto" },
        ],
      },
    ],
  };
}

/** The Build mode's dock on the left: the builder first, wider than the other modes' left dock. */
const BUILD_LEFT = { px: 380, min: 280, max: 640 };

/**
 * The Build mode's grid: the builder (its tabs, cells and systems) on the left with the tree and
 * storage behind it, the view in the middle, the selected cell or equipment above the scene and the
 * equipment / system catalogs on the right. No results dock: the toolbar carries compile and commit.
 */
export const DESKTOP_BUILD_GRID: GridNode = {
  kind: "split",
  id: "s-main",
  dir: "row",
  sizes: [0.24, 0.5, 0.26],
  children: [
    { kind: "group", id: DESKTOP_GROUPS.left, panels: [cellbuilder, tree, storage], active: cellbuilder, fixed: BUILD_LEFT },
    { kind: "viewport" },
    {
      kind: "split",
      id: "s-right",
      dir: "col",
      sizes: [0.55, 0.45],
      fixed: RIGHT,
      children: [
        { kind: "group", id: DESKTOP_GROUPS.rightTop, panels: [objectInfo], active: objectInfo },
        { kind: "group", id: DESKTOP_GROUPS.rightBottom, panels: [scene, componentList, equipmentAdmin, systemAdmin], active: scene, arrangement: "auto" },
      ],
    },
  ],
};

/** The Partition mode's side dock: the run feed, the lists and the query, narrow. */
const PARTITION_SIDE = { px: 360, min: 260, max: 640 };

/**
 * The Partition mode's grid: the partition panel (run feed, lists, query; each collapsible) in a
 * narrow dock on the left, the Studio view in the middle -- where the toolbar and the three pane
 * windows are shown (`components/partition/PaneStage.tsx`), so the mode has no fourth view -- and
 * the selected object on the right. Every divider drags; a dock collapses from its header.
 */
export const DESKTOP_PARTITION_GRID: GridNode = {
  kind: "split",
  id: "s-main",
  dir: "row",
  sizes: [0.2, 0.64, 0.16],
  children: [
    { kind: "group", id: DESKTOP_GROUPS.left, panels: [partition, tree, storage], active: partition, fixed: PARTITION_SIDE },
    { kind: "viewport" },
    {
      kind: "split",
      id: "s-right",
      dir: "col",
      sizes: [0.4, 0.6],
      fixed: RIGHT,
      children: [
        { kind: "group", id: DESKTOP_GROUPS.rightTop, panels: [objectInfo], active: objectInfo },
        { kind: "group", id: DESKTOP_GROUPS.rightBottom, panels: [partitionQuery, scene], active: partitionQuery },
      ],
    },
  ],
};

/** The FEA Setup mode's grid: FEA Setup panel on the left, unified viewport in the middle, object info & scene on the right. */
export const DESKTOP_FEA_SETUP_GRID: GridNode = {
  kind: "split",
  id: "s-main",
  dir: "row",
  sizes: [0.22, 0.62, 0.16],
  children: [
    { kind: "group", id: DESKTOP_GROUPS.left, panels: [feaSetup, tree, storage], active: feaSetup, fixed: PARTITION_SIDE },
    { kind: "viewport" },
    {
      kind: "split",
      id: "s-right",
      dir: "col",
      sizes: [0.5, 0.5],
      fixed: RIGHT,
      children: [
        { kind: "group", id: DESKTOP_GROUPS.rightTop, panels: [objectInfo], active: objectInfo },
        { kind: "group", id: DESKTOP_GROUPS.rightBottom, panels: [scene], active: scene },
      ],
    },
  ],
};
/** The Model mode's grid: results dock collapsed. */
export const DESKTOP_GRID: GridNode = desktopGrid(true);
/** The Results mode's grid: results dock open. */
export const DESKTOP_RESULTS_GRID: GridNode = desktopGrid(false);

/**
 * The tool rail down the left edge, outside the docks: opening files, the
 * camera, visibility, selection, display, history. Users add, remove and
 * reorder tools; theirs is kept per shell (`LayoutPrefs.rail`).
 */
export const DESKTOP_RAIL_TOOLS: readonly string[] = [
  CORE_COMMAND_IDS.openFile,
  // Storage, docked with the tree in every mode (a mode without a group for it would float it).
  `panel:${CORE_PANEL_IDS.storage}`,
  RAIL_SEPARATOR,
  CORE_COMMAND_IDS.fitAll,
  CORE_COMMAND_IDS.fitSelection,
  CORE_COMMAND_IDS.resetCamera,
  cameraViewCommandId("isometric"),
  RAIL_SEPARATOR,
  CORE_COMMAND_IDS.hideSelected,
  CORE_COMMAND_IDS.hideOthers,
  CORE_COMMAND_IDS.showAll,
  RAIL_SEPARATOR,
  CORE_COMMAND_IDS.measure,
  RAIL_SEPARATOR,
  CORE_COMMAND_IDS.selectAll,
  CORE_COMMAND_IDS.clearSelection,
  CORE_COMMAND_IDS.selectParent,
  CORE_COMMAND_IDS.selectChild,
  CORE_COMMAND_IDS.selectPrevSibling,
  CORE_COMMAND_IDS.selectNextSibling,
  RAIL_SEPARATOR,
  CORE_COMMAND_IDS.edges,
  CORE_COMMAND_IDS.colorLegend,
  CORE_COMMAND_IDS.dataDock,
  CORE_COMMAND_IDS.feaClearIsolation,
  RAIL_SEPARATOR,
  CORE_COMMAND_IDS.undo,
  CORE_COMMAND_IDS.redo,
];

/** Where plugin panels that name a dock go, the first time they are seen. */
const DOCKS = { left: DESKTOP_GROUPS.left, right: DESKTOP_GROUPS.rightBottom, bottom: DESKTOP_GROUPS.bottom };

/** The ids the Desktop UI's modes had before they were core's modes, and the mode each is now. */
export const DESKTOP_MODE_ALIASES = {
  model: Mode.TopologyOutput,
  results: Mode.FemResults,
  build: Mode.TopologyInput,
} as const;

/** The Desktop UI's spec. */
export function desktopUiShellSpec(): UiShellSpec {
  return {
    id: DESKTOP_UI_SHELL_ID,
    label: "Desktop",
    description: "A menu bar, a tool rail and docked panels around the 3D view, with a status bar.",
    order: 5,
    layout: {
      grid: DESKTOP_GRID,
      open: [tree, objectInfo, scene],
      docks: DOCKS,
      // Core's modes (`Mode`), under this UI's own labels.
      modes: [
        {
          id: Mode.TopologyOutput,
          label: "Model",
          hint: "The model, its tree and properties",
          // "view" (Default/Transparent) is here and on FEM Results below -- not on Build, which
          // has no compiled/meshed model of its own to make see-through. "mass": the mass-and-COG
          // overview's toggle -- not on Build either, same reasoning (nothing compiled yet).
          toolbars: ["section", "representation", "colorBy", "view", "mass"],
          // This mode's "Colour by" paints the compiled model's OWN design properties
          // (Material, Section, Thickness) -- its own colouring, not an FEA result's. Declaring
          // `sceneColor: "own"` takes the scene-colour ownership off the FEA field while this
          // mode is active (suspended, restored on leaving, same as a plugin's `ownsSceneColor`
          // mode); core's own default for the mode (`feaMesh: false`, `@/layout/modes.ts`) is what
          // actually keeps the FEA "Properties/*" colour-by entries from being offered here at all
          // (`utils/scene/colorBy.ts`'s `feaPropertyFields`) -- there is no FEA mesh to paint, not
          // merely another mode on top of the FEA field.
          behaviour: { builder: "compare", sceneColor: "own" },
        },
        {
          id: Mode.FemResults,
          label: "Results",
          hint: "Simulation results under the view",
          grid: DESKTOP_RESULTS_GRID,
          open: [tree, objectInfo, simulation],
          // "view": the FEA mesh's own shells/plates ~30% opaque, its beam-solid mesh (and any
          // line-rendered beam) stays opaque. "mass": one toolbar for both of this mode's
          // Simulation-panel tabs (simPanelTabs.ts's MODEL_TAB and RESULTS_TAB -- "Fem > Model"
          // and "Fem > Results" are tabs of the one mode, not separate modes), so the toggle
          // reaches both at once.
          toolbars: ["playback", "representation", "colorBy", "view", "mass"],
          behaviour: { builder: "compare" },
        },
        {
          id: Mode.TopologyInput,
          label: "Build",
          hint: "Build a procedural model: cells, equipment and systems, compile and commit",
          grid: DESKTOP_BUILD_GRID,
          open: [cellbuilder, objectInfo, scene],
          toolbars: ["build", "section"],
          // Always offered: Build is where a model is started or opened, so its commands grey with their reasons until one is open.
          // The model is edited here: a pick stays in Properties whatever the builder draws after a compile.
          behaviour: { builder: "edit" },
        },
        // FEM > Partition, under core's label and behaviour (the builder away, no FEA colouring).
        {
          id: Mode.FemPartition,
          grid: DESKTOP_PARTITION_GRID,
          open: [partition, objectInfo, partitionQuery],
          toolbars: ["section", "colorBy"],
        },
        // FEM > FEA Setup: loads, boundary conditions, couplings and solver export.
        {
          id: Mode.FemSetup,
          grid: DESKTOP_FEA_SETUP_GRID,
          open: [feaSetup, objectInfo],
          toolbars: ["section", "colorBy"],
        },
        // Construction's simulation cells, under core's labels. Their behaviour is core's default
        // (`CORE_MODES`): the builder put away, no FEA colouring or warp, and the Simulations panel
        // listing the providers that declare the mode. The panel is open under the view, with
        // storage beside the tree and the selected object on the right.
        {
          id: Mode.ConstructionRobotSim,
          grid: DESKTOP_RESULTS_GRID,
          open: [storage, objectInfo, simulation],
          toolbars: ["playback", "representation", "colorBy"],
        },
        {
          id: Mode.ConstructionInstallationSim,
          grid: DESKTOP_RESULTS_GRID,
          open: [storage, objectInfo, simulation],
          toolbars: ["playback", "representation", "colorBy"],
        },
      ],
      defaultMode: Mode.TopologyOutput,
      // The ids these modes had before they were core's: an old `?mode=` link or remembered mode lands on the mode it means.
      modeSwitching: { aliases: DESKTOP_MODE_ALIASES },
      // Raise when the arrangements above change, so saved ones start over.
      version: 10,
    },
    panels: {
      // In the Build mode the toolbar carries undo / redo, compile and commit, so the panel leaves out its footer and undo / redo.
      [cellbuilder]: { options: (mode) => (mode === Mode.TopologyInput ? { showFooter: false, showUndoRedo: false } : {}) },
    },
    chrome: {
      header: () => import("./DesktopHeader"),
      // Core's status bar, composed from core's items and one of its own (`StatusBar`).
      statusItems: ["connection", "models", "selection", "mode", "compile", "undo", "version", { id: "ui", text: "Desktop UI", muted: true, end: true }],
      pageHeader: () => import("./DesktopPageHeader"),
      rail: { tools: DESKTOP_RAIL_TOOLS },
      // Core's wheel (hold the right button over the view, or Shift+E); on unless the user turns it off.
      markingMenu: {},
      toolbar: false,
      groups: { actions: ["add", "collapse", "pin"], tabIcons: true },
      commandPalette: { keys: "Ctrl+K" },
      overlays: { legend: "right-center", pluginPanels: "top-left", colorByLegend: "right-center", labels: true, builder: true },
      toastAnchor: "bottom-right",
    },
  };
}

/** Register the Desktop UI (idempotent). */
export function registerDesktopUiShell(): void {
  if (!getUiShell(DESKTOP_UI_SHELL_ID)) registerUiShell(desktopUiShellSpec(), OWNER);
}
