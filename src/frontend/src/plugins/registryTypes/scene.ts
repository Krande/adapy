// The plugin API's scene handle (`AdaPluginContext.scene`) and the overlays, layers, images and
// models it draws. Types only: part of the plugin API `../registry` versions and re-exports.

import type { ColorScale } from "@/utils/colorScale";
import type { ScenePickOptions, ScenePickSession } from "../scenePicks";
import type { SceneHighlight, SceneHighlightOptions, SceneHighlightRef } from "../sceneHighlights";
import type { PlaceBoxOptions, PlacedBox } from "../sceneBox";
import type { PlaceCameraOptions, PlacedCamera } from "../sceneCamera";
import type { SceneContactAnswer, SceneContactOptions, SceneObjectRef } from "../sceneContact";
import type { SelectedObjectBox } from "@/viewport/api/viewportApi";
import type { BuilderRefProvider } from "@/state/cellbuilder/refsSlice";

/** Values a color-field provider returns for core to paint + legend. */
export interface SceneColorFieldResult {
  // Per-entity scalar values. A typed array (index-aligned to the mesh) or a
  // Map keyed by entity id — the same two shapes the FEA paint path accepts.
  values: Float32Array | Map<string, number>;
  range: [number, number];
  // Optional explicit colour mapper; when omitted core uses the active colormap.
  colorFor?: (v: number) => [number, number, number];
}

/** sRGB, as CSS: "#ffaa00", or [r, g, b] in 0..1. */
export type SceneColor = string | readonly [number, number, number];

/** Something core drew for a plugin; `remove` takes it out of the scene. (1.30.0) A clear of the
 *  scene takes it out too (see `SceneHandle.onSceneCleared`). Once taken out, by either, the handle
 *  stays safe to call: every call does nothing, `remove` again included, and nothing is drawn again.
 *  To draw it again after a clear, make a new one. */
export interface SceneOverlay {
  remove: () => void;
}

/** (1.30.0) A clear of the scene, as `SceneHandle.onSceneCleared` tells it. */
export interface SceneCleared {
  // Who asked, in a few words ("scope change", "replace", "gallery", ...); null when nobody said.
  // For a log, not to branch on: the words may change.
  reason: string | null;
  // A load is putting a model in place of what was cleared (a file opened over it, a plugin's
  // `loadModel` with placement "replace", a renderer switch handing the models over).
  replacing: boolean;
  // Whether the plugins' overlays went with it: those of `addLines`, `addLabels`,
  // `addElementOutlines`, `paintFeaElements`, `addLineLayer`, `addPointLayer` and `addImage`. True
  // for every clear but a replace, which leaves them (those pinned to an FEA result still go with it).
  overlaysRemoved: boolean;
}

/** (1.33.0) Options of `SceneHandle.loadSavedGroup`. */
export interface SceneGroupLoadOptions {
  // Each stage of the load, in a few words ("loading 3 of 7", ...): for a progress line, not to
  // branch on.
  onStage?: (stage: string) => void;
}

/** (1.33.0) What `SceneHandle.loadSavedGroup` did. Plain data: members are named as the Scene panel
 *  names them. */
export interface SceneGroupLoad {
  groupId: string;
  groupName: string;
  // Models put in the scene by this call: one per member loaded alone, one per document loaded whole.
  loaded: number;
  // Documents already in the scene, left as they were.
  already: number;
  // Objects hidden in the documents that had to be loaded whole, so only the members show.
  hidden: number;
  // What could not be loaded: the document, its members, and why.
  failed: { source: string; members: string[]; reason: string }[];
  // Objects selected afterwards.
  selected: number;
  // Members loaded but not found in their model.
  notFound: string[];
  // The camera was moved to frame the members (the scene was empty before).
  framed: boolean;
  // (1.33.0) The box round what was selected afterwards -- the group's members as drawn -- in the
  // scene's own coordinates (those `placeBox` takes and gives: world less the scene's offset); null
  // when nothing of the group draws. For a plugin that places something in or over the group.
  bounds: SceneBox | null;
  // The outcome in one line, as the Scene panel shows it; "warn" when something was not loaded or found.
  text: string;
  tone: "info" | "warn";
}

/** The coordinates an overlay's points are in. "fea" (the default): the FEA model's own while one
 *  is loaded (the active FEA mesh's local frame, which core recentres), the viewport's world
 *  otherwise; what is drawn so goes with that FEA result. "world": the viewport's world whether an
 *  FEA model is loaded or not -- no FEA matrix applied, and kept while results come and go -- for
 *  a plugin that places its points itself (from the scene's own translation, say). Additive: an
 *  older core draws every overlay as "fea", so a plugin reads `SceneHandle.overlayFrames` first. */
export type SceneOverlayFrame = "fea" | "world";

/** Line segments in the FEA model's coordinates (world coordinates without an FEA model, or with
 *  `frame: "world"`). */
export interface SceneLines {
  // 6 numbers per segment: x0, y0, z0, x1, y1, z1.
  segments: Float32Array | readonly number[];
  // One colour for all, or `colors`: 3 numbers (sRGB, 0..1) per segment.
  color?: SceneColor;
  colors?: Float32Array | readonly number[];
  widthPx?: number; // default 2
  dashed?: { dash: number; gap: number }; // in model units
  opacity?: number; // 0..1; default 1
  // Drawn over the model instead of hidden behind it (a selection behind a deck is still where
  // it is). Of several, the one added last draws on top.
  throughModel?: boolean;
  frame?: SceneOverlayFrame; // what `segments` are in; default "fea"
}

/** The outline of FEA elements' faces: the edges no two of them share, following the warp. */
export interface SceneElementOutline {
  elements: Iterable<number>; // element labels of the active FEA mesh
  color?: SceneColor; // default white
  widthPx?: number; // default 2
  dashed?: { dash: number; gap: number }; // in model units
  opacity?: number; // 0..1; default 1
  throughModel?: boolean; // as on `SceneLines`
}

/** A screen-space label pinned to a point (FEA model coordinates, as `SceneLines`). */
export interface SceneLabel {
  // Where it is pinned: a point, or `atElements`, the centre of those FEA elements' faces, which
  // moves with the warp. One of the two.
  position?: readonly [number, number, number];
  atElements?: Iterable<number>;
  // Several: a line each, the first bold.
  text: string | readonly string[];
  color?: string; // text, CSS; default dark slate
  background?: string; // CSS; none by default
  border?: string; // CSS outline around the background; none by default
  shape?: "rect" | "rounded" | "circle";
  // "center" (default) centres it on the point; "above-right" puts its lower-left corner just
  // above it, so it does not cover what it names.
  anchor?: "center" | "above-right";
}

export interface SceneLabelOptions {
  heightPx?: number; // on-screen height, CSS px; default 18
  // What the labels' `position`s are in (`SceneOverlayFrame`); default "fea". A label `atElements`
  // stays on its elements either way.
  frame?: SceneOverlayFrame;
}

/** Colours for elements of the active FEA mesh, drawn over the model and following its warp. */
export interface SceneElementPaint {
  colors: ReadonlyMap<number, SceneColor>; // element label -> colour
  // Colour for elements in `only` (or every element, without `only`) that `colors` leaves out;
  // omitted / null: those are not drawn.
  neutral?: SceneColor | null;
  only?: Iterable<number>;
  // Which of the FEA model's meshes: "model" (default), its shells and lines as drawn, or
  // "beamSolids", the swept beam sections when they are shown (same element labels).
  on?: "model" | "beamSolids";
}

// ── Layers whose data changes over time (1.18.0) ──────────────────────────────
//
// Coordinates are the model's own: those of the loaded model's file (the recording's frame), z-up,
// whatever the viewer does to place the model. The three.js viewport recentres what it loads, and
// core moves these layers by the same offset, again whenever the offset changes (a model loaded
// later); the three.js-free viewport draws both where the file puts them. So a point given at a
// model coordinate is drawn on that point of the model, on either viewport. (`addLines` and the
// other 1.9.0 verbs are unchanged: the FEA model's coordinates when one is loaded, the viewport's
// world otherwise.) A handle draws in the viewport that was on screen when it was made. Arrays handed in are read during the call and not kept, so one buffer
// can be filled and handed over again every frame.

/** A row of core's Layers panel. Several things drawn with the same `id` are one row. */
export interface SceneLayerRef {
  id: string; // unique within the plugin
  label: string;
  group?: string; // rows with the same group are listed together
  // How the row starts: its switch and its slider, when the user has not left a choice for this
  // id in the browser (a stored choice wins). The first thing drawn in a row decides; default on
  // and fully opaque. This is the ROW's look, the user's to change. A spec's own `visible` and
  // `opacity` (and `setLook`) are the plugin's, a second factor: a thing is drawn when both say
  // so, at the product of the two opacities.
  visible?: boolean;
  opacity?: number; // 0..1
}

/** What changes of a drawn thing without making it again. A member left out stays as it is. */
export interface SceneLayerLook {
  visible?: boolean;
  opacity?: number; // 0..1
}

export interface SceneLineLayerSpec {
  // What it draws to begin with (either may be empty or left out): `segments`, 6 numbers each
  // (x0, y0, z0, x1, y1, z1), or `polyline`, 3 numbers per vertex of one open line.
  segments?: Float32Array | readonly number[];
  polyline?: Float32Array | readonly number[];
  color?: SceneColor; // default white
  widthPx?: number; // default 2
  opacity?: number; // 0..1; default 1
  visible?: boolean; // default true
  throughModel?: boolean; // drawn over the model instead of hidden behind it
  layer?: SceneLayerRef; // a row in the Layers panel
}

export interface SceneLineLayer extends SceneOverlay {
  // Replace what it draws with `count` segments (all of `segments` when left out). Any number of
  // them: what the viewport holds is reused while they fit.
  setSegments: (segments: Float32Array, count?: number) => void;
  // The same from the vertices of one open line: `count` vertices, 3 numbers each.
  setPolyline: (points: Float32Array, count?: number) => void;
  setLook: (look: SceneLayerLook & { color?: SceneColor }) => void;
}

export interface ScenePointLayerSpec {
  positions?: Float32Array | readonly number[]; // 3 numbers per point; may be empty or left out
  // A colour per point (sRGB 0..1, 3 numbers each) instead of `color`. Decided here: a layer made
  // without them takes none later.
  colors?: Float32Array | readonly number[];
  color?: SceneColor; // default white
  sizePx?: number; // the diameter; default 6
  opacity?: number;
  visible?: boolean;
  throughModel?: boolean;
  layer?: SceneLayerRef;
}

export interface ScenePointLayer extends SceneOverlay {
  // Replace the points with `count` of them (all of `positions` when left out), and their colours
  // when the layer was made with colours.
  setPoints: (positions: Float32Array, count?: number, colors?: Float32Array) => void;
  setLook: (look: SceneLayerLook & { color?: SceneColor }) => void;
}

/** Where an image lies: from `origin` along `u` (its rows) and `v` (across them). */
export interface SceneImageRect {
  origin: readonly [number, number, number];
  u: readonly [number, number, number]; // the whole width
  v: readonly [number, number, number]; // the whole height
}

export interface SceneImageSpec extends SceneImageRect {
  width: number; // pixels per row
  height: number; // rows
  // RGBA, 4 bytes per pixel, sRGB, straight alpha. Row 0 lies on the edge at the origin that runs
  // along `u`, column 0 on the edge at the origin that runs along `v`: pixel (column i, row j) covers
  // origin + (i..i+1)/width*u + (j..j+1)/height*v. With the origin at the rectangle's least x and y,
  // `u` along +x and `v` along +y, that is row 0 on the min-y edge and column 0 on the min-x edge.
  // Data stored top row first: give the top-left corner as origin and `v` pointing down.
  pixels: Uint8Array | Uint8ClampedArray;
  opacity?: number; // times each pixel's alpha; default 1
  visible?: boolean;
  throughModel?: boolean;
  // Each pixel a flat square, not blended into its neighbours: for a grid of cells.
  nearest?: boolean;
  layer?: SceneLayerRef;
}

export interface SceneImage extends SceneOverlay {
  // New pixels, written in place when the size is the one it has; `width` and `height` change it.
  setPixels: (pixels: Uint8Array | Uint8ClampedArray, width?: number, height?: number) => void;
  setRect: (rect: SceneImageRect) => void;
  setLook: (look: SceneLayerLook) => void;
  // Why the viewport on screen does not draw it at the size it has now, in words for the user;
  // null when it is drawn, and (1.30.0) once it is removed.
  unavailable: () => string | null;
}

/** A GLB to load as the scene's model. One of `bytes` and `url`. */
export interface SceneModelSource {
  bytes?: Uint8Array | ArrayBuffer;
  url?: string;
  // The name the model is loaded under: its identity, and what `unloadModel` takes.
  sourceName: string;
  // What the model is called to a person: its root row in the Scene tree. Left out, the model's
  // own root name, else `sourceName`.
  displayName?: string;
  // "replace" (default) shows it instead of what is loaded; "overlay" beside it.
  placement?: "replace" | "overlay";
  // The up axis of the file's own coordinates; "z" (default) or "y" (the glTF convention). Read by
  // the three.js viewport; the three.js-free one draws the file as it is.
  sourceUpAxis?: "z" | "y";
  // (1.20.0) The model's nodes are placed by the plugin (`poseModel`) instead of by an animation
  // of its own. Needed for `poseModel` to find its nodes on the three.js-free viewport, which
  // otherwise merges them; an animation the file has is then not played there.
  posable?: boolean;
  // (1.25.0) Leave the camera where it is instead of framing the model (auto-fit), on both
  // viewports: for the same thing loaded again, so the view the user has is kept.
  keepCamera?: boolean;
}

/** (1.20.0) The named nodes of a loaded model, placed by the plugin. See `SceneHandle.poseModel`. */
export interface SceneModelPose {
  // Put each node where its matrix says. `matrices` holds sixteen numbers per name, in the order
  // the names were given: the node's place in the model's own coordinates (those of its file),
  // column-major as in glTF. What hangs on a node in the file moves with it. A matrix of zeros
  // hides the node. The last placement is kept and applied again to a model that is loaded under
  // the same name later, or when the viewport is switched. The array is read during the call
  // and not kept.
  place: (matrices: Float32Array) => void;
  // Per name: whether the model on screen has a node of that name that can be placed. Null while
  // no such model is on screen.
  found: () => readonly boolean[] | null;
  // Stop placing. The model stays as it was last placed.
  remove: () => void;
}

/** A manifest-relative byte/JSON fetcher handed to sidecar loaders. */
export interface SidecarFetcher {
  json: (relKey: string) => Promise<unknown>;
  bytes: (relKey: string, range?: { start: number; end: number }) => Promise<ArrayBuffer>;
  url: (relKey: string) => string;
}

/** Owned-object scene handle: every plugin Object3D is added through this so
 * core's helper-exclusion (zoomToAll), isolate, and model-clear can treat plugin
 * resources uniformly by owner. Kept structural (`unknown` object type) so this
 * module needs no `three` import. */
export interface SceneHandle {
  /** @deprecated A raw three.js object draws only as the renderer in use happens to treat it; use
   *  `addLines` / `addLabels` / `paintFeaElements`, or ask core for the verb you need. */
  add: (owner: string, obj: unknown) => void;
  // Removes `obj`, or everything `owner` added (by `add` and the overlay verbs below).
  remove: (owner: string, obj?: unknown) => void;
  requestRender: () => void;
  // Route a named color field through core's paint + legend path
  // (applyField / colorLegendStore). Core owns the single active-field arbiter.
  paintField: (fieldId: string, result: SceneColorFieldResult) => void;
  // The active FEA mesh (a custom-batch mesh with per-element ``drawRanges``), or
  // null when no FEA model is loaded. Lets a result plugin drive element-level
  // scene ops (isolate / highlight / attach overlays) off the same mesh core
  // deforms. Structural ``unknown`` — no three import in this dependency-free core.
  /** @deprecated Reaches into the FEA mesh's internals; use `paintFeaElements`,
   *  `isolateFeaElements`, `hideFeaElements` and the selection verbs. */
  getActiveFeaMesh: () => unknown | null;
  // Draw-range ids (per-element selection) currently highlighted on the active
  // FEA mesh, or an empty array when nothing is selected / no FEA model is
  // loaded. Same identity core's own selection highlight uses, so a plugin
  // drawing an opaque overlay on top of the mesh can mirror the selection
  // colour instead of hiding it. Plain string ids — no three import, names no
  // plugin.
  getSelectedFeaRangeIds: () => string[];
  // Drive core's per-element selection on the active FEA mesh from a set of
  // draw-range ids — writes the SAME selection store a scene click writes, so the
  // highlight uses the exact selection colour + CustomBatchedMesh path as
  // click-select. A plugin listing results should call this (instead of painting
  // its own overlay) so list-selection and click-selection look identical.
  // ``additive`` false (default) replaces the selection; true unions. No-op when
  // no FEA model is loaded. Plain string ids — no three import, names no plugin.
  setSelectedFeaRanges: (rangeIds: string[], additive?: boolean) => void;
  // Load a GLB/glTF from an arbitrary URL and overlay it in the scene, the same
  // way core's own storage-browser load does — a plugin sourcing geometry from
  // somewhere core knows nothing about (an external catalog, a signed URL) has no
  // other way in: `add` takes an already-built Object3D, and core's loaders all
  // resolve a key under a viewer scope. Resolves once the model is in the scene.
  //
  // `sourceName` is the identity the model is registered under (defaults to the
  // URL's filename) and the handle `unloadModel` takes. `headers` are passed to
  // the loader for a URL that needs auth; omit for an already-signed one.
  // `translate` left out places the model exactly as core's storage-browser load
  // places a file (the loader's own overlay rule): it lands in the recentering
  // frame of the models on screen, or recentres on its own box when there is no
  // frame to join. `true` asks for the scene's last frame even where the loader
  // would start a fresh one; `false` re-derives the frame from this model's box.
  //
  // `sourceUpAxis` names the up axis of the file's OWN coordinates. It defaults
  // to "z", meaning the content already matches this viewer's Z-up world — what
  // adapy's own exports carry. Pass "y" for a glTF that follows the glTF 2.0
  // spec's Y-up convention (most third-party producers), and core rotates it
  // upright on load instead of laying it on its side. The rotation is applied
  // before the recentering frame is measured, so it composes correctly with
  // `translate` and leaves a "y" model sharing one frame with a "z" one.
  //
  // `displayName` is what the model is called to a person -- its root row in the Scene tree.
  // Defaults to the model's own root name, else to `sourceName`; the tree can be switched to show
  // the unique `sourceName` instead.
  loadModelFromUrl: (
    owner: string,
    url: string,
    opts?: {
      sourceName?: string;
      displayName?: string;
      headers?: Record<string, string>;
      translate?: boolean;
      sourceUpAxis?: "z" | "y";
    },
  ) => Promise<void>;
  // (1.18.0) Load a GLB from bytes or a URL as the scene's model, through core's own loader: on
  // whichever viewport is on screen, where `loadModelFromUrl` builds a three.js scene only. A model
  // with node animation becomes a track of the playback clock. Resolves when the viewport has it.
  loadModel: (owner: string, source: SceneModelSource) => Promise<void>;
  // (1.20.0) The nodes called `names` (as the file names them) of the model loaded as
  // `sourceName`, for the plugin to place: a rig that follows something still going on. Load the
  // model with `posable`. The model need not be loaded yet; `scene.remove(owner)` stops placing.
  poseModel: (owner: string, sourceName: string, names: readonly string[]) => SceneModelPose;
  // Remove a model previously loaded through `loadModelFromUrl` (or any source
  // registered under that name), disposing its GPU resources. No-op when the
  // name is not loaded.
  unloadModel: (sourceName: string) => void;
  // Empty the scene before showing something of the plugin's own (a replay): every loaded model,
  // and what core drew over them (the connection builder's member axes and weld labels, a clash
  // run's markers, an FEA session), as "clear the scene" does. (1.30.0) The overlays every plugin
  // drew through the verbs below (`addLines` ... `addImage`) go with it, as with every clear but a
  // replace (see `SceneCleared.overlaysRemoved`); three.js objects added with `add` stay theirs to
  // remove. Additive and optional: an older core has no `clearScene`, so ask for it before calling it.
  clearScene?: () => Promise<void>;
  // (1.30.0) Call `listener` after each clear of the scene, whatever asked for it (the user's Clear
  // or Remove all, a scope switch, a load that replaces the scene, a plugin's `clearScene`), once
  // per clear: for a plugin to put back its own state, such as handles to overlays the clear took
  // (they do nothing now) or what it held of the models that went. Returns the function that stops
  // it. Additive: an older core has no `onSceneCleared`, so a plugin asks for it first.
  onSceneCleared: (listener: (cleared: SceneCleared) => void) => () => void;
  // (1.33.0) The Scene panel's "Load into scene" for the saved group `id` of the current scope: its
  // members put in the scene from what is already published or stored (nothing is requested of a
  // provider), the rest of a document loaded whole hidden, and the group selected. For a plugin
  // whose view follows a saved group (one that draws it, say). Resolves what was done
  // (`SceneGroupLoad`), a member that could not be loaded included; rejects when there is no scope
  // or no saved group `id` in it. `onStage` is told each stage, in words. Additive: an older core
  // has no `loadSavedGroup`, so a plugin asks for it first.
  loadSavedGroup: (id: string, opts?: SceneGroupLoadOptions) => Promise<SceneGroupLoad>;

  // ── Renderer-neutral overlays (1.9.0). Core builds and owns the scene objects; they draw
  // the same under three.js and the WebGPU renderer, move and clip with the model, and go
  // with `remove(owner)`. Coordinates are the FEA model's own when one is loaded. ──
  addLines: (owner: string, lines: SceneLines) => SceneOverlay;
  addLabels: (owner: string, labels: SceneLabel[], opts?: SceneLabelOptions) => SceneOverlay;
  // Whether an FEA model is loaded (the frame the coordinates above are in).
  hasFeaModel: () => boolean;
  // The `frame`s `addLines` and `addLabels` take (`SceneOverlayFrame`): ["fea", "world"]. Absent
  // on an older core, which draws every overlay in the FEA model's frame.
  overlayFrames?: readonly SceneOverlayFrame[];
  // Null when no FEA model is loaded (or, `on: "beamSolids"`, its beam solids are not shown).
  paintFeaElements: (owner: string, paint: SceneElementPaint) => SceneOverlay | null;
  // Null when no FEA model is loaded or none of `elements` is in it.
  addElementOutlines: (owner: string, outline: SceneElementOutline) => SceneOverlay | null;
  // Show only these elements of the active FEA model; null shows all again.
  isolateFeaElements: (elements: Iterable<number> | null) => void;
  hideFeaElements: (elements: Iterable<number>) => void;
  hiddenFeaElements: () => number[];
  setFeaElementEdgesVisible: (visible: boolean) => void;
  // Show `scale` (see `ColorScale`, `scaleColor` on @/viewer-core) in core's colour legend,
  // in place of the result colormap, while the plugin paints with it; null takes it away.
  // `remove(owner)` takes it away too.
  showColorScale: (owner: string, scale: ColorScale | null) => void;

  // ── Layers whose data changes over time (1.18.0): see `SceneLineLayerSpec` and the types
  // beside it. Each handle replaces its data in place; `remove(owner)` takes them all away, and so
  // (1.30.0) does a clear of the scene, after which a handle's calls do nothing (`SceneOverlay`). ──
  addLineLayer: (owner: string, spec?: SceneLineLayerSpec) => SceneLineLayer;
  addPointLayer: (owner: string, spec?: ScenePointLayerSpec) => ScenePointLayer;
  addImage: (owner: string, image: SceneImageSpec) => SceneImage;
  // Why the viewport on screen cannot draw an image of this size; null when it can.
  imageUnavailable: (width: number, height: number) => string | null;

  // ── View (1.10.0): what a UI shell's modes and searches ask of the view, without the camera,
  // the scene or the FEA mesh's morph weights. ──
  // `false` holds the FEA model at its undeformed shape (beam solids and overlays with it) until
  // this owner says `true`, whatever the user's warp settings; `remove(owner)` lets go too. The
  // user's settings are left alone and apply again once no owner holds it.
  setFeaDeformationShown: (owner: string, shown: boolean) => void;
  // (1.11.0) The colour of the FEA model (and its beam solids) wherever nothing paints it: its own
  // base colour, so a result, a property or a colour field still draws over it as before. null
  // gives the model its own colour back; `remove(owner)` does too. The latest ask wins.
  setFeaUnpaintedColor: (owner: string, color: SceneColor | null) => void;
  // Frame the camera on elements of the FEA model where they are drawn now; false when none is in it.
  frameFeaElements: (elements: Iterable<number>) => boolean;
  // Frame the camera on a world-space box; false before the viewer has a camera.
  frameBox: (box: SceneBox) => boolean;
  // Frame everything loaded (the toolbar's zoom-to-all).
  frameAll: () => boolean;
  // The loaded CAD models' faces, by source face id then occurrence (empty without face regions).
  findFaces: () => Promise<SceneFace[]>;
  // Highlight `face`, name it in the info box and frame it (unless `frame: false`); null clears
  // the highlight. False when its model is no longer loaded.
  focusFace: (face: SceneFace | null, opts?: { frame?: boolean }) => boolean;
  // (1.26.0) Take the scene's clicks on objects until `end()`: each is handed to `onPick` instead of
  // selecting what was clicked (return false to let one through). For a tool that asks the user to
  // point at objects. Works on either viewport; `remove(owner)` ends it too.
  pickObjects: (owner: string, options: ScenePickOptions) => ScenePickSession;
  // (1.26.0) Put a simple box in the scene with a transform gizmo on it until `end()`: the user moves
  // and turns it with the cell builder's gizmo keys (G, R, X / Y / Z, Escape / Enter), and each change
  // is handed to `onChange` as the box's pose in the scene's own coordinates. `set` moves it from the
  // plugin's side. For a tool that asks where something stands. Works on either viewport;
  // `remove(owner)` ends it too. (1.29.0) `frame: true` frames the camera on the box when it is first
  // drawn: a box in a large model is otherwise a few pixels of the view of the whole.
  placeBox: (owner: string, options: PlaceBoxOptions) => PlacedBox;
  // (1.33.0) Put a camera in the scene with a transform gizmo on it until `end()`: its body, its lens
  // and an arrow to what it looks at. The user moves it (G, X / Y / Z; it goes on looking at its
  // target) and turns it about where it stands (R: a flat ring for its yaw, a standing one for its
  // pitch; the target goes round with it), and each change is handed to `onChange` as where it is and
  // what it looks at, in the scene's own coordinates. For a tool that asks where a view is seen from.
  // Works on either viewport; `remove(owner)` ends it too. Additive: an older core has no
  // `placeCamera`, so a plugin asks for it first.
  placeCamera: (owner: string, options: PlaceCameraOptions) => PlacedCamera;
  // (1.27.0) Where two objects of the loaded models touch: `{contact}` (null when they do not touch
  // within the security margin) or `{unavailable}` with the reason (a model whose geometry is not a
  // stored GLB the viewer can read again). The patches are the polygons where the two objects'
  // convex hulls meet, in the scene's own coordinates. Measured by the viewer's clash module on the
  // stored GLBs, not on what a viewport holds: the same answer on either viewport.
  contactBetween: (a: SceneObjectRef, b: SceneObjectRef, options?: SceneContactOptions) => Promise<SceneContactAnswer>;
  // (1.31.0) The objects the user has selected, each with its box in the model's own coordinates
  // (the frame `addLines` / `addPointLayer` take, not the viewport's recentred world), its name and
  // the names above it: one entry per selected object that draws something, hidden ones included;
  // [] when nothing is selected or there is no 3D view. For a tool that works from the selection
  // ("make a modification from the selected plates"). Works on either viewport. Additive and
  // optional: an older core has no `selectionBoxes`, so ask for it before calling it.
  selectionBoxes?: () => SelectedObjectBox[];
  // (1.31.0) Show rows of the plugin's own as boxes among the cell builder's cells ("builder
  // refs"): `project` makes them from the open doc's extras and its cells, and is called again
  // when either changes. The builder draws them, lists them in its model tree, and picks, moves
  // and resizes them with the cells' gizmos and snapping, as each ref's `edit` allows; every
  // edit is handed back (`setIncluded`, `rename`, `remove`, `write`) for the plugin to write
  // to its own doc key (the builder store's `setDocExtra`), and the refs follow. A gizmo drag
  // is one undo step. Returns the unregister; `remove(owner)` unregisters too (the provider's
  // `owner` is the plugin's owner). Optional: an older core has none, so ask for it first.
  registerBuilderRefs?: (provider: BuilderRefProvider) => () => void;
  // (1.29.0) Draw `refs` (objects as a `ScenePick` names them: model and id) in `color`, unlit, over
  // their own colour and over the selection's, until `remove()`; `set(refs)` changes which. Not the
  // selection, not a colour the user gave, and no undo step. For a tool that takes the scene's clicks
  // and shows what it has taken. Works on either viewport; `remove(owner)` takes it away too.
  highlightObjects: (owner: string, refs: Iterable<SceneHighlightRef>, options: SceneHighlightOptions) => SceneHighlight;
  // (1.29.0) The objects of the loaded models called one of `names`, as a `ScenePick` names them
  // (model, id, name, source file), read from the Scene tree; with `sourceName`, those of the model
  // loaded from that source only. A name may match several objects. For a plugin that knows
  // objects by name (from a file of its own) and wants to highlight them. Works on either viewport.
  findObjects: (names: Iterable<string>, options?: { sourceName?: string }) => SceneObjectMatch[];
}

/** (1.29.0) An object found by `findObjects`: what `highlightObjects` takes (`model`, `id`), its
 *  name, and the source its model was loaded from (null where the tree does not say). */
export interface SceneObjectMatch {
  model: string;
  id: string;
  name: string;
  sourceName: string | null;
}

/** An axis-aligned world-space box. */
export interface SceneBox {
  min: [number, number, number];
  max: [number, number, number];
}

/** A face of a loaded CAD model: its source face id and occurrence. Pass it back to `focusFace` as
 *  it came from `findFaces`; the rest of it says where it is drawn and is not for reading. */
export interface SceneFace {
  faceId: number;
  seq: number;
  model: string;
  start: number;
  length: number;
}

// ── Builder cell-menu items: a plugin's rows in the builder's 3D right-click menu for a picked
// SPACE SIDE (e.g. a shell plugin's per-side "Add modification…"). Registration is
// `registerBuilderCellMenuItems` on `@/viewer-core` directly (plugins/builderCellMenuItems.ts),
// not `ctx.scene` -- it needs no live scene handle, only these types, so it stays in the
// dependency-free entry point alongside the rest of the plugin-declaration surface. ──────────

/** What a builder cell-menu item provider gets: the space cell's id, the box face index the
 *  menu opened on, and that face as `BOX_FACE_SIDES` (utils/cellbuilder/snap.ts) describes it. */
export interface BuilderCellMenuContext {
  cellId: string;
  faceIndex: number;
  side: { axis: 0 | 1 | 2; positive: boolean; label: string };
}

/** One plugin-contributed row in the builder's 3D right-click menu for a space side. */
export interface BuilderCellMenuItem {
  key: string;
  label: string;
  onClick: () => void;
  disabled?: boolean;
  title?: string;
}

/** A plugin's source of builder cell-menu items (`registerBuilderCellMenuItems`). Called every
 *  time the menu opens on a space's face; an empty return offers nothing for that pick. */
export interface BuilderCellMenuItemProvider {
  owner: string;
  items(ctx: BuilderCellMenuContext): BuilderCellMenuItem[];
}

// ── Builder mirror riders: a plugin's own engine-owned rows that should come along when a space
// is mirrored (e.g. a shell plugin's per-space config rows), alongside the builder's own
// equipment/openings riders. Registration is `registerBuilderMirrorRiders` on `@/viewer-core`
// directly (plugins/builderMirrorRiders.ts), same shape as the cell-menu items above. The Mirror
// panel shows one checkbox per rider kind actually present for the spaces being mirrored
// (built-in "Equipments"/"Openings" plus every registered plugin rider with a non-zero count),
// default ticked; unticking a kind leaves it out of the mirror. `apply` runs for every TICKED
// rider inside the SAME undo step as the mirror itself (the cells are already their mirrored
// copies, and `ctx.spaceNameMap` is already filled in, by the time it runs). ──────────────────

/** What a mirror rider's `count`/`apply` is handed. */
export interface BuilderMirrorRiderContext {
  /** Every SPACE actually being mirrored, by its ORIGINAL name -> its mirrored copy's new
   *  name. Only spaces in the explicit selection (not e.g. a loft) -- a rider that cares about
   *  a different kind of cell has nothing to key off here. */
  spaceNameMap: ReadonlyMap<string, string>;
  /** The mirror plane: the axis it is normal to, and its coordinate along that axis (both as
   *  `utils/cellbuilder/mirror.ts`'s own `mirrorPlanePosition` computes them). */
  axis: 0 | 1 | 2;
  planePosition: number;
  /** The STRUCTURE_NAME the mirrored selection is in, or `null` for one in the open (no
   *  structure) -- a mixed-structure selection reads as the first mirrored space's own. */
  structure: string | null;
  /** The doc's current top-level extras (`docCodec.docExtras`'s own keys -- the engine-owned
   *  lists the builder never parses), as they stand right before this rider runs. */
  docExtras: Readonly<Record<string, unknown>>;
}

/** A plugin's own rider kind for the Mirror panel (`registerBuilderMirrorRiders`). */
export interface BuilderMirrorRider {
  /** Stable id (the panel's checkbox key, and `disabledRiders`' entries); also the owner --
   *  registering the same id again replaces the earlier rider. */
  id: string;
  /** The checkbox's own label ("Modifications", say). */
  label: string;
  /** How many of this rider's own rows the CURRENT mirror would carry -- the panel's "(n)"
   *  count. 0 hides the row rather than showing an empty one; thrown errors count as 0. */
  count(ctx: BuilderMirrorRiderContext): number;
  /** The next docExtras (the FULL object, like `setDocExtra`'s own values -- not a partial
   *  merge) once this rider's own rows are carried over for `ctx.spaceNameMap`. Returns
   *  `ctx.docExtras` unchanged when there is nothing to do; never mutates it in place. Run only
   *  for a ticked rider, after the mirrored copies already exist, in the SAME undo step. */
  apply(ctx: BuilderMirrorRiderContext): Readonly<Record<string, unknown>>;
}

// ── Builder duplicate riders: the same for the Duplicate panel -- a plugin's own rows that should
// come along when a space is duplicated. Registration is `registerBuilderDuplicateRiders` on
// `@/viewer-core` directly (plugins/builderDuplicateRiders.ts), with the mirror riders' rules. ──

/** What a duplicate rider's `count`/`apply` is handed: the copied spaces of ONE structure. With
 *  spaces of several structures selected, each is called once per structure. */
export interface BuilderDuplicateRiderContext {
  /** Every space of `structure` being duplicated, by its ORIGINAL name -> its copy's name. */
  spaceNameMap: ReadonlyMap<string, string>;
  /** The STRUCTURE_NAME those spaces are in, or `null` for spaces in the open (no structure). */
  structure: string | null;
  /** The doc's current top-level extras (the lists the builder itself never parses), as they stand
   *  right before this call: with what an earlier rider, or this one for an earlier structure, did. */
  docExtras: Readonly<Record<string, unknown>>;
}

/** A plugin's own rider kind for the Duplicate panel (`registerBuilderDuplicateRiders`). */
export interface BuilderDuplicateRider {
  /** Stable id (the panel's checkbox key); registering the same id again replaces the earlier rider. */
  id: string;
  /** The checkbox's own label. */
  label: string;
  /** How many of this rider's rows the duplicate would carry for `ctx`. The panel shows the sum over
   *  the structures, and no checkbox for 0; an error thrown counts as 0. */
  count(ctx: BuilderDuplicateRiderContext): number;
  /** The next docExtras (the FULL object, not a partial merge) with a copy of each of this rider's
   *  rows on the spaces of `ctx.spaceNameMap`, naming the copied space. Returns `ctx.docExtras`
   *  unchanged when there is nothing to do; never mutates it in place. Run only for a ticked rider,
   *  after the spaces are copied, in the SAME undo step. A row shown as a builder ref that is copied
   *  here is not handed to its provider's `duplicate` as well. */
  apply(ctx: BuilderDuplicateRiderContext): Readonly<Record<string, unknown>>;
}
