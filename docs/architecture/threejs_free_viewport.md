# A viewer without three.js

The browser viewer draws through one of two paths, chosen in Options > Performance > Renderer or
with `?renderer=` in the URL:

| Choice | `?renderer=` | What draws | What three.js does |
|---|---|---|---|
| three.js (WebGL) | `three` | `THREE.WebGLRenderer` | everything |
| adacpp WebGPU | `webgpu` (also `native`, `adacpp-native`) | adacpp's WebGPU renderer (`adacpp_render.wasm`) | nothing in the viewport's own chunk |

This page is about the second. It records why it is a separate viewport, what the first slice
contained, and what each later slice has to settle. The code is `src/frontend/src/viewport/native`;
the stored value of the choice is `"adacpp-native"` (`state/perfStore.ts`).

## Measuring both renderers

**Options > Performance > Measure both views** measures what the open model costs to draw in either
renderer, on the user's own machine (`utils/viewCost/runBothViews.ts`). It measures the view on
screen, shows the other one for a while with the same models, measures that from the same camera,
and goes back. The result says which view was measured first, and can be copied as text; it names
no model, file or user.

| What is measured | How |
|---|---|
| A frame while the camera turns, in ms | Batches of frames, each ended by waiting for the graphics card: the median, the lowest and the highest batch, and the processor's share. First with everything drawn, then without edges, without faces, without the grid, the background only, with half the pixels each way and, on the WebGPU view, with 4 samples a pixel; at the end everything once more. If that last one differs from the first by more than a fifth, the result says to measure again. |
| Turning and zooming on screen | The time between the frames that are shown, for 2.5 seconds each: the average, and the worst 5 %. |
| What the numbers depend on | The graphics card as the browser names it, whether it is drawn in software, mains or battery, pixel ratio, window size, pixels, samples, triangles and draws. The result also says whether both views ran on the same card, as far as the browser tells. |

With something selected, each measured frame also draws the outline of the selection, as the frames
on screen do while the camera moves, and its three draws and their triangles are in the counts. Both
views draw it with the same passes, and anew for each turned frame. It is left out along with the
faces: "without faces" and "the background only" have none.

The stored choice of renderer isn't touched: the other view is shown through a choice for now
(`drawForNow` in `state/perfStore.ts`). Afterwards the user's renderer, camera and models are back,
with the hidden parts, colours, selection and measurements. The switch loses only the
undo history. Section planes, the grid and the display settings are the same in both views.

Only the view on screen is measured, and the result says why, when the other can't be shown (no
WebGPU or no WebGL), when an open model can't be read again, or when something shown would not be
the same in the other view, or not be there after the way back (`utils/viewCost/whyNotHandedOver.ts`).
A model that comes from an address or the store is asked for the way loading it would, without
downloading it (`utils/scene/modelsReadable.ts`); one that doesn't answer within 15 seconds counts as
one that can't be read. These things keep the other view from being shown:

- an analysis result, or a timeline that is playing or not at its start
- a model that was moved, hidden as a whole, or turned upright when it was opened, and parts of a
  model that were placed from outside
- "Colour by", whatever its source, and other colours a tool has painted
- the transparent view, and objects that are highlighted or faded
- something in the scene that wasn't opened as a model, and lines or labels that belong to one view

What a plugin draws through `ViewportApi` is drawn in either view. What it adds to the three.js scene
by itself isn't known here. The button is disabled, with the
reason, while there is nothing to measure, something is loading, or the cell builder, the partition
or the analysis setup has unsaved changes.

It ends early in these cases, and the user's view is put back in each:

| What happens | What is shown |
|---|---|
| Cancel, another renderer chosen, the open models or what is shown of them changed, or the page no longer visible | The reason, and no numbers. A renderer chosen meanwhile is the one that stays. |
| The page is reloaded | The user's own view, and that the measurement was interrupted. |
| The second view can't start, is lost, or stops making progress with loading the models for 60 seconds | The numbers of the first view, and why there are none of the second. |
| The last frames of the view before are still being drawn after 60 seconds | As above: no numbers of the view that waited. |

The last row is about work the graphics card still has queued. A view that is left can have many
frames waiting, mostly when drawn in software, and they would slow down what is measured beside
them. So the measurement waits for them before each view (`viewport/api/workLeftBehind.ts`). If it is
the first view that waits too long, because the renderer was switched just before, nothing is
measured.

On the way back the models are waited for until the last one is there, however long they take, and
only then are the hidden parts, colours, camera and measurements put back. A model that isn't loaded
after 10 minutes is given up (`RELOAD_LIMIT_MS` in `loadedModelJournal.ts`), so a load that never ends
doesn't block the button or saving; the rest is put back and a line above the button says that a model
is missing. Models the user opens or closes meanwhile are left as the user has them, and one closed
while it is being loaded again doesn't come back: the camera isn't turned back then, and a measurement returns only while the model it was made on is open. One that the
user deleted during the run doesn't return.

### Loads that are given up

A renderer switch loads the open models again, one at a time (`sceneHelpers/loadedModelJournal.ts`).
The first replaces what the scene holds, and waits in the queue that all such loads share
(`sceneHelpers/loadModel.ts`); the others join it. A load can't be stopped,
only given up, and there is one way to do that (`sceneHelpers/loadTicket.ts`): then it adds nothing
to the scene when it arrives. It happens for three reasons:

| Reason | What follows |
|---|---|
| Its window ran out: 30 seconds, 10 minutes for a model of a renderer switch. The window begins when the load does, not when it is queued | The next load runs. The console names the model. |
| A later "replace" took its place. That one waits 30 seconds for the loads before it, then gives them all up, as it empties the scene anyway | Only the model of the "replace" is on screen. |
| The user closed the model, or cleared the scene | The other models still load. |

A "replaceSource", such as the result of a compile, keeps the other models: it waits for the loads
before it, and takes none off.

## The path that was removed

There was a third choice, "adacpp WebGPU" with the stored value `"adacpp-webgpu"` and
`?renderer=adacpp`: the three.js viewport with only its draw replaced. three.js kept the scene
graph, loading, controls and picking, and each frame the scene was mirrored into the adacpp
renderer (`SceneSync`). Hand-over switches moved labels, point picking and capture to adacpp one
at a time, and a "WebGPU only" mode constructed no `WebGLRenderer` at all. It showed that the
picture can be made without WebGL on the existing data model, but three.js was still loaded and
still owned the scene, so it was never a step towards a viewer without three.js, and every
feature had to be kept working on three paths. It is removed; the viewport described here is the
WebGPU path.

What a choice of it becomes:

| Where the choice was | What happens |
|---|---|
| Stored in the browser (`"adacpp-webgpu"` in the performance settings) | Migrated to `"adacpp-native"` when the settings are read (`migratePerfState`, version 3). Its four hand-over switches are dropped from the stored settings; the three culling switches stay, read by the WebGPU viewport. |
| A link with `?renderer=adacpp` or `?renderer=adacpp-webgpu` | Opens the WebGPU viewport, with one deprecation notice in the console. The names stay readable for at least one release; `?renderer=webgpu` is the name to use. |
| Python: `render_backend="webgpu"` | Unchanged for the caller. It asks the viewer for the WebGPU viewport. |

Where the browser has no WebGPU, or the renderer cannot start, the three.js viewport is shown
with the reason, as before (see "Failure" below).

## Why it is a second viewport, not a switch

About 160 non-test modules under `src/frontend/src` import three.js, and only about two dozen of
them touch the `WebGLRenderer`. The rest use three.js as the **data model**: `CustomBatchedMesh`
holds a model's merged buffers and draw ranges, stores hold `THREE.Object3D`s and `THREE.Plane`s,
and the scene helpers add meshes, lines and sprites to one `THREE.Scene`.

So a viewer without three.js needs another data model. No set of switches on the three.js viewport
gets there, because every feature is written against `THREE.Scene`: replacing the draw alone (the
removed path above) leaves three.js loaded and owning the scene.

## The first slice

`NativeViewport` is mounted by `CanvasWrapper` **instead of** `ThreeCanvas` and the scene
controllers. It is loaded lazily, and its chunk imports no three.js.

```mermaid
flowchart LR
    LOAD["loadModel()<br/>storage / bytes / url"] -->|GLB bytes| STORE["nativeModel.ts<br/>zustand store"]
    STORE --> VIEW["NativeViewport.tsx<br/>object list, hide / show"]
    VIEW --> SCENE["nativeScene.ts<br/>NativeScene"]
    SCENE -->|loadGlb, setSegmentStates, pick, camera*| R["adacpp WebRenderer<br/>(wasm, WebGPU)"]
    R -->|objects, segment -> object| SCENE
    INPUT["viewport input surface"] --> SCENE
```

| Part | How the slice does it |
|---|---|
| Loading | `loadModel` resolves the source as it always does, then hands the GLB **bytes** to the store instead of calling `GLTFLoader`. `NativeScene.load` passes them to the renderer's own reader (`WebRendererApi.loadGlb`), the one the offscreen posters and the WebGPU embed use. |
| Scene model | None on the JavaScript side. The reader merges primitives per topology and material and keeps each adapy draw range as a **segment**, and `loadGlb` returns the model's objects (id, name, parent, bounds, triangle count) and which object each segment draws. |
| Several models | The scene holds any number of models. An object is known by one key made of its model's key and its id (`objectKey`), so two models may use the same ids. A load asked for as an addition joins the others, leaves the camera where it is and adds a root to the Scene tree; unloading a source removes that model's geometry (`ViewportApi.unloadSource`). |
| Per-object state | Two sets, selected and hidden, written to the renderer as segment state (`setSegmentStates`). Hidden wins over selected. |
| Camera and input | The renderer's own camera (`setCameraControlled`). The viewport maps input from the viewport's input surface (`viewport/input.ts`, the same element the three.js controls use) to semantic operations: orbit, pan, zoom, zoom towards the cursor, fit to a box, look from a direction. Fit and the named views move there over a short time, and a drag glides to a stop when the camera settings say so. |
| Picking | `WebRendererApi.pick` at the pointer, mapped through the reader's segment table to an object id. |
| Tree and object info | The viewer's own Scene tree and object info. The viewport announces the model it loaded and what a click picked (`onModelLoaded`, `onViewportPick`); the panels' side (`sceneHelpers/viewportPanelBridge.ts`) builds the tree from the GLB's scene extras and names the picked object. A tree row and a viewport object are the same thing by `ObjectRef`: the model's key and the object's id in it. |
| FEA results | Drawn through **result layers** (see below): the mesh from the bake's GLB as typed arrays, a nodal field as per-vertex colours, the deformed shape as a morph whose influence is the deformation scale. The Simulation panel, the result commands and the colour legend are the viewer's own. |
| Screenshots and the orientation gizmo | `saveScreenshot` draws the view at the screenshot's size and saves the canvas' picture. The world's axes in the corner are an SVG drawn from the camera's pose (`NativeOrientationGizmo.tsx`); an axis end looks at the model from there. |
| Failure | If WebGPU or the module cannot start, or the device is lost, the state becomes `failed` with the reason, `CanvasWrapper` mounts the three.js viewport, and the model that was handed over is loaded there. The Performance panel shows the reason. |

What the main viewer does beyond this is listed in the viewport itself under "Not available in
this mode", so nothing looks broken by omission.

React reads the selection through `viewport/api/useViewportSelection.ts` (its count, the selected
objects, a token that changes with it), so a panel written against it follows whichever viewport is
on screen.

### Keeping the chunk free of three.js

`src/__tests__/viewport/nativeViewportImports.test.ts` walks the import graph from
`NativeViewport.tsx` (static imports, re-exports and `import()`; type-only imports are erased by
the build and do not count) and fails on the first import of `three`, printing the chain that
leads to it. Shared code the chunk needs was moved out of modules that import three.js rather than
duplicated: starting the renderer lives in `viewport/adacpp/rendererModule.ts`, used by both WebGPU
viewports.

The end-to-end test `tests/full/frontend/test_render_backends.py` runs the slice in Chromium
(load, pick, select, hide, show all) and asserts that the page created no WebGL context.

## FEA results on both viewports

A shown result is three things, and only the last differs between the viewports:

```mermaid
flowchart LR
    BAKE["bake<br/>mesh GLB, field blobs"] --> PAINT["nodalFieldPaint.ts<br/>values -> colours, displacement<br/>(typed arrays)"]
    PAINT --> LAYER["ResultMeshLayer<br/>setColors / setDisplacement / setInfluence"]
    STORE["feaAnimationStore<br/>step, factor, scale, playing"] --> DRIVER["feaAnimationDriver.ts<br/>playbackActions.ts"]
    DRIVER -->|influence per frame| LAYER
    LAYER --> T["three.js<br/>colour attribute, morph target 0,<br/>morphTargetInfluences[0]"]
    LAYER --> N["adacpp renderer<br/>updateColors, updateMorph,<br/>setInstance(morphInfluence)"]
```

| Part | Where | What it is |
|---|---|---|
| The numbers | `utils/scene/fea/nodalFieldPaint.ts` | One step of a nodal field as two typed arrays: RGB per node from the colour map and the range (the field's, the measured one, pinned ends, bands), and the un-scaled displacement per node. One pass, no allocation. |
| What a viewport draws | `viewport/api/resultLayer.ts` | `ResultMeshLayer`: colours, displacement, and the **influence** (the drawn shape is `base + influence * displacement`), and a plain colour for while the painted ones are not shown. `ViewportApi.results.createResultMesh` makes one from positions and indices. |
| three.js | `utils/scene/fea/threeResultLayer.ts` | The layer over a mesh: the streaming loader's result mesh is wrapped (`threeResultLayer`), so its selection, overlays and beam sections are as before. |
| adacpp renderer | `viewport/native/nativeResultLayer.ts` | One geometry with colours and a morph, one instance. Colours and displacement are written into buffers kept on the module heap, so a step allocates nothing. |
| Playing | `feaAnimationDriver.ts`, `playbackActions.ts`, `resultInfluence.ts` | The oscillator and the transport write one number per frame to the layer in `feaAnimationStore.resultLayer`. No vertex data moves while a mode shape plays. |
| Controls and legend | `utils/scene/fea/streaming/resultStores.ts` | A painted result is registered the same way from either loader: the session, the step count, the derived deformation scale, the legend's range. |
| The loader without a scene | `utils/scene/fea/streaming/layerSession.ts` | Reads the mesh GLB as typed arrays (`utils/glb/glbMesh.ts`), draws faces and element edges as layers, paints a nodal or an element field, registers the step callback. `load_fea_streaming` hands a load to it while the three.js-free viewport is on screen. |
| Element fields | `utils/scene/fea/elemFieldPaint.ts` | One step of an element (integration point) field as typed arrays: a colour per render vertex, the displacement per node, the result-point markers, the coloured lines of line elements, and each element's painted value. An element's colour is its own, so the mesh it is painted on is element-local (a vertex per triangle corner). `applyElemField.ts` writes the same output to the three.js mesh. |
| Elements as objects | `viewport/api/resultLayer.ts` (`ResultMeshObjects`), `viewport/native/resultObjects.ts` | A result mesh says which objects it is made of: a model key, its object ids, and the part of the index list each draws. The three.js-free scene makes them the renderer's segments and registers the model beside the loaded ones, so pick, select, hide, show, isolate and fit go through `ViewportApi` as for any model, and `onModelLoaded` carries the hierarchy the Scene tree lists. The selection is a per-segment colour, so the other elements keep their result colours. |
| Beam sections | `utils/scene/fea/streaming/layerBeamSolids.ts` | The beam solids of a bake as typed arrays, from the compact artefact (expanded by the compute capability) or the mesh GLB with its sidecars. Drawn as one more layer when asked for; each section is the object its element is. |
| What a layer can be | `viewport/api/resultLayer.ts` | Triangles, lines or points, with a width or diameter in pixels and an opacity: result points are a layer of points, the coloured lines of line elements and the undeformed outline are layers of lines. `streaming/layerGroup.ts` holds a result's layers as one for the controls and the playback driver. |
| Number labels | `utils/scene/fea/labelPlacement.ts`, `layout/NumberLabels.tsx` | What is worth a label and where it goes, from a `LabelSource` (elements, their vertices, where each vertex is now) and a projector. `ViewportApi.projectToScreen` projects a batch of world points to CSS pixels and depth, and `onCameraChange` says when to do it again; the three.js mesh (`numberLabels.ts`) and the layer session are the two sources. |

| Edges of beam sections | `utils/scene/fea/beamSolidFeatureEdges.ts`, `streaming/layerSession.ts` | The corners of each section and the outline of each end, worked out from the beam solids' arrays (in a worker where one can be started) and drawn as a layer of lines over the sections' own vertices: they take the sections' displacement, and a hidden beam's are left out. "Solid edges" shows and hides them. |
| Sets and properties | `utils/scene/fea/streaming/manifestStores.ts`, `utils/scene/fea/layerIsolation.ts` | The manifest's sets, dummy-mass beams and FEA input concepts go into the stores the three.js loader fills, so the Scene tree lists "Sets" and "Properties" for either. A set is a list of element ids, and the elements are the viewport's objects: isolating, hiding and showing a set go through `ViewportApi` (`isolate`, `hide`, `show` take any iterable of refs, read once, so a set of thousands is one reused ref). "Show the rest as wireframe" keeps the edges of the hidden elements, and of the hidden beam sections, in the edge colour they have, as on the three.js viewport. The scene actions pick this module or the three.js one (`feaIsolation.ts`) by how the result is drawn. |
| Beams drawn as lines | `utils/scene/fea/streaming/layerLines.ts` | The coloured lines of line elements are objects of the viewport too: each line is a segment of its layer and the object its element is, so hiding, showing, isolating and selecting an element reach a beam that only a line draws, and an isolation in force is applied again when a field first colours them. The lines of the dummy-mass beams are never drawn, as on the three.js viewport: such a line runs to the mass, where the element is not. |
| Recorded frames | `utils/scene/fea/streaming/layerFrames.ts`, `framesKey.ts` | A frame a play has painted is kept as plain data (the displacement per node, the colours of the faces and of the beam sections as bytes, the colours and displacement of the result points and of the coloured lines) under the key the three.js recorder uses, and written to the layers on the next pass without reading or painting the step. Where the points and lines are is kept once: a frame that has them elsewhere (a value that is not a number leaves its point out) is painted again instead. Out of the step cache's budget, as there. |
| A plugin's view of the result | `utils/scene/fea/deformationGate.ts`, `unpaintedColor.ts` | Who holds the result undeformed (`setFeaDeformationShown`) and who asked for which colour of the unpainted model (`setFeaUnpaintedColor`) is kept once, without three.js. The gate has the last word before each frame of either viewport: on the three.js one it writes the meshes' morph influence (`threeDeformationGate.ts`), on a result drawn through layers the influence of every layer, 0 while held and the user's own when let go. The colour goes to the base material of the three.js meshes (`threeUnpaintedColor.ts`), or to the plain colour of the face and beam-section layers, which shows while nothing paints them and is given back when no one asks. |

| A click on a line | `utils/scene/fea/streaming/layerLinePick.ts`, `viewport/api/objectAt.ts` | The renderer picks triangles, so a beam drawn only as a line is found on the screen: the lines are plain data, projected through the viewport, and the one within a few pixels of the cursor is the click's when it is in front of the surface the renderer's own pick found (with the allowance the three.js viewport gives a stiffener lying on its plate). The viewport asks whoever registered a finder after its own pick. |
| Fading the grid | `utils/scene/fea/edgeFade.ts` | "Fade edges when zoomed out": how opaque the element grid is drawn, from how far apart its edges are on screen where the user is looking. The three.js viewport sets its line material's opacity before each frame; the layer session sets the opacity of its grid layer (`ResultMeshLayer.setOpacity`), and of the beam sections' edges with it, when the camera or the setting changes. |

Both viewports paint with the same kernels, and the layer session does what the three.js
viewport's own loader does.

The "FEM groups" picker of the Scene panel is on both: a set's members are element ids, which are
the result's objects, and `utils/groups/selectGroup.ts` selects them through
`ViewportApi.setSelection` (one reused ref for the whole set). For a GLB the groups come from its
`ADA_EXT_data` extension, which the three.js-free viewport announces as JSON text with the model
(`utils/groups/extensionGroups.ts` lists them), and the members are object names the model's
hierarchy resolves to ids.

## Overlays on both viewports

What a feature draws over the model without it being part of the model is plain data handed to
the viewport on screen, by handle:

```mermaid
flowchart LR
    PLUGIN["plugin<br/>ctx.scene.addLines, addLabels,<br/>addElementOutlines, paintFeaElements"] --> VERBS["plugins/sceneOverlays.ts<br/>colours, frames, owners"]
    VERBS -->|segments, points| OL["ViewportApi.overlays(name)<br/>OverlayLayer"]
    VERBS -->|images| BB["ViewportApi.billboards(name)<br/>BillboardLayer"]
    VERBS -->|elements, positions now| TARGET["elementSource.ts<br/>activeFeaTarget()"]
    TARGET --> MESH["meshOverlayTarget.ts<br/>the three.js result mesh"]
    TARGET --> LAYERS["layerOverlayTarget.ts<br/>the layer session"]
    TICK["beforeDraw.ts<br/>once per frame"] --> VERBS
```

| Part | Where | What it is |
|---|---|---|
| Lines and points | `viewport/api/overlayLayer.ts` | `OverlayLayer`: line segments or points in the world (or in a frame given as a matrix), one colour or a colour each, a width or a size in pixels, dashes, over the model or depth-tested, cut by the section planes or not. `addLines` / `addPoints` return a handle; `setPositions` moves what it draws. |
| three.js | `viewport/api/threeOverlays.ts` | Wide lines (`LineSegments2`) and points in the scene, as plugin lines were always drawn. |
| adacpp renderer | `viewport/native/nativeOverlays.ts` | A geometry of the renderer per overlay, through the scene's result layers with the look of an annotation (`ResultMeshData.overlay`: unlit, never picked, over the model or just in front of the faces it lies on). A move is written as the geometry's morph, and what is drawn is made again after a load emptied the scene. |
| Labels | `viewport/api/billboards.ts` | A plugin's labels are billboards of constant size on screen, cut by the section planes at their anchor (`clipped`), their image sampled without mipmaps (`crisp`). |
| The result under them | `utils/scene/fea/elementSource.ts` | `activeFeaTarget()`: the FEA result on screen as `ElementGeometry` (each element's range of the index list, a vertex where it is drawn now, a version that changes when that may have, where the mesh stands), and the element-level verbs only the result can do (paint, hide, isolate). Two results register themselves: the three.js loader's mesh and the layer session. |
| Following the result | `viewport/api/beforeDraw.ts` | Each viewport's frame loop runs the listeners before it draws. An outline or a pinned label compares the geometry's version and writes new positions only when it changed. |
| Painted elements | `meshOverlayTarget.ts`, `streaming/layerOverlayTarget.ts` | On the three.js mesh, a copy of its triangles with the mesh's morph and its influences (as before). On the layer session, the painted elements' triangles as one more result layer, a vertex per corner, pinned to the session so each step's displacement and the deformation scale reach it. |

The plugin-facing verbs are unchanged. What differs between the viewports: on the three.js-free
one, lines drawn over the model are not ordered among themselves by when they were added, dashes
are measured once (not again after the line moved), and hiding elements through a plugin clears
the selection as any hide does there. An overlay is drawn by the viewport that was on screen when
it was added; it is not carried over when the other viewport takes its place.

## Measuring on both viewports

The Scene panel's tabs are grouped in its strip: Model; View (Overlays, Clip, Mesh); FEM where a
host asks for it; Measure; Tools. Measure is a group of its own, main window only (Shift+M, or the
`Measure` command, opens it). Its tools: **Distance** (two points, with dX / dY / dZ), **Angle** (a
point on one arm, the vertex, a point on the other), **Edge angle** (two clicked edges, 0 to 90
degrees), **Path** (any number of points, per leg and in total; Enter, Escape or Finish ends it) and
**Point** (one point's coordinates). Each is drawn in the scene with its value, listed in the tab
(delete one, clear all, copy as text) and kept until removed or the scene is cleared or replaced.

| Part | Where | What it is |
|---|---|---|
| The tab | `components/info_box_scene/MeasurePanel.tsx` | The tools, the snap switch, the list. Leaving the tab puts the tool down. |
| The tool | `utils/measure/measureController.ts` | While a tool is in hand it holds the scene's clicks (`viewport/api/sceneClicks.ts`, asked by both viewports' click handlers before they pick): a click selects nothing and is no undo step; drags still move the camera. The pointer's hover is snapped too, one pick at a time. Escape ends the measurement being made, a second Escape puts the tool down. |
| Snapping | `utils/measure/snap.ts` | To the nearest corner (an end where the feature edges meet at a corner: one, three or more of them, or two that turn by more than 30 degrees) within 12 pixels, else an edge's middle, else the nearest point of an edge within 8 pixels, else the surface under the pointer. What lies behind that surface is not taken. The marker under the pointer says which, by colour and size. |
| Feature edges | `ViewportApi.featureEdges(ref)` | The outline of one object: boundary edges and folds over 30 degrees (`utils/mesh_select/edgeCore.ts`). three.js: from the object's draw range in its mesh. Three.js-free: the renderer keeps its geometry on the GPU, so the object's triangles are read again from the GLB the model was loaded from (`utils/glb/glbObjectTriangles.ts`, the objects adacpp's reader makes of it) and placed by the scene's offset. |
| The surface | `ViewportApi.surfaceAt(x, y)` | three.js: the GPU pick, refined on the picked object's triangles. Three.js-free: the renderer's pick. |
| Drawing | `utils/measure/measureDrawing.ts` | Points, lines, an arc and labels through `overlays()` and `billboards()`, over the model. |

Coordinates: lengths are in metres, the unit of a glTF file (the viewer neither scales nor converts).
A point is listed in the model's own coordinates, world minus the scene's offset (the translation that
recentres a model far from the origin, `state/sceneFrameStore.ts`), and, where that offset is not
zero, also as drawn in the viewer ("viewer"). On the three.js viewport a Y-up file the loader turned
upright is measured in its turned frame.

## What a model says beside its geometry

A model's `ADA_EXT_data` extension carries what is not geometry: the concepts of an analysis model
(masses, supports, constraints, load scenarios, placed equipment) and what links a design model to
the analysis models made from it. Both are read and shown without a scene object.

| Part | Where | What it is |
|---|---|---|
| The extension | `state/sourceExtensions.ts`, `sceneHelpers/viewportPanelBridge.ts` | The three.js loader keeps a model's extension on its scene group. The three.js-free viewport announces the text with the model, and it is parsed once and kept by source name. A streamed result has no extension: its manifest fills the same stores. |
| The glyphs | `utils/fem/conceptGlyphs.ts` | Plain data from the concepts that are switched on: triangles (spheres, diamonds, boxes, arrow heads) with a colour per vertex and line segments, grouped by how they are drawn (over the model, or behind what is in front of them), and a table of what a click can hit. |
| Drawing them | `components/viewer/FemConceptsController.tsx`, `viewport/api/overlayLayer.ts` | One controller follows the viewport on screen and draws the glyphs as its overlay: `addMesh` (unlit triangles) beside the lines and points an overlay already had. three.js draws a mesh, the adacpp renderer a result layer in the look of an annotation. |
| Clicking them | `utils/fem/conceptPicking.ts` | A click is resolved on the screen against the pick table, through `ViewportApi.projectToScreen`: a ball by its projected radius, a line by its distance in pixels, a box by the faces it shows, with the depth under the cursor. Each viewport asks before it picks an object (the three.js click handler; `NativeScene.clickFirst`). A point glyph wins outright; an equipment box only when it is nearer than the surface under the cursor. |
| The link | `state/lineageStore.ts`, `utils/lineage/registerLineageFromExtension.ts`, `utils/glb/glbBufferView.ts` | Which design object an element was meshed from, and back, keyed by the design's id. Registered from the extension by either viewport; the ids of a large group are in a buffer view, which the three.js loader's parser or a small GLB reader hands over. A result drawn through result layers registers from its manifest. |
| Following it | `utils/scene/crossModelSelect.ts` | "Select in CAD" and "Select FEA elements" find the other model by its root row of the Scene tree, resolve the names against that model's hierarchy and make the objects the viewport's selection. The three.js viewport keeps its own path over its scene objects. |

A click names the file of the model that was picked (`utils/tree_view/modelSource.ts`, by the
model's root row of the Scene tree), on either viewport, so a link is offered for an object of any
loaded model and not only of the one loaded last.

## Box selection on both viewports

A selection box is plain data, and so are its rules; only "which objects are in it" is the
viewport's to answer.

```mermaid
flowchart LR
    STORE["bboxSelectionStore<br/>boxes, the active one"] --> APPLY["applyBoxSelection.ts<br/>box around the selection,<br/>apply a box, screen rectangle"]
    APPLY -->|objectsInBox, objectsInScreenRect,<br/>selectionBounds, setSelection| API["ViewportApi"]
    API --> T["three.js<br/>triangles and cached range bounds"]
    API --> N["NativeScene<br/>each object's box"]
    STORE --> TC["BBoxSelectionController<br/>meshes, TransformControls"]
    STORE --> NC["native/boxSelectionGizmo.ts<br/>helper lines and faces, SVG handles"]
```

| Part | Where | What it is |
|---|---|---|
| The boxes | `state/bboxSelectionStore.ts` | Bounds, mode ("partially within", "fully within"), colour, opacity, visibility, and which box is the active one. No three.js. A change to the boxes records itself as an undo step, as a change to the section planes does. |
| The rules | `utils/bboxSelection/boxMath.ts`, `screenRect.ts`, `boxHandles.ts` | A box against a box or a triangle; a rectangle on the screen against a box's picture (a window takes what is wholly inside, a crossing what touches); a box's edges, faces and handles, and the pointer's place along a handle's axis. Plain numbers, unit-tested. |
| What a viewport answers | `viewport/api/boxSelection.ts` | `objectsInBox(box, mode)`, `objectsInScreenRect(rect, mode)` and `selectionBounds()`, all members of `ViewportApi`. The first two return an `ObjectSet`: iterable as object refs (one ref reused), and taken back by the same viewport's `setSelection` without a lookup per object. Hidden objects and ones a section plane cuts away whole are never in an answer. |
| Applying | `utils/bboxSelection/applyBoxSelection.ts` | A box around the selection, the selection a box makes, the selection a screen rectangle adds, and "the active box's selection follows its bounds and mode". Used by the commands (`Box around selection`, `Selection box takes only what is fully within`, `Reselect with selection box`, `Remove selection boxes`), the Scene panel, the tree's menu and both viewports' controllers. |
| three.js | `utils/bboxSelection/threeBoxSelection.ts`, `BBoxSelectionController.tsx` | As before the interface: an object on a box's boundary is decided on its triangles, one that straddles a screen rectangle on its vertices or triangles. Boxes are meshes, the handles spheres, the move gizmo `TransformControls`. |
| adacpp renderer | `viewport/native/nativeBoxSelection.ts`, `boxSelectionGizmo.ts` | Decided on each object's box from the GLB reader. A box's edges are helper lines and its faces see-through triangles of the renderer; the face handles and the move arrows are an SVG placed from the camera after each frame, and a press is hit-tested against them before the camera sees it. Shift and a drag draws the rectangle; a right-click on a box opens its menu. |

Where the three.js-free viewport's answer is coarser, because it keeps no triangles on the
JavaScript side:

- **Partially within a box.** An object is taken when its box touches the selection box. The
  three.js viewport looks at the triangles of an object on the boundary, so it leaves out a slanted
  or L-shaped object whose box reaches in while the object itself does not. "Fully within" is the
  same on both: an object is inside exactly when its box is.
- **A rectangle on the screen.** A window takes an object when the picture of its box is wholly
  inside, so it can miss a slanted object that is itself inside while its box's corner sticks out;
  a crossing takes an object when the picture of its box touches, so it can take one that only its
  box's corner reaches.
- **An object with children that draws something itself.** The reader reports one box per object,
  of the object and everything below it, so such an object is judged by the larger box.

Two more things about boxes are the same on both viewports:

- **Kept across reloads.** `utils/bboxSelection/boxPersistence.ts` keeps the boxes of a scope in the
  browser, bound by whichever viewport draws them. A box is in world coordinates, and the two
  viewports place a model differently: the three.js one recentres what it loads, the three.js-free
  one draws a model where its file puts it. The offset in use is published as plain numbers
  (`state/sceneFrameStore.ts`: mirrored from the three.js model state, zero on the three.js-free
  viewport) and stored with the boxes, so a box moves by the difference and stays over the same
  object, on a reload and from one viewport to the other.
- **"Request from source".** What a box holds is asked of the viewport on screen (`objectsInBox`),
  read as object refs and folded to whole levels of the Scene tree (`captureObjects` in
  `utils/groups/groupScene.ts`); where each loaded model's own frame is in the world comes from the
  viewport too (`sourceOrigin`). Finding candidates, the plan and the request are then the same code
  for both. Putting what was requested into the scene (`boxSiteLoad.ts`) loads whole sites and hides
  the rest by tree row. Holding a model invisible while it loads is the three.js loader's, so on the
  three.js-free viewport a site would be drawn whole until the rest is hidden; that last step has
  not been exercised there against a live source.

## Undo and redo on both viewports

One history (`state/viewerHistoryStore.ts`), filled by `recordViewerAction` in
`utils/scene/viewerHistory.ts`, which imports no three.js. What is selected and what is hidden is
the viewport's own, so the history asks the viewport on screen:

```mermaid
flowchart LR
    ACT["an action<br/>(command, key, click, drag)"] --> REC["recordViewerAction(kind, fn)"]
    REC -->|"captureState({selection, visibility})"| API["ViewportApi"]
    REC -->|"fn()"| ACT2["the change"]
    REC -->|"stateChange(before)"| API
    REC --> ENTRY["entry<br/>before, after, store slices, object info"]
    ENTRY -->|"undo: restoreState(before)<br/>redo: restoreState(after)"| API
    API --> T["three.js<br/>hidden ranges per mesh, selection store"]
    API --> N["NativeScene<br/>selected and hidden key sets"]
```

| Part | Where | What it is |
|---|---|---|
| The interface | `viewport/api/viewportState.ts` | `captureState(what)` notes the state before an action, `stateChange(before)` says what the action changed (and gives the state after it on request), `restoreState(state)` goes to one end of a step. A state is opaque outside the viewport that made it. An action that cannot hide or show anything asks for the selection only, and the viewport then does not look at what is hidden. |
| The history | `utils/scene/viewerHistory.ts` | One entry per user action: the two ends of the viewport's step, the store slices it was given (section planes, selection boxes, FEA isolation) and the object info's name. Nested actions are one entry, actions with the same coalesce key in quick succession (a drag) are one entry, and nothing records while an entry is applied. The section and box stores record through it directly. |
| three.js | `utils/scene/threeViewportState.ts` | As before the interface: the hidden ranges per mesh are copied before an action that can hide, and the entry keeps the difference per model by its scene name; the selection is kept as element ids per model. Entries survive a model being removed and loaded again. |
| adacpp renderer | `viewport/native/nativeViewportHistory.ts` | The selected keys as a copy, and the keys a step hid and showed. `setSelection`, `clearSelection`, `hide`, `show`, `isolate`, `showAll`, `hideSelected`, `hideOthers` and a click in the view are each one step. A key names a model and an object in it; keys of a model no longer on screen are skipped. A model's key is new with each load, so a state also notes the source of each model on screen: once a model has been removed and loaded again, its keys are read as the keys it has now. |
| Models loaded and removed | `utils/scene/modelHistory.ts`, `utils/scene/modelViews.ts`, `viewport/api/sourceViews.ts` | One entry per change of the loaded models, on both viewports. Undo and redo load through the load queue and remove through the unload handler, which hand the model to the viewport on screen; no bytes are kept, only how to fetch the model again. What was hidden and selected in a removed model is kept with the entry by object id: read from the three.js scene, or asked of the three.js-free viewport, which also notes it for the models a replacing load is about to empty out. |
| Keys and commands | `viewport/api/viewportShortcuts.ts`, `layout/coreCommands.ts` | Undo and Redo (Ctrl+Z, Ctrl+Y, Ctrl+Shift+Z) are bound by each viewport to the same history. |

A model that replaces the scene keeps the history on both viewports: the replaced model's removal
and the new model's load are two entries, and the entries before them work again once an undo has
brought the model back.

## Layers that change over time, and one clock

Replaying something recorded (a run of a machine, a simulation) is a model that moves and data
drawn around it that is different at every moment: a map on the ground, a planned path, a range
scan. None of that is specific to one kind of recording, and none of it is a viewport's own:

```mermaid
flowchart LR
    PLUGIN["plugin<br/>ctx.scene.addImage, addLineLayer, addPointLayer<br/>ctx.playback.addTrack"] --> VERBS["plugins/sceneLayers.ts<br/>colours, the scene offset, owners"]
    VERBS -->|segments, points| OL["ViewportApi.overlays(name)<br/>setGeometry, setLook"]
    VERBS -->|pixels| IL["ViewportApi.images(name)<br/>ImageLayer"]
    VERBS --> REG["state/layerRegistry.ts<br/>rows of the Layers panel"]
    CLOCK["state/playbackClock.ts<br/>duration, time, playing, speed"] -->|"show(t)"| TRACKS["tracks"]
    TRACKS --> VERBS
    TRACKS --> ANIM["ViewportApi.modelAnimation()<br/>showTime(t)"]
    FRAME["each viewport's frame loop<br/>tick(now)"] --> CLOCK
```

| Part | Where | What it is |
|---|---|---|
| The clock | `state/playbackClock.ts` | Duration, time, playing, speed, loop and "follow the end". Something timed registers a track (`{id, duration, show(t)}`) and is shown whenever the time changes. The clock has no timer: each viewport's frame loop calls `tick` (the three.js render loop, `NativeScene.beforeFrame`), and `tick` answers whether another frame is wanted, so the three.js-free viewport's loop is awake only while the clock plays. Paused, a frame pays one comparison. The duration is the longest track's; a shorter track holds its last moment. A track's duration may grow (a recording still being written), and following the end keeps the time there. |
| A model's animation | `ViewportApi.modelAnimation()`, `state/modelAnimationTrack.ts` | The node animation of the models on screen as `{duration, showTime(t)}`, registered as a track of the clock when a model that has one is loaded and removed with the model. Every animation of every such model is shown at the same time, each no further than its own end. three.js: a mixer per model, rooted at the model, evaluated at the clock's time (`utils/scene/animations/nodeAnimation.ts`); the clip controls of the Simulation panel are as they were. adacpp renderer: a file that names animations is read with its moving nodes as instances of their own, and `NativeScene` asks the renderer to place them at a time (`setAnimationTime`). A file with one animation is one call per frame. The renderer poses a model from one animation at a time, so a file with several is asked for each in turn and a node is put where the animation that moves it has it; two animations that move the same node, or a node and its parent, are not combined. A moving part is picked, selected and hidden where it is drawn; its box (what a fit and a label go by) is the one the reader measured. |
| A model placed from outside | `viewport/api/modelPose.ts`, `ViewportApi.modelNodes()` | A model whose parts are moved by something that is still happening (a run being followed), where a file's own animation only replays what was recorded. A caller holds a `ModelPose` for a model's name and a list of node names and gives it a matrix per node (the node's place in the model's own coordinates, column-major; zeros hide it); the pose outlives the model being loaded again and the viewport being switched, placing each new one as the last was. Each viewport answers `modelNodes` with its adapter. three.js (`threeModelPose.ts`): a node is the object of the loaded scene the file names, and placing it sets that object's matrix under the object that carries the file's coordinates. adacpp renderer (`native/nodePlacement.ts`, `NativeScene.modelNodes`): the renderer merges a file's nodes unless an animation moves them, so a model loaded as `posable` is given one that names every node and moves none (`utils/glb/glbPosable.ts`); a node is then the instances that draw it and what hangs on it, each kept where it is on the node, and where an instance was put at rest says where the file's coordinates are in the renderer's. Such a model's animations are not played. The plugin's verb is `scene.poseModel` (plugin API 1.20.0). |
| Lines and points that change | `viewport/api/overlayLayer.ts` | `setGeometry(handle, positions, count, colors)` replaces what a handle draws with another number of segments or points, and `setLook` changes its visibility, opacity, colour and matrix. three.js keeps the buffer while the new data fits and draws a range of it; a larger one is a new geometry and the old one is disposed, so nothing is left on the GPU. The adacpp renderer cannot change a geometry's vertex count: the data is written as the geometry's morph, the vertices beyond it are put on the last one drawn (a segment without length, a point under its twin), and only data that no longer fits makes a larger geometry. |
| Images in the world | `viewport/api/imageLayer.ts` | `ImageLayer`: a rectangle given as an origin and two edges, textured with RGBA bytes (sRGB, straight alpha) that are replaced in place, with an opacity, depth-tested or on top, blended or one flat square per pixel. Row 0 lies along the first edge at the origin and column 0 along the second: the rectangle says how the rows lie, and no buffer is flipped. Any size the GPU takes, on both viewports. |
| three.js | `viewport/api/threeImages.ts` | A quad with a `DataTexture`, sRGB decoded by the GPU, without mipmaps. New pixels of the same size are written into the texture; another size is another texture. |
| adacpp renderer | `viewport/native/nativeImages.ts` | A textured quad of the renderer per image: the pixels as a texture without a mip chain, written in place, each pixel's own alpha drawn, sampled blended or flat. The renderer has a texture's first row on the quad's upper edge, so the quad's own y axis is placed against the rectangle's second edge and no row is moved. Quads and textures go when a load empties the renderer's scene; the layer keeps each image's pixels and makes them again. |
| The Layers panel | `state/layerRegistry.ts`, `components/layers/LayersPanel.tsx` | What draws a named layer joins the registry with a function that applies the layer's look. The panel (`core:layers`) lists a row per layer with a switch and an opacity slider, remembers both per layer id in the browser, and is offered only while a layer is registered. |
| The transport | `components/playback/PlaybackTransport.tsx` | Play and pause, a scrub bar, the time, the speed, loop and "live", over the bottom of either viewport while the clock has a track. |
| The play range | `PlaybackClock.setRange` / `range` | In and out points: playing starts at the in point and stops, or loops, at the out point. A seek may still go outside them. The timeline editor sets them, and plugins through `ctx.timeline.setRange`. |
| The timeline editor | `state/animation/timelineStore.ts`, `components/timeline/TimelineEditor.tsx` | Tracks of keys at moments of the clock, registered by what owns them (`registerTimelineTrack`: the scene cameras, a plugin's `ctx.timeline.addTrack`, plugin API 1.46.0). A track that gives `moveKeys`, `deleteKeys`, `insertKey`, `copyKeys` and `pasteKeys` is edited in the editor, and its owner keeps the keys and its undo. One that does not is read-only. The clock's own tracks are listed read-only with their samples. The component also takes `tracks`, `duration`, `time` and `onSeek` for keys on an axis of their own (the Simulation panel's time-history steps, `components/simulation/FeaResultTimeline.tsx`). |
| The scene cameras | `state/animation/sceneCameras.ts`, `cameraKeyframes.ts`, `cameraDirector.ts` | Cameras the user makes, keyed on the clock (constant, linear, ease, smooth spline), kept in the browser, each edit one step of the viewer's undo history. The director is the clock track `core:camera-animation` and draws the frustums through `ViewportApi.overlays`. Looking through a camera puts its shot on the view with `setCameraPose` and `setCameraFov`. With the camera locked to the view, a camera change the director did not cause (`onCameraChange`) moves or keys the camera. A recording samples `cameraPose` while the clock plays and thins the samples (Ramer-Douglas-Peucker over time). Both viewports implement these calls, so the same code runs on each. Roll is not keyed (the three.js viewport's `setCameraPose` keeps the world's up), and a camera has no projection of its own: the Orthographic view setting applies to it as to the free view. The video export (`utils/scene/fea/animationExport`, its loop `frameLoop.ts`) draws through `ViewportApi.beginFrameCapture` (`viewport/api/frameCapture.ts`), on either viewport: the three.js one renders its scene with a camera copy at the export's size (`threeFrameCapture.ts`); the three.js-free one holds its WebGPU drawing buffer at the export's size, lets its loop draw each moment, then draws and copies the frame in one task (`NativeScene.beginCapture` / `drawnFrame` / `captureInto`). A frame is filmed from the looked-through camera's pose at its moment. A recording is smoothed (a centred local quadratic fit, `cameraSmoothing.ts`) and fitted to the monotone playback spline within a tolerance. |
| Animated sequences | `state/animation/animatedSequence.ts`, `sequenceChannels.ts`, `builderChannels.ts`, `sequences.ts` | A recording of the app's state over time beside the camera: each sequence channel (the builder's model as its document, its compiled result as a stored key, the builder's view, the UI's mode; a plugin's own through `ctx.timeline.addChannel`) is read at the start and on every change. On the clock (track `core:animated-sequence`), a time puts back each channel's value at that time, in order, so a seek is the state then. A value that takes a while (a stored result loading) holds the clock until it is shown, and an export awaits `settlePlayback()` (`state/playbackSettle.ts`) before each frame. Stored as `ada.viewer/animated-sequence@1` JSON under `animated-sequences/` in the scope. |
| The plugin's verbs | `plugins/sceneLayers.ts` | `addLineLayer`, `addPointLayer`, `addImage`, `ctx.playback` and `ctx.layers`. Coordinates are the model's own: the three.js viewport recentres what it loads (`state/sceneFrameStore.ts`), so the layers are moved by the same offset there, again whenever it changes, and a point given at a model coordinate is drawn on the model on either viewport. Everything a plugin made goes with `removeOwnerOverlays`. |

The FEA result playback is not on the clock. A mode shape is an oscillator with a period, not a
timeline, and a time history is a row of steps fetched one at a time, the next asked for when the
last has been painted; `feaAnimationDriver.ts` and the Simulation panel's transport drive them as
before, from the same two frame loops. Its own transport is unchanged, and the clock's transport is
drawn only while the clock has a track.

A double-click (or two taps) on the model makes the point under it what the camera orbits about, on
both viewports. The three.js viewport moves the pivot of its controls; the renderer's camera orbits
about what it looks at, so the three.js-free viewport turns to look at the point
(`NativeScene.setOrbitPivot`, also `ViewportApi.setOrbitPivot`). A click with a modifier adds to the
selection and is never half of a double-click there.

## Appearance on every renderer

The same model is the same picture whichever of the two draws it, and what a user changes about
its look changes on both. Both are one module each: the settings
(`state/appearanceStore.ts`) and the colours given to objects (`viewport/api/objectColors.ts`).
Neither imports three.js.

```mermaid
flowchart LR
    OPT["Options > Appearance<br/>palette: Appearance: …"] --> STORE["appearanceStore<br/>default colour, background,<br/>brightness, ambient share, shade results,<br/>FEA edge colour and brightness"]
    STORE -->|"AmbientLight / DirectionalLight intensity,<br/>scene.background, material colour, one uniform"| T["three.js"]
    STORE -->|"setLighting, setBackground,<br/>segment colours, instance flags"| N["NativeScene"]
    CMD["Set colour of selection…<br/>Reset colours, the tree's menu"] --> API["ViewportApi.setObjectColors(refs, colour)"]
    API -->|"colour attribute of the batched mesh"| T
    API -->|"segment colours (setSegmentStates)"| N
```

### What was different, and why

Measured on the same models in headless Chromium (the page's pixels, sRGB levels of 255), before
anything was changed:

| What | three.js | three.js-free | Cause |
|---|---|---|---|
| Background | 57 | 57 | the same |
| CAD, a face towards the camera | 223 | 223 | the same lights and material |
| CAD, a face at 55 degrees (the default view) | 196 | 196 | |
| CAD, a face seen at a grazing angle | 162 | 162 | |
| FEA result, near the largest value (its colour-map colour: 255, 30, 0) | 101, 27, 0 | 228, 71, 0 | see below |
| FEA result, mid range (0, 201, 255) | 0, 82, 92 | 0, 204, 227 | |
| FEA result, near the smallest value (0, 3, 255) | 0, 4, 91 | 0, 24, 226 | |

The colours in brackets are what three.js draws at those pixels now, from vertex colours kept as
floats; the first was also read off the legend's bar at the same value.

A CAD model was already the same picture: the renderer's lit path is three.js'
`MeshStandardMaterial` for one ambient light and one headlight (Lambert diffuse, a GGX highlight,
linear light in, sRGB out, no tone mapping), with the same two intensities, and both sides of a
face are lit from the side the camera is on. The FEA result was not, for three reasons:

1. **A metal on one, a matte surface on the other.** The bake's mesh GLB names no metalness, and
   glTF's default is fully metallic. three.js drew the result with that material: no diffuse
   light at all, only the headlight's highlight, about a ninth of the colour in linear light. The
   layer session draws its faces as a matte surface.
2. **sRGB numbers used as linear light.** A colour map's channels are sRGB, the numbers the legend
   writes into CSS. Both viewports took them as linear light and encoded the picture to sRGB again,
   so even a fully lit colour was lighter than its swatch (128 came out as 188).
3. **Lighting.** Both lit the result, so a colour depended on how its face was turned: between a
   half and 0.95 of it on the three.js-free viewport.

### What a result colour is now

A colour read against a legend has to be the legend's colour, on every renderer and whichever way
the face is turned. So:

- The paint kernels hand over **linear light** (`linearColormap` in `utils/scene/fea/colormaps.ts`,
  a table, no `pow` per vertex), which is what `ResultMeshLayer.setColors` always said it took.
- A **painted result is drawn flat**: the three.js-free viewport sets the instance's `Unlit` flag
  while the colours show; three.js keeps its material and replaces the lit colour by the colour
  itself where vertex colours are on (`utils/scene/fea/threeResultLook.ts`, one shared uniform).
  Unpainted, the faces are lit like any model.
- A result's faces are a **matte surface** on three.js too (metalness 0, roughness 1), so the
  unpainted model and a shaded result are the same there.
- **"Shade FEA results"** (on by default since version 2 of the settings) lights a painted result,
  for a user who wants the shape as well as the colour. It is the same picture on both, and it
  only darkens the legend's colour: in linear light the colour times
  `min(1, exposure * (ambient + headlight * N.L) / pi)`, one factor for all three channels
  (`utils/scene/fea/resultShading.ts`). Two things used to make it paler than the legend instead,
  mint and pale teal where the legend shows green and cyan: the matte material's highlight, which
  adds the same light to every channel and so lifts a saturated colour's weak channels off zero
  (about 0.06 of saturation lost on a large shell-and-beam model, both renderers), and, at a
  brightness that lights a face past its colour, each channel clipped at 1, which brings the weak
  channels up towards the strong one. A shaded result has no highlight now, and `exposure` scales
  the lights down so a face square to the headlight is at most its legend colour. three.js computes
  the factor in its shader from its own lights' diffuse terms (`threeResultLook.ts`); the adacpp
  renderer lights a colour by exactly that factor without the highlight, so the instance is given
  `specular = false` and `exposure` as its colour.
  Measured against the flat picture on the same camera (the flat colours are the legend's), the
  shaded faces' hue is within 0.4 degrees (median 0.1) and their saturation unchanged, on both.

After, at the same three pixels (the shaded rows are from another load, which the three.js-free
viewport framed a few pixels differently):

| What | three.js | three.js-free | Colour-map colour |
|---|---|---|---|
| Near the largest value | 255, 30, 0 | 255, 29, 0 | 255, 30, 0 |
| Mid range | 0, 201, 255 | 0, 201, 255 | 0, 201, 255 |
| Near the smallest value | 0, 3, 255 | 0, 2, 255 | 0, 3, 255 |
| Shaded ("Shade FEA results"), near the largest value | 226, 36, 17 | 226, 40, 17 | |
| Shaded, near the smallest value | 13, 15, 226 | 13, 15, 226 | |

Over the whole painted surface the colours of two renderers are within 3 levels of each other
(each channel's values taken in order of size, the mean distance: 2.8 between three.js and the
three.js-free viewport), flat or shaded; a shaded result is
15 to 23 from a flat one. A CAD model is within one level, pixel for pixel. The browser tests
(`tests/full/frontend/test_appearance.py`) assert both with room to spare, and that the lit
levels are the ones the two lights give.

Two things are left, both the renderer's to finish:

- The adacpp renderer keeps vertex colours as 8 bits of **linear** light a channel. That moves the
  darkest channel values by up to 6.4 levels (under 0.7 on average over a colour map); three.js
  keeps floats. Vertex colours kept as sRGB and decoded in the shader would make them exact.
- Inside an element both renderers blend the nodes' colours in linear light, and the legend's bar
  blends in sRGB: at a node the colour is the legend's, between nodes it is up to a few levels
  lighter (4 on average on a coarse mesh). Banded contours have one colour per band and are exact.
  Decoding in the fragment shader would settle this too, on both.

### The settings

| Setting | Default | three.js | adacpp renderer |
|---|---|---|---|
| Default colour: what geometry without a colour of its own is drawn in | `#e7e7e7` (0.8 linear, the grey ada writes) | the colour of each material marked as having none (`defaultBlackColor.ts`): black, or exactly ada's grey | `NativeScene` reads the GLB's materials once at load (`utils/glb/glbUncoloured.ts`) and draws those objects with the default colour as their segments' colour |
| Background | `#393939` | `scene.background` | `setBackground` |
| Brightness: multiplies both lights | 0.5 (1 is the lights the viewer had before the settings) | the two lights' intensities | `setLighting(ambient, headlight)` |
| Ambient share: how the light is split between the ambient light and the headlight | 0.529 (pi / 2 of pi / 2 + 1.4) | the two lights' intensities | `setLighting` |
| Shade FEA results | on | two uniforms (flat, exposure) | the instance's `Unlit` flag; shaded, no highlight and the exposure as its colour |
| FEA edge colour: a result's element edges (the shell grid, the beam solids' edges) | `#ffffff` | one shared `THREE.Color` per edge colour (`threeEdgeLook.ts`) | the edge layers' `setColor` (`layerSession.ts`) |
| FEA edge brightness: the edges' colour times this, on its sRGB value; the beam elements' grey edges too | 1 | the same | the same |

Brightness 1 and an ambient share of 0.529 are the look the viewer had before the settings, to the
number. A change is applied when the store changes, by a subscription: a light is two numbers, a
colour is three on a material or one pass over the segment states, and no geometry is touched.
Nothing is read per frame. They are kept in the browser (`ada-appearance`), and each is a command of
the palette (`core:option.*`, `layout/optionCommands.ts`).

Settings > Appearance (`components/options/AppearanceOptions.tsx`) holds everything that changes the
picture, also what other stores keep (edges, point size, sharpness), in groups with a "Default" each.
A setting the current renderer doesn't draw is shown there disabled, with the renderer that does. The
edge and point settings of `state/optionsStore.ts` are kept in the browser as well (`ada-view-options`).

Version 2 of the stored settings made brightness 0.5 and shaded results the defaults. Version 1
stored every setting whenever one changed, so a stored value cannot tell "left at the default" from
"chosen": `migrateAppearance` takes a version-1 value equal to the version-1 default (brightness 1,
results not shaded) as never chosen and gives it the new default, and keeps any other value.

three.js smooths a one-pixel line and the adacpp renderer does not, which is the difference left
between two pictures of a model with its edges.

### Colours given to objects

`ViewportApi.setObjectColors(refs, colour)` gives objects a colour (sRGB, `"#rrggbb"`) in place of
the model's own; `null` for `refs` is every object, `null` for the colour takes it back. `refs` is
read once and no ref is kept, as for `setSelection`.

| | Stored as | Drawn by |
|---|---|---|
| three.js | a packed colour per draw range on the `CustomBatchedMesh` (`setUserColors`) | the mesh's one colour attribute: while any range has a colour, the material is white and every vertex carries its colour, the mesh's own or the user's. No material and no group per object. |
| three.js-free | a packed colour per object on the model (`NativeScene.setObjectColors`) | each segment's colour, written with its hidden and selected state in the one pass `setSegmentStates` already was |

A given colour is the object's base colour: it is lit by the object's own material, hiding,
isolating and section planes do not look at it, and the selection is drawn over it (its overlay on
three.js; on the adacpp renderer hidden wins, then the selection, then the given colour, then the
default colour). It is linear light in 8 bits on the adacpp renderer, as vertex colours are.

**The elements of an FEA result are never recoloured.** A result's colours are the result's,
painted or not (the plain colour of an unpainted result is `setFeaUnpaintedColor`). A call that
names only such elements changes nothing and returns 0, and the dialog says why. On three.js any
mesh whose vertex colours are someone else's (a file's own, a colouring by property) is left alone
the same way.

Each call is one undo step: the history keeps the colours before and after it as a state only the
viewport that made it reads (`captureObjectColors` / `restoreObjectColors`, a copy of the packed
colours of the meshes or models that have any), through the history's store slices. The commands
are "Set colour of selection…" (a dialog; with nothing selected it says the colour goes to every
object) and "Reset colours", which gives every object its own colour back and also ends a
colouring by property; the Scene tree's menu has "Set colour…" and "Model's own colour" for its
selection. Per-object opacity is not offered: a segment's colour in the renderer has
no alpha of its own.

Recolouring 10,000 objects, measured in the unit tests on stand-ins for the GPU: 1.8 ms on the
three.js mesh, 2.2 ms on the three.js-free scene, one upload each, nothing made per object.

### Visual effects (native viewport only, for now)

The adacpp renderer can do more than flat CAD shading (adacpp `docs/render_effects.md`):

- an HDR target with tone mapping and bloom;
- image-based lighting, so metals look like metal;
- point lights that can flicker;
- emissive ramps, a part glowing and cooling down;
- particle emitters for sparks and smoke.

The viewport uses them in two ways.

- **The look is the viewer's.** Tone mapping, exposure, bloom and environment lighting are
  appearance settings (`toneMapping`, `exposure`, `bloom`, `bloomStrength`, `environment`,
  `environmentIntensity`, `environmentRotation`).
  `nativeLook()` turns them into the renderer's `setPost` / `setEnvironment`. At their defaults
  everything is off, and the renderer draws exactly as before and runs the same shaders.
- **The effects are the scene's.** A model carries them as plain data in its GLB's scene extras,
  under `ada_effects` (`ada.visit.gltf.effects.EffectSpec`, set with `RenderParams.effects`).
  - The viewport asks the renderer to read them at load (`loadGlb({effects: true})`). Emissive
    targets are object ids, resolved to the segments that draw them, so one object of a batched
    mesh can glow.
  - They are released with the model (`removeEffects`).
  - Every effect is a pure function of one clock, `setTime`. While the model's animations are on
    the timeline, that clock is the timeline's time, so scrubbing scrubs the effects. Otherwise it
    is seconds since the load, and the loop keeps drawing only while `animating()` says something
    still moves.

A plugin can offer the look without settings of its own. `ctx.appearance` (plugin API 1.38.0) has
`applyPreset("realistic" | "default")`, `current()` and `subscribe()`:

- **"realistic"** writes the Appearance settings: neutral tone mapping, a moderate bloom, and the studio
  environment, with the viewer's own lights turned down. It also remembers what it replaced.
- **"default"** puts back what "realistic" replaced. That is the user's own settings, not the factory
  defaults.

The settings stay the one source of truth and persist per user, so a plugin's "Realistic lighting"
switch and the Options panel always agree.

**Effects at runtime.** A plugin can also show effects without writing them into a model's file and loading
it again. `ctx.effects` (plugin API 1.40.0, `plugins/pluginEffects.ts`) takes the same description:

- `apply(sourceId, spec, {model})` shows lights, emitters and ramps in place of what was shown under that
  id. `clear(sourceId)` takes them away.
- Times are seconds on the playback clock, so the effects play, pause and scrub with everything on it.
- Positions are in the scene's coordinates, as a plugin's layers are.
- Ramps target object ids of `model` (a source name). The effects are drawn while that model is on
  screen.
- `drawn()` and `subscribe()` say whether the viewport on screen draws effects, so a plugin can tell the
  user where to see them.

What is applied is kept per plugin and source id and handed to each viewport that comes on screen
(`ViewportApi.applyEffects`). The native scene holds it across loads:

- a replacing load empties the renderer, and a model loaded again has other instances, so the effects
  are put on again after every load (`NativeScene.applyEffects`);
- lights and emitters go into one effect set, moved into the renderer's world;
- ramps are put on the segments of the targets and of everything below them (`setSegmentEmissive`),
  because the browser's `applyEffects` has no model to resolve targets against.

![A generic effects scene on the timeline at 2.5 s: a torch travels along a strip it lays, with flicker, sparks and smoke](../screenshots/ada-studio/native-effects-t2.5.png)
![The same at 6 s: each piece glows from the moment it is laid and cools down](../screenshots/ada-studio/native-effects-t6.png)
![At 6 s with ACES tone mapping, bloom and environment lighting](../screenshots/ada-studio/native-effects-look.png)

The three.js viewport draws none of this yet: it ignores the settings and the extras. A basic
three.js counterpart is follow-up work. It would map tone mapping and exposure onto the renderer,
use `RoomEnvironment` through PMREM, `PointLight`s with the same flicker noise, `emissive` with the
ramp, `UnrealBloomPass` and a `Points` emitter.

### Presentation (native viewport only)

The model can also be shown as a picture: standing in a sea with its own sky, lit by a sun with shadows, in
weathered and painted steel. The renderer calls it the presentation mode (adacpp `docs/render_effects.md`).
It is off until a plugin asks for it, and the plain view costs nothing extra.

`ctx.presentation` (plugin API 1.53.0, `plugins/pluginPresentation.ts`):

- `apply(spec)` shows a `PresentationDescription`: `ocean`, `appearance` (sun and steel), `materials` (paints),
  `objects` (which model or objects have which paint), `floating` (which models move on the waves; the others stand
  still) and `look` (tone mapping, exposure, bloom). Every setting is optional and has the renderer's name and unit. Heights are in the model's own coordinates, so a sea level holds
  wherever the scene's offset puts the model.
- `clear()` is back to the plain view. With several plugins the one that came last is shown.
- `drawn()` and `subscribe()` say whether the viewport on screen can show it, so a plugin can offer to change to
  this one.
- `save(file)` (1.54.0, `utils/scene/presentationExport.ts`) saves the view as a PNG, or as an MP4 when it is given a
  length in `seconds`. A film moves the clock on by one frame at a time instead of recording the screen, so it runs
  evenly on a slow computer too. The camera may be moved meanwhile, and the film follows it.

It changes what is drawn and nothing else: selecting, hiding, colouring, cutting and measuring work as before.
The native scene (`NativeScene.applyPresentation`, `native/nativePresentation.ts`) looks after the rest:

- the ground grid and the feature edges are left out while it is shown;
- the user's Appearance settings are kept, and are drawn again when it is cleared. Meanwhile the presentation's own
  tone mapping and bloom are used, and a sea brings its own background and sky;
- the paints are put on again after every load, since a model loaded again has other instances;
- `apply` may be called for every step of a slider: only the settings that differ are sent to the renderer;
- the loop keeps drawing while there is a sea, on the effects' clock;
- a floating model moves in the renderer alone: a selected object of it has the selection's colour without the
  outline, and labels stay where the model is at rest.

## What the next slices have to settle

These are open design points, ordered by how much of the viewer depends on them.

1. **The interface features program against.** A feature that reaches into `THREE.Scene` exists on
   one viewport only. `src/frontend/src/viewport/api` is the interface both stand behind:
   `ViewportApi` (the selection as object refs and its changes, hiding, showing and isolating
   objects, how each is drawn, the model's box, what a box or a screen rectangle takes, its undoable state, fit, named views, reset, orbit and pan by step), implemented by `threeViewport.ts` over the three.js scene and by
   `native/nativeViewportApi.ts` over `NativeScene`. The viewport on screen registers itself
   (`setActiveViewport`); commands ask `activeViewport()`, and the keys are bound once for both in
   `viewportShortcuts.ts`. A viewport says what it cannot do yet (`unavailable(feature)`), and the
   command is offered disabled with that reason. The interface grows one feature area at a time:
   a colour per object is on it (see "Appearance on every renderer"); still to come are an
   object's transparency and its bounds.
   Overlay geometry (lines, points) by handle is `overlays(name)`. An area not on it yet still goes straight to
   three.js and is absent on the three.js-free viewport.
2. **Where per-object state lives.** `CustomBatchedMesh` owns hidden and selected ranges, and a
   number of scene objects update themselves in `onBeforeRender`. Without three.js there is no such hook: state has to live in stores keyed by object id,
   and whatever follows the camera or the animation has to be driven from the frame loop.
3. **The model beyond geometry.** `GLTFLoader` also gives the main viewer the node hierarchy, the
   `ADA_EXT_data` extension (design / simulation objects, FEA metadata) and animations (node
   animation is on the interface as `modelAnimation()`, which both viewports answer: see "Layers
   that change over time, and one clock"; what is left there is the box of a part that has moved,
   and two animations of one file that move the same node). The native
   path gets the hierarchy from the reader, which also hands back the extension data as JSON text:
   it is announced with the model (`LoadedModelInfo.adaExtData`), and the panels' side keeps it by
   source name (`state/sourceExtensions.ts`) and reads the analysis concepts and the design-to-analysis
   link from it (see "What a model says beside its geometry"). A streamed FEA result does not come through the reader at all: its mesh is
   read as typed arrays and drawn through result layers (above), which name the elements as the
   mesh's objects, so they are picked, selected and hidden like a loaded model's.
4. **Section planes and caps.** The planes are plain data in `state/sectionStore` (no three.js),
   and both viewports cut by them, so the section commands and the panel's sliders work on either.
   On the three.js-free viewport the reader flags single-sided surfaces as closed solids, so their
   cut is filled, and `native/sectionGizmo.ts` draws the active plane's outline and an arrow that
   drags it (helper lines on top, hit-tested on screen).
5. **Labels and markers.** Both viewports draw them from plain data. A feature asks the viewport
   on screen for a layer of billboards (`ViewportApi.billboards(name)`, `viewport/api/billboards.ts`)
   and adds camera-facing images to it by handle: a world position, an image painted on a plain
   canvas, and a height in world units or in pixels. The three.js viewport draws each as a
   `THREE.Sprite` (`threeBillboards.ts`), the three.js-free one as a sprite of the renderer with the
   canvas' pixels as its texture (`native/nativeBillboards.ts`); a load empties the renderer's scene,
   so that layer keeps the pixels and makes its sprites again. Where an object is comes from the
   viewport too (`objectsCentre`), as does a change of selection (`onSelectionChange`). The type
   icons of a procedural model and the names of the selected objects ("Object names") are drawn
   this way, by controllers that follow the viewport on screen (`followActiveViewport`). The number labels
   of an FEA result are HTML placed through the viewport (`projectToScreen`, `onCameraChange`), on
   either one. A plugin's labels (`addLabels`), which can pin to FEA elements and are cut by
   section planes at their anchor, are billboards too (see "Overlays on both viewports").
6. **Controls parity.** The renderer's camera covers orbit, pan, zoom, zoom towards the cursor, fit
   to the model or the selection, named views and the user's input mapping. Still the main
   viewer's only: the orientation gizmo and 3D-mouse input. The projection setting is plain data
   (`state/projectionStore`), which this viewport follows with the renderer's own camera
   (`cameraSetOrthographic`). In the orthographic view the screen-sized billboards are scaled by
   the view's height in the world before each frame (`NativeScene.onBeforeDraw`), their clicks are
   hit-tested for that projection (`BillboardCamera.orthoHeight`), and the clip range is the
   renderer's own, which spans the scene on both sides of the camera. A fit there uses the shared
   orthographic fit (`viewport/api/cameraFrame` `orthoFramePose`), as on the three.js viewport.
7. **Uses of three.js outside the main viewport.** The cell builder is ported (see "The cell
   builder" below). The equipment preview, the robot (STL) loader, the FEA GLB assembly (`GLTFLoader` / `GLTFExporter` used to build data, not
   to draw) and the three.js embed each need a decision of their own: ported, exempt, or dropped.

The slice is there to make these concrete on real models before any of them is decided.

## Not on the three.js-free viewport yet

- **Scene annotations** (`registerSceneAnnotations`): neither a plugin's lines nor their labels are
  drawn. `SceneAnnotationsController` is mounted on the three.js viewport only, and the lines are
  three.js objects. `ViewportApi.unavailable("scene-annotations")` answers with the reason.

## The cell builder

The procedural cell builder (`components/viewer/cellbuilder`) works on both viewports with one scene
logic. Its cells, ghost, gizmos, resize handles, dimension lines, info label, refs and CAD previews
are three.js objects, picked with a three.js raycaster, on either viewport; three.js is the builder's
data model here, as it is the main viewer's. What differs is one interface, `BuilderViewHost`
(`cellbuilder/viewHost.ts`): where the objects live, the camera they are picked and sized with, the
element the pointer arrives on, how the camera is held during a drag, the loaded geometry an
equipment box fits to, and the ground grid.

- On the three.js viewport (`threeViewHost`) the objects are in its scene, drawn by its renderer.
- On the three.js-free one (`cellbuilder/nativeViewHost.ts`) they are in a scene of the builder's
  own. `viewport/sceneMirror.ts` draws that scene through the viewport's overlays (meshes per
  material group, lines, fat lines) and billboards (sprites), before each frame and whenever the
  builder asks for one (`requestRender` tells `onRenderRequest` listeners). A camera is kept in step
  with the viewport's (`ViewportApi.cameraMatrices`), in its orthographic mode when the view is
  orthographic. The presses the builder makes a drag of (a gizmo handle, a face, a resize handle)
  and the selection rectangle over the cells are taken from the camera (`ViewportApi.takePresses`).
  The cells follow the viewport's model offset, as they follow the three.js loader's.

The interface methods it reads are optional on `ViewportApi` and internal (not plugin API):
`cameraMatrices`, `elements`, `takePresses`, `setGroundGridHidden`, `objectsNamed` (the CAD an
equipment box fits to) and `shiftSource` (a compiled model shown beside the cells).

What still differs: a lit material (a "Show as CAD" preview) is drawn with a fixed light baked into
its colours, as overlays are unlit; the renderer blends see-through faces as it blends any
transparent instance, which hides the edges behind a see-through face; and the port snap of an
equipment fitted to its CAD snaps to the CAD's outline (its feature edges), not every vertex.
