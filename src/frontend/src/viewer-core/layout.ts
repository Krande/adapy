// `@/viewer-core/layout` — core's panels as content a shell can frame itself, the
// shared panel chrome, and the layout host.
//
// Each core panel is published here WITHOUT its classic frame: the content the
// classic UI draws inside its menu-column card, bottom sheet or window. A shell
// mounts these in its own docks and frames, and gets every fix and feature of the
// panel with them, instead of carrying a copy. The same contents are reachable
// by id through the panel registry (`PanelSpec.content`, from `@/viewer-core`).
//
// Separate from `/app` by WEIGHT: importing this entry imports the panels.
// Everything here assumes an enclosing `<AdaViewerProvider>`.
//
// See `@/viewer-core` for the contract rules (leaf re-exports only, no
// `@/plugins` barrel, additions are contract decisions).

// ---------------------------------------------------------------------------
// Panel contents. Each ignores the host's `PanelProps`, so it can be registered
// as a panel body as it is.
// ---------------------------------------------------------------------------
export { default as SceneBody } from "@/components/info_box_scene/SceneBody";
export type { SceneArrangement, SceneBodyProps } from "@/components/info_box_scene/SceneBody";
export type { SceneTab } from "@/components/info_box_scene/sceneTabs";
export { CORE_PROPERTY_PROVIDERS, ObjectInfoBody } from "@/components/info_box_selected_object/ObjectInfoBoxComponent";
export type { ObjectInfoBodyProps } from "@/components/info_box_selected_object/ObjectInfoBoxComponent";
// One layout for a topology item in the Properties panel (1.31.0): its parents line, badge and name,
// geometry and groups; `Field` is a group's compact label / value row, its help text or the engine's
// field help for a doc list and column. For a plugin's own form of its builder ref (`BuilderRefEdit.form`).
export { Field, FieldCheck, PropertyGroup, PropertyItemLayout } from "@/components/info_box_selected_object/cellBuilderSelection/PropertyItemLayout";
export type {
  FieldHelpSource,
  FieldProps,
  PropertyItemGeometry,
  PropertyItemGroup,
  PropertyItemLayoutProps,
  PropertyItemParents,
} from "@/components/info_box_selected_object/cellBuilderSelection/PropertyItemLayout";
export { STORAGE_MODIFIED_MIN_PX, StorageBody } from "@/components/storage/StorageBrowser";
export type { StorageBodyProps } from "@/components/storage/StorageBrowser";
export { OptionsBody } from "@/components/OptionsComponent";
export type { OptionsBodyProps, OptionsSectionId } from "@/components/OptionsComponent";
// The settings sections (one per Settings page: id, title, whether it applies here, its controls), and the
// seam a shell's own Settings window registers on, so core's "open this setting" commands open it.
export { SETTINGS_SECTIONS, availableSettingsSections } from "@/components/settings/settingsSections";
export type { SettingsSection, SettingsSectionId } from "@/components/settings/settingsSections";
export { setSettingsHost } from "@/components/settings/settingsTab";
// The Model panel's view (flat or tree, folded rows) and its three actions -- the state, not the store.
export { useModelPanelView } from "@/state/modelPanelViewStore";
export type { ModelPanelView } from "@/state/modelPanelViewStore";
export type { SettingsHost } from "@/components/settings/settingsTab";
// The calculation options (cores, memory, mode: `useComputeStore`), also the Options panel's "compute" section.
export { default as ComputeOptionsBody } from "@/components/options/ComputeOptions";
// The procedural model's cells, lofts, openings and equipment as a list (the `core:component-list` panel's content).
export { ComponentList, ComponentListBody } from "@/components/viewer/cellbuilder/panel/ComponentList";
// The builder's compile log (the Tools tab's "Compile log"), for a shell's own place for it -- a
// drawer it opens when a compile fails (`onCompileFailed`, on /app); and the "Compile settings"
// block of the Build tab.
export { CompileLogView } from "@/components/viewer/cellbuilder/panel/CompileLogSection";
export { CompileSettingsSection } from "@/components/viewer/cellbuilder/panel/CompileSettingsSection";
// The builder's grid & snapping settings: the Settings window's "Grid & snapping" page (`grid`),
// which `CORE_COMMAND_IDS.builderGridSettings` opens.
export { GridSnappingOptions } from "@/components/viewer/cellbuilder/panel/GridSnappingOptions";
export type { SceneTreeRowOptions } from "@/components/tree_view/CustomNode";
export {
  AnimationControls,
  SimulationBody,
  SimulationContent,
  useSimulationTabs,
} from "@/components/simulation/SimulationControls";
export type {
  ResultControlsOptions,
  SimulationBodyProps,
  SimulationTabs,
} from "@/components/simulation/SimulationControls";
export { default as FeaTableBody } from "@/components/simulation/SimulationDataInfoPanel";
export {
  CellBuilderBody,
  CellBuilderContent,
  useCellBuilderPanelState,
} from "@/components/viewer/CellBuilderPanel";
export type { CellBuilderBodyProps, CellBuilderPanelState, CellBuilderTab } from "@/components/viewer/CellBuilderPanel";
export { ComponentControlsBody } from "@/components/component_view/ComponentControls";
export { default as TreeBody } from "@/components/asset_browser/AssetBrowser";
export type { TreeBodyProps } from "@/components/asset_browser/AssetBrowser";
export { default as SceneTreeBody } from "@/components/tree_view/TreeViewComponent";
export type { SceneTreeProps, SceneTreeRootFilter, SceneTreeRootFilterLabels } from "@/components/tree_view/TreeViewComponent";
export type { TreeNodeData } from "@/components/tree_view/CustomNode";
export { default as AttributeSearchBody } from "@/components/asset_browser/AttributeSearchPanel";
export { default as ConvertBody } from "@/components/convert/ConvertPage";
export type { ConvertBodyProps } from "@/components/convert/ConvertPage";
export { default as ConversionProgress } from "@/components/conversion/ConversionProgress";
export type { ConversionProgressProps, ToastAnchor } from "@/components/conversion/ConversionProgress";
export type { IsClaimed } from "@/components/conversion/claimedLoads";
export { ServerInfoBody } from "@/components/server_info/ServerInfoBox";
export { WebsocketStatusBody } from "@/components/WebsocketStatusMenu";

// ---------------------------------------------------------------------------
// Core's glyphs: the icon set core draws its panels, toolbars and tree with (plain components, no
// props needed), so a shell uses the same marks instead of copying them. Not the command icons
// (`CORE_COMMAND_ICONS`, below), which are keyed by command id.
// ---------------------------------------------------------------------------
export { default as ToggleControlsIcon } from "@/components/icons/AnimationControlToggle";
export { default as AttributeSearchIcon } from "@/components/icons/AttributeSearchIcon";
export { default as CellBuilderIcon } from "@/components/icons/CellBuilderIcon";
export { default as ChevronRightIcon } from "@/components/icons/ChevronRightIcon";
export { default as ComponentIcon } from "@/components/icons/ComponentIcon";
export { default as CopyIcon } from "@/components/icons/CopyIcon";
export { default as DeformScaleIcon } from "@/components/icons/DeformScaleIcon";
export { default as DocumentIcon } from "@/components/icons/DocumentIcon";
export { default as EquipmentCatalogIcon } from "@/components/icons/EquipmentCatalogIcon";
export { default as ExpandIcon } from "@/components/icons/ExpandIcon";
export { default as ExportAnimationIcon } from "@/components/icons/ExportAnimationIcon";
export { default as FEMDataPanelIcon } from "@/components/icons/FEMDataPanelIcon";
export { default as FileTypeIcon } from "@/components/icons/FileTypeIcon";
export { default as FolderClosedIcon } from "@/components/icons/FolderClosedIcon";
export { default as FolderOpenIcon } from "@/components/icons/FolderOpenIcon";
export { default as GearIcon } from "@/components/icons/GearIcon";
export { default as GraphIcon } from "@/components/icons/GraphIcon";
export { default as GroupIcon } from "@/components/icons/GroupIcon";
export { default as InfoIcon } from "@/components/icons/InfoIcon";
export { default as PlayPauseIcon } from "@/components/icons/PlayPauseIcon";
export { default as PlusIcon } from "@/components/icons/PlusIcon";
export { default as PopOutIcon } from "@/components/icons/PopOutIcon";
export { default as ProceduralModelIcon } from "@/components/icons/ProceduralModelIcon";
export { default as ProcedureIcon } from "@/components/icons/ProcedureIcon";
export { default as ReloadIcon } from "@/components/icons/ReloadIcon";
export { default as SceneIcon } from "@/components/icons/SceneIcon";
export { default as ServerIcon } from "@/components/icons/ServerIcon";
export { default as StorageIcon } from "@/components/icons/StorageIcon";
export { default as StopIcon } from "@/components/icons/StopIcon";
export { default as SystemCatalogIcon } from "@/components/icons/SystemCatalogIcon";
export { default as TreeViewIcon } from "@/components/icons/TreeViewIcon";
export { default as UploadIcon } from "@/components/icons/UploadIcon";
export { default as ViewIcon } from "@/components/icons/ViewIcon";
export { default as ViewOffIcon } from "@/components/icons/ViewOffIcon";

// ---------------------------------------------------------------------------
// Panel chrome, shared by core's panels and available to a shell's.
// ---------------------------------------------------------------------------
export {
  PANEL_CHROME,
  PANEL_SURFACE,
  GROUP_DIVIDER,
  GROUP_HEADER,
  PANEL_BODY_ATTR,
  PANEL_ID_ATTR,
  bodyPaletteCss,
  groupTabClass,
  panelBodyAttrs,
  panelBodyAttrsFor,
  WINDOW_CARD,
  WINDOW_HEADER,
  WINDOW_HEADER_BUTTON,
  panelClass,
  windowHeaderClass,
} from "@/components/ui/panelChrome";
export type { PanelCardVariant } from "@/components/ui/panelChrome";
// The popup menu core's menus use (anchored to a button's rect or a point, dismissed by a click outside) and the modal card
// of its dialogs (title, body, a row of buttons; Escape closes).
export { PositionedMenu } from "@/components/common/PositionedMenu";
export type { KebabMenuItem, MenuAnchor } from "@/components/common/PositionedMenu";
export { ModalButton, ModalFrame } from "@/components/ui/ModalFrame";
export type { ModalFrameProps } from "@/components/ui/ModalFrame";
// Core bodies drawn outside a panel (a dialog, a flyout) take the shell's body palette under this.
export { PanelBodyPalette } from "@/components/ui/PanelBodyPalette";
export type { PanelBodyPaletteProps } from "@/components/ui/PanelBodyPalette";
export {
  AddGlyph,
  PinGlyph,
  CloseGlyph,
  DockGlyph,
  ExternalGlyph,
  FloatGlyph,
  MinimiseGlyph,
  MoreGlyph,
  MoveGlyph,
  PanelCard,
  PanelFrame,
  PanelHeaderActions,
  PanelHeaderActionsProvider,
  usePanelHeaderActions,
  WindowDockActions,
  WindowDockProvider,
  WindowFrame,
  WindowHeaderActions,
  WindowHeaderButton,
  WindowHeaderMenuButton,
  useWindowDock,
  windowDockAttrs,
} from "@/components/ui/PanelFrame";
export type { PanelCardProps, WindowDock, WindowFrameProps, WindowHeaderButtonProps } from "@/components/ui/PanelFrame";
export { FloatingWindow, usePointerDrag } from "@/components/ui/FloatingWindow";
export type { FloatingWindowProps, RememberedRect } from "@/components/ui/FloatingWindow";
export { SheetHandle } from "@/components/ui/SheetHandle";
export { CollapsibleSection } from "@/components/ui/CollapsibleSection";
export type { CollapsibleSectionProps } from "@/components/ui/CollapsibleSection";
export { useBottomSheet } from "@/utils/useBottomSheet";
export type { BottomSheet, SheetGrab } from "@/utils/useBottomSheet";
export { useIsMobile, useIsNarrow, useIsWide, useMediaQuery } from "@/utils/useIsMobile";
export { BREAKPOINTS, COMPACT_QUERY, NARROW_QUERY, WIDE_QUERY } from "@/layout/breakpoints";
export { clampRect, defaultRect } from "@/assets/floatingWindow";
export type { Extent, WindowRect } from "@/assets/floatingWindow";
export { OverlayPortal, TransformedHost, useInTransformedHost } from "@/components/ui/OverlayPortal";

// ---------------------------------------------------------------------------
// The layout host, its store and its pure reducers.
// ---------------------------------------------------------------------------
export { LayoutHost, PanelMount, lazyPanelBody, useLayout, usePanelStates, zonePanels } from "@/layout/LayoutHost";
export { PanelToggles } from "@/layout/PanelToggles";
export {
  customisablePanels,
  customisablePanelsRequired,
  setCustomisablePanels,
  useCustomisablePanels,
  useCustomisablePanelsRequired,
} from "@/layout/customisable";
export {
  COMMAND_PALETTE_COMMAND,
  COMMAND_PALETTE_SHORTCUT,
  CommandPaletteHost,
  CorePaletteHost,
  MenuBar,
  closeCommandPalette,
  offeredMenuItems,
  openCommandPalette,
  paletteConfig,
} from "@/layout/CommandPalette";
export type { MenuBarProps, MenuDef, MenuItemDef } from "@/layout/CommandPalette";
// The marking menu over the 3D view (a composed layout mounts its host) and core's tool rail (`chrome.rail: {tools}`).
export {
  MARKING_MENU_SHORTCUT,
  MarkingMenuHost,
  MarkingMenuView,
  clampMarkingCentre,
  isViewTarget,
  markingSlots,
  moreSlots,
} from "@/layout/MarkingMenu";
export type { MarkingMenuViewProps, MarkingSlot } from "@/layout/MarkingMenu";
export { markingMenuMounted, openMarkingMenu, servedMarkingMenu, setMarkingMenuOn, useServedMarkingMenu } from "@/layout/markingMenuState";
export type { ServedMarkingMenu } from "@/layout/markingMenuState";
export { ToolRail, ToolRailCustomiseDialog, ToolRailCustomiseHost } from "@/layout/ToolRail";
export type { ToolRailProps } from "@/layout/ToolRail";
export {
  activeRail,
  closeRailCustomise,
  openRailCustomise,
  railList,
  resetRail,
  saveRail,
  savedRail,
  useRailCustomiseOpen,
  useRailList,
} from "@/layout/toolRailState";
// Core's commands' icons, and the initials drawn for a command without one.
export { CORE_COMMAND_ICONS, CommandGlyph, commandInitials } from "@/layout/commandIcons";
export {
  deleteWorkspace,
  listWorkspaces,
  loadWorkspace,
  resetArrangement,
  saveWorkspace,
} from "@/layout/presets/classicPlace";
export { COMPACT_GROUP_PX } from "@/layout/presets/groupCompact";
// The Desktop UI's menu model (command ids only), for a shell that starts from it.
export { desktopMenus, menuCommandIds } from "@/layout/desktop/desktopMenus";
export type { DesktopMenuInputs } from "@/layout/desktop/desktopMenus";
export { openShortcutsDialog } from "@/components/options/ShortcutsModal";
// The user's keyboard shortcuts: the editor's model (`keyRows`), assigning with conflicts and refusals, resetting.
export { assignKeys, chordFromEvent, chordHolder, keyRows, normaliseChord, refuseChord, resetAllKeyBindings, setKeyBinding, shortcutIdOf } from "@/layout/keyBindings";
export type { KeyRow } from "@/layout/keyBindings";
// Every Options setting as a command (`core:option.<id>`), from one list.
export { EXISTING_COVERAGE, optionCommandId, optionDescriptors, openOption } from "@/layout/optionCommands";
export type { OptionDescriptor } from "@/layout/optionCommands";
// UI freeze: lock the served UI's panel arrangement (`core:toggle-ui-freeze`, `UiShellChrome.uiFreeze`).
export { setUiFrozen, uiFreezeOffered, uiFrozen, uiFreezeOn, useUiFreezeOffered, useUiFrozen } from "@/layout/uiFreeze";
export type { UiFreezeOption } from "@/layout/uiFreeze";
// Core's About and Export dialogs (what `core:about` / `core:export-*` open); a composed layout mounts their host.
export { closeCoreDialog, openCoreDialog } from "@/layout/coreDialogs";
export type { CoreDialogRequest, ExportScope } from "@/layout/coreDialogs";
// Multi-window dashboards: this page's window bus, the windows open, moving panels between them.
export {
  REOPEN_WINDOWS_COMMAND,
  SESSION_KEEP,
  SESSION_MAX_AGE_MS,
  closedWindows,
  dashboardKey,
  dashboardProbed,
  dashboardSession,
  ensureDashboardSession,
  focusWindow,
  lastDashboardKey,
  lastDashboardSession,
  pruneSessions,
  sessionsKey,
  setDashboardSession,
  touchSession,
  installMainWindow,
  moveToWindowItem,
  onFocusPanel,
  openNewWindow,
  openPopoutWindow,
  reopenWindows,
  storeWindowLabel,
  storedWindowLabel,
  thisWindowId,
  useMainWindowLive,
  useOpenWindows,
  useThisWindow,
  windowBus,
  windowLabelKey,
  windowLayoutKey,
} from "@/layout/windows";
export type { MainWindowDeps, PanelHandover } from "@/layout/windows";
export { dockAtWindowEdge, dockInWindow, removeFromWindow, windowContext, windowPanels } from "@/layout/windowLayout";
export {
  FEA_SESSION_TOPIC,
  SELECTION_TOPIC,
  SELECT_NODE_COMMAND,
  registerCoreMirror,
  selectionSnapshot,
} from "@/layout/windowMirrorCore";
export type { SelectionSnapshot as MirroredSelection } from "@/layout/windowMirrorCore";
// What a scene panel does, run here in the main window and sent there from a pop-out.
export {
  MIRRORED_CORE_COMMANDS,
  SCENE_ACTION_COMMANDS,
  isMirroredWindow,
  remoteSceneActions,
  sceneActions,
  useSceneActions,
} from "@/layout/sceneActions";
export type { BoxPatch, GroupKey, RowSelectMode, SceneActions } from "@/layout/sceneActions";
// The Scene panel in a pop-out window.
export { SCENE_INFO_GROUP_CAP, SCENE_INFO_TOPIC } from "@/layout/sceneInfoMirror";
export type { MirroredGroup, SceneInfoSnapshot } from "@/layout/sceneInfoMirror";
// The scene tree's mirror topic (`core:scene-tree`): the main window's source, a pop-out's sink.
export { SCENE_TREE_TOPIC, coreSceneTreeSink, coreSceneTreeSource } from "@/layout/sceneTreeMirrorCore";
export { useSceneMirrorStore } from "@/state/sceneMirrorStore";
export type { SceneMirrorState } from "@/state/sceneMirrorStore";
export { CLASSIC_GRID_OPS, GridOpsProvider, GridView } from "@/layout/presets/classicGrid";
export type { GridOps, GridViewProps } from "@/layout/presets/classicGrid";
export { default as PopoutPage, POPOUT_ZONE } from "@/layout/PopoutPage";
export { ShellModeSwitcher, ShellModeToolbar, ShellModeToolbarEnd, useShellMode } from "@/layout/ShellModeSwitcher";
export type { ShellModeSwitcherProps } from "@/layout/ShellModeSwitcher";
// Core's mode toolbars: a mode names them (`UiShellMode.toolbars`) or a shell mounts them itself.
export {
  CommandButton,
  CORE_MODE_TOOLBARS,
  CoreModeToolbars,
  ColorByToolbar,
  BuilderGizmoTools,
  BuilderPlacementTools,
  BuilderToolbar,
  BuilderViewTools,
  MassToolbar,
  PlaybackToolbar,
  RepresentationToolbar,
  SectionToolbar,
  ViewToolbar,
} from "@/layout/ModeToolbars";
export type { CommandButtonProps } from "@/layout/ModeToolbars";
export { COMMAND_BUTTON, COMMAND_BUTTON_ON } from "@/layout/CommandButton";
// A split button: an action and a picker on a caret, over a command.
export { SplitButton, splitButtonState } from "@/layout/SplitButton";
export type { SplitButtonItem, SplitButtonProps, SplitButtonState } from "@/layout/SplitButton";
// The status bar and the page header the Desktop UI draws, for a shell that composes them (`UiShellChrome.statusItems`, `pageHeader`).
export { CORE_STATUS_ITEMS, StatusBar, StatusItem, compileLabel, connectionLabel, resolveStatusItems } from "@/layout/StatusBar";
export type { StatusBarProps } from "@/layout/StatusBar";
export { PageHeader } from "@/layout/PageHeader";
export type { PageHeaderProps } from "@/layout/PageHeader";
// The result view's actions outside the Simulation panel (what `core:color-legend`, `core:fem-concepts` and `core:data-dock` run).
export { openFemConcepts, toggleColorLegend, toggleDataTable } from "@/layout/resultViewActions";
export { NumberLabels, LABEL_CAP, LABEL_SCAN_CAP } from "@/layout/NumberLabels";
export { ColorByLegend } from "@/layout/ColorByLegend";
export type { PanelTogglesProps } from "@/layout/PanelToggles";
export type { LayoutContextValue, LayoutHostProps } from "@/layout/LayoutHost";
export { DefaultWindowChrome, FloatLayer } from "@/layout/FloatLayer";
export type { FloatLayerProps, WindowChrome } from "@/layout/FloatLayer";
export { createLayoutController } from "@/layout/controller";
export {
  createLayoutStore,
  layoutStore,
  memoryLayoutPersistence,
  migrateLayoutPrefs,
} from "@/layout/layoutStore";
export type { LayoutStoreState } from "@/layout/layoutStore";
export { LAYOUT_PREFS_STORAGE_KEY, localLayoutPersistence } from "@/layout/localPersistence";
export type { PrefsStorage } from "@/layout/localPersistence";
export {
  LAYOUT_PREFERENCE_KEY,
  LAYOUT_SAVE_DEBOUNCE_MS,
  serverLayoutPersistence,
} from "@/layout/serverPersistence";
export type {
  PreferenceStore,
  ServerLayoutPersistence,
  ServerLayoutPersistenceOptions,
} from "@/layout/serverPersistence";
export {
  LAYOUT_DOC_VERSION,
  adoptNewPanels,
  closePanel,
  dockInGridDoc,
  dockPanel,
  emptyLayoutDoc,
  floatPanel,
  floatPanelAt,
  gridOf,
  isInGrid,
  isOpenIn,
  migrateLayoutDoc,
  minimisePanel,
  movePanel,
  openPanel,
  raiseFloat,
  restorePanel,
  setFloatRect,
  setZoneCollapsed,
  setZoneSize,
  updateGrid,
  whereOpen,
} from "@/layout/reducers";
export type { OpenTarget } from "@/layout/reducers";
export {
  PANEL_ACTIONS_ATTR,
  PANEL_TOGGLE_ATTR,
  ZONE_ATTR,
  ZONE_ORDER,
  ZONE_PANEL_ATTR,
  cycleZone,
  orderZones,
  zoneKeyIntent,
} from "@/layout/zoneKeys";
export type { ZoneKeyContext, ZoneKeyEvent, ZoneKeyIntent, ZoneKind } from "@/layout/zoneKeys";
export { ZoneKeys, focusZone, requestFloatFocus, restoreFocus, useFloatFocus } from "@/layout/zoneFocus";
export {
  DROP_ATTR,
  DROP_AXIS_ATTR,
  DROP_EDGES_ATTR,
  DROP_INDEX_ATTR,
  cancelDockDrag,
  dockDragStore,
  dropTargetAt,
  dropZoneAt,
  edgeAt,
  endDockDrag,
  endDockDragAt,
  moveDockDrag,
} from "@/layout/dockDrag";
export type { DockDragState, DropCandidate, DropEdge, DropTarget } from "@/layout/dockDrag";
export type { ZoneKeysProps } from "@/layout/zoneFocus";
export { panelStates, panelStatesKey, subscribePanels } from "@/layout/panelStates";
export type { PanelState } from "@/layout/panelStates";
// DEPRECATED (released in 1.12.0): the layout engine is the only path, so
// `layoutEngineEnabled()` is always true and the parameter / key are ignored.
export { LAYOUT_ENGINE_PARAM, LAYOUT_ENGINE_STORAGE_KEY, layoutEngineEnabled } from "@/layout/flag";
export {
  COLLAPSED_PX,
  clampFixed,
  setFixedPx,
  setGroupArrangement,
  setGroupCollapsed,
} from "@/layout/splitTree";
export {
  DEFAULT_GRID,
  ROOT_NODE,
  VIEWPORT_NODE,
  dockInGrid,
  equaliseSplit,
  findNode,
  gridGroups,
  gridPanels,
  groupOf,
  normaliseGrid,
  removeFromGrid,
  resizePair,
  setActiveTab,
  setSplitSizes,
  shownGrid,
  splitShare,
} from "@/layout/splitTree";
export type {
  DockEdge,
  GridNode,
  GridTarget,
  GroupNode,
  Rect,
  ShownNode,
  ShownSplit,
  SplitDir,
  SplitNode,
  ViewportNode,
} from "@/layout/splitTree";
