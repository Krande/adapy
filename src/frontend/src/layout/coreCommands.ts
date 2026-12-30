// Core's own commands, registered for every composed shell (`./ComposedLayout`)
// so its menu bar and command palette can name them (`CORE_COMMAND_IDS`). Each
// wraps an action core already has -- the viewer's keys (Shift+H, Shift+A,
// Ctrl+Z, ...), the Options panel's toggles, the layout's workspaces -- or one
// of the scene actions made for the menus (open a local file, select all /
// invert, the named camera views, the export and About dialogs). Chords core
// handles are shown with `shortcut`, which names the registry entry
// (`./coreShortcutTable`) that binds the key, so the chord shown is the real one.
//
// The scene-side actions are imported when run, so registering the commands
// costs no scene code.

import {
  hasHiddenToComplement,
  hasShowTarget,
  hasVisibilitySelection,
  hideOthers,
  hideSelection,
  showAll,
  showComplement,
  showSelection,
} from "@/utils/scene/visibilityActions";
import {useMemo} from "react";
import {useStore} from "zustand";

import {runtime} from "@/runtime/config";
import {useFileLinkStore} from "@/hooks/fileLink";
import {copyLinkDisabledReason, copyViewLink} from "@/utils/clipboard/copyViewLink";
import {listUiShells, activeUiShellId, setActiveUiShell} from "@/plugins/uiShells";
import {promptDialog} from "@/plugins/dialogs";
import {capabilities} from "@/services/capabilities";
import {workerPreferred} from "@/services/compute/executionPolicy";
import {isSequenceModel, SEQUENCE_REPLAY_REFUSAL} from "@/state/animation/sequenceModel";
import {useCellBuilderStore} from "@/state/cellBuilderStore";
import {useSceneCameras} from "@/state/animation/sceneCameras";
import {useFeaAnimationStore} from "@/state/feaAnimationStore";
import {useGalleryStore} from "@/state/galleryStore";
import {useBBoxSelectionStore} from "@/state/bboxSelectionStore";
import {useSectionStore, type SectionPlane} from "@/state/sectionStore";
import {useObjectInfoStore} from "@/state/objectInfoStore";
import {useOptionsStore} from "@/state/optionsStore";
import {useOpenProjectStore} from "@/state/openProjectStore";
import {useAssetBrowserStore} from "@/state/assetBrowserStore";
import {useScopeGrantsStore} from "@/state/scopeGrantsStore";
import {scopeUrlPart, useScopeStore} from "@/state/scopeStore";
import {knownWithoutGeometry, noGeometryShort} from "@/assets/openProject";
import {useProjectionStore} from "@/state/projectionStore";
import {useGroundGridStore} from "@/state/groundGridStore";
import {useTopologyViewStore} from "@/state/topologyViewStore";
import {usePartitionPanelStore} from "@/state/partition/partitionPanelStore";
import {activeShellMode as activePartitionShellMode} from "./shellModes";
import {Mode as CoreMode} from "./modes";
import {useIncludeViewStore} from "@/state/includeViewStore";
import {requestRender} from "@/state/perfStore";
import {THEME_PRESETS, useThemeStore, type ThemePresetId} from "@/state/themeStore";
import {useSelectedObjectStore} from "@/state/useSelectedObjectStore";
import {useViewerHistoryStore} from "@/state/viewerHistoryStore";
import {getViewerRuntime} from "@/state/viewerRuntime";
import {loadedSourceGroups, useModelState} from "@/state/modelState";
import {useColorByStore} from "@/state/colorByStore";
import {useColorStore} from "@/state/colorLegendStore";
import {useFemConceptsStore} from "@/state/femConceptsStore";
import {useMassOverlayStore} from "@/state/massStore";
import {sceneExtentsHost, sceneExtentsUnavailable, toggleSceneExtents, useSceneExtentsStore} from "@/state/sceneExtentsStore";
import {useTableNavStore} from "@/state/tableNavStore";
import {clearMeasurements, useMeasureStore} from "@/state/measureStore";
import {feedbackOffered} from "@/utils/feedback/draftStore";
import {feModelLoaded, hasFemConcepts} from "@/components/simulation/simPanelTabs";
import {beamSolidsToggleState} from "@/utils/scene/fea/streaming/beamSolidsToggle";
import {getActiveFeaViewportController} from "@/utils/scene/fea/feaViewportRegistry";
import {feaControlActions} from "@/utils/scene/fea/feaControls";
import {useLabelsStore} from "@/state/labelsStore";
import {useTypeIconsStore} from "@/state/typeIconsStore";
import {anyShownRange} from "@/utils/mesh_select/selectionSets";
import {playbackAvailable} from "@/utils/scene/fea/playbackActions";
import {openLocalFilePicker} from "@/utils/scene/handlers/localOpenPlan";
import {feaContextReason, feaIsolationNow, feaIsolationReason, feaTreeView} from "@/utils/scene/fea/feaTree";

import {
  CAMERA_VIEWS,
  CORE_COMMAND_IDS as ID,
  cameraViewCommandId,
  themeCommandId,
  uiShellCommandId,
  workspaceCommandId,
  type CameraView,
} from "./coreCommandIds";
import {openCoreDialog} from "./coreDialogs";
import {inputTargetOr} from "@/viewport/api/inputTarget";
import {sectionBounds, subscribeSectionBounds} from "@/viewport/api/sectionBounds";
import {activeViewport as onScreenViewport, NO_VIEWPORT} from "@/viewport/api/viewportApi";

const activeViewport = () => inputTargetOr(onScreenViewport());
import {registerCommand, unregisterCommand, type CommandSpec} from "./commands";
import {layoutStore} from "./layoutStore";
import {listShellModes} from "./shellModes";
import {openSettingsTab, registerOptionCommands} from "./optionCommands";
import {setUiFrozen, uiFreezeOffered, uiFrozen} from "./uiFreeze";
import {builderLoaded} from "./modeRequirements";
import {deleteWorkspace, listWorkspaces, loadWorkspace, resetArrangement, saveWorkspace} from "./presets/classicPlace";
import {openNewWindow, thisWindowId, windowBus} from "./windows";
import {MAIN_WINDOW_ID} from "./windowBus";
import {sceneActions} from "./sceneActions";
import {CORE_COMMAND_ICONS} from "./commandIcons";
import {openFemConcepts, toggleColorLegend, toggleDataTable} from "./resultViewActions";
import {markingMenuMounted, openMarkingMenu, servedMarkingMenu, setMarkingMenuOn} from "./markingMenuState";
import {activeRail, openRailCustomise} from "./toolRailState";
import {FEA_ELEMENT_SETS_ID, FEA_SETS_ROOT_ID, elementSetFromRowId} from "@/utils/scene/fea/feaTreeRows";
import {equipmentCadFitted, resizeRefusal} from "@/utils/cellbuilder/cellResize";

/** Element sets the FEA rows list (here, or the main window's in a pop-out). */
function feaSetCount(): number {
  const sets = feaTreeView().roots.find((r) => r.id === FEA_SETS_ROOT_ID);
  if (!sets) return 0;
  const branch = sets.children.find((c) => c.id === FEA_ELEMENT_SETS_ID);
  return (branch ?? sets).children.filter((c) => elementSetFromRowId(c.id) !== null).length;
}

const OWNER = "core";

const noResults = () => (playbackAvailable() ? null : "No result is loaded");

const measureActions = () => import("./measureActions");
/** Measuring is done in the main window's view. */
const noMeasuring = () => (thisWindowId() !== MAIN_WINDOW_ID ? "Measure in the main window" : noViewport());

/** The section plane the toolbar edits: the active one, else the last. */
export function workingPlane(): SectionPlane | undefined {
  const {planes, activeId} = useSectionStore.getState();
  return planes.find((p) => p.id === activeId) ?? planes[planes.length - 1];
}

/** A section command's tick and reason read the planes: its button redraws when they change. */
const watchSections = (onChange: () => void) => useSectionStore.subscribe(onChange);

/** A new plane goes through the middle of what is shown: with nothing shown there is none to add. */
const nothingToCut = () => (sectionBounds() ? null : "No model is loaded");

type FeaState = ReturnType<typeof useFeaAnimationStore.getState>;

/** A switch of how a loaded FEA result is drawn: ticked while on, offered once a result is loaded. */
function feaViewToggle(
  id: string,
  label: string,
  read: (s: FeaState) => boolean,
  setter: (s: FeaState) => (v: boolean) => void,
): CommandSpec {
  return {
    id,
    label,
    group: "View",
    checked: () => read(useFeaAnimationStore.getState()),
    disabledReason: () => (useFeaAnimationStore.getState().sessionActive ? null : "No result is loaded"),
    run: () => {
      const s = useFeaAnimationStore.getState();
      setter(s)(!read(s));
      requestRender();
    },
  };
}
/** How many draw ranges are selected. */
export function selectionCount(selected: ReadonlyMap<unknown, ReadonlySet<string>> = useSelectedObjectStore.getState().selectedObjects): number {
  let n = 0;
  for (const ids of selected.values()) n += ids.size;
  return n;
}

/** Selection, visibility and the camera go through the viewport on screen, three.js or not. */
const noViewport = () => (activeViewport() ? null : NO_VIEWPORT);
const boxSelection = () => import("@/utils/bboxSelection/applyBoxSelection");
const NO_ACTIVE_BOX = "No active selection box";
/** The selection box the handles are on. */
const activeSelectionBox = () => {
  const s = useBBoxSelectionStore.getState();
  return s.boxes.find((b) => b.id === s.activeId) ?? null;
};
// With no 3D view there is nothing selected either, and that is the reason a user recognises.
const nothingSelected = () => ((activeViewport()?.selectionCount() ?? 0) === 0 ? "Nothing selected" : null);
/** Cells selected in the open procedural builder: Fit selection frames them (fitSelectionView), though
 *  they are not the viewer's selection (selectionCount()). */
const builderHasSelection = () => {
  const cb = useCellBuilderStore.getState();
  return cb.active !== null && cb.selection !== null && cb.selectedCellIds.length > 0;
};

/** The procedural builder takes Ctrl+Z / Ctrl+Y for its own history while it is open. */
const builderOwnsHistory = () => (useCellBuilderStore.getState().active !== null ? "The procedural builder has its own undo" : null);

const noBuilderModel = () => (builderLoaded() ? null : "No procedural model is open");

type BuilderState = ReturnType<typeof useCellBuilderStore.getState>;
type GizmoKind = "translate" | "rotate" | "resize";

/** The kind of the selected builder component, or null with none. */
function selectedComponentKind(s: BuilderState): "cell" | "equipment" | "loft" | "opening" | null {
  return s.selection?.cellId ? (s.cells[s.selection.cellId]?.kind ?? null) : null;
}

/** Which components a gizmo works on (the G / R / S keys): rotate is for equipment; resize
 *  for spaces, openings and equipment, and a selected component it refuses says why. */
const GIZMO_TARGETS: Readonly<Record<GizmoKind, {kinds: readonly string[]; need: string}>> = {
  translate: {kinds: ["cell", "equipment", "loft", "opening"], need: "Select a cell or equipment to move"},
  rotate: {kinds: ["equipment"], need: "Select equipment to rotate"},
  resize: {kinds: ["cell", "equipment", "opening"], need: "Select a cell, an opening or equipment to resize"},
};

/** Why the resize gizmo refuses the selected component (a loft band, a CAD-fitted equipment), or null. */
function resizeRefusedFor(s: BuilderState): string | null {
  const cell = s.selection?.cellId ? s.cells[s.selection.cellId] : undefined;
  return cell ? resizeRefusal(cell.kind, {cadFitted: equipmentCadFitted(cell, s)}) : null;
}

/** One builder gizmo: pressing it brings it up on the selection, pressing it again puts it away. */
function builderGizmo(id: string, label: string, kind: GizmoKind): CommandSpec {
  return {
    id,
    label,
    group: "Build",
    shortcut: id,
    checked: () => useCellBuilderStore.getState().gizmoMode === kind,
    disabledReason: () => {
      const s = useCellBuilderStore.getState();
      const target = GIZMO_TARGETS[kind];
      const k = selectedComponentKind(s);
      return (
        builderReadOnly() ??
        (kind === "resize" ? resizeRefusedFor(s) : null) ??
        (k && target.kinds.includes(k) ? null : target.need)
      );
    },
    run: () => {
      const s = useCellBuilderStore.getState();
      s.setGizmoMode(s.gizmoMode === kind ? "none" : kind);
    },
  };
}

/** One of the builder's three views of the model (topology, simulation, detail). */
function builderRep(id: string, label: string, mode: BuilderState["repMode"]): CommandSpec {
  return {
    id,
    label,
    group: "Build",
    checked: () => useCellBuilderStore.getState().repMode === mode,
    disabledReason: noBuilderModel,
    run: () => void useCellBuilderStore.getState().setRepMode(mode),
  };
}

/** The type placed by "add opening" / "add equipment": the one picked last, else the first on offer. */
function placementType(picked: string | null, types: readonly {slug: string}[]): string | null {
  return picked && types.some((t) => t.slug === picked) ? picked : (types[0]?.slug ?? null);
}
/** Editing, compiling and committing need a model opened from storage, on a connection that can edit it. */
const builderReadOnly = () =>
  noBuilderModel() ??
  (isSequenceModel(useCellBuilderStore.getState().active) ? SEQUENCE_REPLAY_REFUSAL : null) ??
  (useCellBuilderStore.getState().active
    ? capabilities.procedural.canEdit
      ? null
      : "This connection cannot edit procedural models"
    : "This model was read off the scene, not opened from storage");
const builderCompileBusy = () => {
  const job = useCellBuilderStore.getState().compileJob;
  return job && (job.status === "queued" || job.status === "running") ? "A compile is running" : null;
};
// A compile builds in the browser by default (local only; see jobsSlice); only
// when the execution policy puts the worker first does it need the server's preview route.
const builderServerCompile = () =>
  builderReadOnly() ??
  builderCompileBusy() ??
  (!workerPreferred("procedural_compile", useCellBuilderStore.getState().selectedEngine || "*") ||
  capabilities.procedural.supports("previewModel")
    ? null
    : "Server-side compile is not available over this connection");

/** The scene's handles, when a canvas is mounted. */
function sceneHandles() {
  const {scene, camera, controls} = getViewerRuntime();
  return scene.current && camera.current && controls.current ? {scene: scene.current, camera: camera.current, controls: controls.current} : null;
}

const noScene = () => (sceneHandles() ? null : "No 3D view");

/** Select all / invert take the shown elements: none, and there is nothing to do. */
const nothingToSelect = () => noScene() ?? (anyShownRange(getViewerRuntime().scene.current) ? null : "Nothing to select");

/** The exports are written by the server from the model's source. */
const notServer = () => (runtime.isRestMode() ? null : "Exports are written by a server, and this viewer is not connected to one");

/** The named views as the menus word them. */
export const CAMERA_VIEW_LABELS: Readonly<Record<CameraView, string>> = {
  top: "Top",
  bottom: "Bottom",
  front: "Front",
  back: "Back",
  left: "Left",
  right: "Right",
  isometric: "Isometric",
};

const fullscreenAvailable = () => typeof document !== "undefined" && !!document.documentElement?.requestFullscreen;
const isFullscreen = () => typeof document !== "undefined" && !!document.fullscreenElement;

/** Why "Load project models" cannot run now. A collection known to have a tree and no geometry is
 *  one reason; one whose geometry is not read (or could not be) is not: running it reads that. */
function openProjectBlocked(): string | null {
  if (useOpenProjectStore.getState().running) return "A project's models are loading";
  const {scope, collection, geometryRollup} = useAssetBrowserStore.getState();
  if (!collection) return "Choose a project in the Sources tab first";
  // After a scope switch the Sources tab's state is the old scope's until the tab reads again.
  if (scope !== scopeUrlPart(useScopeStore.getState().current)) return null;
  const grants = useScopeGrantsStore.getState().byScope[scope];
  return knownWithoutGeometry(collection, geometryRollup, grants) ? noGeometryShort(collection) : null;
}

/** Core's commands, as specs (registered by `registerCoreCommands`). */
export function coreCommandSpecs(): CommandSpec[] {
  const camera = () => import("@/components/viewer/sceneHelpers/setupCameraControlsHandlers");
  const visibility = () => import("@/utils/scene/visibility");
  const selection = () => import("@/utils/scene/selectionCommands");
  const playback = () => import("@/utils/scene/fea/playbackActions");
  const animation = () => import("@/state/animation/cameraActions");
  const colorBy = () => import("@/utils/scene/colorBy");
  const navigation = () => import("@/utils/tree_view/treeNavigation");
  const specs: CommandSpec[] = [
    // File
    {
      id: ID.uploadFile,
      label: "Upload file…",
      group: "File",
      when: () => runtime.isRestMode(),
      run: () => void import("@/utils/scene/handlers/upload_source_file").then((m) => m.triggerUploadPicker()),
    },
    {
      id: ID.openFile,
      label: "Open…",
      group: "File",
      shortcut: "core:open-file",
      disabledReason: noScene,
      // The picker opens synchronously, inside the click: a browser shows one only from a gesture.
      run: () => openLocalFilePicker(),
    },
    {
      // A project is a collection of the Sources tab; this loads the one chosen there
      // (`openProject(collection)` chooses one first).
      id: ID.openProject,
      label: "Load project models",
      group: "File",
      keywords: ["open", "project", "collection", "published", "sources", "provider"],
      when: () => runtime.isRestMode(),
      disabledReason: openProjectBlocked,
      watch: (onChange) => {
        const stops = [
          useOpenProjectStore.subscribe(onChange),
          useScopeGrantsStore.subscribe(onChange),
          useScopeStore.subscribe((s, prev) => {
            if (s.current !== prev.current) onChange();
          }),
          useAssetBrowserStore.subscribe((s, prev) => {
            if (s.collection !== prev.collection || s.geometryRollup !== prev.geometryRollup || s.scope !== prev.scope) onChange();
          }),
        ];
        return () => stops.forEach((stop) => stop());
      },
      run: () => void import("@/utils/scene/openProject").then((m) => m.runOpenProjectCommand()),
    },
    {
      id: ID.exportSelection,
      label: "Export selection…",
      group: "File",
      disabledReason: () => notServer() ?? nothingSelected(),
      run: () => openCoreDialog({kind: "export", scope: "selection"}),
    },
    {
      id: ID.exportModel,
      label: "Export model…",
      group: "File",
      disabledReason: () => notServer() ?? (useModelState.getState().loadedSourceNames.size ? null : "No model loaded"),
      run: () => openCoreDialog({kind: "export", scope: "model"}),
    },
    // Edit
    {
      id: ID.undo,
      label: "Undo",
      group: "Edit",
      shortcut: "core:undo",
      disabledReason: () => builderOwnsHistory() ?? (useViewerHistoryStore.getState().past.length ? null : "Nothing to undo"),
      run: () => void import("@/utils/scene/viewerHistory").then((m) => m.undoViewerAction()),
    },
    {
      id: ID.redo,
      label: "Redo",
      group: "Edit",
      shortcut: "core:redo",
      disabledReason: () => builderOwnsHistory() ?? (useViewerHistoryStore.getState().future.length ? null : "Nothing to redo"),
      run: () => void import("@/utils/scene/viewerHistory").then((m) => m.redoViewerAction()),
    },
    {
      id: ID.selectAll,
      label: "Select all",
      group: "Edit",
      shortcut: "core:select-all",
      disabledReason: nothingToSelect,
      run: () => void selection().then((m) => m.selectAllRanges()),
    },
    {
      id: ID.invertSelection,
      label: "Invert selection",
      group: "Edit",
      disabledReason: nothingToSelect,
      run: () => void selection().then((m) => m.invertSelection()),
    },
    {
      id: ID.clearSelection,
      label: "Clear selection",
      group: "Edit",
      disabledReason: nothingSelected,
      run: () => activeViewport()?.clearSelection(),
    },
    // Walk the scene tree from the selection (Shift+arrows; the tree's own level navigation).
    {
      id: ID.selectParent,
      label: "Select parent",
      group: "Edit",
      shortcut: "core:select-parent",
      disabledReason: nothingSelected,
      run: () => sceneActions().selectParent(),
    },
    {
      id: ID.selectChild,
      label: "Select first child",
      group: "Edit",
      shortcut: "core:select-child",
      disabledReason: nothingSelected,
      run: () => void navigation().then((m) => m.selectChildLevel()),
    },
    {
      id: ID.selectPrevSibling,
      label: "Select previous sibling",
      group: "Edit",
      shortcut: "core:select-prev-sibling",
      disabledReason: nothingSelected,
      run: () => void navigation().then((m) => m.selectSibling(-1)),
    },
    {
      id: ID.selectNextSibling,
      label: "Select next sibling",
      group: "Edit",
      shortcut: "core:select-next-sibling",
      disabledReason: nothingSelected,
      run: () => void navigation().then((m) => m.selectSibling(1)),
    },
    {
      id: ID.copyNames,
      label: "Copy names",
      group: "Edit",
      shortcut: "core:copy-names",
      disabledReason: nothingSelected,
      run: () =>
        void import("@/utils/clipboard/copySelectionNames").then((m) => m.copySelectionNames()),
    },
    {
      id: ID.copyLink,
      label: "Copy link to this view",
      group: "Edit",
      keywords: ["share", "url", "address", "link"],
      disabledReason: () => copyLinkDisabledReason(),
      watch: (onChange) => useFileLinkStore.subscribe(onChange),
      run: () => void copyViewLink(),
    },
    {
      id: ID.groupSelection,
      label: "Save selection as group…",
      group: "Edit",
      shortcut: "core:group-selection",
      disabledReason: nothingSelected,
      run: () => void import("@/utils/groups/groupShortcut").then((m) => m.groupSelectionFromKeyboard()),
    },
    {
      id: ID.hideSelected,
      label: "Hide selected",
      group: "Edit",
      shortcut: "core:hide-selected",
      disabledReason: () => (hasVisibilitySelection() ? null : nothingSelected()),
      run: () => void hideSelection(),
    },
    {
      id: ID.hideOthers,
      label: "Hide others",
      group: "Edit",
      shortcut: "core:hide-others",
      disabledReason: () => (hasVisibilitySelection() ? null : nothingSelected()),
      run: () => void hideOthers(),
    },
    {
      id: ID.showSelected,
      label: "Show selected",
      group: "Edit",
      keywords: ["unhide", "add selection", "bring back", "visible"],
      shortcut: "core:show-selected",
      // With nothing selected, the command still runs (restoring the last hide) as long as
      // there is one to restore -- `hasShowTarget` covers both, so "Nothing selected" is shown
      // only when neither applies.
      disabledReason: () => (hasShowTarget() ? null : nothingSelected()),
      run: () => void showSelection(),
    },
    {
      id: ID.showAll,
      label: "Show all",
      group: "Edit",
      shortcut: "core:show-all",
      disabledReason: noViewport,
      run: () => void showAll(),
    },
    {
      id: ID.showComplement,
      label: "Show complement",
      group: "Edit",
      keywords: ["invert visibility", "swap hidden", "genie"],
      shortcut: "core:show-complement",
      disabledReason: () => (hasHiddenToComplement() ? null : "Nothing is hidden"),
      run: () => void showComplement(),
    },
    // View
    {
      id: ID.screenshot,
      label: "Take screenshot",
      group: "View",
      keywords: ["image", "png", "capture", "save"],
      disabledReason: noViewport,
      run: () => activeViewport()?.saveScreenshot(),
    },
    {
      id: ID.fitAll,
      label: "Fit all",
      group: "View",
      shortcut: "core:fit-all",
      disabledReason: noViewport,
      run: () => activeViewport()?.fitAll(),
    },
    {
      id: ID.fitSelection,
      label: "Fit selection",
      group: "View",
      shortcut: "core:fit-selection",
      disabledReason: () => noViewport() ?? activeViewport()?.unavailable("fit-selection") ?? (builderHasSelection() ? null : nothingSelected()),
      run: () => activeViewport()?.fitSelection(),
    },
    {
      id: ID.resetCamera,
      label: "Reset camera",
      group: "View",
      disabledReason: noViewport,
      run: () => activeViewport()?.resetCamera(),
    },
    ...CAMERA_VIEWS.map(
      (view): CommandSpec => ({
        id: cameraViewCommandId(view),
        label: `${CAMERA_VIEW_LABELS[view]} view`,
        group: "View",
        disabledReason: noViewport,
        run: () => activeViewport()?.setView(view),
      }),
    ),
    // The projection has a command for each side, so either is found by name in the palette.
    // Perspective only switches to it; Orthographic is the toggle.
    {
      id: ID.perspective,
      label: "Perspective view",
      group: "View",
      keywords: ["projection", "camera"],
      checked: () => !useProjectionStore.getState().orthographic,
      watch: (onChange) => useProjectionStore.subscribe(onChange),
      disabledReason: noViewport,
      run: () => {
        useProjectionStore.getState().setOrthographic(false);
        requestRender();
      },
    },
    {
      id: ID.orthographic,
      label: "Orthographic view",
      group: "View",
      keywords: ["projection", "camera", "parallel"],
      checked: () => useProjectionStore.getState().orthographic,
      watch: (onChange) => useProjectionStore.subscribe(onChange),
      // Every viewport draws it: the three.js one on either renderer (utils/scene/orthographicProjection.ts),
      // the three.js-free one with the renderer's own camera (viewport/native/nativeScene.ts).
      disabledReason: () => noViewport() ?? activeViewport()?.unavailable("orthographic") ?? null,
      run: () => {
        useProjectionStore.getState().toggleOrthographic();
        requestRender();
      },
    },
    {
      id: ID.groundGrid,
      label: "Ground grid",
      group: "View",
      checked: () => useGroundGridStore.getState().visible,
      watch: (onChange) => useGroundGridStore.subscribe(onChange),
      disabledReason: noViewport,
      run: () => {
        useGroundGridStore.getState().toggle();
        requestRender();
      },
    },
    // FEM > Partition: its pane windows, one toggle each (also on its toolbar).
    ...([
      [ID.partitionPaneInput, "input", "Input solids window"],
      [ID.partitionPaneAdjusted, "adjusted", "Adjusted solids window"],
      [ID.partitionPanePartition, "partition", "Partitioned solid window"],
      [ID.partitionPaneMesh, "mesh", "Hex mesh window"],
      [ID.partitionPaneVerify, "verify", "Verify window"],
    ] as const).map(([id, pane, label]) => ({
      id,
      label,
      group: "Window",
      keywords: ["partition", "pane"],
      checked: () => usePartitionPanelStore.getState().panes[pane],
      watch: (onChange: () => void) => usePartitionPanelStore.subscribe(onChange),
      disabledReason: () => (activePartitionShellMode() === CoreMode.FemPartition ? null : "Only in the FEM > Partition mode"),
      run: () => usePartitionPanelStore.getState().togglePane(pane),
    })),
    {
      id: ID.edges,
      label: "Geometry edges",
      group: "View",
      checked: () => useOptionsStore.getState().showEdges,
      // As the Options panel's toggle: the overlays are rebuilt at once.
      run: () => {
        const o = useOptionsStore.getState();
        o.setShowEdges(!o.showEdges);
        void import("@/utils/scene/refreshEdgeOverlays").then((m) => m.refreshEdgeOverlays());
      },
    },
    {
      id: ID.topologyTransparentView,
      label: "Transparent view",
      group: "View",
      checked: () => useTopologyViewStore.getState().mode === "transparent",
      watch: (onChange) => useTopologyViewStore.subscribe(onChange),
      run: () => {
        const next = useTopologyViewStore.getState().mode === "transparent" ? "default" : "transparent";
        void import("@/utils/scene/topologyTransparentView").then((m) => m.setTopologyViewMode(next));
      },
    },
    {
      id: ID.massOverlay,
      label: "Mass",
      group: "View",
      checked: () => useMassOverlayStore.getState().enabled,
      watch: (onChange) => useMassOverlayStore.subscribe(onChange),
      run: () => useMassOverlayStore.getState().toggle(),
    },
    {
      id: ID.stats,
      label: "Performance stats",
      group: "View",
      checked: () => useOptionsStore.getState().showPerf,
      run: () => {
        const o = useOptionsStore.getState();
        o.setShowPerf(!o.showPerf);
      },
    },
    {
      id: ID.sceneExtents,
      label: "Scene extents",
      group: "View",
      keywords: ["stray", "outlier", "bounds", "fit"],
      checked: () => useSceneExtentsStore.getState().enabled,
      watch: (onChange) => useSceneExtentsStore.subscribe(onChange),
      disabledReason: () => sceneExtentsUnavailable(),
      run: () => toggleSceneExtents(),
    },
    {
      id: ID.sceneExtentsDetect,
      label: "Detect scene extents",
      group: "View",
      keywords: ["stray", "outlier", "bounds"],
      disabledReason: () => sceneExtentsUnavailable(),
      run: () => sceneExtentsHost()?.detect(),
    },
    {
      id: ID.sceneExtentsEdit,
      label: "Edit scene extents",
      group: "View",
      keywords: ["stray", "outlier", "bounds", "box"],
      disabledReason: () => sceneExtentsUnavailable(),
      run: () => sceneExtentsHost()?.edit(),
    },
    {
      id: ID.gallery,
      label: "Gallery walk",
      keywords: ["gallery", "gallery mode", "toggle gallery mode", "walk", "slideshow", "browse"],
      group: "View",
      shortcut: "core:toggle-gallery",
      checked: () => useGalleryStore.getState().enabled,
      run: () => useGalleryStore.getState().toggle(),
    },
    {
      id: ID.fullscreen,
      label: "Full screen",
      group: "View",
      when: fullscreenAvailable,
      checked: isFullscreen,
      run: () => {
        if (isFullscreen()) void document.exitFullscreen?.();
        else void document.documentElement.requestFullscreen?.();
      },
    },
    // FEA: the loaded result's sets and properties (`@/utils/scene/fea/feaTree`), through the
    // scene actions so a pop-out window's palette acts on the main window's scene.
    {
      id: ID.feaIsolateSets,
      label: "Isolate FEA sets…",
      group: "FEA",
      disabledReason: () => feaIsolationReason() ?? (feaSetCount() ? null : "The loaded result carries no element sets"),
      run: () =>
        void promptDialog({
          title: "Isolate FEA sets",
          body: "Every element set whose name holds this text is isolated, together.",
          label: "Set name",
          confirmLabel: "Isolate",
        }).then((text) => {
          if (text?.trim()) sceneActions().feaIsolateMatching(text.trim());
        }),
    },
    {
      id: ID.feaIsolateSelectionSets,
      label: "Isolate the picked element's FEA sets",
      group: "FEA",
      disabledReason: () => feaIsolationReason() ?? (feaTreeView().picked?.sets.length ? null : "Pick an element that belongs to a set"),
      run: () => {
        const rows = feaTreeView().picked?.sets.map((s) => s.rowId) ?? [];
        if (rows.length) sceneActions().feaIsolate(rows, "replace");
      },
    },
    {
      id: ID.feaClearIsolation,
      label: "Clear FEA isolation",
      group: "FEA",
      disabledReason: () => feaIsolationReason() ?? (feaIsolationNow().rows.length ? null : "Nothing is isolated"),
      run: () => sceneActions().feaClearIsolation(),
    },
    {
      id: ID.feaToggleContextWireframe,
      label: "Show the rest as wireframe",
      group: "FEA",
      checked: () => feaIsolationNow().contextWireframe && feaContextReason() === null,
      disabledReason: feaContextReason,
      run: () => sceneActions().feaToggleContext(),
    },
    // Window
    {
      id: ID.newWindow,
      label: "New window",
      group: "Window",
      // From the main window; a pop-out window opens its own from its Move menus.
      when: () => thisWindowId() === MAIN_WINDOW_ID,
      run: () => {
        if (!openNewWindow(windowBus())) console.warn("[windows] the browser blocked the new window");
      },
    },
    {id: ID.resetLayout, label: "Reset layout", group: "Window", run: () => resetArrangement()},
    {
      id: ID.toggleUiFreeze,
      label: "Freeze layout",
      group: "Window",
      when: uiFreezeOffered,
      checked: () => uiFrozen(),
      run: () => setUiFrozen(!uiFrozen()),
    },
    {
      id: ID.resetAllLayouts,
      label: "Reset every mode's layout",
      group: "Window",
      // Core's own UI (and a shell without modes) has one layout: "Reset layout" is the one.
      disabledReason: () => (listShellModes().length ? null : "This user interface has no modes"),
      run: () => resetArrangement(true),
    },
    {
      id: ID.saveWorkspace,
      label: "Save workspace…",
      group: "Window",
      run: () =>
        void promptDialog({title: "Save workspace", body: "The arrangement of every mode, under a name.", label: "Name", confirmLabel: "Save"}).then(
          (name) => {
            if (name?.trim()) saveWorkspace(name);
          },
        ),
    },
    {
      id: ID.deleteWorkspace,
      label: "Delete workspace…",
      group: "Window",
      when: () => listWorkspaces().length > 0,
      run: () =>
        void promptDialog({title: "Delete workspace", body: `Saved: ${listWorkspaces().join(", ")}`, tone: "danger", label: "Name", confirmLabel: "Delete"}).then(
          (name) => {
            const n = name?.trim();
            if (n && listWorkspaces().includes(n)) deleteWorkspace(n);
          },
        ),
    },
    // Help
    {
      id: ID.shortcuts,
      label: "Keyboard shortcuts",
      group: "Help",
      run: () => void import("@/components/options/ShortcutsModal").then((m) => m.openShortcutsDialog()),
    },
    {id: ID.about, label: "About", group: "Help", run: () => openCoreDialog({kind: "about"})},
    {
      id: ID.reportIssue,
      label: "Report an issue…",
      group: "Help",
      keywords: ["bug", "problem", "feedback"],
      // Where the server offers the Feedback panel, a report is a bug sent from it (its log shows
      // what became of it); else the issue-report dialog.
      run: () => openCoreDialog(feedbackOffered() ? {kind: "feedback", category: "bug"} : {kind: "report-issue"}),
      disabledReason: () => (runtime.isRestMode() ? null : "Reports go to a server; this viewer is not connected to one"),
    },
    {
      id: ID.feedback,
      label: "Feedback…",
      group: "Help",
      keywords: ["bug", "feature request", "question", "report", "my feedback"],
      when: feedbackOffered,
      run: () => openCoreDialog({kind: "feedback"}),
    },
    // The marking menu (`./MarkingMenu`) and the tool rail (`./ToolRail`).
    {
      id: ID.markingMenu,
      label: "Marking menu",
      group: "View",
      shortcut: "core:marking-menu",
      // Where the UI has it on, in the main window (its host is mounted there).
      when: () => servedMarkingMenu().on && markingMenuMounted(),
      disabledReason: noScene,
      run: () => void openMarkingMenu(),
    },
    {
      id: ID.toggleMarkingMenu,
      label: "Marking menu on the right button",
      group: "View",
      when: () => servedMarkingMenu().available,
      checked: () => servedMarkingMenu().on,
      run: () => setMarkingMenuOn(!servedMarkingMenu().on),
    },
    {
      id: ID.customiseRail,
      label: "Customise tool rail…",
      group: "Window",
      when: () => activeRail()?.config.customisable === true,
      run: () => openRailCustomise(),
    },
    // Results playback (the transport's actions, shared with the Simulation panel — routed through
    // feaControlActions so the last-clicked viewport is governed and linked viewports stay in sync).
    {
      id: ID.playPause,
      label: "Play / pause results",
      group: "Results",
      disabledReason: noResults,
      checked: () => {
        const ctrl = getActiveFeaViewportController();
        return ctrl ? ctrl.getSnapshot().isPlaying : useFeaAnimationStore.getState().isPlaying;
      },
      run: () => {
        const ctrl = getActiveFeaViewportController();
        if (ctrl) {
          if (ctrl.getSnapshot().isPlaying) ctrl.pause();
          else ctrl.play();
          return;
        }
        void playback().then((m) => m.togglePlayResults());
      },
    },
    {
      id: ID.stopResults,
      label: "Stop results",
      group: "Results",
      disabledReason: noResults,
      run: () => feaControlActions().stop(),
    },
    {
      id: ID.stepBack,
      label: "Previous result step",
      group: "Results",
      disabledReason: noResults,
      run: () => feaControlActions().step(-1),
    },
    {
      id: ID.stepForward,
      label: "Next result step",
      group: "Results",
      disabledReason: noResults,
      run: () => feaControlActions().step(1),
    },
    // Scene cameras and their animation on the playback clock (the Timeline panel).
    {
      id: ID.cameraAdd,
      label: "Add camera from view",
      group: "Animation",
      shortcut: "core:anim-add-camera",
      disabledReason: noScene,
      run: () => void animation().then((m) => m.addCameraFromView()),
    },
    {
      id: ID.cameraLookThrough,
      label: "Look through camera / step out",
      group: "Animation",
      shortcut: "core:anim-look-through",
      disabledReason: () => noScene() ?? (useSceneCameras.getState().doc.cameras.length ? null : "No scene camera"),
      checked: () => useSceneCameras.getState().activeId !== null,
      watch: (cb) => useSceneCameras.subscribe(cb),
      run: () => void animation().then((m) => m.toggleLookThrough()),
    },
    {
      id: ID.cameraInsertKey,
      label: "Insert camera key at playhead",
      group: "Animation",
      shortcut: "core:anim-insert-key",
      disabledReason: noScene,
      run: () => void animation().then((m) => m.insertCameraKey()),
    },
    {
      id: ID.cameraDeleteKey,
      label: "Delete camera key",
      group: "Animation",
      shortcut: "core:anim-delete-key",
      run: () => void animation().then((m) => m.deleteKeys()),
    },
    {
      id: ID.cameraRecord,
      label: "Record camera take",
      group: "Animation",
      shortcut: "core:anim-toggle-record",
      disabledReason: noScene,
      checked: () => useSceneCameras.getState().recording,
      watch: (cb) => useSceneCameras.subscribe(cb),
      run: () => void animation().then((m) => m.toggleRecord()),
    },
    {
      id: ID.timelineNextKey,
      label: "Next key",
      group: "Animation",
      shortcut: "core:anim-next-key",
      run: () => void animation().then((m) => m.seekKey(1)),
    },
    {
      id: ID.timelinePrevKey,
      label: "Previous key",
      group: "Animation",
      shortcut: "core:anim-prev-key",
      run: () => void animation().then((m) => m.seekKey(-1)),
    },
    {
      id: ID.cameraExportPath,
      label: "Save camera path (JSON)…",
      group: "Animation",
      disabledReason: () => (useSceneCameras.getState().doc.cameras.length ? null : "No scene camera"),
      run: () => void animation().then((m) => m.downloadCameraPath()),
    },
    {
      id: ID.cameraImportPath,
      label: "Open camera path (JSON)…",
      group: "Animation",
      run: () => void animation().then((m) => m.openCameraPath().catch((err) => console.error("[camera] could not open the path", err))),
    },
    // Section planes
    ...(["x", "y", "z"] as const).map(
      (axis): CommandSpec => ({
        id: ID[`section${axis.toUpperCase() as "X" | "Y" | "Z"}`],
        label: `Section plane ${axis.toUpperCase()}`,
        group: "Section",
        disabledReason: nothingToCut,
        watch: subscribeSectionBounds,
        run: () => useSectionStore.getState().addPlane(axis),
      }),
    ),
    {
      id: ID.sectionToggle,
      label: "Section plane on / off",
      group: "Section",
      checked: () => workingPlane()?.enabled === true,
      disabledReason: () => (workingPlane() ? null : nothingToCut()),
      watch: (onChange) => {
        const offs = [watchSections(onChange), subscribeSectionBounds(onChange)];
        return () => offs.forEach((off) => off());
      },
      // With no plane yet, the first press cuts through the model on Z.
      run: () => {
        const s = useSectionStore.getState();
        const p = workingPlane();
        if (p) s.toggle(p.id);
        else s.addPlane("z");
      },
    },
    {
      id: ID.sectionFlip,
      label: "Flip section plane",
      group: "Section",
      disabledReason: () => (workingPlane() ? null : "No section plane"),
      watch: watchSections,
      run: () => {
        const p = workingPlane();
        if (p) useSectionStore.getState().flip(p.id);
      },
    },
    {
      id: ID.sectionGizmo,
      label: "Show section gizmo",
      group: "Section",
      keywords: ["outline", "arrow", "handle", "drag"],
      checked: () => useSectionStore.getState().gizmoVisible,
      disabledReason: () => (workingPlane() ? null : "No section plane"),
      watch: watchSections,
      run: () => {
        const s = useSectionStore.getState();
        s.setGizmoVisible(!s.gizmoVisible);
        requestRender();
      },
    },
    {
      id: ID.sectionCaps,
      label: "Fill section cut",
      group: "Section",
      keywords: ["cap", "fill", "solid", "cross-section"],
      checked: () => useSectionStore.getState().capsVisible,
      disabledReason: () => (workingPlane() ? null : "No section plane"),
      watch: watchSections,
      run: () => {
        const s = useSectionStore.getState();
        s.setCapsVisible(!s.capsVisible);
        requestRender();
      },
    },
    {
      id: ID.sectionClear,
      label: "Remove section planes",
      group: "Section",
      disabledReason: () => (useSectionStore.getState().planes.length ? null : "No section plane"),
      watch: watchSections,
      run: () => useSectionStore.getState().clearAll(),
    },
    // Measuring: the Scene panel's Measure tab, alone or with a tool in hand (main window only).
    {
      id: ID.measure,
      label: "Measure",
      group: "View",
      shortcut: "core:measure",
      disabledReason: noMeasuring,
      run: () => void measureActions().then((m) => m.openMeasure()),
    },
    ...(
      [
        [ID.measureDistance, "distance", "Measure distance"],
        [ID.measureAngle, "angle", "Measure angle at a vertex"],
        [ID.measureEdgeAngle, "edgeAngle", "Measure angle between edges"],
        [ID.measurePath, "path", "Measure path length"],
        [ID.measurePoint, "point", "Measure point coordinates"],
      ] as const
    ).map(
      ([id, tool, label]): CommandSpec => ({
        id,
        label,
        group: "View",
        disabledReason: noMeasuring,
        run: () => void measureActions().then((m) => m.openMeasure(tool)),
      }),
    ),
    {
      id: ID.measureClear,
      label: "Remove measurements",
      group: "View",
      disabledReason: () => (useMeasureStore.getState().measurements.length ? null : "No measurement"),
      run: () => clearMeasurements(),
    },
    // Selection boxes: on whichever viewport is on screen (utils/bboxSelection/applyBoxSelection).
    {
      id: ID.selectionBoxAdd,
      label: "Box around selection",
      group: "Edit",
      disabledReason: nothingSelected,
      run: () => void boxSelection().then((m) => m.addBoxAroundSelection()),
    },
    {
      id: ID.selectionBoxFullyWithin,
      label: "Selection box takes only what is fully within",
      group: "Edit",
      checked: () => activeSelectionBox()?.mode === "full",
      disabledReason: () => (activeSelectionBox() ? null : NO_ACTIVE_BOX),
      run: () => {
        const box = activeSelectionBox();
        if (box) useBBoxSelectionStore.getState().update(box.id, {mode: box.mode === "full" ? "partial" : "full"});
      },
    },
    {
      id: ID.selectionBoxReselect,
      label: "Reselect with selection box",
      group: "Edit",
      disabledReason: () => noViewport() ?? (activeSelectionBox() ? null : NO_ACTIVE_BOX),
      run: () => {
        const box = activeSelectionBox();
        if (box) void boxSelection().then((m) => m.applyBoxSelection(box.id));
      },
    },
    {
      id: ID.selectionBoxClear,
      label: "Remove selection boxes",
      group: "Edit",
      disabledReason: () => (useBBoxSelectionStore.getState().boxes.length ? null : "No selection box"),
      run: () => useBBoxSelectionStore.getState().clearAll(),
    },
    // Representation of a loaded FEA result
    feaViewToggle(ID.feaToggleUndeformed, "Undeformed outline", (s) => s.showUndeformed, (s) => s.setShowUndeformed),
    feaViewToggle(ID.feaToggleElementEdges, "Element edges", (s) => s.elementEdgesVisible, (s) => s.setElementEdgesVisible),
    feaViewToggle(ID.feaToggleResultColors, "Result colours", (s) => s.resultColorsVisible, (s) => s.setResultColorsVisible),
    // The loaded result's view: the same state and actions as the Simulation panel's controls.
    {
      id: ID.colorLegend,
      label: "Colour legend",
      group: "Results",
      checked: () => useColorStore.getState().showLegend,
      disabledReason: () =>
        useFeaAnimationStore.getState().sessionActive || useColorByStore.getState().activeId !== null ? null : "No result is loaded",
      run: () => toggleColorLegend(),
    },
    {
      id: ID.femConcepts,
      label: "FE model (FEM concepts)",
      group: "Results",
      disabledReason: () =>
        feModelLoaded({manifest: useFeaAnimationStore.getState().manifest, femHasConcepts: hasFemConcepts(useFemConceptsStore.getState())})
          ? null
          : "No FE model is loaded",
      run: () => openFemConcepts(),
    },
    {
      id: ID.dataDock,
      label: "Result data table",
      group: "Results",
      checked: () => useTableNavStore.getState().isPanelOpen,
      disabledReason: () => (useFeaAnimationStore.getState().sessionActive ? null : "No result is loaded"),
      run: () => toggleDataTable(),
    },
    {
      id: ID.beamSections,
      label: "Beams as sections",
      group: "Results",
      checked: () => {
        const s = useFeaAnimationStore.getState();
        return beamSolidsToggleState(s.manifest, s.beamSolidsUnavailable).enabled && s.beamSolidsVisible;
      },
      disabledReason: () => {
        const s = useFeaAnimationStore.getState();
        if (!s.sessionActive) return "No result is loaded";
        const t = beamSolidsToggleState(s.manifest, s.beamSolidsUnavailable);
        return t.enabled ? null : t.offered ? t.title : "This result has no beam sections";
      },
      run: () => feaControlActions().setBeamSolids(!useFeaAnimationStore.getState().beamSolidsVisible),
    },
    {
      id: ID.warp,
      label: "Warp by displacement",
      group: "Results",
      checked: () => useFeaAnimationStore.getState().warpEnabled,
      disabledReason: () => (useFeaAnimationStore.getState().sessionActive ? null : "No result is loaded"),
      run: () => feaControlActions().setWarp(!useFeaAnimationStore.getState().warpEnabled),
    },
    // Number labels (node and element ids of a loaded FEA result)
    {
      id: ID.labelsNodes,
      label: "Node numbers",
      group: "View",
      checked: () => useLabelsStore.getState().nodes,
      disabledReason: () => (useFeaAnimationStore.getState().sessionActive ? null : "No result is loaded"),
      run: () => useLabelsStore.getState().setNodes(!useLabelsStore.getState().nodes),
    },
    {
      id: ID.labelsElements,
      label: "Element numbers",
      group: "View",
      checked: () => useLabelsStore.getState().elements,
      disabledReason: () => (useFeaAnimationStore.getState().sessionActive ? null : "No result is loaded"),
      run: () => useLabelsStore.getState().setElements(!useLabelsStore.getState().elements),
    },
    {
      id: ID.labelsValues,
      label: "Property values",
      group: "View",
      checked: () => useLabelsStore.getState().values,
      disabledReason: () => (useFeaAnimationStore.getState().sessionActive ? null : "No result is loaded"),
      run: () => useLabelsStore.getState().setValues(!useLabelsStore.getState().values),
    },
    // Labels and icons either viewport draws: the names of the selected objects, the type icons
    {
      id: ID.labelsNames,
      label: "Object names",
      group: "View",
      checked: () => useLabelsStore.getState().names,
      disabledReason: () => (activeViewport() ? null : NO_VIEWPORT),
      run: () => useLabelsStore.getState().setNames(!useLabelsStore.getState().names),
    },
    {
      id: ID.typeIcons,
      label: "Type icons",
      group: "View",
      checked: () => useTypeIconsStore.getState().enabled,
      disabledReason: () => (activeViewport() ? null : NO_VIEWPORT),
      run: () => useTypeIconsStore.getState().toggle(),
    },
    // Colour by property
    {
      id: ID.colorByNext,
      label: "Colour by next property",
      group: "View",
      checked: () => useColorByStore.getState().activeId !== null,
      run: () =>
        void colorBy().then(async (m) => {
          const next = m.nextColorBySource();
          if (next) await m.applyColorBy(next);
        }),
    },
    {
      id: ID.colorByModel,
      label: "Colour by model",
      group: "View",
      checked: () => useColorByStore.getState().activeId === "model",
      disabledReason: () => (loadedSourceGroups.size > 1 ? null : "Needs two or more loaded models"),
      run: () =>
        void colorBy().then((m) => (useColorByStore.getState().activeId === "model" ? m.resetColorBy() : m.applyColorBy("model"))),
    },
    {
      id: ID.colorByReset,
      label: "Reset colours",
      group: "View",
      keywords: ["recolour", "recolor", "color", "own", "model"],
      // Both kinds of colouring go: by property, and the colours given to objects.
      disabledReason: () =>
        useColorByStore.getState().activeId || (activeViewport()?.objectColorCount() ?? 0) > 0 ? null : "Nothing is recoloured or coloured by property",
      run: () => {
        if ((activeViewport()?.objectColorCount() ?? 0) > 0) void import("@/utils/scene/objectColorActions").then((m) => m.resetObjectColours());
        if (useColorByStore.getState().activeId) void colorBy().then((m) => m.resetColorBy());
      },
    },
    {
      id: ID.setObjectColour,
      label: "Set colour of selection…",
      group: "Edit",
      keywords: ["recolour", "recolor", "color", "paint", "object", "all"],
      // With nothing selected the colour goes to every object; the dialog says which it is.
      disabledReason: noViewport,
      run: () => openCoreDialog({kind: "object-colour"}),
    },
    {
      // The Scene menu's item of the same name, for the viewport's selection: its exact solid
      // bodies partitioned on the server, the run opened in FEM > Partition.
      id: ID.openInFeaStudio,
      label: "Open in FEA Studio",
      group: "Edit",
      keywords: ["fem", "fea", "partition", "mesh", "selection", "solids", "studio"],
      disabledReason: () =>
        noViewport() ?? (activeViewport()?.selectionCount() ? null : "Select the objects to partition first"),
      run: () => void import("@/utils/feaSetup/openSelectionInFeaStudio").then((m) => m.openSelectionInFeaStudio()),
    },
    // The procedural builder (the Build mode's toolbar)
    {
      id: ID.builderNew,
      label: "New procedural model…",
      group: "Build",
      disabledReason: () => (capabilities.procedural.canEdit ? null : "This connection cannot edit procedural models"),
      run: () => void import("@/utils/cellbuilder/newModel").then((m) => m.createAndOpenProceduralModel()),
    },
    {
      id: ID.builderUndo,
      label: "Undo build step",
      group: "Build",
      disabledReason: () => builderReadOnly() ?? (useCellBuilderStore.getState().past.length ? null : "Nothing to undo"),
      run: () => useCellBuilderStore.getState().undo(),
    },
    {
      id: ID.builderRedo,
      label: "Redo build step",
      group: "Build",
      disabledReason: () => builderReadOnly() ?? (useCellBuilderStore.getState().future.length ? null : "Nothing to redo"),
      run: () => useCellBuilderStore.getState().redo(),
    },
    {
      id: ID.builderCompile,
      label: "Compile preview",
      group: "Build",
      disabledReason: builderServerCompile,
      run: () => void useCellBuilderStore.getState().compilePreviewSelected(),
    },
    {
      id: ID.builderRecompile,
      label: "Recompile preview (force)",
      group: "Build",
      disabledReason: builderServerCompile,
      run: () => void useCellBuilderStore.getState().compilePreviewSelected(true),
    },
    {
      id: ID.builderCompileBrowser,
      label: "Compile in browser (WASM)",
      group: "Build",
      disabledReason: () => builderReadOnly() ?? builderCompileBusy(),
      run: () => void useCellBuilderStore.getState().compileInBrowser(),
    },
    {
      id: ID.builderCommit,
      label: "Commit model",
      group: "Build",
      disabledReason: () => {
        const s = useCellBuilderStore.getState();
        return builderReadOnly() ?? (s.committing ? "A commit is running" : s.dirty ? null : "No unsaved changes");
      },
      run: () => void useCellBuilderStore.getState().commit(),
    },
    {
      id: ID.builderClose,
      label: "Close procedural model",
      group: "Build",
      disabledReason: () => (useCellBuilderStore.getState().active ? null : "No procedural model is open"),
      // A sequence's replayed model: closing it closes the sequence, and the user's own model is back.
      run: () =>
        isSequenceModel(useCellBuilderStore.getState().active)
          ? void import("@/state/animation/sequences").then((m) => m.closeSequence())
          : useCellBuilderStore.getState().close(),
    },
    // Placement: the tools that put a component in the model (a second press puts the tool away).
    {
      id: ID.builderAddCell,
      label: "Add cell",
      group: "Build",
      // The builder's own A key (keyboard.ts) does the same: shown with the command, listed once.
      shortcut: "core:builder-place-cell",
      checked: () => useCellBuilderStore.getState().mode === "add-cell",
      disabledReason: builderReadOnly,
      run: () => {
        const s = useCellBuilderStore.getState();
        s.setMode(s.mode === "add-cell" ? "idle" : "add-cell");
      },
    },
    {
      id: ID.builderAddLoft,
      label: "Add loft",
      group: "Build",
      disabledReason: builderReadOnly,
      run: () => useCellBuilderStore.getState().addLoftMember(),
    },
    {
      id: ID.builderAddOpening,
      label: "Add opening",
      group: "Build",
      checked: () => useCellBuilderStore.getState().mode === "add-opening",
      disabledReason: () => builderReadOnly() ?? (useCellBuilderStore.getState().openingTypes.length ? null : "No opening types"),
      run: () => {
        const s = useCellBuilderStore.getState();
        if (s.mode === "add-opening") return s.setMode("idle");
        const slug = placementType(s.selectedOpeningType, s.openingTypes);
        if (slug) {
          s.setSelectedOpeningType(slug);
          s.setMode("add-opening");
        }
      },
    },
    {
      id: ID.builderAddEquipment,
      label: "Add equipment",
      group: "Build",
      checked: () => useCellBuilderStore.getState().mode === "add-equipment",
      disabledReason: () => builderReadOnly() ?? (useCellBuilderStore.getState().equipmentTypes.length ? null : "No equipment types"),
      run: () => {
        const s = useCellBuilderStore.getState();
        if (s.mode === "add-equipment") return s.setMode("idle");
        const slug = placementType(s.selectedEquipmentType, s.equipmentTypes);
        if (slug) {
          s.setSelectedEquipmentType(slug);
          s.setMode("add-equipment");
        }
      },
    },
    // Gizmos on the selected component, as the G / R / S keys.
    builderGizmo(ID.builderTranslate, "Move gizmo", "translate"),
    builderGizmo(ID.builderRotate, "Rotate gizmo", "rotate"),
    builderGizmo(ID.builderResize, "Resize gizmo", "resize"),
    // What the builder shows.
    builderRep(ID.builderRepTopology, "Topology view", "topology"),
    builderRep(ID.builderRepSimulation, "Simulation view", "simulation"),
    builderRep(ID.builderRepDetail, "Detail view", "detail"),
    {
      id: ID.builderSuperimpose,
      label: "Result over topology",
      group: "Build",
      checked: () => useCellBuilderStore.getState().superimpose,
      disabledReason: () =>
        noBuilderModel() ?? (useCellBuilderStore.getState().repMode === "topology" ? "Needs the simulation or the detail view" : null),
      run: () => void useCellBuilderStore.getState().setSuperimpose(!useCellBuilderStore.getState().superimpose),
    },
    {
      id: ID.builderSideBySide,
      label: "Result beside topology",
      group: "Build",
      checked: () => useCellBuilderStore.getState().sideBySide,
      disabledReason: noBuilderModel,
      run: () => useCellBuilderStore.getState().setSideBySide(!useCellBuilderStore.getState().sideBySide),
    },
    // What the build leaves out (utils/cellbuilder/include): one of three views, a radio group.
    ...([
      [ID.builderIncludeDimmed, "dimmed", "Included, with excluded dimmed"],
      [ID.builderIncludeOnly, "included", "Included only"],
      [ID.builderIncludeAll, "all", "All, excluded drawn like the rest"],
    ] as const).map(
      ([id, view, label]): CommandSpec => ({
        id,
        label,
        group: "Build",
        keywords: ["include", "exclude", "excluded", "INCLUDE"],
        checked: () => useIncludeViewStore.getState().view === view,
        watch: (onChange) => useIncludeViewStore.subscribe(onChange),
        disabledReason: noBuilderModel,
        run: () => useIncludeViewStore.getState().setView(view),
      }),
    ),
    {
      id: ID.builderGridSettings,
      label: "Grid & snapping…",
      group: "Build",
      keywords: ["grid", "snap", "snapping", "step", "vertex", "select mode", "settings"],
      run: () => openSettingsTab("grid"),
    },
  ];
  for (const [id, preset] of Object.entries(THEME_PRESETS)) {
    specs.push({
      id: themeCommandId(id),
      label: preset.name,
      group: "Theme",
      checked: () => {
        const t = useThemeStore.getState();
        return t.preset === id && !t.customBg && !t.customText;
      },
      run: () => useThemeStore.getState().setPreset(id as ThemePresetId),
    });
  }
  for (const shell of listUiShells()) {
    specs.push({
      id: uiShellCommandId(shell.id),
      label: shell.label,
      group: "User interface",
      checked: () => activeUiShellId() === shell.id,
      // Persisted, then in place (core's own UI, composed shells) or by a reload (`setActiveUiShell`).
      // "palette": an explicit pick in the command palette, so the switch toast
      // (unless this is core -> core, a no-op above) says why.
      run: () => {
        if (activeUiShellId() !== shell.id) setActiveUiShell(shell.id, { reason: "palette" });
      },
    });
  }
  // Icons, for the tool rail and the marking menu.
  for (const s of specs) s.icon ??= CORE_COMMAND_ICONS[s.id];
  return specs;
}

/**
 * Run core command `id`'s action here, registered or not and without its
 * `when` / `disabledReason` (the caller decided): what a pop-out window's
 * mirrored panel asks the main window for (`./sceneActions`). False for an id
 * core has no command for.
 */
export function runCoreCommandAction(id: string): boolean {
  const spec = coreCommandSpecs().find((s) => s.id === id);
  if (!spec) return false;
  spec.run();
  return true;
}

let workspaceIds: string[] = [];

/** One "load" command per saved workspace, kept in step with the saved ones. */
function syncWorkspaceCommands(): void {
  const names = listWorkspaces();
  const ids = names.map(workspaceCommandId);
  for (const id of workspaceIds) if (!ids.includes(id)) unregisterCommand(id);
  names.forEach((name, i) => {
    if (workspaceIds.includes(ids[i])) return;
    registerCommand({id: ids[i], label: name, group: "Workspaces", run: () => void loadWorkspace(name)}, OWNER);
  });
  workspaceIds = ids;
}

let unsubscribe: (() => void) | null = null;

/** Register core's commands (idempotent; a later call re-registers them, e.g. after the shell list changed). */
export function registerCoreCommands(): void {
  for (const spec of coreCommandSpecs()) registerCommand(spec, OWNER);
  registerOptionCommands();
  syncWorkspaceCommands();
  unsubscribe ??= layoutStore.subscribe((s, prev) => {
    if (s.prefs.workspaces !== prev.prefs.workspaces) syncWorkspaceCommands();
  });
}

/** The active shell's saved workspaces, re-rendering when they change (for a menu of them). */
export function useWorkspaceNames(): string[] {
  const key = useStore(layoutStore, () => listWorkspaces().join("\u0000"));
  return useMemo(() => (key ? key.split("\u0000") : []), [key]);
}
