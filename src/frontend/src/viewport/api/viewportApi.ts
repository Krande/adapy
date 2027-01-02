// What a viewport does for the rest of the viewer, whichever one is on screen: the three.js viewport or
// the three.js-free one. Commands, keys and panels talk to this interface instead of reaching into a
// THREE.Scene, so a feature written against it works on both, and the choice of viewport is one setting.
//
// The interface grows a feature area at a time as each is moved onto it. An area that is not here yet
// still goes straight to three.js and is simply absent on the three.js-free viewport. Nothing in this
// module (or anything it imports at runtime) may import three.js: the three.js-free viewport's chunk
// depends on it.
import type {ViewportResults} from "./resultLayer";
import type {BeginFrameCapture} from "./frameCapture";
import {type CameraView} from "@/layout/coreCommandIds";
import type {BillboardLayer, Point3} from "./billboards";
import type {OverlayLayer} from "./overlayLayer";
import type {ImageLayer} from "./imageLayer";
import type {ViewportBoxSelection} from "./boxSelection";
import type {ViewportUndoState} from "./viewportState";
import type {ViewportObjectColors} from "./objectColors";
import type {SourceObjects} from "./sourceObjects";
import type {ViewportObjectFade} from "./objectFade";
import type {ViewportTransparentView} from "./transparentView";
import type {ModelNodePoser} from "./modelPose";
import type {ViewMeasurer} from "./viewMeasurer";
import type {ApplyEffectsOptions, EffectsDescription, ViewportEffects} from "./viewportEffects";

export type ViewportKind = "three" | "native";

/** Things one viewport can do and another cannot yet. A caller asks before offering it. */
export type ViewportFeature = "fit-selection" | "orthographic" | "scene-annotations";

/** The node animation of the models on screen (their parts moving over time), shown a moment at a
 *  time. What the playback clock (state/playbackClock.ts) plays as one of its tracks. */
export interface ModelAnimation {
    /** Seconds: the longest of the models' animations. */
    readonly duration: number;
    /** Put every animated part where it is at `t` seconds. Allocates nothing. */
    showTime(t: number): void;
}

/** One object of a loaded model: the model's key and the object's id in it (the GLB's own id for it,
 *  which a Scene tree row carries as `model_key` and `rangeId`). The identity panels use; neither
 *  viewport's own representation of the object appears outside it. */
export interface ObjectRef {
    model: string;
    id: string;
    /** The GLB node that draws it, when the caller already knows (a tree row does): it saves a
     *  viewport that works per node a lookup. Never required. */
    node?: string | null;
}

/** A selected object and its box in the model's own coordinates: those of the loaded model's file
 *  (the frame `ctx.scene.addLines` / `addPointLayer` take positions in), not the viewport's world,
 *  which is recentred on what was loaded. What `selectionBoxes` answers, one per object. */
export interface SelectedObjectBox {
    /** The model (source) the object belongs to, as ObjectRef.model. */
    model: string;
    /** The object's id, as ObjectRef.id. */
    id: string;
    /** The object's name as the GLB/tree names it (the node or draw-range name a user sees), or null. */
    name: string | null;
    /** The names of the object's ancestors from the model's root down (excluding the object), e.g.
     *  ["model.glb", "Mini", "deck_a"]; [] if unknown. Lets a caller group by a top-level node (one
     *  per structure). */
    path: string[];
    /** Axis-aligned box in the model's own (file) coordinates. */
    min: [number, number, number];
    max: [number, number, number];
}

/** A box of a viewport's world (min xyz, max xyz) in the model's own coordinates, for a viewport
 *  that places its models at world = model + offset (null: no offset). */
export function modelBox(min: ArrayLike<number>, max: ArrayLike<number>, offset: ArrayLike<number> | null): Pick<SelectedObjectBox, "min" | "max"> {
    const o = offset ?? [0, 0, 0];
    return {min: [min[0] - o[0], min[1] - o[1], min[2] - o[2]], max: [max[0] - o[0], max[1] - o[1], max[2] - o[2]]};
}

export interface ViewportCameraPose {
    eye: [number, number, number];
    target: [number, number, number];
    up: [number, number, number];
    /** The view's roll about its direction, radians, as `setCameraPose` takes it: `up` turned by it
     *  about the view direction is the camera's own up. Absent: level (or a viewport that rolls by
     *  its `up`). */
    roll?: number;
    fovDeg: number;
}

export interface SetSelectionOptions {
    /** Add to the selection instead of replacing it. */
    add?: boolean;
    /** Runs as part of the same step: state that belongs to the selection (what the object info
     *  names), so an undo takes both back. */
    within?: () => void;
    /** Selections made with the same key in quick succession are one undo step: what re-applies
     *  while something is dragged (a selection box's handles). */
    coalesce?: string;
}

/** Reads how one object is drawn now: "shown", "hidden", or null when the viewport draws nothing for
 *  it (a level of the hierarchy). Good for one pass over many objects; get a new one after a change. */
export type ObjectVisibilityReader = (model: string, id: string, node?: string | null) => "shown" | "hidden" | null;

/** A box in the world: min x, y, z, max x, y, z. */
export type ModelBounds = [number, number, number, number, number, number];

export interface ViewportApi {
    readonly kind: ViewportKind;
    /** Why this viewport cannot do `feature`, in words for the user; null when it can. */
    unavailable(feature: ViewportFeature): string | null;

    // Selection and visibility, of the model's objects.
    selectionCount(): number;
    /** The selected objects. */
    selection(): ObjectRef[];
    /** A value that is a different one whenever the selection has changed. */
    selectionToken(): unknown;
    /** Called after each change of the selection. Returns the unsubscribe function. */
    onSelectionChange(listener: () => void): () => void;
    /** Make `refs` the selection (one undo step where the viewport has undo). Objects that are not
     *  drawn (a level of the hierarchy, an unknown id) are left out. */
    /** Returns how many objects it selected. `refs` is read once, in order, and no ref is kept: a
     *  caller selecting thousands of objects may yield one object over and over with new values. */
    setSelection(refs: Iterable<ObjectRef>, options?: SetSelectionOptions): number;
    clearSelection(): void;
    hideSelected(): void;
    /** Hide everything that is not selected. */
    hideOthers(): void;
    showAll(): void;
    /** Swap what is shown for what is hidden (GeniE's "Show complement", Alt+Q): a double call is
     *  the identity. Clears the selection, as hiding does. Optional: a viewport that does not
     *  implement it simply has no command for it (`core:show-complement` is then not offered). */
    showComplement?(): void;
    /** Whether anything in this viewport is hidden now -- the "Nothing is hidden" disabled reason
     *  for `core:show-complement`. Paired with `showComplement`; absent on a viewport that does
     *  not implement it. */
    hasHidden?(): boolean;
    /** How many objects are hidden now, each counted once (however many meshes draw it). Optional:
     *  a viewport without it has no count to give. */
    hiddenCount?(): number;
    /** Optional O(|hidden|) lookup of hidden object IDs belonging to `model` (avoids scanning every object). */
    hiddenIdsForModel?(model: string): ReadonlySet<string>;
    /** Hide `refs` (one undo step where the viewport has undo); the selection is cleared, as its
     *  highlight would keep drawing what was hidden. */
    hide(refs: Iterable<ObjectRef>): void;
    show(refs: Iterable<ObjectRef>): void;
    /** Show `refs` and hide everything else. As with `setSelection`, `refs` is read once and no
     *  ref is kept. */
    isolate(refs: Iterable<ObjectRef>): void;
    objectVisibility(): ObjectVisibilityReader;
    // Undo: the selection and what is hidden as a state the history captures before an action and
    // puts back on undo and redo (./viewportState.ts). Each of the calls above that changes either is
    // one undo step.
    captureState: ViewportUndoState["captureState"];
    stateChange: ViewportUndoState["stateChange"];
    restoreState: ViewportUndoState["restoreState"];
    // Colours the user gives objects in place of the model's own (./objectColors.ts).
    setObjectColors: ViewportObjectColors["setObjectColors"];
    objectColorCount: ViewportObjectColors["objectColorCount"];
    captureObjectColors: ViewportObjectColors["captureObjectColors"];
    restoreObjectColors: ViewportObjectColors["restoreObjectColors"];
    // Objects a tool marks for a while, in colours of its own (no undo step).
    setObjectMarks?: ViewportObjectColors["setObjectMarks"];
    // Objects a tool fades for a while, around the few it keeps solid (./objectFade.ts; no undo step).
    setObjectFade?: ViewportObjectFade["setObjectFade"];
    // Topology Output's Transparent view, around the few kept opaque (./transparentView.ts).
    setTransparentView?: ViewportTransparentView["setTransparentView"];
    /** Where the origin of the model loaded from `sourceName` is in the world: the offset its
     *  loader moved it by (state/sceneFrameStore has the scene's one offset). Null when no such model
     *  is on screen. */
    sourceOrigin(sourceName: string): Point3 | null;

    /** The box (min xyz, max xyz) of the models on screen, null with none: CAD models, and a FEA model or
     *  result with all it is drawn as (faces, element edges, beams as lines or as sections). The
     *  undeformed shape: it does not follow the step or the deformation scale. The same object until it
     *  changes. */
    modelBounds(): ModelBounds | null;
    /** Called when `modelBounds` has changed: a model came, went or was replaced. Not called for a
     *  frame, a step, a field or a deformation scale. Returns the unsubscribe function. */
    onModelBoundsChange(listener: () => void): () => void;
    /** Drawing an FEA result: meshes whose colours and displacement are replaced step by step
     *  (./resultLayer.ts). */
    readonly results: ViewportResults;

    /** Take the model loaded from `sourceName` off the screen, when this viewport holds its models
     *  itself; false when it does not (the three.js scene's models are unloaded with the scene). */
    unloadSource(sourceName: string): boolean;
    /** Take every model off the screen (Clear / Remove all), whichever renderer this viewport is:
     *  the loaded models and any result mesh, with their selection and hidden state. The scene's
     *  bookkeeping (tree, loaded sources, FEA session) is `clearScene`'s, which calls this. */
    clearModels(): void;
    /** Save a picture of the view as it is now (a PNG download), as `fileName` (default
     *  "screenshot.png"). */
    saveScreenshot(fileName?: string): void;
    /** The view as a picture of `width` x `height`, null when it can't be drawn now. A viewport without it is drawn by
     *  utils/takeScreenshot (three.js). */
    picture?(width: number, height: number): HTMLCanvasElement | null;
    /** Capture a run of frames at an export's size, for an animation export (./frameCapture.ts).
     *  Optional: a viewport without it exports nothing. */
    beginFrameCapture?: BeginFrameCapture;

    /** For measuring what this viewport's frames cost (./viewMeasurer.ts), from the view as it is now. Its code is
     *  loaded by the call. Optional: a viewport without it can't be measured. */
    measurer?(): Promise<ViewMeasurer>;

    // The camera.
    /** Where the camera is and what it looks at, for input that moves it directly (a 3D mouse).
     *  `up` is the world's up axis, not the camera's own; null before there is a camera. */
    cameraPose(): ViewportCameraPose | null;
    /** Put the camera at `eye` looking at `target`, rolled by `roll` radians about that direction. */
    setCameraPose(eye: Point3, target: Point3, roll: number): void;
    /** Set the camera's vertical field of view (degrees), keeping where it is and what it looks at:
     *  what looking through a scene camera with its own lens needs. Optional: a viewport without it
     *  keeps its own field of view. */
    setCameraFov?(fovDeg: number): void;
    fitAll(): void;
    fitSelection(): void;
    setView(view: CameraView): void;
    resetCamera(): void;
    /** One keyboard step of orbit: `right` around the up axis, `up` over the top; negative the other way. */
    orbitStep(right: number, up: number): void;
    /** One keyboard step of pan in the plane of the screen. */
    panStep(right: number, up: number): void;

    // Labels, markers and icons over the model.
    /** A point in the middle of what `refs` draw, in world space: where a label or a marker for them
     *  goes. Null when none of them is drawn. */
    objectsCentre(refs: readonly ObjectRef[]): Point3 | null;
    /** The viewport's layer of camera-facing images called `name`, made on first use; asking again
     *  gives the same layer until it is disposed. */
    billboards(name: string): BillboardLayer;
    /** The viewport's layer of lines and points called `name` (./overlayLayer.ts), made on first
     *  use; asking again gives the same layer until it is disposed. */
    overlays(name: string): OverlayLayer;
    /** The viewport's layer of images lying in the world called `name` (./imageLayer.ts), made on
     *  first use; asking again gives the same layer until it is disposed. */
    images(name: string): ImageLayer;
    /** The node animation of the models on screen; null when none of them has one. The same object
     *  until the models change. */
    modelAnimation(): ModelAnimation | null;
    /** The nodes called `names` of the model loaded as `sourceName`, for a caller that places them
     *  itself (./modelPose.ts); null when no such model is on screen, or this viewport cannot place
     *  its nodes. Callers hold a `ModelPose`, which asks again when the model or the viewport changes. */
    modelNodes(sourceName: string, names: readonly string[]): ModelNodePoser | null;
    /** Whether this viewport draws visual effects (./viewportEffects.ts). Absent: it draws none. */
    drawsEffects?(): boolean;
    /** Hold `spec`'s effects until removed (./viewportEffects.ts); null when this viewport draws none.
     *  Callers hold them through `ctx.effects`, which applies them again on a viewport that comes on screen. */
    applyEffects?(spec: EffectsDescription, options?: ApplyEffectsOptions): ViewportEffects | null;
    /** Orbit about `point` from now on (what a double-click on the model does). */
    setOrbitPivot(point: Point3): void;
    /** Frame the camera on a box in the world (min xyz, max xyz), keeping the direction it looks
     *  in. False when there is no camera yet or the box is empty. */
    fitBox(min: Point3, max: Point3): boolean;

    // Box selection: what a box in the world or a rectangle on the screen takes (./boxSelection.ts).
    objectsInBox: ViewportBoxSelection["objectsInBox"];
    objectsInScreenRect: ViewportBoxSelection["objectsInScreenRect"];
    selectionBounds: ViewportBoxSelection["selectionBounds"];
    /** Each selected object that is drawn and has geometry, with its box in the model's own
     *  coordinates, its name and the names above it; [] when nothing is selected. A selected object
     *  that is hidden is still in it; a level of the hierarchy that draws nothing is not. */
    selectionBoxes(): SelectedObjectBox[];
    // Screen positions, for what is drawn in HTML over the view (number labels).
    /** Where `count` world points (xyz each, in `world`) are in the view now: per point, x and y in
     *  CSS pixels from the view's top-left corner and the depth (0 at the near plane, 1 at the far
     *  one) into `out`, three numbers each; a point behind the camera gets NaN. Returns the view's
     *  size in CSS pixels. Nothing is allocated per point. */
    projectToScreen(world: Float32Array, count: number, out: Float32Array): {width: number; height: number};
    /** Called when the camera has moved or the view has changed size: what was projected is out
     *  of date. A viewport that draws only when something changed may call it for every frame it
     *  draws. Returns the unsubscribe function. */
    onCameraChange(listener: () => void): () => void;
    /** Optional pre-draw camera step notification (fires after camera update and before rendering,
     *  so linked viewports can sync poses and draw in the same frame without 1-frame lag). */
    onCameraStep?(listener: () => void): () => void;

    // Pointing at the model: what the Measure tab snaps to (utils/measure). Optional: a viewport
    // without them measures nothing.
    /** What is drawn at a point of the view (CSS pixels from its top-left corner): the object hit,
     *  when it is one, and the point of its surface in the world. Null for empty space. */
    surfaceAt?(x: number, y: number): Promise<SurfaceHit | null>;
    /** The feature edges of one object -- its outline as the viewport draws it: the boundary, and the
     *  folds sharper than 30 degrees -- in the world, six numbers per segment. Null when the viewport
     *  cannot say (an object it does not draw, a part that moves). */
    featureEdges?(ref: ObjectRef): Float32Array | null;

    // What a tool that keeps a three.js scene of its own reads to draw it through this viewport (the
    // cell builder on the three.js-free viewport, components/viewer/cellbuilder/nativeViewHost.ts).
    // Optional: the three.js viewport draws such a scene itself.
    /** The camera as it draws now: its view and projection matrices (column-major, clip depth 0 at
     *  the near plane and 1 at the far one) and the view's size in CSS pixels. */
    cameraMatrices?(): {view: Float32Array; proj: Float32Array; width: number; height: number};
    /** The element the view fills and the one its pointer events arrive on. */
    elements?(): {view: HTMLElement; input: HTMLElement};
    /** Ask `taker` at each press, before the camera and the viewport's own drags: a handler it
     *  returns gets every move of that drag, and the camera neither moves for it nor selects on its
     *  release. Returns the function that stops asking. */
    takePresses?(taker: (e: PointerEvent) => ((move: PointerEvent) => void) | null): () => void;
    /** Leave the ground grid out (a tool draws a grid of its own), or draw it again as the Ground
     *  grid switch says. */
    setGroundGridHidden?(hidden: boolean): void;
    /** The objects drawn whose own name is `name`, each with its box in the world. */
    objectsNamed?(name: string): {ref: ObjectRef; min: Point3; max: Point3}[];
    /** One object's vertices in the world, three numbers each, in the order its file lists them:
     *  what the three.js viewport's mesh of it holds (an equipment's port snaps to them). Null when
     *  the viewport cannot say. */
    objectVertices?(ref: ObjectRef): Float32Array | null;
    /** The objects of the model loaded from `sourceName`: names, boxes and triangles (./sourceObjects.ts).
     *  Null when no such model is on screen. Read now; ask again when the models change. */
    sourceObjects?(sourceName: string): SourceObjects | null;
    /** Draw the model loaded from `sourceName` moved by `shift` in the world from where it was
     *  placed ([0, 0, 0] puts it back), and return its box as placed (min xyz, max xyz, without the
     *  shift); null when no such model is on screen. What shows a compiled model beside the cell
     *  builder's cells (utils/scene/handlers/side_by_side.ts). */
    shiftSource?(sourceName: string, shift: Point3): [number, number, number, number, number, number] | null;
}

/** What `surfaceAt` found under a point of the view. */
export interface SurfaceHit {
    ref: ObjectRef | null;
    world: Point3;
}

let active: ViewportApi | null = null;
const listeners = new Set<() => void>();

/** The viewport on screen, or null when there is no 3D view. */
export function activeViewport(): ViewportApi | null {
    return active;
}

/** Make `viewport` the one on screen. Returns the function that withdraws it (when it unmounts); a
 *  viewport that has since been replaced withdraws nothing. */
export function setActiveViewport(viewport: ViewportApi): () => void {
    active = viewport;
    listeners.forEach((l) => l());
    return () => {
        if (active !== viewport) return;
        active = null;
        listeners.forEach((l) => l());
    };
}

/** Called whenever the viewport on screen changes. Returns the unsubscribe function. */
export function onActiveViewportChange(listener: () => void): () => void {
    listeners.add(listener);
    return () => void listeners.delete(listener);
}

/** Resolves once a viewport is on screen, however long that takes: at once when one is. */
export function whenViewportUp(): Promise<void> {
    if (active) return Promise.resolve();
    return new Promise((resolve) => {
        const off = onActiveViewportChange(() => {
            if (!active) return;
            off();
            resolve();
        });
    });
}

/** Called whenever the selection on screen may have changed: the viewport's selection did, or another
 *  viewport took its place. What a panel subscribes to (see `useViewportSelection`). */
export function subscribeSelection(listener: () => void): () => void {
    let off = active?.onSelectionChange(listener) ?? null;
    const offViewport = onActiveViewportChange(() => {
        off?.();
        off = active?.onSelectionChange(listener) ?? null;
        listener();
    });
    return () => {
        off?.();
        offViewport();
    };
}

/** Called whenever the box of the models on screen may have changed: the viewport's did, or another
 *  viewport took its place. What a panel subscribes to (see `useModelBounds`). */
export function subscribeModelBounds(listener: () => void): () => void {
    let off = active?.onModelBoundsChange(listener) ?? null;
    const offViewport = onActiveViewportChange(() => {
        off?.();
        off = active?.onModelBoundsChange(listener) ?? null;
        listener();
    });
    return () => {
        off?.();
        offViewport();
    };
}

/** Keep something attached to whichever viewport is on screen: `attach` runs for the one there now and
 *  for each that replaces it, and what it returns is called when that viewport leaves. Returns the
 *  function that detaches for good. */
export function followActiveViewport(attach: (viewport: ViewportApi) => () => void): () => void {
    let detach: (() => void) | null = null;
    let attached: ViewportApi | null = null;
    const follow = () => {
        if (active === attached) return;
        detach?.();
        attached = active;
        detach = active ? attach(active) : null;
    };
    follow();
    const off = onActiveViewportChange(follow);
    return () => {
        off();
        detach?.();
        detach = null;
    };
}

export const NO_VIEWPORT = "No 3D view";

/** A model a viewport loaded without building a three.js scene for it: what the panels need to list it. */
export interface LoadedModelInfo {
    /** True when it joined the models on screen instead of replacing them. */
    added?: boolean;
    model: string;
    sourceName: string;
    /** What the model is called to a person (its root row in the Scene tree), when its loader was
     *  told; the model's own root name or the source name otherwise. */
    displayName?: string;
    /** The GLB scene's extras, as JSON text ("" when it has none). */
    sceneExtras: string;
    /** The same extras as an object, from a viewport that made them itself instead of reading
     *  them from a file; `sceneExtras` is then "". */
    extras?: Record<string, unknown>;
    /** The root `ADA_EXT_data` extension, as JSON text ("" when it has none). */
    adaExtData?: string;
    /** Reads one of the file's buffer views (what the extension refers to by index); null when
     *  there is none. Good during the announcement only: a listener does not keep it. */
    bufferView?: (index: number) => Uint8Array | null;
}

/** A click in a viewport: the object under it, or null for empty space. */
export interface ViewportPick {
    ref: ObjectRef | null;
    /** Where on the object, in the model's own coordinates, when the viewport says (what the
     *  Selected Object panel shows as the clicked coordinate); absent or null when it does not. */
    point?: [number, number, number] | null;
}

/** The clicked coordinate a pick names: its point on an object, else none. */
export function pickCoordinate(pick: ViewportPick): {x: number; y: number; z: number} | null {
    if (!pick.ref || !pick.point) return null;
    const [x, y, z] = pick.point;
    return {x, y, z};
}

function channel<T>(): {on: (listener: (value: T) => void) => () => void; emit: (value: T) => void} {
    const subscribers = new Set<(value: T) => void>();
    return {
        on: (listener) => {
            subscribers.add(listener);
            return () => void subscribers.delete(listener);
        },
        // Each is told, whatever another does with it; the first failure goes to whoever announced.
        emit: (value) => {
            const errors: unknown[] = [];
            subscribers.forEach((l) => {
                try {
                    l(value);
                } catch (err) {
                    errors.push(err);
                }
            });
            if (errors.length) throw errors[0];
        },
    };
}

const modelLoaded = channel<LoadedModelInfo>();
const picked = channel<ViewportPick>();
/** A viewport replaced what it shows with this model. The panels' side listens (the Scene tree). */
export const onModelLoaded = modelLoaded.on;
export const notifyModelLoaded = modelLoaded.emit;
/** A viewport's click picked an object (or nothing), after it updated its selection. */
export const onViewportPick = picked.on;
export const notifyViewportPick = picked.emit;

const animationChanged = channel<void>();
/** The models on screen changed in a way that may have changed `modelAnimation()`: one with an
 *  animation was loaded, or removed. */
export const onModelAnimationChange = animationChanged.on;
export const notifyModelAnimationChange = (): void => animationChanged.emit();
