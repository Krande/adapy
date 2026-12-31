// The Desktop UI's menus: command ids only (core's commands, `panel:<id>` and
// `mode:<id>`), so the menu bar, the palette and the keys agree, and an item
// whose command is not offered right now (a REST-only panel on the desktop
// viewer, say) is left out by `MenuBar`. Pure, so it is tested without a DOM.

import type { MenuDef, MenuItemDef } from "../CommandPalette";
import {
  CAMERA_VIEWS,
  CORE_COMMAND_IDS as C,
  cameraViewCommandId,
  themeCommandId,
  uiShellCommandId,
  workspaceCommandId,
} from "../coreCommandIds";
import { CORE_PANEL_IDS as P } from "../corePanelIds";
import { Mode } from "../modes";

const panel = (id: string) => `panel:${id}`;
const SEP: MenuItemDef = { separator: true };

/** What the menus list that changes at run time. */
export interface DesktopMenuInputs {
  /** The active shell's modes (`listShellModes()`), plugins' included. */
  modes: readonly { id: string }[];
  /** The saved workspaces (`listWorkspaces()`). */
  workspaces: readonly string[];
  /** The user interfaces to pick from, by the keys of `listUiChoices()`. */
  shells: readonly { id: string }[];
  /** The panel theme presets (`THEME_PRESETS`). */
  themes: readonly string[];
}

/** The menu bar's menus. */
export function desktopMenus({ modes, workspaces, shells, themes }: DesktopMenuInputs): MenuDef[] {
  const menus: MenuDef[] = [
    {
      label: "File",
      items: [
        C.openFile,
        C.uploadFile,
        SEP,
        C.exportSelection,
        C.exportModel,
        SEP,
        panel(P.storage),
        panel(P.convert),
        SEP,
        panel(P.options),
      ],
    },
    {
      label: "Edit",
      items: [
        C.undo,
        C.redo,
        SEP,
        C.selectAll,
        C.invertSelection,
        C.clearSelection,
        C.copyNames,
        C.groupSelection,
        SEP,
        { label: "Navigate", items: [C.selectParent, C.selectChild, C.selectPrevSibling, C.selectNextSibling] },
        { label: "Visibility", items: [C.hideSelected, C.hideOthers, C.showAll, C.showComplement] },
      ],
    },
    {
      label: "View",
      items: [
        {
          label: "Panels",
          items: [
            panel(P.tree),
            panel(P.objectInfo),
            panel(P.scene),
            panel(P.storage),
            panel(P.attributeSearch),
            panel(P.simulation),
            panel(P.componentControls),
            panel(P.cellbuilder),
            panel(P.componentList),
            panel(P.console),
            panel(P.simulations),
            panel(P.layers),
          ],
        },
        SEP,
        { label: "Camera", items: [C.fitAll, C.fitSelection, C.resetCamera, SEP, ...CAMERA_VIEWS.map(cameraViewCommandId), SEP, C.perspective, C.orthographic] },
        {
          label: "Display",
          items: [C.edges, C.groundGrid, C.feaToggleResultColors, C.feaToggleElementEdges, C.feaToggleUndeformed, C.warp, C.beamSections, SEP, C.stats, C.gallery, SEP, C.toggleMarkingMenu],
        },
        { label: "Labels and colours", items: [C.labelsNodes, C.labelsElements, C.labelsValues, C.labelsNames, C.typeIcons, SEP, C.colorByNext, C.colorByModel, C.colorByReset] },
        { label: "Section", items: [C.sectionX, C.sectionY, C.sectionZ, SEP, C.sectionToggle, C.sectionFlip, C.sectionClear] },
        { label: "Results", items: [C.playPause, C.stopResults, C.stepBack, C.stepForward, SEP, C.colorLegend, C.femConcepts, C.dataDock] },
        // The loaded result's sets and properties (rows in the tree too); greyed, with the reason, without one.
        {
          label: "FEA sets",
          items: [C.feaIsolateSets, C.feaIsolateSelectionSets, C.feaClearIsolation, SEP, C.feaToggleContextWireframe],
        },
        { label: "Theme", items: themes.map(themeCommandId) },
        { label: "User interface", items: shells.map((s) => uiShellCommandId(s.id)) },
        SEP,
        C.toggleUiFreeze,
        C.commandPalette,
        C.markingMenu,
        C.fullscreen,
      ],
    },
  ];
  if (modes.length) menus.push({ label: "Modes", items: modes.map((m) => `mode:${m.id}`) });
  // The builder's commands, once the shell has a mode for it; greyed, with the reason, until a model is open.
  if (modes.some((m) => m.id === Mode.TopologyInput)) {
    menus.push({
      label: "Build",
      items: [C.builderNew, SEP, C.builderUndo, C.builderRedo, SEP, C.builderAddCell, C.builderAddLoft, C.builderAddOpening, C.builderAddEquipment, SEP, C.builderTranslate, C.builderRotate, C.builderResize, SEP, C.builderRepTopology, C.builderRepSimulation, C.builderRepDetail, C.builderSuperimpose, C.builderSideBySide, SEP, C.builderIncludeDimmed, C.builderIncludeOnly, C.builderIncludeAll, SEP, C.builderCompile, C.builderRecompile, C.builderCompileBrowser, SEP, C.builderCommit, C.builderClose, SEP, panel(P.cellbuilder), panel(P.componentList)],
    });
  }
  menus.push(
    {
      label: "Window",
      items: [
        C.newWindow,
        C.reopenWindows,
        SEP,
        C.resetLayout,
        C.resetAllLayouts,
        C.toggleUiFreeze,
        C.customiseRail,
        SEP,
        // FEM > Partition: its pane windows and its panels, where panel toggles are looked for.
        ...(modes.some((m) => m.id === Mode.FemPartition)
          ? [{ label: "Partition panes", items: [C.partitionPaneInput, C.partitionPaneAdjusted, C.partitionPanePartition, C.partitionPaneMesh, C.partitionPaneVerify, SEP, panel(P.partition), panel(P.objectInfo), panel(P.partitionQuery)] }, SEP]
          : []),
        {
          label: "Workspaces",
          items: [C.saveWorkspace, ...(workspaces.length ? [SEP, ...workspaces.map(workspaceCommandId), SEP] : []), C.deleteWorkspace],
        },
      ],
    },
    {
      label: "Help",
      items: [C.shortcuts, SEP, panel(P.serverInfo), panel(P.wsStatus), SEP, C.feedback, C.reportIssue, C.about],
    },
  );
  return menus;
}

/** Every command id the menus name, nested ones included. */
export function menuCommandIds(menus: readonly MenuDef[]): string[] {
  const out: string[] = [];
  const walk = (items: readonly MenuItemDef[]) => {
    for (const it of items) {
      if (typeof it === "string") out.push(it);
      else if ("items" in it) walk(it.items);
    }
  };
  for (const m of menus) walk(m.items);
  return out;
}
