// Core plugin registry — the frontend twin of the backend's slug-keyed
// engine catalogs (`ada/topo_model/engine_catalog.py` et al). Core adapy carries
// NO hardcoded knowledge of any feature plugin: a plugin self-describes what UI
// slots it fills via `registerPlugin({...})` at module import, core snapshots the
// registry and iterates it, and it never names a plugin by id.
//
// This module is deliberately free of heavy runtime imports (no three, no
// zustand, no React runtime) so it can be unit-tested under plain `node --test`
// + tsx. All React / store / scene types are pulled in `import type` only, so
// they are erased at transpile and add no runtime dependency. The concrete
// runtime context (stores + refs + a SceneHandle) is assembled by core UI in
// `@/plugins/context`, not here.

import { registerUiShell } from "./uiShells";
import { panelSpecFromSlot } from "@/layout/pluginPanels";
import { registerPanel, removePanelsOwnedBy } from "@/layout/registry";
import { isPlacedElsewhere } from "@/layout/placedElsewhere";
import { accessGateOf, isGateOpen, noteGatedRegistration } from "./pluginAccess";
import type { AdaPluginContext, PanelSlot, PluginModeSpec, PluginRegion, PluginSpec, RegisteredPlugin, RenderableFileProvider, ResultSidecarLoader, SceneColorFieldProvider, SimulationProviderUi, StorageAssetType, StorageAssetTypeArgs, UrlParamHandler } from "./registryTypes/slots";

export { type PluginRegion, type PluginDockId, type PluginModeId, type PluginModeSpec, type PluginLogLevel, type PluginApiClient, type PluginComputeHandle, type PluginTheme, type AdaPluginContext, type ActivationPredicate, type TopBarButtonSpec, type PanelSlot, type SceneColorFieldProvider, type ResultSidecarLoader, type RenderableFileProvider, type SimulationParameterFormArgs, type SimulationFormSubject, type SimulationOpenResultArgs, type SimulationProviderUi, type UrlParamHandler, type PluginSpec, type RegisteredPlugin, type StorageAssetTypeArgs, type StorageAssetUpload, type StorageAssetType } from "./registryTypes/slots";
export { type SceneColorFieldResult, type SceneColor, type SceneOverlay, type SceneLines, type SceneElementOutline, type SceneLabel, type SceneLabelOptions, type SceneOverlayFrame, type SceneElementPaint, type SceneLayerRef, type SceneLayerLook, type SceneLineLayerSpec, type SceneLineLayer, type ScenePointLayerSpec, type ScenePointLayer, type SceneImageRect, type SceneImageSpec, type SceneImage, type SceneModelSource, type SceneModelPose, type SidecarFetcher, type SceneHandle, type SceneCleared, type SceneGroupLoad, type SceneGroupLoadOptions, type SceneBox, type SceneFace, type SceneObjectMatch } from "./registryTypes/scene";
export { type PluginPlaybackTrack, type PluginPlaybackTrackHandle, type PluginPlaybackState, type PluginPlayback, type PluginPlaybackMarker, type PluginPlaybackMarkerEntry, type PluginPlaybackMarkerKind, type PluginPlaybackStepSize, type PluginLayerState, type PluginLayers, type PluginSimulationSubject, type PluginSimulationSubjectHandle, type PluginSimulations } from "./registryTypes/playback";
export type { ScenePick, ScenePickOptions, ScenePickSession } from "./scenePicks";
export type { PluginModes, PluginModeActivateOptions } from "./pluginModes";
export type { PluginAppearance, PluginAppearanceSnapshot } from "./pluginAppearance";
export type { PluginEffects, EffectsDescription } from "./pluginEffects";
export type { PluginPresentation, PresentationAppearance, PresentationDescription, PresentationFile, PresentationFloating, PresentationMaterial, PresentationObjects, PresentationOcean } from "./pluginPresentation";
export type { PluginTimeline, PluginTimelineKey, PluginTimelineTrack, PluginTimelineTrackHandle, PluginSceneCameraInfo, PluginSequenceChannel } from "./pluginTimeline";
export type { PluginAccess, PluginAccessSpec, PluginAccessAnswer } from "./pluginAccess";
export { isGateOpen as isPluginGateOpen, subscribePluginAccess } from "./pluginAccess";
export type { AppearancePresetId } from "@/state/appearanceStore";
export type { SceneHighlight, SceneHighlightOptions, SceneHighlightRef } from "./sceneHighlights";
export type {
  SceneContact,
  SceneContactAnswer,
  SceneContactOptions,
  SceneContactPatch,
  SceneObjectRef,
} from "./sceneContact";
export type { BoxFace, PlaceBoxOptions, PlaceBoxResize, PlacedBox, PlacedBoxMode, PlacedBoxPose } from "./sceneBox";
export type { PlaceCameraOptions, PlacedCamera, PlacedCameraMode, PlacedCameraPose } from "./sceneCamera";
export type { SelectedObjectBox } from "@/viewport/api/viewportApi";

// Bumped on a breaking change to any slot interface below. A plugin declares the
// core range it was built against via `coreApiRange`; an out-of-range plugin is
// skipped with a visible log rather than loaded half-way (Decision 5 / lifecycle).
//
// Also bumped on an ADDITIVE capability a plugin can DEPEND on — which 1.1.0 and
// 1.2.0 both are. Without a version to name in `coreApiRange`, a plugin built
// against the newer core fails on an older one at an undefined import, from
// inside the plugin, with nothing naming the mismatch. A minor bump turns that
// into the registry's own "built against x, this core is y — skipped" line.
//
//   1.1.0  placement (`dock` / `modes`) — see the section below
//   1.2.0  browser-side external-model providers
//          (`registerExternalModelClient`, @/services/externalModels)
//   1.3.0  `trackJob` — hand a worker job to the global toast instead of
//          watching it from inside a panel
//   1.4.0  mode-owned scene colouring (`PluginModeSpec.ownsSceneColor`,
//          honoured via `notifyActiveModeSceneColor`), and kept in step with
//          viewer-core 1.4.0 (compute settings store, set isolation on the
//          scene facade) -- which is what a shell's `coreApiRange` is checked
//          against, so a shell built for those exports can name a core that
//          has them.
//
//          This entry was 1.3.0 on this branch. main published 1.3.0 as
//          `trackJob` first, and an out-of-tree plugin already depends on
//          1.3.0 meaning `trackJob` under `plugin_api >= 1.3.0`, so the
//          number could not be reused for a different capability. Moving up
//          costs nothing here, and keeps the viewer-core parity above intact.
//   1.5.0  `renderableFileProviders` — a plugin declares that it can turn a
//          stored file of some kind into scene content core has no converter
//          for. This is the first slot core's OWN behaviour reads outside a
//          render path: `canOpenInScene` (@/utils/scene/fileKinds) asks the
//          registry whether any plugin claims a key, so the storage browser
//          and the gallery offer exactly the files something can actually
//          open. A plugin built against this and loaded into a 1.4.0 core
//          would register a slot nothing reads — its files would be filtered
//          out of every list by 1.4.0's own predicate, silently — which is
//          precisely the "fails from inside the plugin with nothing naming
//          the mismatch" case a minor bump exists to turn into one log line.
//   1.6.0  `registerAssetTreeClient` — a plugin supplies a BROWSER-SIDE client for one asset
//          provider, and core's reading paths dispatch to it per call instead of the REST
//          route. It exists for a provider that must be read as the SIGNED-IN USER: a
//          service authenticating the person cannot be proxied by a worker without either
//          handing the worker that identity or flattening every user to one service account.
//          The same reasoning already produced `registerExternalModelClient`
//          (`services/externalModelClients.ts:117`); this is that shape for assets.
//          A minor bump by the criterion above: it is a registry a plugin DEPENDS on, and a
//          plugin built against it and loaded into 1.5.0 core would register into nothing —
//          its collections would simply not appear, with no line naming the mismatch.
//   1.7.0  kept in step with viewer-core 1.7.0 (`stopLocalViewer` on
//          `@/viewer-core/app`), which is what a shell's `coreApiRange` is
//          checked against — the same reason as 1.4.0.
//   1.8.0  `@/services/assetScopeCollections` — the pure reader for which of an asset
//          provider's collections may be REQUESTED per scope (`parseScopeCollections`,
//          `enabledFor`, the `public.assets.scope_collections` setting the admin Providers tab
//          writes). `enabledFor` returns `null` for unrestricted and `[]` for nothing enabled,
//          and the type keeps them apart. A minor bump by the criterion above: a plugin that
//          imports the module and is built into a 1.7.0 core fails at an undefined import from
//          inside itself; with the bump it is skipped with one line naming the mismatch.
//          This entry was 1.7.0 on its branch; main published 1.7.0 first, for viewer-core
//          parity, so -- as with 1.4.0 -- the number moved up rather than meaning two things.
//          Plugin-side only, so viewer-core stays at 1.7.0, as it did through 1.6.0.
// 1.9.0 -- renderer-neutral scene overlays on `SceneHandle`: `addLines`, `addLabels`,
//          `paintFeaElements` (each returns a `SceneOverlay`), `hasFeaModel`, `showColorScale`
//          (a plugin's banded scale in core's colour legend), `trackJob` `kind` / `data` /
//          `persist` (with `registerJobFinisher` on @/viewer-core/app), FEA element isolation
//          (`isolateFeaElements`, `hideFeaElements`, `hiddenFeaElements`) and
//          `setFeaElementEdgesVisible`. A plugin states what to draw in plain data and core
//          builds it, so it draws the same under three.js and the WebGPU renderer and moves
//          and clips with the model. `add` (a raw Object3D) and `getActiveFeaMesh` stay, now
//          deprecated: they tie a plugin to one renderer and to the FEA mesh's internals.
//          Also `addElementOutlines` (an element set's outline, following the warp),
//          `paintFeaElements` `on: "beamSolids"`, lines `opacity` / `throughModel`, and labels
//          with several lines, `atElements` (pinned to a warping element set) and an `anchor`.
//          Additive, so a minor bump.
// 1.10.0 — the view, for a UI shell's modes and searches: `setFeaDeformationShown` (hold the FEA
//          model undeformed, beside the user's warp settings), `frameFeaElements` / `frameBox` /
//          `frameAll` (the camera), `findFaces` / `focusFace` (a CAD model's faces by source face
//          id). Additive, so a minor bump.
// 1.11.0 — `setFeaUnpaintedColor` (the plain FEA model's colour where nothing paints it), and
//          `addLabels` labels cut whole at their anchor under section planes (they lost part of
//          their text at the cut). Additive, so a minor bump.
// 1.12.0 — kept in step with viewer-core 1.10.0: the panel registry (`registerPanel`,
//          `listPanels`, `getPanel`) and the panel intents (`reveal`, `hide`, `toggle`,
//          `isPanelOpen`) on `@/viewer-core`. Every accepted `PanelSlot` is also registered
//          there as a panel, under the same namespaced id, so a host lists plugin panels
//          beside core's. Slots themselves are unchanged and still mounted by region.
//          Additive, so a minor bump.
// 1.13.0 — kept in step with viewer-core 1.13.0: a UI shell without `load` is composed from
//          core's layout (`UiShellSpec.layout` / `chrome` / `themeTokens`). An older core
//          rejects such a shell, so a shell built on it names this version in `coreApiRange`.
//          Additive, so a minor bump.
// 1.14.0 — kept in step with viewer-core 1.14.0: core binds Ctrl+A (select all) and Ctrl+O
//          (open a file from disk) itself, so `registerShortcut` refuses those two chords to a
//          plugin, as it does core's other keys (`RESERVED_SHORTCUTS`). Nothing else changes for
//          a plugin; the new core commands are named by id like the others. Also reserved:
//          Shift+E (core's marking menu, `core:marking-menu`). A shell's `chrome.rail` may be
//          core's rail as data (`{tools}`) and `chrome.markingMenu` turns core's marking menu on.
// 1.15.0 — kept in step with viewer-core 1.15.0. All additive:
//          - a composed shell's mode may name core's toolbars (`UiShellMode.toolbars`: playback,
//            section, representation, colorBy, build) for its toolbar slot;
//          - number labels (`core:labels-nodes`, `core:labels-elements`; `chrome.overlays.labels`)
//            and colour by property (`registerColorBySource`);
//          - `UiShellMode.requires` (`"builder"`), `chrome.overlays.builder` and the
//            `core:builder-*` commands;
//          - the mirror topics `core:fea-controls`, `core:fea-table` and `core:scene-info`,
//            `feaControlActions`, and the new `SceneActions` (models, groups, selection boxes, related).
// 1.16.0 — kept in step with viewer-core 1.16.0. The node editor was removed (its panel,
//          `enableNodeEditor`, its exports on `@/viewer-core*`). Otherwise additive: core commands for the tree
//          (`core:select-parent` / `-child` / `-prev-sibling` / `-next-sibling`), the result view
//          (`core:color-legend`, `core:fem-concepts`, `core:data-dock`, `core:beam-sections`,
//          `core:warp`, `core:labels-values`) and the builder (`core:builder-new`, placement, gizmos,
//          views); `UiShellChrome.statusItems` (core's status bar, composed); the `core:component-list`
//          panel; property value labels; the Options "compute" section; the split button, status bar,
//          page header, glyphs, `PositionedMenu` and `ModalFrame` on `@/viewer-core/layout`, and
//          `@/viewer-core/theme`; `CommandSpec.keywords`, `core:option.*` commands for every Options
//          setting, and user-editable keyboard shortcuts (a `keys` is a default the user may override).
// 1.17.0 — `simulationProviders`: a plugin's UI for simulation providers, matched by provider id
//          or by domain (the kind of simulation: `fea`, `robotics`, `cfd`). Each entry may give a
//          parameter form section (`renderParameters`) and an "open result" handler
//          (`openResult`) for the Simulations panel (`core:simulations`); without one the panel
//          builds the form from the provider's JSON Schema and lists the artefacts as downloads.
//          Additive, so a minor bump: a plugin built against it and loaded into 1.16.0 would
//          register into nothing, and its results would open as a list of files with no line
//          naming the mismatch. viewer-core moves to 1.17.0 with it (the panel id, the types).
// 1.18.0 — what replaying something recorded over time needs: a moving model with layers of
//          data that change with it. All additive, on both viewports.
//          - `ctx.scene.addLineLayer`, `addPointLayer`, `addImage`: lines, points and an image
//            lying in the world, each returned as a handle whose data is replaced in place (another
//            number of segments or points every frame without a new buffer every frame, new pixels
//            in the same texture) and whose look (`visible`, `opacity`) changes without making it
//            again. Coordinates are the scene's own, z-up. `imageUnavailable` says when the
//            viewport on screen cannot draw an image of a size.
//          - `layer` on each of them: a row in core's Layers panel (`core:layers`) with a switch
//            and an opacity slider, remembered per layer id. `ctx.layers` reads and sets them.
//          - `ctx.playback`: the viewer's one playback clock. `addTrack({id, duration, show})`
//            registers something timed; `play` / `pause` / `seek` / `setSpeed` / `setLoop`,
//            `followEnd` for a recording that is still growing, `state` / `time` / `subscribe`.
//            A loaded model's node animation is a track of the same clock, so it and a plugin's
//            layers show the same moment.
//          - `ctx.scene.loadModel`: a GLB from bytes or a URL as the scene's model, on whichever
//            viewport is on screen (`loadModelFromUrl` built a three.js scene only until 1.26; it now
//            takes the same path).
//          - `simulationsApi.fetchArtefact` (@/viewer-core/app): a run artefact's bytes, whole or
//            from a byte offset, for one that is still being written.
//          `ctx.scene.remove(owner)` takes all of it away, tracks included. Draco-compressed
//          GLBs load.
// 1.19.0 — `openResultLiveLabel` on a simulation provider's UI: the open-result button's text
//          while the run is still going ("Live" beside a "Replay"), so a handler that follows
//          a run as it happens does not offer to replay what has not ended. Additive: without
//          it the button reads `openResultLabel` throughout, as before, and an older core
//          ignores it.
// 1.20.0 — a model whose parts the plugin moves itself, for showing something while it is still
//          happening (a file's own animation can only replay what was recorded). Additive, on
//          both viewports.
//          - `posable` on `SceneModelSource`: load the model for its nodes to be placed.
//          - `ctx.scene.poseModel(owner, sourceName, names)`: the nodes of that model called
//            `names`, as a handle whose `place(matrices)` puts each where a matrix says, in the
//            model's own coordinates. What hangs on a node in the file moves with it.
//          An older core has neither: a plugin asks for `poseModel` before it relies on it.
// 1.21.0 — simulation subjects: a run can be started ON a stored file (a part with its welds),
//          produced by one plugin and run by a provider of another, who never know each other.
//          Additive.
//          - `ctx.simulations.offerSubject({kind, key, label, scope?, source?})` offers the file to
//            the Simulations panel and returns `{withdraw}`. `kind` is one of the server's subject
//            kinds (`weld-assembly`); the panel starts a run on it with a provider whose
//            `accepts` lists the kind (`SimulationProviderInfo.accepts`), sending
//            `subject: {kind, key}`; the provider reads it as `case.subject`.
//          - `SimulationRun.subject`, `StartSimulationBody.subject` on `/app`.
//          An older core has no `ctx.simulations`: ask for it before relying on it.
// 1.22.0 — `registerToastSlot` / `unregisterToastSlot` (@/viewer-core): a plugin's own toasts
//          in the app's one toast stack.
// 1.23.0 — `setBuilderDefaults` (@/viewer-core): a shell's default Builder engine/blueprint.
//          `notifyPluginActivationChanged()`: a plugin whose activation predicate reads its own
//          state says when that state changed, and a placed panel showing "Nothing to show
//          here yet" re-asks it (the panel also re-asks on every loaded-model change).
// 1.24.0 — additive, both optional: an older core has neither.
//          - `SimulationParameterFormArgs.subject` ({kind, key, label} or null): the subject the
//            run will be started on, so a provider's form can leave out fields that name the part.
//          - `ctx.scene.clearScene()`: empties the scene as the Scene tab's Remove all does, for a
//            plugin about to show something of its own (a replay).
// 1.25.0 — `keepCamera` on `SceneModelSource`: the camera stays where it is when the model is
//          loaded, instead of framing it as the user's auto-fit setting says. For a model loaded
//          again in another form (a finer mesh of the same thing). Additive: an older core
//          ignores it and frames the model as before.
// 1.26.0 — what a tool of a plugin's own needs of the viewer. All additive: an older core has
//          none of it, so a plugin asks for a verb first, or names this version where a slot must
//          be seen.
//          - `ctx.scene.pickObjects(owner, {onPick})`: a plugin takes the scene's clicks on
//            objects for a while (a tool that asks the user to point at things), on either
//            viewport. A click it takes selects nothing and is no undo step; `end()` (or
//            `scene.remove(owner)`) gives the clicks back. `ScenePick` names what was clicked:
//            model, object id, name, source file, and the point in the model's own coordinates.
//          - `ctx.scene.placeBox(owner, {box, position, yawDeg?, constrain?, snap?, onChange, ...})`:
//            a plugin puts a simple box in the scene with a transform gizmo on it, for a tool that
//            asks the user where something stands, and is told the box's pose (position and turn
//            about Z, in the scene's own coordinates) as the user moves it. The gizmo answers the
//            cell builder's keys by the builder's rules -- G move, R turn, X / Y / Z lock an axis,
//            Escape / Enter -- and snaps as it does; its handles are drawn through the viewport
//            interface, so it works on either viewport. `set` moves the box from the plugin's
//            side; `end()` (or `scene.remove(owner)`) takes it away.
//          - `ctx.scene.loadModelFromUrl` goes through the loader that knows both viewports (it
//            built a three.js scene only).
//          - `registerPlaybackAction` / `unregisterPlaybackAction` / `notifyPlaybackActionsChanged`
//            (@/viewer-core): a shell's or plugin's buttons in the bar with play, the scrub bar and
//            the run's Console -- what shows and hides the things that follow the clock.
//          - `PanelSlot.toggled`: a panel with no top-bar button that code opens and closes;
//            `PanelSlot.title` and `floatSize`; a slot with `dock: "float"` starts in a window of
//            the layout (once; after that it is where the user left it), in core's own UI too.
//          - `storageAssetTypes`: a plugin adds a kind of stored asset to the storage browser,
//            beside the scope's files: a section the plugin fills with what the open scope has of
//            that kind, and, when it gives `upload`, an entry of the browser's "+" menu that opens
//            a form of the plugin's own in a dialog. `available` says per scope whether the kind
//            is there at all.
//          - the `connection-builder` region: a plugin's tab in the connection builder panel
//            (`core:component-controls`), after the builder's own. Every panel of the region is a
//            tab; `asTab` gives its label, order and badge. With no such panel the builder panel
//            has no tab strip and is what it was.
// 1.27.0 — `ctx.scene.contactBetween(a, b, options?)`: where two objects of the loaded models
//          touch -- the nearest points, the normal, the distance and the contact patches (the
//          polygons where their convex hulls meet), in the scene's own coordinates -- measured by
//          the viewer's clash module on the models' stored GLBs, so it answers the same on either
//          viewport. For a tool that places something where two objects meet. Additive: an older
//          core has no `contactBetween`, so a plugin asks for it first.
// 1.28.0 — kept in step with viewer-core 1.28.0: `CORE_COMMAND_IDS.orthographic`
//          (`core:view.orthographic`) and `CORE_COMMAND_IDS.groundGrid`
//          (`core:view.ground-grid`), commands a plugin may run or place. `CommandSpec.watch`:
//          a command says when its tick or reason changes, and its toolbar button redraws.
//          `CORE_COMMAND_IDS.sectionGizmo` (`core:section-gizmo`): show or hide the section gizmo.
//          A shell's `modeArrangements[id].toolbar` adds its controls to a plugin's mode.
//          `CORE_COMMAND_IDS.builderIncludeDimmed` / `builderIncludeOnly` / `builderIncludeAll`: how
//          the builder draws what the build leaves out (INCLUDE false). Additive.
// 1.29.0 — `ctx.scene.highlightObjects(owner, refs, {color})`: a plugin draws objects of the loaded
//          models in a colour of its own -- over their own colour and over the selection's -- until
//          `remove()` (or `scene.remove(owner)`); `set(refs)` changes which. For a tool that takes
//          the scene's clicks (`pickObjects`) and shows what it has taken. Not the selection, not a
//          colour the user gave, and no undo step; on either viewport. Additive: an older core has
//          no `highlightObjects`, so a plugin asks for it first.
//          `placeBox`'s `frame: true` frames the camera on the box when it is first drawn, on either
//          viewport (the scene's offset is the viewer's to add: a plugin cannot frame it with
//          `frameBox`, which takes the world's coordinates). An older core ignores it.
//          - the `joint-review` region: a plugin's section of the Connections panel's Review tab,
//            after core's produced and identified joints, headed by the panel's `title` and ordered
//            by `order` (`getJointReviewSections`). The Review tab is there while any section is
//            active, joints or not. An older core mounts the region nowhere.
//          - `ctx.scene.findObjects(names, {sourceName?})`: the objects of the loaded models called
//            one of `names`, as a `ScenePick` names them (model, id, name, source file), read from
//            the Scene tree; for a plugin that knows objects by name and wants to highlight them.
//          - `openConnectionsTab(tab)` on `@/viewer-core/app`: the Connections panel opened on one of
//            its tabs -- core's, or a plugin's `connection-builder` panel by its namespaced id --
//            for a section that sends the user to a plugin's tab.
//          - `weldSymbolSvg(type, {size?, stroke?, strokeWidth?, referenceLine?})` on `@/viewer-core`:
//            a weld type's ISO 2553 basic symbol as a square SVG icon on its reference line, as markup
//            (stroked in `currentColor` unless `stroke` says otherwise), or null for no weld / a type it
//            does not know. `type` is an `ada` `WeldType` value in any case, `WELD_TYPE_` prefix or not.
//            Drawn in the browser from geometry generated from `ada.api.weld_symbols`: the same SVG as
//            the server's `symbol_svg`. With it `weldTypeName(type)`, the type's short name.
//          All additive: an older core has none of them, so a plugin asks for them first.
//          Not an API change, but seen by a `connection-builder` tab: the Connections panel has
//          core's Clashes, Overlays and Review tabs too now (they were the Scene panel's Joints
//          group), after Builder and before the plugins' tabs, and is offered everywhere.
//          Nor is this: the Clashes tab runs the convex-contact engine by default (it ran core's
//          connectivity check, `adapy`, now labelled "Member connectivity"), and falls back to that
//          one, with a note, where convex contact cannot run. A clash run a plugin reads back is a
//          convex-contact run unless the user picked another engine.
//          Not an API change either, but seen by a plugin that reads a model's metadata
//          (`useLineageStore().getMetadata`): a beam's entry from a model loaded through ada-py may
//          carry its POLY section's outline (`section.outer`, and `section.inner` for a void: points
//          `[x, y]` or `[x, y, r]` with a corner's fillet radius, in the section's plane) and its
//          `booleans` (its cuts: `{kind: "box" | "cyl" | ..., ...}`, in the frame of `axis`), as
//          `ada.comms.msg_handling.member_dict` writes them; absent for other sections and for a
//          beam with no booleans, and from an older ada-py.
// 1.30.0 — a clear of the scene takes the plugins' overlays with it. Every clear (the user's Clear
//          and Remove all, a scope switch, the gallery, a re-convert, a plugin's `clearScene`)
//          removes what any plugin drew through `addLines`, `addLabels`, `addElementOutlines`,
//          `paintFeaElements`, `addLineLayer`, `addPointLayer` and `addImage`; a load that replaces
//          the scene leaves them, as before. Their handles stay safe to call and do nothing (nothing is
//          drawn again: a plugin makes a new one). Playback tracks, posed models, placed boxes and
//          three.js objects added with `add` stay. Before, a clear left every one of them on screen.
//          - `ctx.scene.onSceneCleared(listener)`: `listener(cleared)` after each clear, once,
//            whatever asked for it, with `SceneCleared` ({reason, replacing, overlaysRemoved}); returns
//            the unsubscribe. Additive: an older core has no `onSceneCleared`, so a plugin asks first.
// 1.31.0 — `ctx.scene.selectionBoxes()`: the objects the user has selected, each with its box in
//          the model's own coordinates (the frame `addLines` / `addPointLayer` take, not the
//          viewport's recentred world), its name and the names above it (`SelectedObjectBox`), on
//          either viewport. For a tool that works from the selection: it groups the boxes by
//          structure by their names and converts them to its own frame. The builder store's
//          `setDocExtra(key, value)` (state/cellbuilder/documentSlice.ts): a shell edits an
//          engine's own doc list (a key the builder does not own, e.g. `modifications`) as one
//          undo step that dirties the model and is committed with it; `docExtras` holds them.
//          Additive: an older core has no `selectionBoxes`, so a plugin asks for it first.
//          Builder refs: a plugin's rows shown as boxes among the cell builder's cells
//          (`ctx.scene.registerBuilderRefs(provider)`, and `registerBuilderRefs` on
//          `@/viewer-core/app`). The provider's `project(docExtras, cells)` makes the refs (id
//          `owner:key`, name, kind label, box in the model frame, structure / space, include,
//          look, what may be edited, colour); the builder store holds them as `refs`, projected
//          again when the doc's extras or the cells change. The builder draws them, puts them in
//          its model tree (`GroupNode.refs`), picks them (`BuilderSelection` kind "ref"), and moves
//          and resizes them with the cells' gizmos and snapping; each edit is handed back
//          (`setIncluded`, `rename`, `remove`, `write`) for the plugin to write with
//          `setDocExtra`; a provider's optional `renameSpace(from, to, docExtras)` rewrites its rows
//          that name a space being renamed, in the rename's own undo step. `SelectionSnapshot`
//          kind "ref" with `refOwner` / `refKey`, and the
//          `structure` / `space` a builder selection belongs to. Additive: an older core has no
//          `registerBuilderRefs`, so a plugin asks for it first. `registerBeforeCommit(owner, hook)`
//          on `@/viewer-core/app`: an engine-agnostic async check before every commit of the
//          procedural model, handed `{doc, docExtras}`; answering false vetoes the commit (the
//          store's `commit` returns false, the model stays dirty), a hook that throws does not.
//          `UiShellMode.toolbarEnd(ctx)` (and `modeArrangements[id].toolbarEnd` for a plugin's
//          mode): a shell's controls at the far right of the mode's toolbar region, outside the
//          clip the toolbars sit in, so never folded behind "»"; run as the shell. Additive.
//          `SelectionSnapshot.shellMode`: the composed shell's active mode (absent without modes),
//          so a provider can keep to the modes it is for. The Properties panel's options
//          (`ObjectInfoBodyProps`, a shell sets them per mode with `PanelOverride.options` as a
//          function of the mode): `sections(providerId, sel)` filters the matching sections,
//          and `flat` draws the picked element's properties open with no foldable heading.
//          `registerShortcut({id, keys, label, group, local: true}, owner)` (`LocalShortcutSpec`):
//          a shell's widget's own key, listed in the shortcuts dialog and never dispatched (no
//          `run`); it may share a dispatched chord and holds none. Not an API change, but seen
//          in the dialog: every cell-builder key is listed (a "typed values" group too), a run
//          of digits as one line (`RegisteredShortcut.keysLabel`, "1–9"), a command's own chord
//          beside the core key it names (`KeyRow.extraKeys`), and the search matches chords.
//          `BuilderRef.info` / `BuilderRefSpec.info` (`string[]`): what the builder's info label
//          (I, the store's `infoLabel` / `setInfoLabel`) shows of a ref under its kind and name;
//          its size when absent. Not an API change, but a user sees it: the keyboard equipment
//          insert moved from I to Q, and its readout reads "Insert <type> in <host>".
//          Field help: an engine summary's `field_help` (`{list: {COLUMN: text}}`, from
//          /procedural-engines: adapy's entity descriptions under the engine's own, which win per
//          column; an engine gives it with `register_procedural_engine_capabilities(...,
//          field_help=...)`), read with `fieldHelp(list, column)` / `useFieldHelp` (and the pure
//          `engineFieldHelp`, `fieldHelpText`) on `@/viewer-core/app`. Additive.
//          `PropertyItemLayout` and `Field` / `FieldCheck` on `@/viewer-core/layout`: one layout
//          for a topology item in the Properties panel (the parents line "in <space> · <structure>
//          [blueprint]" of links first, then its badge and name renamed in place, a Geometry grid,
//          then its groups); `Field({label, help, inline})` a compact row, its help text or
//          `{list, column}` of the engine's field help. Core's builder item is drawn on it (no
//          gizmo buttons, include toggles or nested Properties there: the Model panel and the
//          toolbar have them), the space and structure are its parents line (no
//          `cellbuilder-space` section), and `cellbuilder-structure` is a structure on its own.
//          `BuilderRefEdit.form`: the provider draws its ref's whole form (on
//          `PropertyItemLayout`), core draws nothing for that item. `ObjectInfoBodyProps.
//          builderSummary: false`: no summary (name, Hide, Unhide all, Add mode) for a builder pick.
//          A floating window's body (`WINDOW_CARD`) is opaque: `--ada-window-bg` laid over
//          `--ada-window-base` (the theme store sets it, dark or light with the theme; a shell may
//          set its own), so a translucent panel colour no longer shows the model through a window.
//          Not an API change, but seen by every plugin that draws on FEA elements: a hidden element
//          (hide, isolate) is hidden in what is drawn over it too, on both viewports, and a repaint
//          after the hide keeps it so. `paintFeaElements`, `addLabels` (`atElements`: a label whose
//          elements are all hidden is taken away until one is shown) and `addElementOutlines` (the
//          outline of the shown elements) follow every hide / show; `highlightObjects` marks too.
//          A mesh a plugin hangs on the FEA mesh it got from `getActiveFeaMesh` (or on its beam
//          solids) that copies the mesh's index list -- de-indexed, vertex k = index entry k, or
//          sharing the index -- is given the hidden ranges on add and on every hide / show
//          (`CustomBatchedMesh.isAlignedOverlay`), so its colours leave hidden elements alone with
//          no change to the plugin. Lines and sprites of a plugin's own are not: those it hides.
//          `ShellModeToolbarEnd` (on `/layout`) and `ShellModeToolbar end={false}`: a shell whose
//          toolbar row is its own mounts the mode's end controls at the row's end itself; inside
//          the region they sit at its right edge only as far as the region is given room (`flex-1`).
//          Not an API change, but seen by a shell: a builder pick (a cell or a ref) while the
//          builder's cells are not on screen (a mode that keeps the model open behind it) is no
//          selection of the Properties panel: `SelectionSnapshot.kind` is not "cell" / "ref" then, so
//          neither the summary nor a builder section is drawn, and a provider matching builder picks
//          is not asked. `builderCellsShown()` (state/cellbuilder/builderVisibility) is the rule.
//          A result sidecar loader's disposer belongs to the model it loaded for (its `sourceName`):
//          a load of another model beside it (a design GLB over a SIN's results, with no manifest)
//          runs that model's loaders alongside and no longer disposes it. It is disposed when its
//          model is loaded again, leaves the scene, or the scene is cleared (a replace load).
//          `disposeResultSidecarLoaders(sourceName?)`: one model's, or every one's. Before, every
//          load disposed every loader, so overlaying a GLB took a capacity plugin's colours away.
//          Core section `fea-element` (order 32): a picked FEA element in the flat Properties
//          layout (`flat: true`): ELEMENT badge, its type, instance and nodes, its section and
//          dimensions, plate thickness and material (E, ν, ρ, σ_y, σ_u), from the bake's element
//          properties and the manifest's tables. The flat object metadata leaves those rows to it.
//          Nodal result values (on `@/viewer-core/scene`): `feaValuesForElement(label, scope,
//          {nodal: true})` also returns the nodal attributes `scope` names ("active": the displayed
//          one; "all": every nodal one) at the element's nodes, for the step on screen, as
//          `NodalFieldValues` {kind: "nodal", field, position, attribute, unit, components,
//          nodes: [{node, values}], stepIndex, stepLabel}; element entries carry `kind: "element"`
//          (`FeaFieldValues` is the union; `ElementValuesResult<FeaFieldValues>` the result).
//          `feaValuesForNode(nodeLabel, scope)` reads one node's (`NodeValuesResult`). Without
//          `nodal`, as before (typed element entries only). `elementNodes` also gives `indices`.
//          `ObjectInfoBodyProps.summary: "full" | "menu"` (default "full", as before): "menu" draws
//          no name row, no Hide / Hide others / Unhide all, no notices, no "Clicked at" row and no
//          "Mesh (n tris)" section; one "⋯" at the body's top right instead, whose menu holds Show
//          in data, Download as… (greyed out with the reason as its tooltip), Copy clicked position
//          and the mesh's stats as a line. The sections below are drawn and get the pick as before.
//          `PropertyGroup` on `/layout` (with `PropertyItemLayout`): one titled group drawn as the
//          item layout draws its groups. Core's `fea-sets` section is one in the flat panel.
// 1.32.0 — Core's modes and their behaviour, assigned per UI (layout/modes.ts). `Mode` names core's
//          modes as typed constants (TopologyInput, TopologyOutput, FemModel, FemResults,
//          ConstructionFabrication), grouped under `ModeGroup` (Topology, Fem, Construction); a
//          string is only how a mode is stored. A composed shell offers core's modes by their
//          constant (`UiShellMode.id`; `label` and `hint` now default to core's) and gives each a
//          `behaviour` (`ModeBehaviour`): `builder` ("edit" | "compare" | "away"), `sceneColor`,
//          `deformation`, and `scene` (which loaded models the mode draws, applied by core
//          reversibly). `UiShellLayout.modeSwitching` (remember, `?mode=`, fallback, `aliases` for
//          ids a UI used before); `PluginModeSpec.group` and `.behaviour`
//          (`modeArrangements[id].behaviour` wins). Core reacts to a mode ONLY through the active
//          mode's declared behaviour: the Properties panel's builder pick follows `builder` (a mode
//          that declares none: "compare", as since 1.31.0; core's own UI, which has no modes:
//          always shown), and the builder panel is offered in an "edit" mode instead of a mode
//          called "build". The mode state is a zustand store (`modeStore`); the functions are as
//          before. The Desktop UI's modes are core's now (Model = TopologyOutput, Results =
//          FemResults, Build = TopologyInput); its old ids are aliases.
// 1.33.0 — `ctx.scene.loadSavedGroup(id, {onStage})`: the Scene panel's "Load into scene" for a saved
//          group of the current scope, for a plugin whose view follows a saved group (one that draws
//          it, say). Puts the members in the scene from what is already published or stored, hides the
//          rest of a document loaded whole, selects the group, and resolves `SceneGroupLoad`
//          ({groupId, groupName, loaded, already, hidden, failed, selected, notFound, framed, bounds,
//          text, tone}; `bounds` the box round the selected members in the scene's own coordinates,
//          the ones `placeBox` takes, or null); rejects when there is no scope or no such group. Additive: an older core has no
//          `loadSavedGroup`, so a plugin asks first.
//          - a `scene-info` panel with `asTab` is a tab of the Scene panel, in its strip after core's
//            own groups (Model, View, Measure, Tools), ordered by `asTab.order`, with its
//            `contextual` dot and `badge`; only the tab on show is mounted (`getSceneTabs`). Before,
//            core's Scene panel mounted no `scene-info` panel at all. One without `asTab` is a
//            section as before. A plugin that wants its tab there on a newer core and elsewhere on an
//            older one reads the version first (`PLUGIN_API_VERSION` >= 1.33.0).
//          - `placeBox`'s `resize` (`true`, or `{faces, minSize}`): a handle on each face of the box,
//            in a gizmo of its own (S, by the cell builder's rules, or `setMode("resize")`), that drags
//            that face along its normal, the opposite face staying put and the box's size across it
//            snapping to the move's step; X / Y / Z keep that axis' handles. The pose then has the
//            box as it is now (`box`); its origin and turn do not change. On either viewport.
//          - `placeBox`'s `constrain.rotate: "xyz"`: a box that turns every way -- R brings up a ring
//            about each of the scene's X, Y and Z (R then X / Y / Z keeps the one), snapped as the
//            turn about Z is -- with `axes` (its own x, y, z in the scene) in its pose, in the
//            options and in `set` to say how it is turned. An older core reads it as "z".
//          - `placeBox`'s `set({box})` moves what is drawn for the box instead of drawing it anew,
//            so what a plugin drew over the box stays over it.
//          - `ctx.scene.placeCamera(owner, {position, target, size?, snap?, mode?, color?, frame?,
//            onChange, ...})`: a camera in the scene -- a body, a lens and an arrow to what it looks
//            at -- with a transform gizmo: G moves it (it goes on looking at its target), R turns it
//            about where it stands (a flat ring for its yaw, a standing one for its pitch; the target
//            goes round with it), the box's keys otherwise. `onChange` is handed `{position, target}`
//            in the scene's own coordinates. For a tool that asks where a view is seen from. On either
//            viewport; `end()` (or `scene.remove(owner)`) takes it away.
//          All additive: an older core ignores `resize` and `axes`, and has no `placeCamera`.
// 1.34.0 — Construction's phases, and a plugin asking for a mode.
//          - `Mode` names the Construction chain in work order: `ConstructionFabrication`,
//            `ConstructionRobotSim` ("Robot-sim (weld)", the robot cell: the stock material,
//            cutting and welding) and `ConstructionInstallationSim` ("Installation-sim", the
//            assembly cell).
//          - `CoreModeDef.behaviour`: core's default for a mode, which the offering UI's `behaviour`
//            overrides field by field (`withCoreBehaviour`). The two simulation cells default to the
//            builder `"away"`, `sceneColor: "own"`, no deformation, and
//            `simulations: {domain: "robotics", empty}`.
//          - `ModeBehaviour.simulations` ({domain, empty}): what the Simulations panel lists in the
//            mode -- one domain's providers and runs, the providers whose UI declares the mode
//            first (none is hidden for declaring no mode), and what it says while none declares it.
//          - `SimulationProviderUi.mode`: the mode a provider's runs belong to. The Simulations
//            panel switches there before it opens a run's result (where the UI offers it);
//            `resolveSimulationProviderUi(...).mode`.
//          - `ctx.modes` (`PluginModes`): `active`, `offered(id)`, `activate(id, {reason})` and
//            `subscribe(cb)`. For following through on what the user just did (they pressed Replay,
//            say), never for switching by itself. In core's own UI (no modes) `active` is null and
//            `activate` returns false. Optional on the context: an older core has none, so a plugin
//            asks first (`ctx.modes?.activate(...)`) or reads `PLUGIN_API_VERSION` >= 1.34.0.
//          - The Desktop UI offers Robot-sim (weld) and Installation-sim.
//          All additive.
// 1.35.0 — Batches of simulation runs.
//          - `StartSimulationBody.batch` ({id, label?, source?: {kind: "group" | "node", key}}): the
//            runs a plugin starts together carry the same batch, and the Simulations panel lists
//            them as one line (label, provider, runs by status, progress, the newest start) that
//            opens to its runs. `SimulationRun.batch` is the batch a run was started in, or null.
//          - `simulationsApi.listBatches(scope)` ({batches: SimulationBatch[], unbatched}, or null
//            from a server without batches) and `simulationsApi.listRunsPage(scope, {batch, status,
//            before, limit, ...})` ({runs, next}): a batch's runs a page at a time, or with
//            `batch: "none"` the runs of no batch. `listRuns` takes the same options.
//          All additive: an older core has neither call (a plugin that pages a batch asks first)
//          and sends a body's `batch` on as it is; an older server ignores it.
// 1.36.0 — Per-element associations: what has been found, built and simulated under a node.
//          - `SelectionSnapshot.nodes` (`ElementNodeRef[]`: the selection's members of stored models,
//            folded to whole levels as a saved group folds them) and `SelectionSnapshot.group_id`
//            (the saved group the selection is, while it is the selection Scene > Groups made).
//          - `queryElementLinks(scope, {nodes | group_id | keys | cks, kinds, include_stale,
//            latest_only, cursor, limit})` and `elementLinks(scope, key)` (@/viewer-core/app): the
//            contacts, connections, welds, subjects and simulation runs under the nodes -- summary
//            counts, rows grouped per connection (`ck`) with `stale` / `orphan` / `superseded` flags,
//            a keyset `next`. `elementLinksApi.connection(scope, ck)`, `.makeSubjects(scope, body)`
//            and `.startBatch(scope, {nodes | group_id | cks, provider, parameters, policy:
//            "missing" | "failed" | "all", dry_run, batch, cursor})` -- one press is one batch, a
//            connection is never queued twice.
//          - `useElementLinks(scope, query, {limit, refreshMs})`: pages on `loadMore`, read again
//            every 5 s while a run on them is queued or running.
//          - The Selected Object panel's Results section (core `element-links`, order 55).
//          All additive: an older server answers 404 to the calls (a plugin asks first).
// 1.37.0 — Robot-asset bundles (`.adabots`, docs/architecture/robot_asset_bundles.md).
//          - `robotBundlesApi` (@/viewer-core/app), admin only: `list()` (the provider store's robot
//            assets, each id with its versions newest first, the scopes holding the `robots` grant,
//            the bundle limits), `exportBundle({refs} | {all: true})` ({blob, filename}; `saveBundle`
//            hands it to the browser), `previewImport(file, onProgress)` (validated and staged:
//            per robot `new` / `unchanged` / `newer` / `older` / `conflict` / `invalid`, nothing
//            written), `applyImport(uploadId, {add_older, robots: {ref: {include, add_older}}})` and
//            `discardImport(uploadId)`. The shapes (`RobotAssetList`, `RobotImportPreview`,
//            `RobotImportResult`, ...) and `ROBOT_BUNDLE_SUFFIX` come with it.
//          - Admin panel: core's "Robot bundles" tab (`#robots`): multi-select, "Download selected",
//            "Download all", "Import bundle…" with its preview and results. A plugin's own robot-asset
//            tab can call the same API rather than draw another import.
//          All additive: an older server answers 404 to the calls (a plugin asks first).
// 1.38.0 — Appearance presets and visual effects.
//          - `ctx.appearance` (`PluginAppearance`): `applyPreset("realistic" | "default")`, `current()`
//            ({preset, toneMapping, exposure, bloom, environment, environmentIntensity, brightness}) and
//            `subscribe(cb)`. A preset only writes the user's Appearance settings, which stay the one
//            source of truth and persist per user: "realistic" is the native viewport's HDR look (neutral
//            tone mapping, a moderate bloom, the studio environment, the viewer's lights turned down) and
//            remembers what it replaced; "default" puts that back, not the factory defaults. For a
//            "Realistic lighting" switch in a plugin's own panel.
//          - A model's visual effects (its GLB scene extras' "ada_effects": point lights with flicker,
//            particle emitters, emissive ramps; `ada.visit.gltf.effects.EffectSpec` writes them) are drawn
//            by the native viewport and follow the playback clock.
//          All additive: an older core has no `ctx.appearance` (a plugin asks first).
// 1.39.0 — Precise timeline scrubbing: markers, steps and frame capture on `ctx.playback`.
//          - `setMarkers(sourceId, [{t, label, kind?, color?}])` / `clearMarkers(sourceId)`: labelled
//            ticks on the scrub bar (`kind` "stage" | "event" | "warning" | "error"), a tooltip each,
//            a click seeks there; `[` / `]` and the transport's buttons go to the previous / next.
//            `markers()` lists every source's, `seekMarker(direction)` goes to one. A plugin's go with
//            `ctx.scene.remove(pluginId)`.
//          - `PluginPlaybackTrack.samples` (sorted or not) / `stepSample(t, direction)`, and the
//            handle's `setSamples(times)`: a track's recorded sample times, which the transport's
//            "1 frame" step goes between (a display frame where no track has any);
//            `nextSample(t, direction)` reads them, `step(direction, size?, {shift, alt}?)` takes a
//            step as ← / → do ("frame" or seconds; Shift ×10, Alt ÷10).
//          - `captureFrame({time?, prefix?})`: pause, go to the moment, let a frame be drawn and save
//            the view as "<prefix>_t<mm>m<ss.mmm>s.png", on either viewport.
//          - `PlaybackActionSpec.icon: "camera"`.
//          Not an API change, but seen by every track: the transport has step buttons and a step
//          size, a fine drag (Shift, or the pointer pulled off the bar: 1/10, 1/100; a long press on
//          touch), wheel / pinch / drag-range zoom of the bar, the time as mm:ss.mmm (click to type
//          one) and a capture-frame button. All additive: an older core has none of the verbs, so a
//          plugin asks first.
//          Also additive, for simulation runs: the Simulations panel moves runs between batches and
//          deletes runs or whole batches, and `simulationsApi` (@/viewer-core/app) has the calls:
//          `moveRunsToBatch`, `removeRunsFromBatch`, `deleteRuns` (with `{dry}`), `deleteRun`,
//          `deleteBatch`. An older server answers 404 to them (a plugin asks first).
// 1.40.0 — Visual effects at runtime.
//          - `ctx.effects` (`PluginEffects`): `apply(sourceId, spec, {model?})` shows point lights, particle
//            emitters and emissive ramps -- an "ada_effects" description as plain data -- in place of what
//            was shown under that id; `clear(sourceId)` takes them away. Times are seconds on the playback
//            clock, positions in the scene's coordinates; ramps target object ids of `model` (a source
//            name), and the effects are drawn while that model is on screen, put on again when it is
//            loaded again. No reload of a model is needed to change them.
//          - `drawn()` / `subscribe(cb)`: whether the viewport on screen draws effects (the native one
//            does; the three.js one does not yet), so a plugin can say where they are seen.
//          - `ViewportApi.drawsEffects` / `applyEffects` (optional) behind it.
//          All additive: an older core has no `ctx.effects` (a plugin asks first).
// 1.41.0 — Scope-gated plugins: an admin turns a plugin on per scope or per user.
//          - `PluginSpec.access`: `"scope"` (gated under the plugin's id) or `{gate: "<id>"}` (a gate id
//            several registrations share). Such a plugin is OFF until an admin turns it on (Admin >
//            Plugins) for the open scope or for the signed-in user; a user's own "off" wins over the
//            scope's "on". While it is off core hides EVERY slot of the registration, as if its
//            activation predicate were false: top-bar buttons, panels and tabs, colour fields, sidecar
//            loaders, renderable files, URL handlers, simulation UIs, storage asset types and modes. The
//            answer is asked again on every scope switch (`GET /scopes/{scope}/plugin-access`).
//          - `PropertyProvider.access` and `CommandSpec.access` (a gate id): a Selected Object section
//            or a command registered outside `registerPlugin` is hidden by the same switch.
//          - `ctx.access` (`PluginAccess`): `gate`, `enabled()`, `loaded()`, `subscribe(cb)`, `refresh()`.
//          - The server refuses a simulation run on a provider whose `access_gate` names a gate that is
//            off, and a plugin job whose backend spec does (403, detail `{code: "plugin_access_off"}`).
//          All additive: a plugin that declares nothing behaves as before, and an older core ignores
//          `access` (so a plugin that must stay hidden there checks `PLUGIN_API_VERSION` >= 1.41.0).
// 1.42.0 — No silent fallback to Classic.
//          - `setActiveUiShell(id, {reason})`: `reason` ("switcher" | "palette" | "options",
//            `UiShellSwitchReason`) carries WHY a switch happened through to a toast.
//            `onUiShellSwitchNotice(cb)`: subscribes to it (`UiShellSwitchNotice`: `toId`,
//            `toLabel`, `fromId`, `reason`); no notice for a switch away from core, nor for one
//            with no `reason` (e.g. a plain `?ui=` boot).
//          - `UiShellSwitcher` takes an opt-in `confirm` prop: a menu button or an explicit pick
//            switches; arrow keys and typing while the select has focus do not.
//          - `skippedPluginReason(id)`: why a plugin's registration was skipped (most often an
//            out-of-range core), read for a boot toast when the shell it would have provided was
//            never installed.
//          - All additive: an older core has none of this, so a plugin checks
//            `PLUGIN_API_VERSION` >= 1.42.0 (or `typeof x === "function"`) first.
//          Per-structure grouping as a core feature: the built-in engine now advertises
//          `supports_grouping: true` (python only -- `ProceduralEngineSummary.supports_grouping`
//          already existed as a field, a plugin reads it the same way). `ProceduralDoc.groups[].origin`
//          is now a declared field (it already round-tripped through `extra="allow"`; the wire
//          shape is unchanged).
//          `core:show-complement` (Alt+Q in the GeniE profile, and in the default profile too,
//          where it was free): inverts the hidden set on either viewport and the builder at once,
//          one undo step, disabled with "Nothing is hidden". Alt+Minus then Alt+Plus now restores
//          what the first hide just cleared, instead of the second step being a no-op.
//          A plugin's ref (a load/support/modification box) on a structure the build leaves out
//          now dims/hides with it, in 3D and the tree, like a cell: `refIncludeState(ref, groups)`
//          reads the same three states `itemIncludeState` already does for a cell (`"included"` |
//          `"excluded"` | `"excluded-by-structure"`).
//          The Selected Object panel's providers gain a static layout a shell sets without a
//          selection-dependent rule: `PropertyProviderLayout` (`show?`, `hide?`, `order?`) and
//          `applyProviderLayout(list, layout)`; a shell passes it as `ObjectInfoBodyProps.providers`
//          through `PanelOverride.options` for `core:object-info` (`ObjectInfoBodyProps.sections`
//          still covers a selection-dependent rule, and runs after this). Registering a provider
//          id a DIFFERENT owner already holds is now refused (warned once, its unregister a
//          no-op) instead of silently replacing it; a plugin provider using one of core's own ids
//          is dropped unless it is itself owner `"core"` (reserved). No known plugin re-registers
//          another's id or a core id; this only guards against it happening by accident.
//          Also documented here, added earlier in this feature but never given a version note:
//          `BuilderRef.look: "none"` (kept in the tree/Properties, drawn as nothing -- an older
//          core draws it as a box instead); a provider's optional `duplicate(refs)` (Shift+D
//          copies its rows too, a provider with no verb here is simply skipped);
//          `PanelOverride.titleFor(mode)` (a dock tab's title as a function of the active mode,
//          beside the static `title` fallback an older core still shows); `SceneHandle.overlayFrames`
//          and `SceneLines.frame` / `SceneLabelOptions.frame` (`SceneOverlayFrame`: "fea" | "world"
//          -- which frame `addLines`/`addLabels`/`addPointLayer` read positions in; default "fea");
//          `SelectionSnapshot.selectionSource` and `ObjectInfoBodyProps.selectionSource` ("builder"
//          | "scene" | "any": which kind of pick a panel shows); `fieldLabel`/`useFieldLabel` (the
//          engine catalog's `<list>.labels` sibling entry, alongside `fieldHelp`/`useFieldHelp`).
//          All additive.
//   1.43.0 Additive, all feature-detectable. The builder's 3D right-click menu takes a plugin's
//          rows for a picked space side: `registerBuilderCellMenuItems(provider)` /
//          `releaseBuilderCellMenuItems(owner)` (`BuilderCellMenuContext` = `{cellId, faceIndex, side}`).
//          A space's checkbox is its own flag only: it no longer writes INCLUDE onto its children;
//          they read as `"excluded-by-space"` instead, and `setIncludeParents(rule)` lets a plugin
//          leave refs out for a reason of its own (`"excluded-by-parent"`). A brand-new procedural
//          model can be seeded by `BuilderDefaults.newModelDoc` (falls back to the empty doc). A
//          compiled source's glTF `asset.extras` is readable with `getAssetExtras` (`/scene`), e.g.
//          an engine's generated grid. Settings: a settings-profile section registry
//          (`registerSettingsSection` and helpers) so a plugin's settings travel in one exported
//          profile. Keys: the builder's next/prev-element shortcuts are rebindable
//          (`CoreShortcutDef.rebindable`). A scene restore's reopen of the Topology Input model
//          is marked so a shell can skip its own mode switch for it: `lastOpenOrigin()` reads
//          "restore" | null (`open()`'s new `origin` option). `PositionedMenu`'s `KebabMenuItem`
//          (`/layout`) gains an optional `shortcut` -- a plugin's own cell-menu rows can show a
//          key hint the same way core's now do.
//   1.44.0 Additive, all feature-detectable. The builder's Mirror panel takes a plugin's own
//          rider kind: `registerBuilderMirrorRiders(rider)` / `releaseBuilderMirrorRiders(id)`
//          (`BuilderMirrorRider` = `{id, label, count(ctx), apply(ctx)}`, `BuilderMirrorRiderContext`
//          = `{spaceNameMap, axis, planePosition, structure, docExtras}`). The panel shows one
//          checkbox per rider kind actually present for the mirrored spaces (built-in
//          Equipments/Openings plus every registered plugin rider with a non-zero count),
//          default ticked, with the count; unticking a kind leaves it out of the mirror. A
//          ticked rider's `apply` runs in the SAME undo step as the mirror itself, once the
//          mirrored copies already exist, and returns the next docExtras (the full object, not
//          a partial merge).
//          Also: a panel's command is found by the command palette under its own core title
//          (`basePanelTitle`) AND any shell's override title, and under declared `PanelSpec.aliases`
//          (e.g. "outliner" for the Selection tree panel) -- a shell renaming a panel for display no
//          longer makes it unfindable by its original name. A panel's own inner tabs (`PanelSpec.tabs`:
//          `PanelTab` = `{id, label, aliases?, available?}`) each get their own palette command,
//          revealing the panel on that tab via the new `revealPanel(id, {tab})` (`PanelSpec.selectTab`
//          is the panel's own write side-channel for it). `isTopLevelPanel` and `listTopLevelPanels`
//          pull out the "not a tab/section of another panel" rule the palette's panel commands already
//          used, so a shell's own "every panel" listing (a View menu, say) agrees with the palette.
//          Also: a plugin's own world-space 3D annotation lines with labels, drawn in the SAME
//          look the builder's own dimension lines use (dashed, a canvas-sprite label), never
//          picked -- `registerSceneAnnotations(spec, owner)` / `requestSceneAnnotationsRedraw(id)`
//          (`SceneAnnotationSpec` = `{id, lines(), when?()}`, `SceneAnnotationLine` = `{id, from,
//          to, color?, label?, labelAt?, dashed?}`) on `/scene`. Coordinates are model space --
//          the builder's own, unrecentred frame; core applies the scene's current recentring
//          translation to the drawn group itself, the same offset the cell container carries, so
//          a plugin's lines sit on the cells whatever the recentring. `formatLength` (the cell
//          dimension's own "6.875m" formatter) is re-exported alongside it.
// 1.45.0 — `asTab.group`: a plugin declares which of its Simulation tabs belong together
//          ("Capacity"). How a group is shown is each UI's choice: core's own Simulation panel
//          (`SimulationControls`) folds a group into ONE tab with its members as sub-tabs; the
//          embeddable `SimulationBody` does so only when asked (`groupPluginTabs`), so a shell
//          keeps its layout unless it opts in. Likewise `modelTabFirst` (Model before Results),
//          on in core's own panel and off in `SimulationBody` unless asked. Additive: a plugin
//          that names no group, or a host that predates it, shows each tab as before.
//          Also: files dragged from the desktop and dropped anywhere on the window open core's
//          "Store dropped files" dialog (scope, folder, open after storing; GLB / glTF may open
//          without storing), in every UI under core's root. A shell takes the drop itself with
//          `setFileDropHandler(fn)` (called with the files) or turns the layer off with
//          `setFileDropHandler(false)`; `null` restores core's dialog. It returns the undo. A drop
//          an inner zone claims (`preventDefault`) never reaches it. Additive: a shell that does
//          not call it gets the dialog.
// 1.46.0 — The animation timeline: `ctx.timeline` (plugins/pluginTimeline.ts). `addTrack({id, label,
//          keys, moveKeys?, deleteKeys?, insertKey?, copyKeys?, pasteKeys?, activateKey?, ...})` puts
//          a row of keys on the timeline editor of core's new Timeline panel (`core:timeline`): with
//          the callbacks the user drags, deletes, inserts, copies and pastes them there (the plugin
//          keeps the keys and does its own undo); without them they are shown read-only. `playbackTrack`
//          names the plugin's own `ctx.playback` track the row stands for, so the clock's read-only row
//          for it is not listed again. `setRange` / `range` are the clock's new play range (in / out
//          points: play and loop within them); `open()` opens the panel; `cameras()` lists the scene
//          cameras the user made and `lookThrough(id | null)` steps the view into one (its animation
//          plays through the view) or out. Removed with `ctx.scene.remove(pluginId)`.
//          Animated sequences: `addChannel({id, label, capture, subscribe, apply, ...})` records a
//          state of the plugin's own in a sequence (the modelling steps a shell adds), and
//          `recordSequence(name)` / `stopSequence()` / `saveSequence(name?)` / `openSequence(key)`
//          record one, store it in the scope (`animated-sequences/`) and put one on the clock.
//          All additive: an older core has no `ctx.timeline`, so a plugin asks first
//          (`ctx.timeline?.addTrack(...)`).
//          Also in 1.46.0: `SimulationParameterFormArgs.onProblemsChange(problems)`: a plugin's
//          start form says why the run cannot be started yet, and the Start button is disabled with
//          the reasons as its tooltip while the list is not empty. And core's own `fea` domain UI
//          (`core-fea`, lowest priority): the FEA run setup form (model, steps, supports, loads, the
//          provider's solver section) for a provider whose schema takes
//          `steps`/`boundary_conditions`/`loads`, and "Open result" (the run's `result` artefact in
//          the FEA result view). Additive: a plugin's entry for a provider or the domain still wins;
//          an older form never calls it.
//          Also in 1.46.0: one Admin tab per subject. `asTab.supersedes` on an `admin` panel names a
//          core Admin tab it takes the place of: core leaves its own tab out while the plugin's is
//          shown, and the core tab's deep link opens the plugin's. For the robot assets,
//          `RobotBundlesSection` (@/viewer-core/app) is core's bundle download and import (the
//          "Robot bundles" tab's content, 1.37.0) drawn as a section of the plugin's own tab, with
//          `onImported` to refresh the plugin's list. Without a plugin claiming it, core's "Robot
//          bundles" tab is there as before. Additive: an older core ignores `supersedes` and has no
//          `RobotBundlesSection` (a plugin asks first).
//          Also in 1.46.0: core's Compile log panel, `CORE_PANEL_IDS.compileLog` (`core:compile-log`):
//          the last procedural compile's state and its engine messages, fed by core's compile job
//          runner. A shell may name it in its layout, `reveal` it on `onCompileFailed`, or keep its
//          own panel around `CompileLogView`. Additive: an older core has no such id (a shell asks
//          `getPanel` first).
//          Also in 1.46.0: clean panels, the user's setting (`LayoutPrefs.cleanPanels`, default off):
//          core's panel headers show their title only, and their actions are in the header's
//          right-click menu (in normal mode too) and in the palette. A shell's own window frame gets
//          the same by passing its actions as data, `WindowFrame`'s new `menuActions` / `onClose`;
//          an `actions` node it passes is drawn as before in both modes. A grid node's edge drop
//          zones are now a fraction of the node clamped in px (`dropTargetAt`), and a window's
//          title-bar drag reports nothing to `onDragMove` before 5 px of travel. Additive.
//          Also in 1.46.0: a provider's own download formats. A provider registers a writer for its
//          published nodes (`ada.assets.download_formats.register_asset_download_format(provider,
//          id, factory, label=, extension=, media_type=, description=?, available=?)`); a worker
//          advertises it on its heartbeat (`asset_download_formats`), `GET /api/scopes/{scope}/
//          export-selection/formats` lists `{provider, id, label, extension, media_type,
//          description?, job_kind: "asset_download", available}`, and the object panel's "Download
//          as…" offers it after STEP and IFC for one selection in a node that provider published.
//          It is started like core's formats -- `POST .../export-selection` with `format: <id>` and
//          the node -- through the same gates, and runs as an `asset_download` job on a pool that
//          advertised the format. Additive: an older server has no listing and the menu shows
//          core's formats only.
//          Also in 1.46.0: model actions, declared by a BACKEND plugin's spec (no frontend package
//          needed; ada.comms.rest.routes.model_actions): `model_actions` are buttons on the selected
//          model (the edited procedural model, else the loaded file) in the storage browser, each
//          shown / enabled by key presence under the plugin's own `_derived/<plugin>/` and disabled
//          with the plugin's reason; running one is a plugin job with `model_ref` in its options. An
//          action whose `result` is `report` answers an `ada.report@1` document (utils/reports/
//          adaReport) that core draws generically: counts per row, findings (click: select and
//          frame the element; failing ones coloured in the 3D view), downloads, run history. And
//          `client_uploads` (a client may PUT declared suffixes under a declared prefix of the
//          plugin's `_derived/<plugin>/`, through the ordinary blob route) and `stamp_user` (a
//          job's options carry `_submitted_by`). Additive: a spec without them is unchanged.
// 1.47.0 — The role the UI renders for, from `@/viewer-core/app`: `useIsAdmin()`, `isAdminNow()` and
//          `useViewAsUser()` (state/role.ts). An admin's "Show as user" makes every admin-vs-user branch
//          render the regular user's version; a plugin that reads the role from these follows it, one
//          that reads /api/me or a token does not. UI only: the API keeps the real rights. Additive.
//   1.48.0 Additive, all feature-detectable. `currentCompiledResult()` / `subscribeCompiledResult(cb)`
//          on `/scene` (`CurrentCompiledResult` = `{sourceName, storageKey, local}`): the compiled
//          procedural result Topology Output is actually showing, covering every way it got
//          there -- a worker compile's own storage key, the key a Storage row / an Excel-run
//          startup model handed straight to `viewResult`, or `local: true` for a browser build
//          (never uploaded, so no key). Unlike `compileJob` (still exported, unchanged), which
//          only ever reflects the last IN-VIEWER compile, this answers "what did Output load"
//          even when nothing compiled this session -- the seam Mesh, Sesam FEM and the generated
//          grid now read instead of each reaching into `compileJob` on their own.
//          `SceneAnnotationLine.arrows` (`"both" | "start" | "end" | "none"`, default `"none"`)
//          on `/scene`'s `registerSceneAnnotations`: arrowheads at a line's own end(s), the same
//          cone look the builder's resize/move dimension lines use -- a grid-spacing dimension
//          wants both ends marked, a plain reference line none.
//          Topology Output's "View" toolbar, Default/Transparent. New core mode toolbar id
//          `"view"` (`CORE_MODE_TOOLBAR_IDS`, `ViewToolbar` on `/layout`): a picker over
//          `CustomBatchedMesh.setTransparentView`, applied to every loaded design model by
//          `utils/scene/topologyTransparentView.ts`'s `setTopologyViewMode`/
//          `applyTopologyTransparentView`. `CORE_COMMAND_IDS.topologyTransparentView`
//          (`core:view.topology-transparent`) is the same pick as a palette/menu toggle.
//          `itemIncludeState`'s "excluded-by-parent" is no longer a REF-only state --
//          `setCellIncludeRule(rule, owner?)` (`rule: CellIncludeRule = (cell: CellInclude) => boolean`,
//          `CellInclude` = `{id?, name, kind}`) is the cell analogue of `setIncludeParents`, read
//          on every `itemIncludeState` call for a space/equipment/opening the same way a ref's
//          rule already is. Unset by default (no cell is ever excluded this way until a plugin
//          calls it); a Conditions sheet naming equipment/openings is the motivating case -- the
//          Model panel dims them and a 3D view that reads `itemIncludeState` hides them, exactly
//          as an excluded ref already does, with no new core concept of "a condition" at all.
//          Rules are keyed by `owner`: a second plugin's own call no longer silently replaces the
//          first plugin's rule (a different owner's is ignored; the SAME owner may still replace
//          its own), and a throwing rule is caught and disables only its own owner, with one
//          console warning, instead of breaking the Model panel for every plugin.
//          `PluginModeSpec.toolbars` (`./registryTypes/slots`): a plugin's own mode can now ask
//          for core's ready-made toolbars by id (the same field `UiShellMode.toolbars` already
//          gives a shell's own mode), drawn before the mode's own `toolbar`. An older core simply
//          never reads the field at all (harmless to set on any core); `CoreModeToolbars` already
//          skips an id it does not itself know, so no feature check of its own is needed either
//          way.
//          `BuilderRefProvider.visibilityKind` (`./registryTypes` re-export of
//          `@/state/cellbuilder/refsSlice`): groups a provider's refs under one Topology Input
//          "Show" toggle (`useKindVisibilityStore`/`kindToggles`/`isKindVisible` on the root).
//          Omitted: the provider's refs are never gated by a kind toggle, exactly as before this
//          field existed. `buildModelTree`'s `ModelTreeInput.kindVisible` and the resulting
//          `kindHidden` on `ItemNode`/`ModelGroupNode`/`ModelRefNode` are the same addition's
//          other half, for a shell's own Model-panel tree.
//          The mass-and-COG overview: `"mass"` joins `CORE_MODE_TOOLBAR_IDS` (so a plugin's own
//          mode can ask for it through `PluginModeSpec.toolbars`, exactly as it already could for
//          `"view"`), and `CORE_COMMAND_IDS.massOverlay` is a new key on the existing
//          `CORE_COMMAND_IDS` export (same pattern as 1.28.0's `orthographic`/`groundGrid`). Core
//          draws the overlay and its COG marker itself, unconditionally, so a plugin needs
//          nothing further to get them -- only a toolbar button (`MassToolbar`, or a
//          `CommandButton` of its own) and the scene menu's new "Centre of gravity…" item (drawn
//          by core's own scene-menu components; a plugin that replaces them decides for itself
//          whether to carry it over). See VIEWER_CORE_API_VERSION's 1.48.0 note for the rest
//          (`massTakeoffNow`, `MASS_CATEGORY_DEFS`, `useMassOverlayStore` on `/scene`). The
//          take-off itself moves to SCHEMA_VERSION 3: `total_mass`/`total_cog` now include
//          equipment and point masses, not only beams and plates.
//          Loft member editing (adapy frontend). A per-engine capability, advertised like
//          `supports_grouping` but shaped as a dict: `ProceduralEngineSummary.loft_profile` =
//          `{station_types: string[], owns_structure: boolean, honours: string[]}` (absent = no
//          loft capability -- `loft_members` round-trip only, never interpreted).
//          `engineLoftProfile(engines, slug)` / `loftProfile()` / `useLoftProfile()` on `/app`
//          read it the same way `engineFieldHelp`/`fieldHelp`/`useFieldHelp` already read
//          `field_help`.
//          "The viewer cannot repair it" fixes: the loft slice's `setLoftMemberStructure` /
//          `setLoftMemberIncluded` (a loft band carries no STRUCTURE_NAME/INCLUDE of its own --
//          both are the parent MEMBER's); `setCellGroup`/`setCellsIncluded` route a loft band cell
//          onto them instead of writing fields nothing read back. `itemIncludeState`'s own
//          `isItemIncluded` now reads a loft band's `loft.included` (carried on every
//          `LoftBand`, `memberToBands`) instead of hardcoding "always built" -- an excluded
//          member's bands still exist (drawn dashed/ghosted), they no longer vanish outright. The
//          Model panel's structure tree files a loft band as a PEER of its structure's spaces,
//          never swept into "Unassigned" (modelTree.ts).
//          Preview fidelity (`utils/cellbuilder/loft.ts`): circle stations sample `SEGMENTS`
//          (default 36, matching the build, not the stale viewer default of 16); a rectangle
//          station's `CORNER_RADIUS > 0` draws the rounded 12-point outline; an `"intersection"`
//          station (no outline of its own) is resolved by linear interpolation between its
//          nearest included explicit neighbours, by Z; an `INCLUDE: false` STATION is skipped
//          entirely, as if never authored; `LOFT_AXIS` ("X"/"Y"/"Z", default "Z") rotates the
//          whole stack before `PLACEMENT` -- all mirroring the backend `TopoLoftMember` exactly.
//          `insertStation` keeps `STATIONS` sorted by Z.
//          Mirror (`mirrorSlice.ts`): a loft member -- refused entirely before this -- mirrors as
//          a WHOLE member (every bay), the reflection composed into `PLACEMENT` alone
//          (`mirrorMember`; `STATIONS`/`LOFT_AXIS` untouched), under a freshly-numbered name, in
//          the SAME undo step and Move-arming Duplicate already ends in.
//          Duplicate (`duplicateSlice.ts`): a copied loft member whose engine advertises
//          `loft_profile.owns_structure` gets its OWN new structure (a fresh group, same
//          blueprint) instead of sharing the original's -- two members can never share one
//          structure under such an engine ("the structure row IS the loft").
//          Fixes three reported problems with the preview grid overlay, all on `/scene`'s
//          existing `registerSceneAnnotations` seam (1.44.0): a 0m spacing at a structure's own
//          ends (the fix is entirely in `gridOverlay.ts`'s own `overlayLinesOf`, deduping
//          coordinates within 1e-6m -- never a core change); erratic world-space label sizing,
//          replaced by a genuinely constant screen size drawn through the viewer's own label
//          manager (`SceneAnnotationLine.labelPixelHeight`, see VIEWER_CORE_API_VERSION's own
//          1.48.0 note for the full reasoning); and a grid that only ever drew on the structure's
//          own edges, never in the view's own plane for a standard axis-aligned view
//          (`currentViewAxis()`, same note). A plugin on an older core simply keeps today's
//          behaviour on all three -- nothing here is required to draw the overlay at all, only
//          to draw it better.
//          `groupColorOverrides(modelId)` / `onGroupColorOverrideChange(cb)` -- the user's own
//          "Colour by group" per-group swatch, read-only, for a shell drawing its own copy of a
//          structure's colour (the Docked UI's grid overlay). Also additive: the cell-type /
//          opening-type registries (`ada.topo_model.register_procedural_cell_type` /
//          `register_procedural_opening_type`) and the `/cell-types` / `/opening-types` REST
//          routes take an engine, mirroring the structural-blueprint catalog; a caller that omits
//          it keeps today's `adapy-default`-only behaviour.
//   1.49.0 Registry ownership.
//          `registerCommand`, `registerViewportOverlay` and `registerJobFinisher` no longer let a
//          later registration replace one a DIFFERENT owner made: the id (or job kind) stays with
//          its first owner, the later call is refused with a warning, and each now returns whether
//          it registered. The same owner registering again still replaces its own (a shell
//          re-installed). `registerJobFinisher(kind, fn, owner?)` takes an owner for that; one
//          registered without an owner is replaced by nothing. A plugin that needs to know asks
//          for the return value (`undefined` on an older core).
//   1.50.0 Kept in step with VIEWER_CORE_API_VERSION: the per-mode Topology View exports on
//          `@/viewer-core/scene` (`setDefaultTopologyViewModes`, `setTopologyViewMode`, ...).
//          No change to the plugin context itself.
//   1.51.0 Kept in step with VIEWER_CORE_API_VERSION: on `@/viewer-core/scene`, the default of
//          `SceneAnnotationLine.labelPixelHeight` is now 20 px, was 12. A plugin that sets it sees
//          no change; set 12 to keep the old size.
//   1.52.0 Additive: a plugin's own rows on the builder's Duplicate panel,
//          `registerBuilderDuplicateRiders(rider)` / `releaseBuilderDuplicateRiders(id)`
//          (`BuilderDuplicateRider` = `{id, label, count(ctx), apply(ctx)}`,
//          `BuilderDuplicateRiderContext` = `{spaceNameMap, structure, docExtras}`), registered as the
//          mirror riders are; with spaces of several structures selected, both are called once per
//          structure. `BuilderRefProvider.duplicate` gets an optional second argument,
//          `{spaceNameMap?}`: the spaces copied along, original name -> copy's name. `kindToggles`
//          always lists Spaces, Equipment and Openings, and takes the registered providers' kinds as
//          an optional third argument.
//   1.53.0 Additive: `ctx.presentation` (`apply(spec)`, `clear()`, `drawn()`, `subscribe(cb)`) -- the
//          model shown with a sea and its sky, a sun with shadows, and weathered, painted steel
//          (`PresentationDescription`), kept across loads and viewport switches. The native (WebGPU)
//          viewport draws it, with a renderer that has the presentation mode; `drawn()` says so.
//   1.54.0 Additive, on `ctx.presentation`: `PresentationDescription` gets `floating` (the models that move
//          on the waves), `ocean.structureFoam`, `ocean.wetness`, `ocean.motion`, `appearance.cloudCover`
//          and `appearance.cloudCoverHigh`, which an older renderer ignores. `save(file)` saves the view as
//          a picture, or as a film of `file.seconds`; feature-detect it.
export const PLUGIN_API_VERSION = "1.54.0";

/** What the Simulations panel writes on a run's open-result button. */
export function openResultButtonLabel(
  ui: Pick<SimulationProviderUi, "openResultLabel" | "openResultLiveLabel">,
  active: boolean,
): string {
  return (active ? ui.openResultLiveLabel : undefined) ?? ui.openResultLabel ?? "Open";
}

// Slug-keyed, insertion-ordered map — the plain-Map twin of the backend's
// dict registries. Duplicate ids are ignored (first-writer-wins) with a warning.
const _registry = new Map<string, RegisteredPlugin>();

function namespaced(pluginId: string, localId: string): string {
  return localId.startsWith(`${pluginId}:`) ? localId : `${pluginId}:${localId}`;
}

// Minimal semver range check supporting the `">=1.0 <2.0"` grammar the manifest
// uses (space-joined comparator clauses; `*`/empty = any). Enough for core↔plugin
// compat gating without pulling a semver dependency into the bundle.
function versionSatisfies(version: string, range?: string): boolean {
  if (!range || range.trim() === "" || range.trim() === "*") return true;
  const parse = (v: string): number[] =>
    v
      .split(".")
      .map((p) => parseInt(p, 10))
      .map((n) => (Number.isFinite(n) ? n : 0));
  const cmp = (a: number[], b: number[]): number => {
    for (let i = 0; i < Math.max(a.length, b.length); i++) {
      const d = (a[i] ?? 0) - (b[i] ?? 0);
      if (d !== 0) return d < 0 ? -1 : 1;
    }
    return 0;
  };
  const cur = parse(version);
  for (const clause of range.trim().split(/\s+/)) {
    const m = clause.match(/^(>=|<=|>|<|=)?\s*([0-9][0-9.]*)$/);
    if (!m) return false;
    const op = m[1] ?? "=";
    const c = cmp(cur, parse(m[2]));
    const ok =
      op === ">="
        ? c >= 0
        : op === "<="
          ? c <= 0
          : op === ">"
            ? c > 0
            : op === "<"
              ? c < 0
              : c === 0;
    if (!ok) return false;
  }
  return true;
}

// Why a plugin's registration was skipped, by id -- read by `UiShellHost`'s boot toast
// (via `skippedPluginReason`) when the shell `?ui=`/stored/default asked for was never registered
// because ITS plugin was skipped here (an out-of-range core, most often), so the toast can say
// WHY instead of only "not available". Keyed by plugin id, not shell id: a shell names its
// `pluginId` (`uiShells.ts`), the same id this registry is keyed by.
const _skippedPlugins = new Map<string, string>();

/** Why plugin `id`'s registration was skipped, or null if it registered fine (or was never
 * offered at all -- this only remembers an attempt `registerPlugin` saw and rejected). */
export function skippedPluginReason(id: string): string | null {
  return _skippedPlugins.get(id) ?? null;
}

/** Register (or reject a duplicate of) a plugin. Idempotent-by-id: a second
 * registration of the same id is ignored with a warning (mirrors the backend's
 * last/first-writer-wins registries). An out-of-`coreApiRange` plugin is skipped
 * with a visible warning and contributes no slots. */
export function registerPlugin(spec: PluginSpec): void {
  const id = spec.id?.trim();
  if (!id) {
    console.warn("[plugins] registerPlugin called without an id; ignored");
    return;
  }
  if (_registry.has(id)) {
    console.warn(`[plugins] duplicate plugin id "${id}"; ignoring the later registration`);
    return;
  }
  if (!versionSatisfies(PLUGIN_API_VERSION, spec.coreApiRange)) {
    const reason = `requires core API ${spec.coreApiRange}; this core is ${PLUGIN_API_VERSION}`;
    _skippedPlugins.set(id, reason);
    console.warn(`[plugins] plugin "${id}" ${reason} — skipped`);
    return;
  }

  const panels = [...(spec.panels ?? []), ...(spec.topBarButtons ?? [])].map((p) => ({
    ...p,
    id: namespaced(id, p.id),
  }));
  const sceneColorFields = (spec.sceneColorFields ?? []).map((f) => ({
    ...f,
    id: namespaced(id, f.id),
  }));
  const resultSidecarLoaders = (spec.resultSidecarLoaders ?? []).map((l) => ({
    ...l,
    id: namespaced(id, l.id),
  }));
  const renderableFileProviders = (spec.renderableFileProviders ?? []).map((r) => ({
    ...r,
    id: namespaced(id, r.id),
  }));
  const urlParamHandlers = spec.urlParamHandlers ?? [];
  const simulationProviders = (spec.simulationProviders ?? [])
    .filter((u) => {
      if (u?.providerId || u?.domain) return true;
      console.warn(
        `[plugins] plugin "${id}": simulation provider UI "${u?.id}" names neither a providerId nor a domain; ignored`,
      );
      return false;
    })
    .map((u) => ({ ...u, id: namespaced(id, u.id) }));
  const storageAssetTypes = (spec.storageAssetTypes ?? [])
    .filter((t) => {
      if (t?.id && t.label && typeof t.render === "function") return true;
      console.warn(`[plugins] plugin "${id}": storage asset type "${t?.id}" has no id, label or render; ignored`);
      return false;
    })
    .map((t) => ({ ...t, id: namespaced(id, t.id) }));
  // UI shells go to their own registry (core mounts exactly one), but are
  // registered here so a plugin still has ONE entry point: registerPlugin().
  const uiShellIds: string[] = [];
  for (const shell of spec.uiShells ?? []) {
    registerUiShell(shell, id);
    if (shell?.id) uiShellIds.push(shell.id);
  }
  const accessGate = accessGateOf(id, spec.access);
  if (accessGate) noteGatedRegistration();

  _registry.set(id, {
    id,
    version: spec.version ?? "0.0.0",
    coreApiRange: spec.coreApiRange,
    schemaVersion: spec.schemaVersion,
    apiNamespace: spec.apiNamespace ?? id,
    activationPredicate: spec.activationPredicate,
    panels,
    sceneColorFields,
    resultSidecarLoaders,
    renderableFileProviders,
    urlParamHandlers,
    simulationProviders,
    storageAssetTypes,
    // NOT namespaced, unlike panels and colour fields. A mode id is user-facing —
    // a panel writes `modes: ["capacity"]` and a shell may accept `?mode=capacity`
    // — so it has to be the word the author chose. Collisions are the same
    // first-writer-wins as everywhere else in this registry.
    modes: spec.modes ?? [],
    uiShellIds,
    accessGate,
  });

  // The same panels, in the panel registry's terms (see @/layout/pluginPanels).
  // Additive: the region hosts above still read `panels` directly.
  // Unavailable while disabled, or while the plugin's own activation predicate is
  // false (when the bootstrap gave a context to ask it with).
  const isUnavailable = () => {
    const p = _registry.get(id);
    if (!p || p.disabled || !isGateOpen(p.accessGate)) return true;
    if (!p.activationPredicate || !_contextFactory) return false;
    return !isActive(p, _contextFactory(id));
  };
  for (const slot of panels) registerPanel(panelSpecFromSlot(id, slot, isUnavailable), id);
}

let _contextFactory: ((pluginId: string) => AdaPluginContext) | null = null;

/**
 * Hand the registry a way to build a plugin's context outside a mounted host, so
 * a plugin's panels in the panel registry are unavailable while the plugin's own
 * activation predicate is false (a dormant plugin's panels are not placed or
 * listed). Called once by the bootstrap; without it only disabling counts.
 */
// What a plugin's activation predicate reads that core cannot watch -- its own results,
// say -- changes when the plugin says so. A placed panel re-asks its predicate then.
let _activationVersion = 0;
const _activationListeners = new Set<() => void>();

/** Tell core that what a plugin's activation predicate reads has changed (1.23.0), so a
 *  panel waiting on it ("Nothing to show here yet") asks again. Cheap; call it freely. */
export function notifyPluginActivationChanged(): void {
  _activationVersion += 1;
  for (const cb of [..._activationListeners]) cb();
}

export function subscribePluginActivation(cb: () => void): () => void {
  _activationListeners.add(cb);
  return () => _activationListeners.delete(cb);
}

export const pluginActivationVersion = (): number => _activationVersion;

export function setPluginContextFactory(factory: ((pluginId: string) => AdaPluginContext) | null): void {
  _contextFactory = factory;
}

/** All registered plugins in insertion order (test/introspection helper). */
export function getRegisteredPlugins(): RegisteredPlugin[] {
  return [..._registry.values()];
}

export function getPlugin(id: string): RegisteredPlugin | undefined {
  return _registry.get(id);
}

/** Clear the registry — for unit tests only. */
export function resetRegistry(): void {
  for (const id of _registry.keys()) removePanelsOwnedBy(id);
  _registry.clear();
}

/** Mark a plugin disabled for the session (called by core on a slot throw). */
export function disablePlugin(id: string, reason: string): void {
  const p = _registry.get(id);
  if (p && !p.disabled) {
    p.disabled = reason;
    console.error(`[plugins] plugin "${id}" disabled for this session: ${reason}`);
  }
}

function isActive(p: RegisteredPlugin, ctx: AdaPluginContext): boolean {
  if (p.disabled) return false;
  // A scope-gated plugin that is not turned on where the user is (1.41.0): every slot of it is hidden,
  // whatever its own predicate says. Core enforces it so a plugin cannot forget.
  if (!isGateOpen(p.accessGate)) return false;
  if (!p.activationPredicate) return true;
  try {
    return !!p.activationPredicate({ ...ctx, pluginId: p.id });
  } catch (err) {
    disablePlugin(p.id, `activationPredicate threw: ${String(err)}`);
    return false;
  }
}

/** Panels for a region, deterministically ordered by `(order ?? 0, id)`, filtered
 * by whole-plugin + per-slot activation predicates against the given ctx. Each
 * entry carries its owning `pluginId` so core can build a per-plugin ctx + wrap
 * the render in an ErrorBoundary keyed on the plugin. */
/**
 * Every mode contributed by an enabled plugin, in switcher order.
 *
 * Context-free: a shell needs this to build its mode switcher, which exists before
 * any model is loaded and long before a plugin context is worth constructing. So
 * `activationPredicate` is NOT consulted — a mode is a place you can go, not a
 * thing that comes and goes. A mode whose panels are all inactive is an empty
 * mode, which is a smaller failure than a switcher button that appears and
 * disappears under the pointer.
 */
export function getPluginModes(): Array<{ pluginId: string; mode: PluginModeSpec }> {
  const out: Array<{ pluginId: string; mode: PluginModeSpec; order: number }> = [];
  for (const p of _registry.values()) {
    if (p.disabled || !isGateOpen(p.accessGate)) continue;
    for (const mode of p.modes) {
      if (!mode?.id) continue;
      out.push({ pluginId: p.id, mode, order: mode.order ?? 0 });
    }
  }
  out.sort((a, b) => a.order - b.order || a.mode.id.localeCompare(b.mode.id));
  return out.map(({ pluginId, mode }) => ({ pluginId, mode }));
}

export function getPanelsForRegion(
  region: PluginRegion,
  ctx: AdaPluginContext,
  opts: { includePlacedElsewhere?: boolean } = {},
): Array<{ pluginId: string; panel: PanelSlot }> {
  const out: Array<{ pluginId: string; panel: PanelSlot; order: number }> = [];
  for (const p of _registry.values()) {
    const pctx: AdaPluginContext = { ...ctx, pluginId: p.id };
    if (!isActive(p, pctx)) continue;
    for (const panel of p.panels) {
      if (panel.region !== region) continue;
      // Shown by the layout in a group or window of its own, not in its region
      // (its top-bar button stays: `includePlacedElsewhere`).
      if (!opts.includePlacedElsewhere && isPlacedElsewhere(panel.id)) continue;
      if (panel.activationPredicate) {
        try {
          if (!panel.activationPredicate(pctx)) continue;
        } catch (err) {
          disablePlugin(p.id, `panel "${panel.id}" activationPredicate threw: ${String(err)}`);
          break;
        }
      }
      out.push({ pluginId: p.id, panel, order: panel.order ?? 0 });
    }
  }
  out.sort((a, b) => (a.order - b.order) || a.panel.id.localeCompare(b.panel.id));
  return out.map(({ pluginId, panel }) => ({ pluginId, panel }));
}

/** One plugin-contributed Simulation tab. */
export interface SimulationTabEntry {
  pluginId: string;
  panel: PanelSlot;
  asTab: NonNullable<PanelSlot["asTab"]>;
}

/** `fem-sidebar` panels that opt into a Simulation tab (carry `asTab`), filtered
 * by activation exactly like `getPanelsForRegion` and ordered by
 * `(asTab.order ?? 0, id)`. Core appends these after the built-in "animation"
 * tab; each carries its owning `pluginId` so core can build a per-plugin ctx and
 * ErrorBoundary-wrap the mount. Empty when no plugin advertises a tab (the panel
 * then looks byte-identical to the pre-plugin Simulation panel). */
export function getSimulationTabs(ctx: AdaPluginContext): SimulationTabEntry[] {
  const entries = getPanelsForRegion("fem-sidebar", ctx)
    .filter(({ panel }) => !!panel.asTab)
    .map(({ pluginId, panel }) => ({ pluginId, panel, asTab: panel.asTab! }));
  entries.sort(
    (a, b) =>
      (a.asTab.order ?? 0) - (b.asTab.order ?? 0) ||
      a.panel.id.localeCompare(b.panel.id),
  );
  return entries;
}

/** Resolve a single Simulation tab by panel id, IGNORING activation predicates.
 * The forced-tab hosts (the "open in new window" follower and the maximized
 * window) mount one specific plugin panel by id; those hosts are canvas-less and
 * load only result sidecars, so the plugin's activation predicate (which may key
 * off a loaded mesh) can be false even though the panel's own data is present.
 * Returns null only when no plugin registers a `fem-sidebar` `asTab` panel with
 * that id at all. */
export function findSimulationTabById(panelId: string): SimulationTabEntry | null {
  for (const p of _registry.values()) {
    if (!isGateOpen(p.accessGate)) continue;
    for (const panel of p.panels) {
      if (panel.region === "fem-sidebar" && panel.asTab && panel.id === panelId) {
        return { pluginId: p.id, panel, asTab: panel.asTab };
      }
    }
  }
  return null;
}

/** `connection-builder` panels (1.26.0): a plugin's tabs in the connection builder panel,
 * filtered by activation exactly like `getPanelsForRegion` and ordered by
 * `(asTab.order ?? order ?? 0, id)`. Core appends these after the builder's own tab. Every
 * panel of the region is a tab; one without `asTab` is labelled by its `title`, else its id.
 * Empty when no plugin has one (the panel then has no tab strip, as before the region). */
export function getConnectionBuilderTabs(ctx: AdaPluginContext): SimulationTabEntry[] {
  const entries = getPanelsForRegion("connection-builder", ctx).map(({ pluginId, panel }) => ({
    pluginId,
    panel,
    asTab: panel.asTab ?? { label: panel.title ?? panel.id, order: panel.order },
  }));
  entries.sort(
    (a, b) =>
      (a.asTab.order ?? a.panel.order ?? 0) - (b.asTab.order ?? b.panel.order ?? 0) ||
      a.panel.id.localeCompare(b.panel.id),
  );
  return entries;
}

/** `scene-info` panels with `asTab` (1.33.0): a plugin's tabs of the Scene panel, filtered by
 * activation exactly like `getPanelsForRegion` and ordered by `(asTab.order ?? 0, id)`. Core's
 * Scene panel draws these in its strip after its own groups (Model, View, Measure, Tools). A
 * `scene-info` panel without `asTab` is not one of them. Empty when no plugin has an active one
 * (the strip is then core's groups only, as before). */
export function getSceneTabs(ctx: AdaPluginContext): SimulationTabEntry[] {
  const entries = getPanelsForRegion("scene-info", ctx)
    .filter(({ panel }) => !!panel.asTab)
    .map(({ pluginId, panel }) => ({ pluginId, panel, asTab: panel.asTab! }));
  entries.sort(
    (a, b) => (a.asTab.order ?? 0) - (b.asTab.order ?? 0) || a.panel.id.localeCompare(b.panel.id),
  );
  return entries;
}

/** One plugin-contributed section of the Review tab. */
export interface JointReviewSectionEntry {
  pluginId: string;
  panel: PanelSlot;
  /** What heads the section: the panel's `title`, else its id. */
  title: string;
}

/** `joint-review` panels (1.29.0): a plugin's sections of the Connections panel's Review tab,
 * filtered by activation exactly like `getPanelsForRegion` and ordered by `(order ?? 0, id)`.
 * Core renders these after its own sections (the produced and the identified joints). Empty when
 * no plugin has an active one (the tab then shows core's sections only, as before the region). */
export function getJointReviewSections(ctx: AdaPluginContext): JointReviewSectionEntry[] {
  return getPanelsForRegion("joint-review", ctx).map(({ pluginId, panel }) => ({
    pluginId,
    panel,
    title: panel.title ?? panel.asTab?.label ?? panel.id,
  }));
}

/** Whether a plugin that is not disabled has a `connection-builder` panel at all. Asked where
 * there is no plugin context to ask the activation predicates with (a panel's `available`): the
 * connections panel is offered where the builder is, and wherever a plugin has a tab for it. */
export function hasConnectionBuilderTabs(): boolean {
  for (const p of _registry.values()) {
    if (p.disabled || !isGateOpen(p.accessGate)) continue;
    if (p.panels.some((panel) => panel.region === "connection-builder")) return true;
  }
  return false;
}

/** One plugin-contributed admin tab. */
export interface AdminTabEntry {
  pluginId: string;
  panel: PanelSlot;
  label: string;
  /** The core Admin tab this one takes the place of (`asTab.supersedes`), if any. */
  supersedes?: string;
}

/** `admin` panels, filtered by activation exactly like `getPanelsForRegion` and
 * ordered by `(order ?? 0, id)`. Core appends these after the built-in admin
 * tabs; each carries its owning `pluginId` so core can build a per-plugin ctx and
 * ErrorBoundary-wrap the mount. Empty when no plugin advertises an admin tab (the
 * page then looks byte-identical to the pre-plugin admin page). */
export function getAdminTabs(ctx: AdaPluginContext): AdminTabEntry[] {
  return getPanelsForRegion("admin", ctx).map(({ pluginId, panel }) => ({
    pluginId,
    panel,
    label: panel.asTab?.label ?? panel.id,
    ...(panel.asTab?.supersedes ? { supersedes: panel.asTab.supersedes } : {}),
  }));
}

/** Color-field providers available under the given ctx, ordered by `id`. */
export function getSceneColorFieldProviders(
  ctx: AdaPluginContext,
): Array<{ pluginId: string; provider: SceneColorFieldProvider }> {
  const out: Array<{ pluginId: string; provider: SceneColorFieldProvider }> = [];
  for (const p of _registry.values()) {
    const pctx: AdaPluginContext = { ...ctx, pluginId: p.id };
    if (!isActive(p, pctx)) continue;
    for (const provider of p.sceneColorFields) {
      if (provider.available) {
        try {
          if (!provider.available(pctx)) continue;
        } catch (err) {
          disablePlugin(p.id, `colorField "${provider.id}" available() threw: ${String(err)}`);
          break;
        }
      }
      out.push({ pluginId: p.id, provider });
    }
  }
  out.sort((a, b) => a.provider.id.localeCompare(b.provider.id));
  return out;
}

/** All sidecar loaders across active plugins (order = insertion). */
export function getResultSidecarLoaders(
  ctx: AdaPluginContext,
): Array<{ pluginId: string; loader: ResultSidecarLoader }> {
  const out: Array<{ pluginId: string; loader: ResultSidecarLoader }> = [];
  for (const p of _registry.values()) {
    const pctx: AdaPluginContext = { ...ctx, pluginId: p.id };
    if (!isActive(p, pctx)) continue;
    for (const loader of p.resultSidecarLoaders) out.push({ pluginId: p.id, loader });
  }
  return out;
}

/**
 * Does ANY enabled plugin claim it can render this key?
 *
 * CONTEXT-FREE, and that is the whole reason it exists next to
 * `getRenderableFileProviders` rather than being expressed through it. The
 * caller is core's file-kind predicate: it runs per file over a whole listing,
 * during render, in modules (`@/utils/scene/fileKinds`) that are deliberately
 * free of stores and scene state. Building an `AdaPluginContext` there — which
 * reaches into the mounted viewer's runtime — to answer a question about a
 * string would invert that dependency for no gain.
 *
 * So `activationPredicate` is NOT consulted here, for the same reason
 * `getPluginModes` does not consult it: what a plugin CAN render is a property
 * of the plugin, not of the current scene. A file that appears and disappears
 * from the storage list as the scene changes underneath it would be a worse
 * failure than offering one file whose provider then declines. `open` runs the
 * real, context-filtered resolution.
 *
 * A throwing `claims` disables its plugin for the session (failure isolation,
 * Decision 4) and is treated as "does not claim" — a predicate that cannot
 * answer must not make every file in the scope unopenable.
 */
export function isRenderableByPlugin(key: string): boolean {
  for (const p of _registry.values()) {
    if (p.disabled || !isGateOpen(p.accessGate)) continue;
    for (const provider of p.renderableFileProviders) {
      try {
        if (provider.claims(key)) return true;
      } catch (err) {
        disablePlugin(p.id, `renderable provider "${provider.id}" claims() threw: ${String(err)}`);
        break;
      }
    }
  }
  return false;
}

/** Renderable-file providers across active plugins, ordered by `(order ?? 0,
 * id)`. Unlike `isRenderableByPlugin` this DOES honour activation predicates:
 * there is a context by the time a file is actually being opened, and a plugin
 * that says it is inactive should not be handed work. */
export function getRenderableFileProviders(
  ctx: AdaPluginContext,
): Array<{ pluginId: string; provider: RenderableFileProvider }> {
  const out: Array<{ pluginId: string; provider: RenderableFileProvider; order: number }> = [];
  for (const p of _registry.values()) {
    const pctx: AdaPluginContext = { ...ctx, pluginId: p.id };
    if (!isActive(p, pctx)) continue;
    for (const provider of p.renderableFileProviders) {
      out.push({ pluginId: p.id, provider, order: provider.order ?? 0 });
    }
  }
  out.sort((a, b) => a.order - b.order || a.provider.id.localeCompare(b.provider.id));
  return out.map(({ pluginId, provider }) => ({ pluginId, provider }));
}

/** All url-param handlers across active plugins (order = insertion). */
export function getUrlParamHandlers(
  ctx: AdaPluginContext,
): Array<{ pluginId: string; handler: UrlParamHandler }> {
  const out: Array<{ pluginId: string; handler: UrlParamHandler }> = [];
  for (const p of _registry.values()) {
    const pctx: AdaPluginContext = { ...ctx, pluginId: p.id };
    if (!isActive(p, pctx)) continue;
    for (const handler of p.urlParamHandlers) out.push({ pluginId: p.id, handler });
  }
  return out;
}

/**
 * The storage asset types of the active plugins that the scope has, ordered by `(order ?? 0, id)`.
 * Activation predicates are honoured, and each type's own `available`. A throwing `available`
 * disables its plugin for the session, as every other predicate of this registry does.
 */
export function getStorageAssetTypes(
  ctx: AdaPluginContext,
  args: StorageAssetTypeArgs,
): Array<{ pluginId: string; type: StorageAssetType }> {
  const out: Array<{ pluginId: string; type: StorageAssetType; order: number }> = [];
  for (const p of _registry.values()) {
    const pctx: AdaPluginContext = { ...ctx, pluginId: p.id };
    if (!isActive(p, pctx)) continue;
    for (const type of p.storageAssetTypes) {
      try {
        if (type.available && !type.available(pctx, args)) continue;
      } catch (err) {
        disablePlugin(p.id, `storage asset type "${type.id}" available() threw: ${String(err)}`);
        break;
      }
      out.push({ pluginId: p.id, type, order: type.order ?? 0 });
    }
  }
  out.sort((a, b) => a.order - b.order || a.type.id.localeCompare(b.type.id));
  return out.map(({ pluginId, type }) => ({ pluginId, type }));
}

/** One capability of the simulation seam, resolved for a provider. */
export interface ResolvedSimulationUi {
  pluginId: string;
  ui: SimulationProviderUi;
}

/**
 * The plugin UI for one simulation provider: who renders its parameter form and who opens its
 * results, each resolved on its own -- one plugin may supply the form for a provider while
 * another opens every result of its domain. `null` for either means core's own (the form from
 * the JSON Schema, the artefacts as downloads).
 *
 * A provider-id match beats a domain match; then `order`, then id. Activation predicates are
 * honoured, as for the other slots a context is at hand for.
 */
export function resolveSimulationProviderUi(
  ctx: AdaPluginContext,
  provider: { id: string; domain: string },
): {
  parameters: ResolvedSimulationUi | null;
  openResult: ResolvedSimulationUi | null;
  /** The mode the provider's runs belong to (`SimulationProviderUi.mode`, 1.34.0); null for none. */
  mode: string | null;
} {
  const matches: Array<ResolvedSimulationUi & { rank: number; order: number }> = [];
  for (const p of _registry.values()) {
    if (!isActive(p, { ...ctx, pluginId: p.id })) continue;
    for (const ui of p.simulationProviders) {
      // An entry naming both must match both; the provider id is what makes it specific.
      if (ui.providerId && ui.providerId !== provider.id) continue;
      if (ui.domain && ui.domain !== provider.domain) continue;
      matches.push({ pluginId: p.id, ui, rank: ui.providerId ? 0 : 1, order: ui.order ?? 0 });
    }
  }
  matches.sort((a, b) => a.rank - b.rank || a.order - b.order || a.ui.id.localeCompare(b.ui.id));
  const pick = (has: (ui: SimulationProviderUi) => boolean): ResolvedSimulationUi | null => {
    const m = matches.find((x) => has(x.ui));
    return m ? { pluginId: m.pluginId, ui: m.ui } : null;
  };
  return {
    parameters: pick((ui) => typeof ui.renderParameters === "function"),
    openResult: pick((ui) => typeof ui.openResult === "function"),
    mode: pick((ui) => typeof ui.mode === "string" && ui.mode !== "")?.ui.mode ?? null,
  };
}

// Re-export the range checker so tooling / tests can reuse the exact grammar.
export { versionSatisfies as _versionSatisfies };
