// `@/viewer-core/scene` — the 3D half of the shell contract.
//
// Split from `@/viewer-core` by WEIGHT, not by taste: this entry point pulls the
// canvas, the loaders and the FEA streaming path (hundreds of KB), so a shell
// profile that never shows a model — a /convert or /admin page — must not import
// it, exactly as core's own `app.tsx` keeps those routes off `CanvasWrapper`.
//
// Everything here assumes an enclosing `<AdaViewerProvider>` from `@/viewer-core`.
//
// See `@/viewer-core` for the contract rules (leaf re-exports only, no
// `@/plugins` barrel, additions are contract decisions).

// ---------------------------------------------------------------------------
// The canvas. `CanvasWrapper` is the whole scene: renderer, camera, controls,
// lights, gizmo, pointer handling and the feature controllers. A shell mounts it
// and sizes its container — the canvas resizes itself via its ResizeObserver, so
// it must never be re-parented or covered by a shell's layout.
// ---------------------------------------------------------------------------
export { default as CanvasWrapper } from "@/components/viewer/CanvasWrapper";
export type { CanvasWrapperProps } from "@/components/viewer/CanvasWrapper";

// ---------------------------------------------------------------------------
// Deep links. Handles `?file=`, `?gltf=`, procedural/sim params and routes FEA
// results to the streaming path. A shell that skips this silently breaks every
// shared viewer link.
// ---------------------------------------------------------------------------
export { useUrlParamLoad } from "@/hooks/useUrlParamLoad";

// ---------------------------------------------------------------------------
// Loading + unloading model sources.
// ---------------------------------------------------------------------------
export {
  load_glb_by_url_rest,
  load_glb_from_bytes,
  view_file_object_from_server,
} from "@/utils/scene/handlers/view_file_object_from_server";
export { derivedKeyForGlb, overlay_file_in_scene } from "@/utils/scene/handlers/overlay_file_in_scene";
export { unload_any_source } from "@/utils/scene/handlers/unload_any_source";
export { clear_loaded_model } from "@/utils/scene/handlers/clear_loaded_model";
export { applySideBySideOffset } from "@/utils/scene/handlers/side_by_side";
// A source's glTF `asset.extras` (1.43.0; feature-detect with `typeof getAssetExtras ===
// "function"` on an older core): whatever
// a procedural engine embedded in the compiled GLB that core itself does not interpret, e.g.
// an engine's generated grid under `generated_grid` (per structure: faces/primary/
// secondary/stiffeners x/y/z coordinate lists plus the primary grid's labels). Coordinates
// are the structure's own frame (before it is placed at its origin) -- a plugin reading them
// must offset by the structure's placement itself if it needs world coordinates.
export { getAssetExtras } from "@/state/modelState";
// The compiled procedural result Topology Output shows right now (1.48.0): a worker compile's
// own storage key, the key a Storage row / an Excel-run startup model handed straight to
// `viewResult`, or `local: true` for a browser build (never uploaded, so no key) -- the one seam
// Mesh, Sesam FEM and the generated grid need instead of each reaching into `compileJob`, which
// only ever reflects the last IN-VIEWER compile and so misses the other two cases. Feature-detect
// with `typeof currentCompiledResult === "function"` on an older core.
export { currentCompiledResult, subscribeCompiledResult } from "@/state/cellbuilder/compiledResult";
export type { CurrentCompiledResult } from "@/state/cellbuilder/compiledResult";

// ---------------------------------------------------------------------------
// FEA streaming. The active mesh + its per-element selection: what a shell needs
// to drive results UI off the same objects core paints and deforms.
// ---------------------------------------------------------------------------
export {
  getActiveFeaMesh,
  getActiveFeaSelectedRangeIds,
  setActiveFeaSelectedRangeIds,
  setFeaUndeformedGhost,
  setFeaElementEdgesVisible,
  setFeaResultColorsVisible,
  hasFeaElementEdges,
} from "@/utils/scene/handlers/load_fea_streaming";
export {
  selectFeaResultComponent,
  selectFeaResultLayer,
} from "@/utils/scene/fea/resultSelection";
// Mode-owned scene colouring: a shell reports mode transitions, core suspends
// and restores the active FEA field on a mode's declared behalf (issue #308).
export {
  notifyActiveModeSceneColor,
  sceneColorOwner,
} from "@/utils/scene/fea/modeSceneColor";
export type { SceneColorMode } from "@/utils/scene/fea/modeSceneColor";
export { buildFeaResultHierarchy } from "@/utils/scene/fea/resultHierarchy";
export { availableResultLayers } from "@/utils/scene/fea/resultLayers";
// Reading a picked element back out as numbers, using the same layer filter and
// IP reduction the colouring used.
// With `{nodal: true}` (1.31.0) also the nodal attributes at the element's nodes; `feaValuesForNode`
// reads one node's.
export { feaValuesForElement, feaValuesForNode, elementLabelNumber } from "@/utils/scene/fea/elementValues";
export type {
    ElementValuesResult,
    ElementFieldValues,
    ElementComponentValue,
    ElementValueScope,
    FeaFieldValues,
    FeaValuesOptions,
    NodalFieldValues,
    NodeValuesResult,
} from "@/utils/scene/fea/elementValues";
export { loadElementValueTable, valueLabelText } from "@/utils/scene/fea/elementValueTable";
export type { ElementValueTable } from "@/utils/scene/fea/elementValueTable";
export { selectedResultRange, selectedResultUnit } from "@/utils/scene/fea/resultUnits";
// Isolating part of a streamed result by named set or by element id: the pure
// arithmetic over the manifest's groups, and the one function that turns a
// keep-set into scene visibility (faces, beam lines and edge overlays alike).
export {
  complementRanges,
  drawRangeIdFor,
  isElementSet,
  unionMembers,
} from "@/utils/scene/fea/feaSets";
export type { FeaSet } from "@/utils/scene/fea/feaSets";
export { applyFeaGroupVisibility, applyFeaIsolationOverlays, clearFeaGroupVisibility } from "@/utils/scene/fea/groupVisibility";
// The loaded result's sets and properties as Scene tree rows, and isolating them (1.14.0): the
// rows' ids and builders (pure), the isolation actions (one undo entry each), what the rows,
// menus and commands read, and the store behind them.
export {
  FEA_ELEMENT_SETS_ID,
  FEA_NODE_SETS_ID,
  FEA_PROPERTIES_ROOT_ID,
  FEA_SETS_ROOT_ID,
  buildFeaTreeRoots,
  buildPropertyRow,
  buildSetsRoot,
  combineIsolation,
  contextWireframeReason,
  elementSetFromRowId,
  elementSetRowId,
  isFeaTreeRowId,
  isIsolatableRowId,
  isolatedMembers,
  nodeSetFromRowId,
  nodeSetRowId,
  propertyFieldsOf,
  propertyLabel,
  propertyRowId,
  propertyValueFromRowId,
  propertyValueLabel,
  propertyValueRowId,
  setRowsMatching,
  setsByElement,
} from "@/utils/scene/fea/feaTreeRows";
export type { FeaSetInfo, FeaTreeInputs, MembershipStatus, PropertyMembership } from "@/utils/scene/fea/feaTreeRows";
export {
  clearFeaIsolation,
  hideFeaRows,
  isolateFeaRows,
  isolateFeaSets,
  isolateFeaSetsMatching,
  showFeaRows,
  toggleFeaContextWireframe,
} from "@/utils/scene/fea/feaIsolation";
export {
  feaContextReason,
  feaIsolationMembers,
  feaIsolationNow,
  feaIsolationReason,
  feaPickedInfo,
  feaTreeView,
  subscribeFeaTreeView,
} from "@/utils/scene/fea/feaTree";
export { ensurePropertyMembership } from "@/utils/scene/fea/feaPropertyMembership";
export { useFeaIsolationStore } from "@/state/feaIsolationStore";
export type { FeaIsolation, FeaPickedInfo, FeaPickedProperty, FeaTreeView } from "@/state/feaIsolationStore";
// The result controls and the result data table in a pop-out window.
export {
  FEA_CONTROLS_TOPIC,
  FEA_CONTROL_COMMANDS,
  feaControlActions,
  localFeaControlActions,
  remoteFeaControlActions,
  useFeaControlActions,
} from "@/utils/scene/fea/feaControls";
export type { FeaControlActions, FeaControlsSnapshot } from "@/utils/scene/fea/feaControls";
export { FEA_TABLE_ROW_CAP, FEA_TABLE_TOPIC } from "@/utils/scene/fea/feaTableMirror";
export type { FeaTableQuery, FeaTableSnapshot } from "@/utils/scene/fea/feaTableMirror";
export { tableRowIndices } from "@/utils/scene/fea/feaTableRows";
export type { TableSort } from "@/utils/scene/fea/feaTableRows";
export type { FeaManifest, FeaManifestField } from "@/services/viewerApi";

// ---------------------------------------------------------------------------
// Camera, selection and visibility ops. Use these rather than touching the
// camera/controls refs directly: they carry the helper-exclusion and
// draw-range bookkeeping that hand-rolled equivalents get wrong.
// ---------------------------------------------------------------------------
export { center_on_bounding_box, centerViewOnSelection } from "@/utils/scene/centerViewOnSelection";
export { zoomToAll } from "@/components/viewer/sceneHelpers/setupCameraControlsHandlers";
export { hideSelectedRanges, hideUnselectedRanges, unhideAllRanges } from "@/utils/scene/visibility";
export { selectInOtherModel } from "@/utils/scene/crossModelSelect";

// ---------------------------------------------------------------------------
// The structures on screen one by one (1.53.0; feature-detect with `typeof listLoadedStructures ===
// "function"` on an older core): their object ids, which `ctx.presentation` takes for a paint per
// structure, and, on the native viewport, their triangles, for a shell that writes the shown model to a
// file format of its own; and the camera's pose.
// ---------------------------------------------------------------------------
export {
  currentCameraPose,
  listLoadedStructures,
  structureGeometry,
  subscribeLoadedStructures,
} from "@/utils/scene/loadedStructures";
export type { LoadedStructure, ModelGeometry, PartGeometry } from "@/utils/scene/loadedStructures";
export type { ViewportCameraPose } from "@/viewport/api/viewportApi";

// ---------------------------------------------------------------------------
// Reusable scene chrome. OPTIONAL: a shell is expected to build its own layout,
// but these two are tightly coupled to the scene (the outliner drives selection;
// the legend reads the active colour field), so re-implementing them is a
// reliable source of drift. Core's menus, panels and info boxes are deliberately
// NOT exported — a shell replaces those.
// ---------------------------------------------------------------------------
export { default as ResizableTreeView } from "@/components/tree_view/ResizableTreeView";
export { default as ColorLegend } from "@/components/viewer/ColorLegend";
// DEPRECATED, kept so a shell built against 1.1.0 still resolves them: the
// external-model browser panel and the store that toggled it.
//
// The panel is gone. Browsing and loading a provider's models is the tree
// view's Sources tab now, for every provider, so core no longer draws a second
// browser beside it. `ExternalModelsPanel` renders nothing, and a shell should
// drop its mount; the store still holds a visibility nobody draws.
export function ExternalModelsPanel(): null {
  return null;
}
export { useExternalModelsStore } from "@/state/externalModelsStore";

// Colour by property and number labels.
export {
  applyColorBy,
  colorBySources,
  registerColorBySource,
  resetColorBy,
  unregisterColorBySource,
} from "@/utils/scene/colorBy";
export type { ColorBySource } from "@/utils/scene/colorBy";
export { useColorByStore } from "@/state/colorByStore";
export type { ColorByLegendData, ColorByLegendEntry } from "@/state/colorByStore";
export { useLabelsStore } from "@/state/labelsStore";

// A plugin's own world-space 3D annotation lines with labels (1.44.0): the Docked UI's input
// grid lines and the spacing between them, drawn in the same look the builder's own dimension
// lines use. `formatLength` is the cell-dimension length formatter ("6.875m"), re-exported as
// the one a plugin's own labels would otherwise have to reimplement. (1.48.0) `currentViewAxis()`:
// which principal axis (if any) the camera is currently close enough to be looking along, with
// hysteresis -- for a plugin's own view-plane mode (`gridOverlay.ts`'s, say), read fresh from
// `lines()` on every redraw.
export {
  registerSceneAnnotations,
  requestSceneAnnotationsRedraw,
  currentViewAxis,
} from "@/utils/scene/sceneAnnotations";
export type { SceneAnnotationLine, SceneAnnotationSpec } from "@/utils/scene/sceneAnnotations";
export type { ViewAxis } from "@/utils/scene/labelDeclutter";

// The mass-and-COG overview (1.48.0): the top-right overlay and COG marker are core's own (drawn
// by `MassOverlayController`, mounted unconditionally); a shell's toolbar reaches the toggle
// through `CORE_COMMAND_IDS.massOverlay` + `CommandButton`/`MassToolbar` (`/layout`). These two are
// for a shell that wants the take-off's own numbers or ticks directly (its own HUD, a status line).
export { massIncluded, massTakeoffNow, useMassOverlayStore } from "@/state/massStore";
export { MASS_CATEGORY_DEFS } from "@/utils/scene/massTakeoff";
export type { MassCategoryKey, MassCategoryResult, MassTakeoffResult } from "@/utils/scene/massTakeoff";
export { formatLength } from "@/components/viewer/cellbuilder/cellDimensions";

// ---------------------------------------------------------------------------
// Topology View (Default / Transparent), per shell mode (1.50.0; feature-detect with
// `typeof setDefaultTopologyViewModes === "function"` on an older core). A shell registers the
// modes that start Transparent; the user's own pick in a mode wins and is remembered per mode.
// `reapplyTopologyTransparentView(true)` is for a mode that hosts the View toolbar conditionally.
// ---------------------------------------------------------------------------
export {
  applyTopologyTransparentView,
  reapplyTopologyTransparentView,
  setDefaultTopologyViewModes,
  setTopologyViewMode,
} from "@/utils/scene/topologyTransparentView";
export { useTopologyViewStore } from "@/state/topologyViewStore";
export type { TopologyViewMode } from "@/state/topologyViewStore";
