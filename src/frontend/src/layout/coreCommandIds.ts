// The ids of core's own commands (`./coreCommands`), apart from the commands
// themselves (which import the stores and the scene), so the dependency-free
// facade root can export them: a composed shell names them in its `MenuDef`s
// without loading them. Core registers the commands for every composed shell.
//
// Core's panels and modes have commands too, by pattern rather than by name:
// `panel:<panel id>` and `mode:<mode id>` (`./commands`).

export const CORE_COMMAND_IDS = {
  /** Pick a file to upload to storage (REST viewer only). */
  uploadFile: "core:upload-file",
  /** Pick GLB / glTF files from disk and open them in the scene, no upload (other formats go through storage on a converting server). */
  openFile: "core:open-file",
  /** The published models of the project (a Sources-tab collection) chosen in the Sources tab, from
   *  the first of its providers (in the admin's order) with geometry in it (REST viewer;
   *  `utils/scene/openProject`). */
  openProject: "core:open-project",
  /** The export dialog on the selection (STEP / IFC, written by the server; REST viewer). */
  exportSelection: "core:export-selection",
  /** The export dialog on a whole loaded model. */
  exportModel: "core:export-model",
  undo: "core:undo",
  redo: "core:redo",
  /** Select every shown element of the loaded models. */
  selectAll: "core:select-all",
  /** Select the shown elements that are not selected, deselect the rest. */
  invertSelection: "core:invert-selection",
  clearSelection: "core:clear-selection",
  copyNames: "core:copy-names",
  groupSelection: "core:group-selection",
  hideSelected: "core:hide-selected",
  hideOthers: "core:hide-others",
  showAll: "core:show-all",
  showSelected: "core:show-selected",
  /** Swap what is shown for what is hidden (GeniE's "Show complement", Alt+Q). */
  showComplement: "core:show-complement",
  fitAll: "core:fit-all",
  fitSelection: "core:fit-selection",
  resetCamera: "core:reset-camera",
  screenshot: "core:screenshot",
  /** Named camera views: the model framed from one side (`cameraViewCommandId`). */
  viewTop: "core:view.top",
  viewBottom: "core:view.bottom",
  viewFront: "core:view.front",
  viewBack: "core:view.back",
  viewLeft: "core:view.left",
  viewRight: "core:view.right",
  viewIsometric: "core:view.isometric",
  edges: "core:edges",
  /** Topology Output's View toolbar -- toggles Default/Transparent (plates and solids ~30%
   *  opaque, in their own colour; beams/stiffeners/girders stay opaque). */
  topologyTransparentView: "core:view.topology-transparent",
  /** The mass-and-COG overview's toolbar toggle -- the top-right overlay (total mass, COG, the
   *  per-category breakdown) and the COG marker, scoped to the 3D selection when there is one. */
  massOverlay: "core:view.mass-overlay",
  perspective: "core:view.perspective",
  orthographic: "core:view.orthographic",
  groundGrid: "core:view.ground-grid",
  /** FEM > Partition: show / hide one of its pane windows. */
  partitionPaneInput: "core:partition.pane-input",
  partitionPaneAdjusted: "core:partition.pane-adjusted",
  partitionPanePartition: "core:partition.pane-partition",
  partitionPaneMesh: "core:partition.pane-mesh",
  partitionPaneVerify: "core:partition.pane-verify",
  stats: "core:stats",
  sceneExtents: "core:scene-extents",
  sceneExtentsDetect: "core:scene-extents.detect",
  sceneExtentsEdit: "core:scene-extents.edit",
  gallery: "core:gallery",
  /** Copy a link to the stored file the scene shows (REST viewer). */
  copyLink: "core:copy-link",
  fullscreen: "core:fullscreen",
  shortcuts: "core:shortcuts",
  /** The About dialog: the viewer's and the server's versions, links to the documentation. */
  about: "core:about",
  /** Report an issue: kept in the server's admin issue-report log, linked from the issue tracker. */
  reportIssue: "core:report-issue",
  feedback: "core:feedback",
  newWindow: "core:new-window",
  resetLayout: "core:reset-layout",
  /** Lock the panel arrangement (UI freeze): checked while frozen; offered where the shell does not opt out (`UiShellChrome.uiFreeze`). */
  toggleUiFreeze: "core:toggle-ui-freeze",
  resetAllLayouts: "core:reset-all-layouts",
  saveWorkspace: "core:save-workspace",
  deleteWorkspace: "core:delete-workspace",
  /** Opens the palette; registered when the shell has one (`UiShellChrome.commandPalette`). */
  commandPalette: "core:command-palette",
  /** Reopens the dashboard's closed windows (`REOPEN_WINDOWS_COMMAND`); offered while there are any. */
  reopenWindows: "core:reopen-windows",
  /** Isolate the loaded FEA result's element sets whose name holds a text (asked for). */
  feaIsolateSets: "core:fea-isolate-sets",
  /** Isolate the element sets the selected FEA elements belong to. */
  feaIsolateSelectionSets: "core:fea-isolate-selection-sets",
  /** Show the whole FEA model again. */
  feaClearIsolation: "core:fea-clear-isolation",
  /** Draw what an FEA isolation hides as a wireframe ("context"), or hide it outright. */
  feaToggleContextWireframe: "core:fea-toggle-context-wireframe",
  /** Open the marking menu at the pointer over the 3D view (Shift+E); offered where the UI has one turned on. */
  markingMenu: "core:marking-menu",
  /** Turn the marking menu on or off in this UI (checked while on); offered where the UI has one. */
  toggleMarkingMenu: "core:toggle-marking-menu",
  /** The tool rail's customise dialog; offered in a shell with core's tool rail. */
  customiseRail: "core:customise-rail",
  /** Result playback (a streaming FEA result): play / pause, stop, a step back and forward. */
  playPause: "core:results-play-pause",
  stopResults: "core:results-stop",
  stepBack: "core:results-step-back",
  stepForward: "core:results-step-forward",
  /** Scene cameras and their animation (state/animation/cameraActions.ts, the Timeline panel). */
  cameraAdd: "core:camera-add",
  cameraLookThrough: "core:camera-look-through",
  cameraInsertKey: "core:camera-insert-key",
  cameraDeleteKey: "core:camera-delete-key",
  cameraRecord: "core:camera-record",
  timelineNextKey: "core:timeline-next-key",
  timelinePrevKey: "core:timeline-prev-key",
  cameraExportPath: "core:camera-export-path",
  cameraImportPath: "core:camera-import-path",
  /** Section planes: add one on an axis (it becomes the one the toolbar edits), switch it on or off, flip it, remove all. */
  sectionX: "core:section.x",
  sectionY: "core:section.y",
  sectionZ: "core:section.z",
  sectionToggle: "core:section-toggle",
  sectionFlip: "core:section-flip",
  /** Show or hide the working plane's outline and drag arrow (the cut stays). */
  sectionGizmo: "core:section-gizmo",
  /** Fill or leave hollow the cross-section cut through closed solids. */
  sectionCaps: "core:section-caps",
  sectionClear: "core:section-clear",
  /** The Scene panel's Measure tab (Shift+M), and the tab with one of its tools in hand; remove every measurement. */
  measure: "core:measure",
  measureDistance: "core:measure.distance",
  measureAngle: "core:measure.angle",
  measureEdgeAngle: "core:measure.edge-angle",
  measurePath: "core:measure.path",
  measurePoint: "core:measure.point",
  measureClear: "core:measure-clear",
  /** Selection boxes: one around the selection (it selects what it touches or holds), the active box's rule (partially or fully within), select again what it takes, remove all. */
  selectionBoxAdd: "core:selection-box.add",
  selectionBoxFullyWithin: "core:selection-box.fully-within",
  selectionBoxReselect: "core:selection-box.reselect",
  selectionBoxClear: "core:selection-box.clear",
  /** Representation of a loaded FEA result: the undeformed outline, the element edges, the result colours. */
  feaToggleUndeformed: "core:fea-toggle-undeformed",
  feaToggleElementEdges: "core:fea-toggle-element-edges",
  feaToggleResultColors: "core:fea-toggle-result-colors",
  /** Number labels over a loaded FEA result: node ids, element ids (all in view, or those of the selection). */
  labelsNodes: "core:labels-nodes",
  labelsElements: "core:labels-elements",
  /** Colour by property: the next source (an FEA property, the models, a registered one), and back to the ordinary colours. */
  colorByNext: "core:color-by-next",
  colorByModel: "core:color-by-model",
  colorByReset: "core:color-by-reset",
  /** A colour for the selected objects (or every object, with none selected), asked for in a dialog. "Reset colours" (`colorByReset`) takes every such colour back. */
  setObjectColour: "core:set-object-colour",
  /** "Open in FEA Studio": the selection's exact solid bodies partitioned on the server, the run opened in FEM > Partition. */
  openInFeaStudio: "core:open-in-fea-studio",
  /** The procedural builder: its own undo and redo, compile (server, forced, in the browser), commit, close the model. */
  builderUndo: "core:builder-undo",
  builderRedo: "core:builder-redo",
  builderCompile: "core:builder-compile",
  builderRecompile: "core:builder-recompile",
  builderCompileBrowser: "core:builder-compile-browser",
  builderCommit: "core:builder-commit",
  builderClose: "core:builder-close",
  /** Start a procedural model: asks for a name, creates it in the active scope's storage and opens it (a server with procedural storage). */
  builderNew: "core:builder-new",
  /** Walk the scene tree from the selection: its parent level, its first child, the previous / next sibling (Shift+arrows). */
  selectParent: "core:select-parent",
  selectChild: "core:select-child",
  selectPrevSibling: "core:select-prev-sibling",
  selectNextSibling: "core:select-next-sibling",
  /** The loaded result's view: the colour legend, the FE-model (FEM concepts) tab, the result data dock, beams as sections, warping by the displacement. */
  colorLegend: "core:color-legend",
  femConcepts: "core:fem-concepts",
  dataDock: "core:data-dock",
  beamSections: "core:beam-sections",
  warp: "core:warp",
  /** Label every element in view with its value of the shown property or result (or of the property `useLabelsStore.valueField` names). */
  labelsValues: "core:labels-values",
  /** Label each selected object with its name, and the type-icon overlay of a procedural model (equipment, media, missing inputs). */
  labelsNames: "core:labels-names",
  typeIcons: "core:type-icons",
  /** The procedural builder's placement tools: add a cell, a loft member, an opening or a piece of equipment (the last two take the type picked last). */
  builderAddCell: "core:builder-add-cell",
  builderAddLoft: "core:builder-add-loft",
  builderAddOpening: "core:builder-add-opening",
  builderAddEquipment: "core:builder-add-equipment",
  /** The builder's gizmos (G, R, S): translate, rotate (equipment), resize (cell). Pressing the active one puts it away. */
  builderTranslate: "core:builder-translate",
  builderRotate: "core:builder-rotate",
  builderResize: "core:builder-resize",
  /** What the builder shows: the editable topology, the compiled simulation model, the detail model; the result over the topology; beside it. */
  builderRepTopology: "core:builder-rep-topology",
  builderRepSimulation: "core:builder-rep-simulation",
  builderRepDetail: "core:builder-rep-detail",
  builderSuperimpose: "core:builder-superimpose",
  builderSideBySide: "core:builder-side-by-side",
  /** How the builder draws what the build leaves out (INCLUDE false, or its structure's): faint with
   * dashed edges (the default), hidden, or like the rest. One of three, remembered in the browser. */
  builderIncludeDimmed: "core:builder-include.dimmed",
  builderIncludeOnly: "core:builder-include.included",
  builderIncludeAll: "core:builder-include.all",
  /** Open Settings on the builder's "Grid & snapping" page (grid step, snap distance, select mode,
   * vertex snap, move equipment with its space, drag faces to resize). */
  builderGridSettings: "core:builder-grid-settings",
} as const;

export type CoreCommandId = (typeof CORE_COMMAND_IDS)[keyof typeof CORE_COMMAND_IDS];

/** The named camera views, in menu order. */
export const CAMERA_VIEWS = ["top", "bottom", "front", "back", "left", "right", "isometric"] as const;
export type CameraView = (typeof CAMERA_VIEWS)[number];

/** The command that frames the model from view `view` (`core:view.top`, ...). */
export const cameraViewCommandId = (view: CameraView): string => `core:view.${view}`;

/** The command that picks panel theme preset `id` (`slate`, `dark`, `mist`, `pale`). */
export const themeCommandId = (id: string): string => `core:theme.${id}`;

/** The command that switches to UI shell `id` (persisted, then a reload). */
export const uiShellCommandId = (id: string): string => `core:ui.${id}`;

/** The command that loads saved workspace `name`. */
export const workspaceCommandId = (name: string): string => `core:workspace.${name}`;
