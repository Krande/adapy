// The three.js-free viewport's scene: a GLB read by adacpp's own reader, drawn by its WebGPU renderer
// under the renderer's own camera, with pick, select and hide resolved per segment (one object each).
// There is no THREE.Scene behind it and no scene model on this side either: the reader reports the
// model's objects and which one each segment draws, per-object state is segment state in the renderer,
// and input is mapped to the camera's semantic operations (orbit, pan, zoom, fit, look from).
import type {ResultMeshData} from "@/viewport/api/resultLayer";
import {invert4} from "@/viewport/api/mat4";
import {MAX_FOLLOWED_VERTICES, MovingPart, layerPart} from "@/viewport/native/movingOutline";
import {NativeResultLayer} from "./nativeResultLayer";
import {glbNamesAnimations} from "@/utils/glb/glbBufferView";
import {makeGlbPosable, type PosableGlb} from "@/utils/glb/glbPosable";
import type {ModelNodePoser} from "@/viewport/api/modelPose";
import {leaveWorkBehind} from "@/viewport/api/workLeftBehind";
import type {ApplyEffectsOptions, EffectData, EffectsClock, EffectsDescription, ViewportEffects} from "@/viewport/api/viewportEffects";
import {placeInstance, planNodePlacement} from "./nodePlacement";
import {notifyModelAnimationChange, type ModelAnimation, type ViewportCameraPose} from "@/viewport/api/viewportApi";
import {growObjectBounds, indexResultSegments, resultSegments} from "./resultObjects";
import {useCameraControlsStore} from "@/state/cameraControlsStore";
import {useVisibilityStore} from "@/state/visibilityStore";
import {dragAction, mouseButtonOf, wheelZoomFactor, type CameraAction} from "@/utils/camera/cameraMapping";
import {acquireSharedRenderer, startOnSharedCanvas, useWebGpuAdapter} from "@/viewport/adacpp/rendererModule";
import {CullCounts, type PanelCounters} from "./cullCounts";
import type {FrameRecorder, TargetsRemade} from "./frameRecorder";
import {rolledUpAxis} from "@/utils/camera/roll";
import {nativeViewPose} from "./viewPose";
import {linearColor, srgbChannel, srgbHexText} from "@/utils/scene/sceneColor";
import {useOptionsStore} from "@/state/optionsStore";
import {useGroundGridStore} from "@/state/groundGridStore";
import {EDGE_HIDDEN_FACE_PX, usePerfStore, type NativeMsaa} from "@/state/perfStore";
import {LOOK_SETTINGS, defaultColorLinear, hexChannels, hexLinear, lightIntensities, nativeLook, selectionEdgeColor, useAppearanceStore} from "@/state/appearanceStore";
import {glbUncoloured, UNCOLOURED_BLACK} from "@/utils/glb/glbUncoloured";
import type {ObjectColorState} from "@/viewport/api/objectColors";
import {FADE_COLOR} from "@/viewport/api/objectFade";
import {type Box6, type Vec3} from "@/viewport/api/sceneFrame";
import {placeInSceneFrame, sceneOffset, useSceneFrameStore} from "@/state/sceneFrameStore";
import {glbObjectReader, type GlbObjectReader, type NodeTriangles} from "@/utils/glb/glbObjectTriangles";
import type {SourceObjects} from "@/viewport/api/sourceObjects";
import {nativeSourceObjects} from "./nativeSourceObjects";
import {computeEdgeArrays} from "@/utils/mesh_select/edgeCore";
import {boundingSphere, clipRangeFor, DEFAULT_VIEW, framePose, namedViewPose, ORTHO_FIT_BOX_MARGIN, ORTHO_FIT_MARGIN, orthoFramePose, selectionFramePose} from "@/viewport/api/cameraFrame";
import {followProjection} from "@/state/projectionStore";
import {loadClock, loadPhase} from "@/utils/scene/loadTimeline";
import {FEATURE_EDGE_ANGLE_DEG, glbReadOptions, nativeFeatureEdgeAngle, type PreparedGlb} from "./glbPrepare";
import {GROUND_GRID, groundGridLines} from "@/viewport/api/groundGrid";
import {mergeOutlineGeometry, NativeSelectionOutline, type OutlineGeometry, type OutlinePlane} from "./nativeSelectionOutline";
import type {GpuDrawDevice} from "@/viewport/adacpp/gpuTypes";
import {InstanceFlag, SegmentFlag, Topology, type AdacppModule, type AdacppStats, type CameraPoseInfo, type GpuDeviceLike, type GpuLike, type LoadedGlb, type LoadedGlbObjects, type RawPick, type WebRendererApi} from "@/viewport/adacpp/types";

/** A press released within this many pixels of where it went down is a click, not a drag. */
const TAP_SLOP_PX = 6;
/** Two clicks this close in time and place are a double-click: as on the three.js viewport. */
const DOUBLE_TAP_MS = 350;
const DOUBLE_TAP_PX = 24;
const MAX_PIXEL_RATIO = 2;
/** How long the camera rests before a view drawn with 1 sample while moving is drawn antialiased again. */
const MSAA_SETTLE_MS = 150;
/** "Frame this box" leaves room around it, and gives a box of no size this much, as three.js' frameBox. */
const FIT_BOX_SCALE = 1.6;
const FIT_BOX_MIN_RADIUS = 1e-4;
/** Fit and the named views move there over this long. */
const MOVE_SECONDS = 0.25;
/** With the user's mapping asking for a glide, the share of a drag not yet applied to the camera that
 *  is applied per 1/60 s: OrbitControls' `dampingFactor` as the three.js viewport sets it
 *  (bindCameraMapping.ts), so a drag eases in and glides out the same way on both viewports. */
const DRAG_DAMPING = 0.1;
/** At most this many frames on the GPU at once (Performance: `nativeFramesInFlight`), so the screen trails the
 *  hand by that many frames, not by however many the GPU has fallen behind. One is the least lag, but the GPU
 *  then idles from finishing a frame to the next animation frame: a frame of 17-33 ms GPU work is shown every
 *  other vsync, 30 fps at 60 Hz. Two keeps it busy, 1000 / GPU ms fps, for at most a frame more lag. */
const framesInFlightAllowed = (): number => Math.min(8, Math.max(1, Math.round(usePerfStore.getState().nativeFramesInFlight || 1)));
/** A release later than this after the drag last moved the camera starts no glide: the hand had stopped. */
const DRAG_RELEASE_WINDOW_MS = 60;
/** A selection too large to follow while it moves is outlined again after standing still this long. */
const OUTLINE_STILL_MS = 150;
/** How long the loop keeps a frame requested after it last drew (see NativeScene.keepAlive). */
const LINGER_MS = 500;
/** OrbitControls turns 2π per viewport height of drag; the renderer's cameraOrbit turns π. */
const ORBIT_DRAG_SCALE = 2;
/** Less than this much of a drag left to apply (drawing-buffer pixels) is applied at once. */
const DRAG_REST_PX = 0.05;
/** A frame after an idle spell must not advance a glide or a move by the whole spell. */
const MAX_FRAME_SECONDS = 0.05;

/** As many section planes as the renderer takes. */
const MAX_CLIP_PLANES = 6;
/** The renderer's world is Z-up. */
const WORLD_UP = [0, 0, 1] as const;

type Bounds = [number, number, number, number, number, number];

export interface NativeObject {
    id: string;
    /** Its names from the root down; the last is its own. */
    path: string[];
}

/** A set of ids that remembers whether it has changed since last asked. */
class TrackedSet extends Set<string> {
    changed = false;
    override add(id: string): this {
        if (!this.has(id)) this.changed = true;
        return super.add(id);
    }
    override delete(id: string): boolean {
        const had = super.delete(id);
        if (had) this.changed = true;
        return had;
    }
    override clear(): void {
        if (this.size) this.changed = true;
        super.clear();
    }
}

/** Between a model's key and an object's id in it, in the one string the scene knows an object by.
 *  Neither a key nor an id contains it. */
const KEY_SEPARATOR = "\u0000";

/** The scene's name for object `id` of model `model`. */
export function objectKey(model: string, id: string): string {
    return model + KEY_SEPARATOR + id;
}

/** The model and the id an object key was made from. */
export function splitObjectKey(key: string): {model: string; id: string} {
    const at = key.indexOf(KEY_SEPARATOR);
    return at < 0 ? {model: "", id: key} : {model: key.slice(0, at), id: key.slice(at + 1)};
}

/** `part` moved by `shift`; `part` itself is left as it is. */
function movedBy(part: OutlineGeometry, shift: Vec3): OutlineGeometry {
    return {positions: part.positions.map((v, i) => v + shift[i % 3]), indices: part.indices};
}

/** One loaded GLB: what the reader said it holds, and what it added to the renderer. */
interface LoadedModel {
    key: string;
    sourceName: string;
    table: LoadedGlbObjects;
    /** Each object's key in the scene, by its index in `table`. */
    keys: string[];
    instances: number[];
    geometries: number[];
    bounds: Bounds;
    /** A model whose objects are drawn by result layers: each layer by its instance, with the
     *  object of each of its segments. Its objects are listed in the order given, not sorted by
     *  name, and its triangles are not counted. */
    resultSegments?: Map<number, {layer: NativeResultLayer; objectOf: Int32Array; ranges: Uint32Array}>;
    /** The colour the user gave each object (`setObjectColors`), by its index in `table`: a
     *  segment's colour as the renderer takes it (linear RGBA8, alpha 255), 0 for the object's
     *  own. Absent until one is given. `colored` counts the objects that have one. */
    colors?: Uint32Array;
    colored?: number;
    /** Each object's index in `table` by its id, made the first time objects are recoloured. */
    idIndex?: Map<string, number>;
    /** Per object: which "no colour" its file gave it (utils/glb/glbUncoloured.ts), 0 for a
     *  colour of its own. Absent when every object has one. */
    uncoloured?: Uint8Array;
    /** Its node animations in the renderer: the set, and how long each animation is (seconds). */
    animations?: {
        set: number;
        durations: number[];
        /** For a file with more than one animation: where each animated node rests (16 numbers
         *  each, in the order of the renderer's node matrices), the instances that draw an animated
         *  node as (instance, node slot) pairs, and room for where the nodes are placed. */
        several: {rest: Float32Array; instances: number[]; placed: Float32Array} | null;
    };
    /** A model loaded for its nodes to be placed from outside (`modelNodes`): the renderer's set
     *  that keeps its nodes apart (never played), what the file says of its nodes, and the
     *  instances that draw each, as (instance, node of the file) pairs. */
    pose?: {set: number; glb: PosableGlb; instances: number[]};
    /** For a model whose nodes move (`animations`, `pose`): an instance that draws each such node, by the node of
     *  the file, and the inverse of where it stood at rest. */
    nodeInstances?: Map<number, {instance: number; fromRest: Float64Array}>;
    /** The file the renderer read (the caller's bytes, not a copy): what an object's triangles are
     *  read from again when they are asked for (`objectFeatureEdges`), and the reader made of it on
     *  first use (null when the file could not be read). A result model has none. */
    file?: Uint8Array;
    /** How many of its objects draw something themselves; counted once (`rebuild`). */
    pickable?: number;
    reader?: GlbObjectReader | null;
    /** Feature edges already found, by object id (a few, the ones measured on lately). */
    edges?: Map<string, Float32Array | null>;
    /** While it is drawn moved from where it was placed (`shiftSource`): each instance's matrix
     *  as placed, in the order of `instances`. */
    unshifted?: Float32Array[];
    /** How far it is drawn from where it was placed, in the world; absent when it is not moved. */
    shift?: Vec3;
    /** The renderer's effect set holding the file's visual effects ("ada_effects"), when it has any. */
    effects?: number;
    /** Per object (its index in `table`), the indices of the objects right below it: made the first
     *  time an effect from outside names its objects. */
    children?: number[][];
}

/** Effects applied from outside the model's file (`NativeScene.applyEffects`), and what of them the
 *  renderer holds now (null: nothing, as while their model is not on screen). */
interface ExternalEffects {
    spec: EffectsDescription;
    model: string | null;
    clock: EffectsClock | null;
    held: HeldEffects | null;
    unresolved: string[];
    off: (() => void) | null;
}

/** What the renderer holds of one `ExternalEffects`: its lights' and emitters' set, its ramps and the
 *  segments they glow on, in the scene of `epoch` (a replacing load empties the renderer). */
interface HeldEffects {
    epoch: number;
    model: LoadedModel | null;
    set: number | null;
    ramps: number[];
    glowing: {instance: number; segments: Uint32Array}[];
}

/** Per object, the objects whose parent it is. */
function childrenOf(parents: Int32Array): number[][] {
    const out: number[][] = Array.from({length: parents.length}, () => []);
    for (let i = 0; i < parents.length; i++) if (parents[i] >= 0 && parents[i] < parents.length) out[parents[i]].push(i);
    return out;
}

let canvasSerial = 0;

/** A faded object's colour (viewport/api/objectFade), linear as the renderer takes an instance's. */
const FADE_RGB = linearColor(FADE_COLOR);
const IDENTITY = new Float32Array([1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1]);

/** Linear RGB (0..1) as the colour of a segment in the renderer: linear RGBA8, alpha 255 (a
 *  colour with alpha 0 is "none" there). */
function packSegmentColor(r: number, g: number, b: number): number {
    const q = (v: number) => Math.max(0, Math.min(255, Math.round(v * 255)));
    return (q(r) | (q(g) << 8) | (q(b) << 16) | 0xff000000) >>> 0;
}

/** The colours the user gave objects at one moment, per model: what the undo history keeps. */
class NativeColorState implements ObjectColorState {
    constructor(
        readonly scene: NativeScene,
        /** By model key: the source it was loaded from, and its colours (a copy). */
        readonly models: ReadonlyMap<string, {source: string; colors: Uint32Array}>,
        readonly count: number,
    ) {}
}

/** The box (min xyz, max xyz) around `positions` (xyz per vertex) placed by `matrix` (column-major
 *  4x4, identity when absent); null for none. */
function boundsOf(positions: Float32Array, matrix?: ArrayLike<number> | null): Bounds | null {
    if (positions.length < 3) return null;
    const m = matrix ?? [1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1];
    const box: Bounds = [Infinity, Infinity, Infinity, -Infinity, -Infinity, -Infinity];
    for (let i = 0; i + 2 < positions.length; i += 3) {
        const x = positions[i], y = positions[i + 1], z = positions[i + 2];
        for (let k = 0; k < 3; k++) {
            const w = m[k] * x + m[4 + k] * y + m[8 + k] * z + m[12 + k];
            if (w < box[k]) box[k] = w;
            if (w > box[k + 3]) box[k + 3] = w;
        }
    }
    return box;
}

/** When a scene's frame tick runs `onBeforeDraw`, linked-camera listeners may call `invalidate()` on
 *  sibling panes. Collecting those siblings in `sameFrameQueue` lets the outer tick prepare and draw
 *  them in the SAME animation frame (zero 1-frame lag), while keeping each scene's `raf` handle
 *  independent so undisposed or idle scenes never block each other. */
let flushingFrame = false;
const sameFrameQueue = new Set<NativeScene>();

export class NativeScene {
    /** Per instance, the object index of each of its segments (-1: none); `outline`: the feature edges
     *  of the objects, which are hidden with them and, while they are selected, drawn in a darker shade
     *  of the selection's colour. */
    private segments = new Map<number, {model: LoadedModel; objects: Int32Array; outline?: boolean}>();
    /** The models on screen, by their key. */
    private readonly models = new Map<string, LoadedModel>();
    /** Every object by its key: the model that holds it and its index in that model's table. */
    private readonly where = new Map<string, {model: LoadedModel; index: number}>();
    private bounds: Bounds | null = null;
    private lastFrame = 0;
    // Visual effects (flicker, ramps, particles) read one clock, the renderer's `setTime`. While a
    // model's animations are shown, it is their time (`showAnimationTime`), so scrubbing the timeline
    // scrubs the effects too; otherwise it is the seconds since the last model with effects was
    // loaded, and the loop keeps drawing for as long as the renderer says something still moves.
    private effectsSince = 0;
    private timelineTime: number | null = null;
    /** The pickable objects by path; null until asked for since the models last changed. */
    private objectList: NativeObject[] | null = [];
    private pickableCount = 0;
    private readonly selected = new Set<string>();
    private readonly hidden = new TrackedSet();
    private dirty = true;
    private statesDirty = false;
    private cssWidth = 0;
    private cssHeight = 0;
    private raf = 0;
    private disposed = false;
    private readonly cleanups: (() => void)[] = [];
    private static readonly PATH_COLLATOR = new Intl.Collator();
    /** Selection, visibility or the object list changed. */
    onChange: (() => void) | null = null;
    /** A click picked an object (its id), or empty space (null); the selection is already updated. */
    onPick: ((id: string | null, world: [number, number, number] | null) => void) | null = null;
    /** The key the loaded model is known by outside the viewport. */
    modelKey = "";
    /** The loaded GLB's scene extras, as JSON text. */
    sceneExtras = "";
    private extData = "";
    /** The root `ADA_EXT_data` extension of the model loaded last, as JSON text ("" when it has none). */
    get adaExtData(): string {
        return this.extData;
    }
    /** A different object whenever the selection has changed. */
    selectionVersion: object = {};
    /** Called after each change of the selection (or of what is hidden). */
    readonly onSelection = new Set<() => void>();
    /** Called after each frame drawn: what follows the camera on screen (the orientation gizmo) redraws. */
    readonly onFrame = new Set<() => void>();
    /** Called before each frame is drawn, once the camera has moved for it: what is sized by the
     *  camera (screen-sized sprites in the orthographic view) is set for this frame. What these
     *  change is drawn in this frame, with no frame of its own. */
    readonly onBeforeDraw = new Set<() => void>();
    /** Called after a model replaced the scene: helper lines are gone with it, and the box has changed. */
    readonly onLoaded = new Set<() => void>();
    /** Called whenever the set of models on screen has changed (a load, an unload, a result layer):
     *  the objects and the model's box are new. */
    readonly onModelsChanged = new Set<() => void>();
    /** Called when the models' box (`modelBounds`) is another one: a model came, went or was replaced.
     *  A result layer made again in the same place changes nothing and is not told. */
    readonly onBoundsChanged = new Set<() => void>();
    /** The box the view frames instead of the whole model's (the Scene extents helper), or null. */
    private extentsBounds: Bounds | null = null;
    /** Called before the models on screen are replaced or cleared, while what is selected and hidden in them
     *  can still be read. */
    readonly onReplacing = new Set<() => void>();
    /** Asked at each press before the camera: return a handler to take the drag (it gets every move
     *  until release), or null to leave it to the camera. */
    dragInterceptor: ((e: PointerEvent) => ((e: PointerEvent) => void) | null) | null = null;
    /** Helper lines by handle (their instance): the geometry to free with each. */
    private readonly helperLines = new Map<number, number>();
    /** The ground grid's helper lines. */
    private gridHandles: number[] = [];
    // The models' placement (world = model + offset) is not kept here: it is the scene frame's
    // (state/sceneFrameStore), shared with the three.js viewport, the loaders and every readout.
    /** The renderer stopped (device lost, a failed frame): the caller falls back. */
    onFailure: ((reason: string) => void) | null = null;
    /** The graphics card stopped while this scene was drawn with it; after `onFailure`. Not called for a device
     *  the page let go of itself. */
    get onDeviceLost(): (() => void) | null {
        return this.deviceLostListener;
    }
    set onDeviceLost(listener: (() => void) | null) {
        this.deviceLostListener = listener;
        if (!listener || !this.deviceLostUntold || this.disposed) return;
        this.deviceLostUntold = false;
        listener();
    }
    private deviceLostListener: (() => void) | null = null;
    /** The card stopped before anyone asked to be told (it can be gone before the first frame): whoever attaches
     *  `onDeviceLost` first is. */
    private deviceLostUntold = false;
    /** Why it stopped, kept for a caller that attaches `onFailure` after the fact: a device can be lost
     *  before the first frame. */
    failure: string | null = null;
    /** The default colour as a segment's colour: what objects without a colour of their own are drawn in. */
    private defaultSegmentColor = 0;
    /** The selection's colour setting as a segment's colour (the same colour as on the three.js viewport). */
    private selectedSegmentColor = 0;
    /** The colour of a selected object's own edges (`selectionEdgeColor`) as a segment's colour. */
    private selectedEdgeSegmentColor = 0;
    /** The grey a file gives such an object: where the default colour is that, nothing is overridden. */
    private static readonly FILE_GREY = packSegmentColor(204 / 255, 204 / 255, 204 / 255);
    /** Changes whenever a colour the user gave an object does; the last state handed to the history. */
    private colorsVersion = 0;
    private colorState: {version: number; state: NativeColorState} | null = null;
    /** The scene extras of the model loaded last, parsed, when the file's JSON was read here. */
    parsedExtras: Record<string, unknown> | null = null;
    /** The result meshes drawn now (createResultLayer). */
    private readonly resultLayers = new Set<NativeResultLayer>();
    /** The box of each result layer that is part of a model: its faces, element edges, coloured lines
     *  and beam sections, whether or not it draws objects. Result points and annotations have none. */
    private readonly resultBoxes = new Map<NativeResultLayer, Bounds>();
    /** Called before each frame is drawn, with the seconds since the last one (0 after an idle
     *  spell). Returning true asks for another frame: what plays a result keeps the loop running. */
    beforeFrame: ((dtSeconds: number) => boolean) | null = null;
    /** Time each frame (the stats panel is shown): `frameTiming` is filled from the next frame on. */
    measureFrames = false;
    /** The last frame drawn: when it started, its CPU time, and the time from its submit until the
     *  GPU finished it (an upper bound of its GPU time; read a frame or two late). Milliseconds. */
    readonly frameTiming = {at: 0, cpuMs: 0, gpuMs: 0};
    /** Running counts, for telling where frames go missing (the stats panel turns them into rates):
     *  animation-frame callbacks the browser ran for this scene, frames drawn, pointer moves seen, and the
     *  browser's frame time of the last callback (the rAF timestamp, one per display frame it produced). */
    readonly frameCounters = {callbacks: 0, drawn: 0, pointerMoves: 0, lastFrameTime: 0, gpuWaits: 0};

    private constructor(
        private readonly container: HTMLElement,
        private readonly input: HTMLElement,
        private readonly canvas: HTMLCanvasElement,
        private readonly module: AdacppModule,
        private readonly renderer: WebRendererApi,
        private readonly device: GpuDeviceLike,
        private readonly ownsDevice = true,
    ) {
        this.cssWidth = container.clientWidth;
        this.cssHeight = container.clientHeight;
        // The appearance settings, shared with the three.js viewport (state/appearanceStore.ts):
        // set here and when they change, never per frame.
        const background = () => {
            const [r, g, b] = hexChannels(useAppearanceStore.getState().background);
            renderer.setBackground(r, g, b);
        };
        const lights = () => {
            const {ambient, headlight} = lightIntensities();
            renderer.setLighting(ambient, headlight);
        };
        // The look of the native viewport alone (for now): tone mapping, bloom, image-based lighting.
        // At the defaults both calls switch everything off, which is how the renderer draws anyway.
        const look = () => {
            if (typeof renderer.setPost !== "function" || typeof renderer.setEnvironment !== "function") return;
            const {post, environment} = nativeLook();
            renderer.setPost(post);
            renderer.setEnvironment(environment);
        };
        background();
        lights();
        look();
        this.defaultSegmentColor = packSegmentColor(...defaultColorLinear());
        this.selectedSegmentColor = packSegmentColor(...hexLinear(useAppearanceStore.getState().selectionColor));
        this.selectedEdgeSegmentColor = packSegmentColor(...hexLinear(selectionEdgeColor()));
        this.cleanups.push(useAppearanceStore.subscribe((now, before) => {
            if (now.background !== before.background) background();
            if (LOOK_SETTINGS.some((k) => now[k] !== before[k])) look();
            const lightsChanged =
                now.brightness !== before.brightness ||
                now.ambientShare !== before.ambientShare ||
                now.environment !== before.environment ||
                now.environmentIntensity !== before.environmentIntensity;
            if (lightsChanged) lights();
            // A shaded result's colour is scaled by the lights + environment (its exposure) as well.
            if (now.shadeResults !== before.shadeResults || lightsChanged) for (const layer of this.resultLayers) layer.refreshLook();
            if (now.defaultColor !== before.defaultColor) {
                this.defaultSegmentColor = packSegmentColor(...defaultColorLinear());
                this.markStatesDirty();
            }
            if (now.selectionColor !== before.selectionColor) {
                this.selectedSegmentColor = packSegmentColor(...hexLinear(now.selectionColor));
                this.selectedEdgeSegmentColor = packSegmentColor(...hexLinear(selectionEdgeColor(now)));
                this.markStatesDirty();
            }
            // A new outline colour is drawn by the outline's own key (`drawOutline`) in the frame asked for here.
            this.invalidate();
        }));
        renderer.setCameraControlled(true);
        // The Orthographic view setting (state/projectionStore), shared with the three.js viewport:
        // the renderer's camera projects either way, keeping its framing (adacpp's camera controller).
        this.cleanups.push(followProjection((on) => {
            if (renderer.cameraPose().orthographic !== on) renderer.cameraSetOrthographic(on);
            this.applyClipRange();
            this.invalidate();
        }));
        // A drag is smoothed here (`dragSmoothing`), as OrbitControls smooths it: the renderer's own
        // glide, which only starts once the drag is released, would come on top of it.
        renderer.cameraSetDamping(0);
        const glide = () => {
            this.dragSmoothing = useCameraControlsStore.getState().mapping.damping;
            if (!this.dragSmoothing) this.stopDragGlide();
        };
        glide();
        this.cleanups.push(useCameraControlsStore.subscribe(glide));
        // The pixel ratio cap of Performance options, which the three.js viewport draws at too.
        this.cleanups.push(usePerfStore.subscribe((now, before) => {
            if (
                now.pixelRatioCap !== before.pixelRatioCap ||
                now.nativeMsaa !== before.nativeMsaa
            ) this.invalidate();
            if (
                now.nativeEdgeLodPx !== before.nativeEdgeLodPx || now.nativeEdgeMinFacePx !== before.nativeEdgeMinFacePx ||
                now.nativeEdgesShown !== before.nativeEdgesShown || now.adacppFrustumCull !== before.adacppFrustumCull ||
                now.adacppConeCull !== before.adacppConeCull || now.adacppOcclusionCull !== before.adacppOcclusionCull ||
                now.nativeGpuTiming !== before.nativeGpuTiming
            ) {
                this.applyEdgeLod();
                this.invalidate();
            }
        }));
        this.applyEdgeLod();
        const resize = new ResizeObserver((entries) => {
            for (const e of entries) {
                this.cssWidth = e.contentRect.width;
                this.cssHeight = e.contentRect.height;
            }
            this.invalidate();
        });
        resize.observe(container);
        this.cleanups.push(() => resize.disconnect());
        void device.lost.then((info) => {
            if (this.disposed) return;
            const running = !this.failure && info.reason !== "destroyed";
            this.fail(`WebGPU device lost: ${info.message}`);
            if (!running) return;
            if (this.deviceLostListener) this.deviceLostListener();
            else this.deviceLostUntold = true;
        });
        this.addGrid();
        // The "Ground grid" toggle (state/groundGridStore).
        this.cleanups.push(
            useGroundGridStore.subscribe((s, prev) => {
                if (s.visible === prev.visible) return;
                this.addGrid();
                this.invalidate();
            }),
        );
        this.home(0);
        this.bindInput();
    }

    /** Throws, with the reason, when WebGPU or the renderer cannot start. */
    static async create(container: HTMLElement, input: HTMLElement): Promise<NativeScene> {
        const {gpu, device, module} = await acquireSharedRenderer("adacpp.native");
        const canvas = document.createElement("canvas");
        canvas.id = `adacpp-native-canvas-${++canvasSerial}`;
        Object.assign(canvas.style, {position: "absolute", inset: "0", width: "100%", height: "100%", display: "block", pointerEvents: "none"});
        // A renderer that does not start, or is too old, takes its canvas with it while keeping
        // the shared GPU device alive for other viewports.
        const renderer = startOnSharedCanvas(container, canvas, () => {
            const made = new module.WebRenderer(`#${canvas.id}`, gpu.getPreferredCanvasFormat());
            if (typeof made.setCameraControlled !== "function") {
                made.delete();
                throw new Error("the WebGPU renderer module is older than this viewer (no camera of its own)");
            }
            return made;
        });
        return new NativeScene(container, input, canvas, module, renderer, device, false);
    }

    /** Show a GLB, known to the rest of the viewer as `modelKey`: instead of what is on screen, or with
     *  `add` beside it (a model already loaded under that key is replaced). Objects are known by
     *  `objectKey(modelKey, id)`. Throws when the GLB has nothing to draw.
     *
     *  `prepared`: the same file as a worker prepared it (glbPrepare.ts). It is uploaded instead of
     *  reading `bytes` when it was prepared with what this load reads the file with -- the offset
     *  of the frame it joins, the feature-edge angle -- and is otherwise ignored. */
    load(
        bytes: Uint8Array,
        modelKey = "",
        options: {add?: boolean; sourceName?: string; posable?: boolean; keepCamera?: boolean; translate?: boolean; featureEdgeAngleDeg?: number; prepared?: PreparedGlb | null} = {},
    ): void {
        // A model whose nodes are placed from outside: every node is kept an instance of its own
        // (utils/glb/glbPosable.ts). What is read below is that file; `bytes` stays the caller's.
        const posable = options.posable && this.playsAnimations ? makeGlbPosable(bytes) : null;
        const file = posable?.bytes ?? bytes;
        const add = !!options.add && this.models.size > 0;
        // Whether the model joins the scene frame (state/sceneFrameStore) or may establish it: a model
        // added beside others joins it; a replace joins it when told to keep its place -- `translate`
        // when the caller gave one (loadModel's placement contract), else `keepCamera` (a compile
        // result must not shift under a still camera). The frame itself outlives this scene's
        // models only while its lifecycle says so (a pin, content still loaded), not by anything here.
        const reuseFrame = add || !!(options.translate ?? options.keepCamera);
        if (add) {
            this.dropModel(modelKey);
        } else {
            for (const listener of this.onReplacing) listener();
            this.detachResultLayers();
            this.renderer.clear();
            this.forgetFade();
            this.forgetTransparentView();
            this.sceneEpoch++;
            this.helperLines.clear(); // renderer.clear() took them
            this.addGrid();
            this.models.clear();
            this.where.clear();
            this.segments = new Map();
            this.selected.clear();
            this.hidden.clear();
            this.statesDirty = false;
            this.colorsVersion++;
        }
        this.modelKey = modelKey;
        this.sceneExtras = "";
        this.extData = "";
        this.parsedExtras = null;
        // A file with node animations keeps each moving node an instance of its own, which the
        // renderer then places by time. Asked for only when the file names animations, so every
        // other model is read exactly as before.
        const animations = this.playsAnimations && (posable !== null || glbNamesAnimations(bytes));
        // The file's visual effects ("ada_effects" in its scene extras), where the module draws
        // them. Their look (tone mapping, bloom, environment) stays the viewer's setting.
        const effects = this.drawsEffects;
        const featureEdgeAngleDeg = options.featureEdgeAngleDeg ?? nativeFeatureEdgeAngle();
        let loaded: LoadedGlb | null = null;
        const prepared = options.prepared;
        if (prepared && !animations && prepared.featureEdgeAngleDeg === featureEdgeAngleDeg && this.joinsFrameAt(reuseFrame, prepared.offset)) {
            loaded = this.loadPrepared(prepared.blob, reuseFrame, effects, options.sourceName);
        }
        if (!loaded) {
            const p = this.module._malloc(file.byteLength);
            try {
                this.module.HEAPU8.set(file, p >>> 0);
                const offset = this.place(p, file.byteLength, reuseFrame);
                // The renderer's own share of a load (read, edges, upload): see utils/scene/loadTimeline.ts.
                const began = loadClock();
                loaded = this.renderer.loadGlb(p, file.byteLength, {...glbReadOptions(featureEdgeAngleDeg, offset, animations), effects});
                loadPhase("native:loadGlb", began, options.sourceName);
            } catch (err) {
                this.nothingLoaded(add);
                throw err;
            } finally {
                this.module._free(p);
            }
        }
        if (!loaded.geometries.length) {
            this.nothingLoaded(add);
            throw new Error("the model has nothing to draw");
        }
        const table = loaded.objects;
        const model: LoadedModel = {
            key: modelKey,
            sourceName: options.sourceName ?? "",
            table,
            keys: table.ids.map((id) => objectKey(modelKey, id)),
            instances: loaded.geometries.map((g) => g.instance),
            geometries: loaded.geometries.map((g) => g.geometry),
            bounds: loaded.bounds,
            file,
        };
        if (posable && (loaded.animationSet ?? -1) >= 0) {
            // Placed from outside, not played: its animations are not the clock's.
            const instances: number[] = [];
            for (const g of loaded.geometries) if ((g.node ?? -1) >= 0) instances.push(g.instance, g.node!);
            model.pose = {set: loaded.animationSet!, glb: posable, instances};
        } else if ((loaded.animationSet ?? -1) >= 0 && loaded.animations?.length) {
            const set = loaded.animationSet!;
            model.animations = {set, durations: loaded.animations.map((a) => a.duration), several: null};
            if (loaded.animations.length > 1) {
                // Several animations are shown together by placing the instances here (see
                // `showAnimationTime`): where each moving node rests, and which instances draw it.
                const nodes = Array.from(loaded.animatedNodes ?? []);
                this.renderer.setAnimationTime(set, -1, 0);
                const rest = new Float32Array(this.renderer.animationNodeMatrices(set));
                const instances: number[] = [];
                for (const g of loaded.geometries) {
                    const slot = nodes.indexOf(g.node ?? -1);
                    if (slot >= 0) instances.push(g.instance, slot);
                }
                model.animations.several = {rest, instances, placed: new Float32Array(rest.length)};
            }
        }
        if ((loaded.animationSet ?? -1) >= 0) {
            // Nothing has been played yet: the renderer has every node at rest.
            model.nodeInstances = new Map();
            for (const g of loaded.geometries) {
                const node = g.node ?? -1;
                const fromRest = new Float64Array(16);
                if (node < 0 || model.nodeInstances.has(node) || !invert4(fromRest, this.renderer.instanceMatrix(g.instance))) continue;
                model.nodeInstances.set(node, {instance: g.instance, fromRest});
            }
        }
        if (loaded.effectsError) console.warn("[adacpp-native] the model's effects could not be read:", loaded.effectsError);
        const fx = loaded.effects;
        if (fx && (fx.lights.length || fx.emitters.length || fx.ramps.length)) {
            model.effects = fx.set;
            this.effectsSince = performance.now();
            if (fx.unresolved.length) console.warn("[adacpp-native] effects name objects the model does not have:", fx.unresolved);
        } else if (fx) {
            this.renderer.removeEffects?.(fx.set);
        }
        this.models.set(modelKey, model);
        this.sceneExtras = loaded.extras;
        this.extData = loaded.adaExtData ?? "";
        for (const g of loaded.geometries) this.segments.set(g.instance, {model, objects: g.segmentObjects, outline: g.featureEdges});
        model.keys.forEach((key, index) => this.where.set(key, {model, index}));
        // The objects whose file gives them no colour are drawn in the default colour.
        const uncoloured = this.markUncoloured(model, bytes, loaded.nodeObjects);
        this.rebuild();
        this.refreshAnimation();
        // A model that joins others leaves the camera where the user has it.
        if (!add) this.framed(options.keepCamera);
        this.tellLoaded();
        if (add) this.pushStates();
        else {
            if (uncoloured) this.markStatesDirty();
            this.onChange?.();
        }
    }

    /** A load put nothing on screen. Without `add` it had cleared the scene by then: everyone who
     *  lists or draws beside its objects is told that they are gone. */
    private nothingLoaded(add: boolean): void {
        this.rebuild();
        this.refreshAnimation();
        if (add) return;
        this.tellLoaded();
        this.onChange?.();
    }

    /** Whether a load that joins the frame when `reuse` is placed at exactly `offset`: what a model
     *  prepared ahead was prepared for. False while the load would establish a frame of its own. */
    private joinsFrameAt(reuse: boolean, offset: readonly number[]): boolean {
        const frame = useSceneFrameStore.getState();
        const o = reuse || frame.pins.size > 0 ? frame.offset : null;
        return !!o && o[0] === offset[0] && o[1] === offset[1] && o[2] === offset[2];
    }

    /** Upload a model prepared in a worker, in the frame it was prepared for (`joinsFrameAt`): no
     *  read of the file on this thread, its bounds included. Null when the renderer does not take it
     *  (an older module, a blob of another build): the caller then reads the file itself. */
    private loadPrepared(blob: Uint8Array, reuse: boolean, effects: boolean, sourceName?: string): LoadedGlb | null {
        if (typeof this.renderer.loadPreparedGlb !== "function") return null;
        const began = loadClock();
        const p = this.module._malloc(blob.byteLength);
        if (!p) return null;
        try {
            this.module.HEAPU8.set(blob, p >>> 0);
            const loaded = this.renderer.loadPreparedGlb(p, blob.byteLength, {effects}) ?? null;
            // Joined, as a direct load joins it: the frame has content from here on.
            if (loaded) this.place(0, 0, reuse);
            return loaded;
        } catch (err) {
            console.warn("[adacpp-native] a prepared model was not taken, reading the file instead:", err);
            return null;
        } finally {
            this.module._free(p);
            loadPhase("native:loadPrepared", began, sourceName);
        }
    }

    /** Note which of `model`'s objects have no colour of their own in the file. True when any of
     *  them is drawn in another colour than the file's now: a black one, or any while the default
     *  colour is not the file's grey. */
    private markUncoloured(model: LoadedModel, bytes: Uint8Array, nodeObjects: boolean): boolean {
        let flags: Uint8Array | null = null;
        let black = false;
        const found = glbUncoloured(bytes, nodeObjects, (id, kind) => {
            const at = this.where.get(objectKey(model.key, id));
            if (at?.model !== model) return;
            (flags ??= new Uint8Array(model.table.count))[at.index] = kind;
            if (kind === UNCOLOURED_BLACK) black = true;
        });
        this.parsedExtras = found?.extras ?? null;
        if (!flags) return false;
        model.uncoloured = flags;
        return black || this.defaultSegmentColor !== NativeScene.FILE_GREY;
    }

    /** Tell everyone that draws beside the models that what is on screen changed. One of them
     *  failing must not keep it from the rest: each draws its own things again after a load. */
    private tellLoaded(): void {
        // First the effects held from outside: on the models as they are now.
        this.reholdExternal();
        for (const listener of this.onLoaded) {
            try {
                listener();
            } catch (err) {
                console.warn("[adacpp-native] after a load:", err);
            }
        }
    }

    /** Take the model loaded from `sourceName` off the screen; false when there is none. */
    unloadSource(sourceName: string): boolean {
        const model = [...this.models.values()].find((m) => m.sourceName === sourceName);
        if (!model) return false;
        this.unloadModels([model.key]);
        return true;
    }

    /** Take the models `keys` off the screen. */
    unloadModels(keys: readonly string[]): void {
        if (!keys.length) return;
        for (const key of keys) this.dropModel(key);
        this.rebuild();
        this.refreshAnimation();
        this.tellLoaded();
        this.pushStates();
    }

    /** Take every model off the screen (Clear / Remove all): the loaded models and any result mesh,
     *  with their selection, hidden state and animation. The grid and helpers stay. */
    clearModels(): void {
        for (const listener of this.onReplacing) listener();
        for (const key of [...this.models.keys()]) this.dropModel(key);
        // The result layers no model holds (a result's element edges, its undeformed outline):
        // removed, not detached. Detaching is for when the renderer drops everything it draws; it
        // does not here, so a detached layer stayed on screen -- and, dead, could no longer be
        // removed by its owner either (an unloaded result's edges, there for good).
        for (const layer of [...this.resultLayers]) layer.remove();
        this.resultLayers.clear();
        // The fade named the models just taken off (their ghosts went with them).
        this.fade = null;
        this.modelKey = "";
        this.sceneExtras = "";
        this.extData = "";
        this.parsedExtras = null;
        this.selected.clear();
        this.hidden.clear();
        this.rebuild();
        this.refreshAnimation();
        this.tellLoaded();
        this.pushStates();
        this.invalidate();
    }

    /** Remove one model's geometry and everything known about its objects. */
    private dropModel(key: string): void {
        const model = this.models.get(key);
        if (!model) return;
        if (model.colored) this.colorsVersion++;
        // A result model's geometry belongs to its layers: they take it off themselves.
        for (const [instance, {layer}] of model.resultSegments ?? []) {
            layer.onRemove = null;
            layer.remove();
            this.resultLayers.delete(layer);
            this.resultBoxes.delete(layer);
            this.segments.delete(instance);
        }
        if (model.resultSegments) model.instances = [];
        for (const instance of model.instances) {
            // Its ghosts draw the same geometry: they go first.
            this.dropGhost(instance);
            this.dropTransparentGhost(instance);
            this.renderer.removeInstance(instance);
            this.segments.delete(instance);
        }
        for (const geometry of model.geometries) this.renderer.removeGeometry(geometry);
        if (model.effects !== undefined) {
            try {
                this.renderer.removeEffects?.(model.effects);
            } catch (err) {
                console.warn("[adacpp-native] releasing a model's effects:", err);
            }
        }
        const set = model.animations?.set ?? model.pose?.set;
        if (set !== undefined) {
            try {
                this.renderer.removeAnimations(set);
            } catch (err) {
                console.warn("[adacpp-native] releasing a model's animations:", err);
            }
        }
        for (const objectKeyOf of model.keys) {
            this.where.delete(objectKeyOf);
            this.selected.delete(objectKeyOf);
            this.hidden.delete(objectKeyOf);
        }
        this.models.delete(key);
    }

    // Node animation: the models on screen whose files have animations, shown a moment at a time.
    // Every animation of every such model is shown at the same time (each no further than its own
    // end), as the three.js viewport plays every clip of every model on its one clock. A file with
    // one animation is one renderer call per frame and allocates nothing; one with several reads
    // the renderer's node matrices back once per animation and frame.

    /** Whether the renderer module draws visual effects (adacpp's effects: an older module does not). */
    get drawsEffects(): boolean {
        return typeof this.renderer.setTime === "function" && typeof this.renderer.removeEffects === "function";
    }

    /** Whether any model on screen carries visual effects, or effects are held from outside (`applyEffects`). */
    get hasEffects(): boolean {
        for (const model of this.models.values()) if (model.effects !== undefined) return true;
        for (const entry of this.external) if (entry.held) return true;
        return false;
    }

    /** The effects' clock for the frame drawn at `now` (see `effectsSince`); true while they still move
     *  on the wall clock, which keeps the loop drawing. On the timeline the timeline's own playback
     *  asks for the frames, and a paused timeline shows its moment, still. Effects held from outside
     *  with a clock of their own (the playback clock) are drawn at its time. */
    private advanceEffects(now: number): boolean {
        if (!this.drawsEffects || !this.hasEffects) return false;
        const clock = this.externalClock();
        if (clock) {
            this.renderer.setTime!(clock.time());
            return false;
        }
        if (this.timelineTime !== null) {
            this.renderer.setTime!(this.timelineTime);
            return false;
        }
        this.renderer.setTime!((now - this.effectsSince) / 1000);
        return this.renderer.animating?.() ?? false;
    }

    // ----- effects from outside a model's file (`applyEffects`, viewport/api/viewportEffects.ts) -----
    // Held by the scene: put on again after every load (a replacing load empties the renderer, and a
    // model loaded again has other instances), and drawn only while the model they are applied with is
    // on screen.

    private readonly external = new Set<ExternalEffects>();

    /** Hold `spec`'s lights, emitters and ramps until removed; null on a renderer module without them. */
    applyEffects(spec: EffectsDescription, options: ApplyEffectsOptions = {}): ViewportEffects | null {
        if (!this.drawsEffects || typeof this.renderer.applyEffects !== "function") return null;
        const entry: ExternalEffects = {spec, model: options.model ?? null, clock: options.clock ?? null, held: null, unresolved: [], off: null};
        // A paused clock that is moved (a seek) draws the moment it was moved to.
        entry.off = entry.clock?.subscribe(() => this.invalidate()) ?? null;
        this.external.add(entry);
        this.holdExternal(entry);
        return {
            update: (next) => {
                if (!this.external.has(entry)) return;
                entry.spec = next;
                this.holdExternal(entry);
            },
            remove: () => {
                if (!this.external.delete(entry)) return;
                this.releaseExternal(entry);
                entry.off?.();
                this.invalidate();
            },
            unresolved: () => entry.unresolved,
        };
    }

    /** The clock of the first effects held from outside that have one. */
    private externalClock(): EffectsClock | null {
        for (const entry of this.external) if (entry.held && entry.clock) return entry.clock;
        return null;
    }

    /** Put `entry`'s effects in the renderer (again), in place of what it held. */
    private holdExternal(entry: ExternalEffects): void {
        this.releaseExternal(entry);
        entry.unresolved = [];
        const model = entry.model === null ? null : [...this.models.values()].find((m) => m.sourceName === entry.model) ?? null;
        // Applied with a model that is not on screen (yet): nothing is drawn until it is.
        if (entry.model !== null && !model) return this.invalidate();
        const [ox, oy, oz] = this.offset;
        const shifted = (p: unknown): unknown =>
            Array.isArray(p) && p.length === 3 ? [Number(p[0]) + ox, Number(p[1]) + oy, Number(p[2]) + oz] : p;
        // Lights and emitters in one set, moved from the scene's coordinates to the renderer's world.
        const lights = (entry.spec.lights ?? []).map((l) => ({...l, position: shifted(l.position ?? [0, 0, 0])}));
        const emitters = (entry.spec.emitters ?? []).map((e) => ({...e, origin: shifted(e.origin ?? [0, 0, 0])}));
        const held: HeldEffects = {epoch: this.sceneEpoch, model, set: null, ramps: [], glowing: []};
        entry.held = held;
        try {
            if (lights.length || emitters.length) {
                const json = {version: 1, ...(lights.length ? {lights} : {}), ...(emitters.length ? {emitters} : {})};
                held.set = this.renderer.applyEffects!(JSON.stringify(json), false).set;
            }
            for (const ramp of entry.spec.emissive ?? []) this.holdRamp(held, ramp, model, entry.unresolved);
        } catch (err) {
            console.warn("[adacpp-native] effects applied from outside could not be shown:", err);
        }
        this.effectsSince ||= performance.now();
        this.invalidate();
    }

    /** One emissive ramp on the segments of its targets in `model` (and of everything below them). */
    private holdRamp(held: HeldEffects, ramp: EffectData & {targets?: readonly unknown[]}, model: LoadedModel | null, unresolved: string[]): void {
        const {targets = [], ...desc} = ramp;
        const ids = targets.map(String);
        const r = this.renderer;
        if (!model || typeof r.addEmissiveRamp !== "function" || typeof r.setEmissiveRamp !== "function" || typeof r.setSegmentEmissive !== "function") {
            unresolved.push(...ids);
            return;
        }
        const table = model.table;
        const index = (model.idIndex ??= new Map(table.ids.map((id, i) => [id, i])));
        const children = (model.children ??= childrenOf(table.parents));
        const stack: number[] = [];
        for (const id of ids) {
            const at = index.get(id);
            if (at === undefined) unresolved.push(id);
            else stack.push(at);
        }
        const perInstance = new Map<number, number[]>();
        const seen = new Set<number>();
        while (stack.length) {
            const o = stack.pop()!;
            if (seen.has(o)) continue;
            seen.add(o);
            for (let k = table.segmentOffsets[o]; k < table.segmentOffsets[o + 1]; k++) {
                const instance = table.segments[2 * k];
                const list = perInstance.get(instance);
                if (list) list.push(table.segments[2 * k + 1]);
                else perInstance.set(instance, [table.segments[2 * k + 1]]);
            }
            stack.push(...(children[o] ?? []));
        }
        if (!perInstance.size) return;
        const id = r.addEmissiveRamp();
        r.setEmissiveRamp(id, desc);
        held.ramps.push(id);
        for (const [instance, segments] of perInstance) {
            const list = Uint32Array.from(segments);
            this.segmentEmissive(instance, list, id);
            held.glowing.push({instance, segments: list});
        }
    }

    /** `segments` of `instance` glow with ramp `ramp` (-1: as their instance does). */
    private segmentEmissive(instance: number, segments: Uint32Array, ramp: number): void {
        const p = this.stageScratch(segments.byteLength);
        // The view is taken now: the heap may have grown.
        new Uint32Array(this.module.HEAPU8.buffer, p >>> 0, segments.length).set(segments);
        this.renderer.setSegmentEmissive!(instance, p, segments.length, ramp);
    }

    /** Take what `entry` holds out of the renderer. */
    private releaseExternal(entry: ExternalEffects): void {
        const held = entry.held;
        entry.held = null;
        // A replacing load emptied the renderer since: what it held went with it, and its ids may be
        // another's now. Nothing to take out, and nothing may be.
        if (!held || held.epoch !== this.sceneEpoch || this.disposed) return;
        const r = this.renderer;
        try {
            if (held.set !== null) r.removeEffects?.(held.set);
            const onScreen = held.model !== null && this.models.get(held.model.key) === held.model;
            if (onScreen) for (const {instance, segments} of held.glowing) this.segmentEmissive(instance, segments, -1);
            for (const ramp of held.ramps) r.removeEmissiveRamp?.(ramp);
        } catch (err) {
            console.warn("[adacpp-native] releasing effects applied from outside:", err);
        }
    }

    /** The models on screen changed: every effect held from outside is put on them again. */
    private reholdExternal(): void {
        for (const entry of this.external) this.holdExternal(entry);
    }

    /** Whether the renderer module places nodes by time at all (an older one does not). */
    get playsAnimations(): boolean {
        return typeof this.renderer.setAnimationTime === "function";
    }

    private animated: LoadedModel[] = [];
    private animation: ModelAnimation | null = null;

    /** The node animation of the models on screen; null when none has one. The same object until
     *  the models change. */
    get modelAnimation(): ModelAnimation | null {
        return this.animation;
    }

    private readonly showAnimationTime = (t: number): void => {
        if (this.disposed) return;
        this.timelineTime = t;
        const models = this.animated;
        for (let m = 0; m < models.length; m++) {
            const {set, durations, several} = models[m].animations!;
            if (!several) {
                this.renderer.setAnimationTime(set, 0, t < durations[0] ? t : durations[0]);
                continue;
            }
            // The renderer poses a model from one animation at a time, every other node at rest.
            // To show them all, each is asked for in turn and a node is put where the animation
            // that moves it has it: where it is not at rest. Two animations that move the same
            // node, or a node and its parent, are not combined: the later one's place is taken.
            const {rest, instances, placed} = several;
            placed.set(rest);
            for (let a = 0; a < durations.length; a++) {
                this.renderer.setAnimationTime(set, a, t < durations[a] ? t : durations[a]);
                const now = this.renderer.animationNodeMatrices(set);
                for (let n = 0; n + 15 < now.length && n + 15 < rest.length; n += 16) {
                    let moved = false;
                    for (let k = 0; k < 16; k++) if (now[n + k] !== rest[n + k]) moved = true;
                    if (moved) for (let k = 0; k < 16; k++) placed[n + k] = now[n + k];
                }
            }
            const p = (this.matrixRoom ||= this.module._malloc(64));
            for (let i = 0; i < instances.length; i += 2) {
                const from = instances[i + 1] * 16;
                // The view is taken now: the heap may have grown.
                const heap = this.module.HEAPF32;
                for (let k = 0; k < 16; k++) heap[(p >>> 2) + k] = placed[from + k];
                this.renderer.setInstanceMatrix(instances[i], p);
            }
        }
        this.invalidate();
    };

    /** Sixteen floats on the module heap, kept for placing instances; 0 until first needed. */
    private matrixRoom = 0;
    /** Growable scratch room on the module heap for segment states, clip planes and emissive lists. */
    private scratchRoom = {ptr: 0, bytes: 0};

    private stageScratch(bytes: number): number {
        const need = Math.max(16, bytes);
        if (this.scratchRoom.bytes < need) {
            if (this.scratchRoom.ptr) this.module._free(this.scratchRoom.ptr);
            this.scratchRoom = {ptr: this.module._malloc(need), bytes: need};
        }
        return this.scratchRoom.ptr;
    }

    /**
     * The nodes called `names` of the model loaded as `sourceName`, for a caller that places them
     * (viewport/api/modelPose.ts). Null when there is no such model, or it was not loaded as
     * `posable`: its nodes are then merged, and there is nothing to move. Which instances a node
     * is, and where each goes, is ./nodePlacement.ts.
     */
    modelNodes(sourceName: string, names: readonly string[]): ModelNodePoser | null {
        const model = [...this.models.values()].find((m) => m.sourceName === sourceName);
        const pose = model?.pose;
        if (!model || !pose) return null;
        const plan = planNodePlacement(pose.glb, names, pose.instances, (instance) => this.renderer.instanceMatrix(instance));
        const placed = new Float64Array(16);
        return {
            found: plan.found,
            alive: () => !this.disposed && this.models.get(model.key) === model,
            place: (matrices) => {
                if (this.disposed || this.models.get(model.key) !== model) return;
                const p = (this.matrixRoom ||= this.module._malloc(64));
                for (let d = 0; d < plan.driven.length; d++) {
                    if (!placeInstance(plan.driven[d], matrices, placed)) continue;
                    // The view is taken now: the heap may have grown.
                    this.module.HEAPF32.set(placed, p >>> 2);
                    this.renderer.setInstanceMatrix(plan.driven[d].instance, p);
                }
                this.invalidate();
            },
        };
    }

    /**
     * Draw the model loaded from `sourceName` moved by `shift` in the world from where it was placed
     * ([0, 0, 0] puts it back): every instance of it, as one. Returns its box as placed, without the
     * shift; null when there is no such model. What a compiled model is shown beside the cell
     * builder's cells with. Its objects' boxes stay where it was placed.
     */
    shiftSource(sourceName: string, shift: readonly [number, number, number]): Bounds | null {
        const model = [...this.models.values()].find((m) => m.sourceName === sourceName);
        if (!model) return null;
        const moved = shift[0] !== 0 || shift[1] !== 0 || shift[2] !== 0;
        if (!model.unshifted && !moved) return [...model.bounds];
        const base = (model.unshifted ??= model.instances.map((instance) => Float32Array.from(this.renderer.instanceMatrix(instance))));
        const p = (this.matrixRoom ||= this.module._malloc(64));
        model.instances.forEach((instance, k) => {
            // The view is taken now: the heap may have grown.
            const heap = this.module.HEAPF32;
            const at = p >>> 2;
            heap.set(base[k], at);
            heap[at + 12] += shift[0];
            heap[at + 13] += shift[1];
            heap[at + 14] += shift[2];
            this.renderer.setInstanceMatrix(instance, p);
        });
        if (!moved) model.unshifted = undefined;
        model.shift = moved ? [shift[0], shift[1], shift[2]] : undefined;
        this.outlineFor = null; // the outline goes with it, in the frame asked for here
        this.invalidate();
        return [...model.bounds];
    }

    /** The objects drawn whose own name is `name`, with their boxes in the world. */
    objectsNamed(name: string): {key: string; box: Bounds}[] {
        const out: {key: string; box: Bounds}[] = [];
        for (const o of this.objects) {
            if (o.path[o.path.length - 1] !== name) continue;
            const box = this.boxOf(o.id);
            if (box) out.push({key: o.id, box});
        }
        return out;
    }

    /** The models on screen changed: what there is to play may have. */
    private refreshAnimation(): void {
        const animated: LoadedModel[] = [];
        let duration = 0;
        for (const model of this.models.values()) {
            if (!model.animations) continue;
            animated.push(model);
            for (const d of model.animations.durations) duration = Math.max(duration, d);
        }
        if (!animated.length) this.timelineTime = null; // the effects' clock is the wall clock again
        if (!animated.length && !this.animated.length) return;
        this.animated = animated;
        this.animation = animated.length ? {duration, showTime: this.showAnimationTime} : null;
        notifyModelAnimationChange();
    }

    /** The models on screen changed: the box around everything and the count of pickable objects,
     *  now. THE LIST ITSELF IS NOT MADE HERE: it is every object of every model with its path,
     *  sorted by a collator, and making it after each model of a bulk load was a sort of the whole
     *  scene per model -- 28 s of a 90 s load of 144 models. It is made when it is next read
     *  (`objects`), which loading a model does not do. */
    private rebuild(): void {
        let count = 0;
        for (const model of this.models.values()) {
            // A result model's objects come and go with its layers: counted each time.
            if (model.pickable === undefined || model.resultSegments) {
                const offsets = model.table.segmentOffsets;
                let n = 0;
                for (let i = 0; i < model.table.count; i++) if (offsets[i + 1] > offsets[i]) n++;
                model.pickable = n;
            }
            count += model.pickable;
        }
        this.objectList = null;
        this.pickableCount = count;
        const moved = this.measure();
        for (const listener of this.onModelsChanged) listener();
        if (moved) for (const listener of this.onBoundsChanged) listener();
    }

    /** The box around every model on screen, a result's being that of its layers. True when it is
     *  another one than before. Boxes only: each was measured once, when its model or layer was made. */
    private measure(): boolean {
        let box: Bounds | null = null;
        const add = (b: Bounds) => {
            box = box ? [Math.min(box[0], b[0]), Math.min(box[1], b[1]), Math.min(box[2], b[2]), Math.max(box[3], b[3]), Math.max(box[4], b[4]), Math.max(box[5], b[5])] : [...b];
        };
        for (const model of this.models.values()) if (!model.resultSegments) add(model.bounds);
        for (const b of this.resultBoxes.values()) add(b);
        const before = this.bounds, now = box as Bounds | null;
        if (now === before || (now && before && now.every((v, i) => v === before[i]))) return false;
        this.bounds = now;
        return true;
    }

    /** A result layer that draws no objects came or went: only the box can have changed. */
    private remeasure(): void {
        if (!this.measure()) return;
        for (const listener of this.onModelsChanged) listener();
        for (const listener of this.onBoundsChanged) listener();
    }

    /** What fit-to-view and the named views frame: the extents box when one is set, else the model's. */
    private get framingBounds(): Bounds | null {
        return this.extentsBounds ?? this.bounds;
    }

    /** Frame `box` (min xyz, max xyz, world) instead of the whole model's box, or the model again
     *  for null (the Scene extents helper keeps stray geometry out of the framing). */
    setExtentsBounds(box: Readonly<Bounds> | null): void {
        this.extentsBounds = box ? [box[0], box[1], box[2], box[3], box[4], box[5]] : null;
    }

    /** The box of every object that draws something, hidden or not, with its key: `boxes` holds six
     *  numbers per key (min xyz, max xyz). An object with no box is left out. */
    objectBoxes(): {keys: string[]; boxes: Float32Array} {
        let total = 0;
        for (const model of this.models.values()) total += model.table.count;
        const keys: string[] = [];
        const boxes = new Float32Array(total * 6);
        for (const model of this.models.values()) {
            const {bounds, segmentOffsets, count} = model.table;
            for (let i = 0; i < count; i++) {
                const o = i * 6;
                if (segmentOffsets[i + 1] === segmentOffsets[i] || !(bounds[o] <= bounds[o + 3])) continue;
                boxes.set(bounds.subarray(o, o + 6), keys.length * 6);
                keys.push(model.keys[i]);
            }
        }
        return {keys, boxes: boxes.subarray(0, keys.length * 6)};
    }


    /** The list of pickable objects of the models on screen: the models' objects by path, then a
     *  result's elements. */
    private listObjects(): NativeObject[] {
        const sortable: {obj: NativeObject; key: string}[] = [];
        // A result's elements, kept in the order they were given: there can be hundreds of
        // thousands, and their ids are numbers that sorting as text would not put in order anyway.
        const unsorted: NativeObject[] = [];
        for (const model of this.models.values()) {
            const table = model.table;
            if (model.resultSegments) {
                for (let i = 0; i < table.count; i++) {
                    if (table.segmentOffsets[i + 1] > table.segmentOffsets[i]) unsorted.push({id: model.keys[i], path: [table.ids[i]]});
                }
                continue;
            }
            // The list is of what can be picked: the objects that draw something themselves.
            for (let i = 0; i < table.count; i++) {
                if (table.segmentOffsets[i + 1] === table.segmentOffsets[i]) continue;
                const path: string[] = [];
                for (let o = i; o >= 0; o = table.parents[o]) path.unshift(table.names[o] || table.ids[o]);
                sortable.push({obj: {id: model.keys[i], path}, key: path.join("/")});
            }
        }
        const compare = NativeScene.PATH_COLLATOR.compare;
        sortable.sort((x, y) => compare(x.key, y.key));
        const list = sortable.map((s) => s.obj);
        return unsorted.length ? (list.length ? list.concat(unsorted) : unsorted) : list;
    }

    /** The box (min xyz, max xyz) of object `key`, with everything below it; null when nothing of it is drawn. */
    private boxOf(key: string): Bounds | null {
        const at = this.where.get(key);
        if (!at) return null;
        const b = at.model.table.bounds, i = at.index * 6;
        return b[i] > b[i + 3] ? null : [b[i], b[i + 1], b[i + 2], b[i + 3], b[i + 4], b[i + 5]];
    }

    /** Draw a result mesh from typed arrays: its colours, displacement and deformation scale are
     *  then set through the layer returned. With `replaceModel` the loaded model goes and the mesh
     *  is what the viewport shows and frames. */
    createResultLayer(data: ResultMeshData, opts: {replaceModel?: boolean} = {}): NativeResultLayer {
        if (opts.replaceModel) {
            for (const listener of this.onReplacing) listener();
            this.detachResultLayers();
            this.renderer.clear();
            this.forgetFade();
            this.forgetTransparentView();
            this.modelKey = "";
            this.sceneExtras = "";
            this.extData = "";
            this.models.clear();
            this.where.clear();
            this.segments = new Map();
            this.objectList = [];
            this.pickableCount = 0;
            this.selected.clear();
            this.hidden.clear();
            this.statesDirty = false;
            this.colorsVersion++;
            this.selectionVersion = {};
            // As a model load: helper lines and sprites went with renderer.clear().
            this.helperLines.clear();
            this.addGrid();
            this.sceneEpoch++;
            this.refreshAnimation();
        }
        const drawn = data.objects ? resultSegments(data) : null;
        const layer = new NativeResultLayer(this.module, this.renderer, data, () => this.invalidate(), this.pixelRatio(), drawn?.segments ?? null);
        this.resultLayers.add(layer);
        // An annotation is not the model, and a result point may lie off the surface it belongs to.
        const box = data.overlay || data.topology === "points" ? null : boundsOf(data.extent ?? data.positions, data.matrix);
        if (box) this.resultBoxes.set(layer, box);
        if (drawn) {
            this.attachResultObjects(layer, data, drawn.objectOf, drawn.segments);
        } else {
            if (box) {
                layer.onRemove = () => {
                    this.resultLayers.delete(layer);
                    this.resultBoxes.delete(layer);
                    this.remeasure();
                };
            }
            if (box || opts.replaceModel) this.remeasure();
        }
        if (opts.replaceModel) {
            this.fit(0);
            this.tellLoaded();
            for (const listener of this.onSelection) listener();
            this.onChange?.();
        }
        this.invalidate();
        return layer;
    }

    /** Make the objects a result layer draws objects of the scene: picked, selected and hidden as a
     *  loaded model's are. The model is made by the first layer that names it; later layers of the
     *  same model add what they draw of its objects. */
    private attachResultObjects(layer: NativeResultLayer, data: ResultMeshData, objectOf: Int32Array, ranges: Uint32Array): void {
        const objects = data.objects!;
        let model = this.models.get(objects.model);
        if (!model?.resultSegments) {
            if (model) this.dropModel(objects.model);
            const count = objects.ids.length;
            const ids = objects.ids as string[];
            model = {
                key: objects.model,
                sourceName: objects.sourceName ?? "",
                table: {
                    count, ids, names: ids, parents: new Int32Array(count).fill(-1),
                    // Inverted until something of the object is drawn.
                    bounds: new Float32Array(count * 6).map((_, i) => (i % 6 < 3 ? Infinity : -Infinity)),
                    triangles: new Uint32Array(count), segmentOffsets: new Uint32Array(count + 1), segments: new Uint32Array(0),
                },
                keys: ids.map((id) => objectKey(objects.model, id)),
                instances: [],
                geometries: [],
                bounds: boundsOf(data.positions, data.matrix) ?? [0, 0, 0, 0, 0, 0],
                resultSegments: new Map(),
            };
            this.models.set(objects.model, model);
            const held = model;
            model.keys.forEach((key, index) => this.where.set(key, {model: held, index}));
        }
        const held = model;
        const instance = layer.instanceId;
        held.instances.push(instance);
        held.resultSegments!.set(instance, {layer, objectOf, ranges});
        this.segments.set(instance, {model: held, objects: objectOf});
        growObjectBounds(held.table.bounds, data);
        indexResultSegments(held.table, held.resultSegments!);
        layer.onRemove = () => {
            this.resultLayers.delete(layer);
            this.resultBoxes.delete(layer);
            this.segments.delete(instance);
            held.resultSegments!.delete(instance);
            held.instances = held.instances.filter((i) => i !== instance);
            if (this.models.get(held.key) !== held) return;
            if (held.resultSegments!.size) {
                indexResultSegments(held.table, held.resultSegments!);
            } else {
                // Its last layer: the model is no longer on screen.
                this.dropModel(held.key);
            }
            this.rebuild();
            this.pushStates();
        };
        this.rebuild();
        // What was selected or hidden before this layer came (another layer of the same model
        // drew it) applies to it too.
        if (this.selected.size || this.hidden.size) this.pushStates();
    }

    /** The renderer is about to drop everything it draws: the result layers go with it. */
    private detachResultLayers(): void {
        for (const layer of this.resultLayers) layer.detach();
        this.resultLayers.clear();
        this.resultBoxes.clear();
    }

    /** Every pickable object on screen, by path. Made on the first read after the models changed
     *  (see `rebuild`); `objectCount` answers "how many" without making it. */
    get objects(): readonly NativeObject[] {
        return (this.objectList ??= this.listObjects());
    }

    /** How many pickable objects are on screen: `objects.length`, without the list. */
    get objectCount(): number {
        return this.pickableCount;
    }

    isSelected(id: string): boolean {
        return this.selected.has(id);
    }

    isHidden(id: string): boolean {
        return this.hidden.has(id);
    }

    get selectedIds(): string[] {
        return [...this.selected];
    }

    /** Make `ids` the selection, or with `add` add them to it; ids that draw nothing themselves, or are
     *  hidden, are left out. Returns how many of `ids` it selected. */
    setSelection(ids: readonly string[], add = false): number {
        if (!add) this.selected.clear();
        let taken = 0;
        for (const id of ids) {
            if (!this.draws(id) || this.hidden.has(id)) continue;
            this.selected.add(id);
            taken++;
        }
        this.pushStates();
        return taken;
    }

    get selectionSize(): number {
        return this.selected.size;
    }

    // Undo: the two sets as the history reads them and puts them back (./nativeViewportHistory.ts).

    /** The selected keys and the hidden keys themselves, to read only: a caller that keeps either
     *  copies it. */
    get selectedKeys(): ReadonlySet<string> {
        return this.selected;
    }

    get hiddenKeys(): ReadonlySet<string> {
        return this.hidden;
    }

    /** Hidden object IDs belonging to `model`, in O(|hidden|) without scanning every loaded object. */
    hiddenIdsForModel(model: string): Set<string> {
        const out = new Set<string>();
        if (this.hidden.size === 0) return out;
        const prefix = model + KEY_SEPARATOR;
        for (const key of this.hidden) {
            if (key.startsWith(prefix)) out.add(key.slice(prefix.length));
        }
        return out;
    }

    /** Go back to a state: show `show`, hide `hide`, and make `selected` the selection (null leaves
     *  it). Keys of objects that are no longer on screen are left out. */
    restoreSets(selected: ReadonlySet<string> | null, hide: readonly string[], show: readonly string[]): void {
        for (const key of show) this.hidden.delete(key);
        for (const key of hide) if (this.where.has(key)) this.hidden.add(key);
        if (selected) {
            this.selected.clear();
            for (const key of selected) if (this.where.has(key)) this.selected.add(key);
        }
        this.pushStates();
    }

    /** Runs a click's change of the selection when set, so the viewport can make it one undo step.
     *  `picked` is false for a click on empty space. */
    pickStep: ((picked: boolean, change: () => void) => void) | null = null;

    /** What a click does: `id` (the object under it, null for empty space) becomes the selection, or
     *  with `additive` joins or leaves it; then the click is announced (`onPick`), with the point of
     *  the surface that was hit, in the world, when the click hit one. */
    pickSelect(id: string | null, additive: boolean, world: [number, number, number] | null = null): void {
        const change = () => this.select(id, additive && !!id);
        if (this.pickStep) this.pickStep(!!id, change);
        else change();
        this.onPick?.(id, id ? world : null);
    }

    /** Whether a model loaded from `sourceName` is on screen. */
    hasSource(sourceName: string): boolean {
        for (const model of this.models.values()) if (model.sourceName === sourceName) return true;
        return false;
    }

    /** The source each model on screen was loaded from, by the model's key; a model without a
     *  source name is left out. */
    modelSources(): Map<string, string> {
        const out = new Map<string, string>();
        for (const model of this.models.values()) if (model.sourceName) out.set(model.key, model.sourceName);
        return out;
    }

    /** Draw line segments (xyz per point, two points per segment) over the model, in one linear colour:
     *  a helper, never picked. Returns the handle for `removeLines`. */
    addLines(points: Float32Array, color: readonly [number, number, number], widthPx: number): number {
        return this.addLineHelper(points, color, widthPx, InstanceFlag.Unlit | InstanceFlag.NoPick | InstanceFlag.OnTop);
    }

    private addLineHelper(points: Float32Array, color: readonly [number, number, number], widthPx: number, flags: number): number {
        const M = this.module;
        const count = points.length / 3;
        const indices = Uint32Array.from({length: count}, (_, i) => i);
        const pPos = M._malloc(points.byteLength), pIdx = M._malloc(indices.byteLength), pMat = M._malloc(64);
        M.HEAPF32.set(points, pPos >>> 2);
        M.HEAPU32.set(indices, pIdx >>> 2);
        M.HEAPF32.set([1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1], pMat >>> 2);
        try {
            const geometry = this.renderer.addGeometry(Topology.Lines, pPos, count, 0, 0, 0, pIdx, count, 0, 0, 0);
            const instance = this.renderer.addInstance(geometry);
            this.renderer.setInstance(instance, pMat, color[0], color[1], color[2], 1, flags, 0, 0, 1, false, widthPx * this.pixelRatio(), 0, 0);
            this.helperLines.set(instance, geometry);
            this.invalidate();
            return instance;
        } finally {
            M._free(pPos);
            M._free(pIdx);
            M._free(pMat);
        }
    }

    removeLines(handle: number): void {
        const geometry = this.helperLines.get(handle);
        if (geometry === undefined) return;
        this.helperLines.delete(handle);
        this.renderer.removeInstance(handle);
        this.renderer.removeGeometry(geometry);
        this.invalidate();
    }

    /** Where a world point is on screen, in client pixels; null behind the camera. */
    worldToClient(p: readonly [number, number, number]): {x: number; y: number} | null {
        this.syncSize();
        const {view: v, proj: q} = this.renderer.cameraMatrices();
        const e = [0, 1, 2, 3].map((r) => v[r] * p[0] + v[4 + r] * p[1] + v[8 + r] * p[2] + v[12 + r]);
        const c = [0, 1, 2, 3].map((r) => q[r] * e[0] + q[4 + r] * e[1] + q[8 + r] * e[2] + q[12 + r] * e[3]);
        if (c[3] <= 1e-9) return null;
        const rect = this.canvas.getBoundingClientRect();
        return {x: rect.left + (c[0] / c[3] * 0.5 + 0.5) * rect.width, y: rect.top + (0.5 - c[1] / c[3] * 0.5) * rect.height};
    }

    /** The camera's view and projection matrices (column-major, clip z from 0 to 1) and the view's
     *  size in CSS pixels: what projecting a batch of points onto the screen needs. */
    screenProjection(): {view: Float32Array; proj: Float32Array; width: number; height: number} {
        this.syncSize();
        const {view, proj} = this.renderer.cameraMatrices();
        return {view, proj, width: this.cssWidth, height: this.cssHeight};
    }

    /** The view as it is now, drawn at `width` x `height` pixels onto a canvas of its own; null when the
     *  picture cannot be read back. The view on screen is redrawn at its own size afterwards. */
    capture(width: number, height: number): HTMLCanvasElement | null {
        const out = document.createElement("canvas");
        out.width = width;
        out.height = height;
        const ctx = out.getContext("2d");
        if (!ctx || this.disposed) return null;
        try {
            this.flushStates();
            this.canvas.width = width;
            this.canvas.height = height;
            this.renderer.resize(width, height);
            this.applyFixedSamples();
            this.renderer.render();
            // The frame just drawn is the canvas' picture until this task ends.
            ctx.drawImage(this.canvas, 0, 0);
            if (this.drawOutline(width, height, true)) ctx.drawImage(this.outline!.canvas, 0, 0);
        } catch (err) {
            console.warn("[adacpp-native] capture failed:", err);
            return null;
        } finally {
            this.invalidate();
        }
        return out;
    }

    /** The drawing buffer's size while an export captures frames; null: the container's. */
    private captureSize: [number, number] | null = null;

    /** The size of the view in device pixels, and the largest edge a capture may have. */
    captureLimits(): {width: number; height: number; maxEdge: number} {
        const ratio = this.pixelRatio();
        return {
            width: Math.max(1, Math.floor(this.cssWidth * ratio)),
            height: Math.max(1, Math.floor(this.cssHeight * ratio)),
            maxEdge: 8192,
        };
    }

    /** Hold the drawing buffer at `width` x `height` from now on, for an export's frames, until
     *  `endCapture`. Every frame the loop draws meanwhile is drawn at that size. */
    beginCapture(width: number, height: number): void {
        this.captureSize = [Math.max(1, Math.round(width)), Math.max(1, Math.round(height))];
        this.syncSize();
        this.invalidate();
    }

    endCapture(): void {
        this.captureSize = null;
        this.invalidate();
    }

    /** Resolves once the loop has drawn a frame (its tracks, effects and overlays brought up to
     *  date), or after `timeoutMs` when no frame comes (a hidden tab). */
    drawnFrame(timeoutMs = 1000): Promise<void> {
        return new Promise((resolve) => {
            let done = false;
            const finish = () => {
                if (done) return;
                done = true;
                this.onFrame.delete(finish);
                clearTimeout(timer);
                resolve();
            };
            const timer = setTimeout(finish, timeoutMs);
            this.onFrame.add(finish);
            this.invalidate();
        });
    }

    /** Draw the view now and copy the picture into `ctx` at `width` x `height`; false when the
     *  picture cannot be read back. The render and the copy are one task: a WebGPU canvas holds its
     *  picture only until the task ends. */
    captureInto(ctx: CanvasRenderingContext2D, width: number, height: number): boolean {
        if (this.disposed) return false;
        try {
            this.syncSize();
            this.flushStates();
            this.applyFixedSamples();
            this.renderer.render();
            ctx.drawImage(this.canvas, 0, 0, this.canvas.width, this.canvas.height, 0, 0, width, height);
            if (this.drawOutline(this.canvas.width, this.canvas.height, true)) ctx.drawImage(this.outline!.canvas, 0, 0, this.canvas.width, this.canvas.height, 0, 0, width, height);
            return true;
        } catch (err) {
            console.warn("[adacpp-native] capture failed:", err);
            return false;
        }
    }

    /** Where the camera is and what it looks at; `up` is the world's up axis, `roll` the view's roll
     *  about its direction (read from the camera's own up: a camera link copies it). */
    viewPose(): ViewportCameraPose {
        return nativeViewPose(this.renderer.cameraPose());
    }

    /** Put the camera at `eye` looking at `target`, rolled by `roll` radians about that direction
     *  (the world's up turned about it). */
    setCameraPose(eye: readonly [number, number, number], target: readonly [number, number, number], roll: number): void {
        this.stopDragGlide();
        const up = rolledUpAxis(eye, target, WORLD_UP, roll);
        const pose = this.renderer.cameraPose();
        this.renderer.cameraSetPose(eye[0], eye[1], eye[2], target[0], target[1], target[2], up[0], up[1], up[2], pose.fov, pose.orthographic, 0, 0);
        this.invalidate();
    }

    /** The camera exactly, as the frame recorder keeps it (frameRecorder.ts `CameraSample`). */
    cameraSample(): number[] {
        const p = this.renderer.cameraPose();
        return [...p.eye, ...p.target, ...p.up, p.fov, p.orthographic ? p.orthoHeight : 0];
    }

    /** Put the camera exactly where a recorded frame had it: a replay of a recording (the stats panel). */
    applyCameraSample(c: readonly number[]): void {
        if (c.length < 11) return;
        this.stopDragGlide();
        this.lastInputAt = performance.now();
        const ortho = c[10] > 0;
        this.renderer.cameraSetPose(c[0], c[1], c[2], c[3], c[4], c[5], c[6], c[7], c[8], c[9], ortho, ortho ? c[10] : 0, 0);
        this.invalidate();
    }

    /** Set the vertical field of view (degrees), keeping the camera where it is, looking where it looks. */
    setCameraFov(fovDeg: number): void {
        const pose = this.renderer.cameraPose();
        if (!(fovDeg > 0) || Math.abs(pose.fov - fovDeg) < 1e-6) return;
        this.stopDragGlide();
        this.renderer.cameraSetPose(
            // Against the world's up, as `setOrbitPivot`: the camera's own up leans with its pitch.
            pose.eye[0], pose.eye[1], pose.eye[2], pose.target[0], pose.target[1], pose.target[2], WORLD_UP[0], WORLD_UP[1], WORLD_UP[2],
            fovDeg, pose.orthographic, pose.orthographic ? pose.orthoHeight : 0, 0,
        );
        this.invalidate();
    }

    /** Orbit about `point` from now on: the camera stays where it is and turns to look at the
     *  point, over a short time. What a double-click on the model does. */
    setOrbitPivot(point: readonly [number, number, number], seconds = MOVE_SECONDS): void {
        const pose = this.renderer.cameraPose();
        const [ex, ey, ez] = pose.eye;
        // A point at the eye has no direction to look in.
        if (Math.hypot(point[0] - ex, point[1] - ey, point[2] - ez) < 1e-9) return;
        this.stopDragGlide();
        // Against the world's up, as every other pose here: the camera's own up (`pose.up`) leans with
        // its pitch, and a pose set with it would roll the view and tilt the axis later orbits turn about.
        this.renderer.cameraSetPose(
            ex, ey, ez, point[0], point[1], point[2], WORLD_UP[0], WORLD_UP[1], WORLD_UP[2],
            pose.fov, pose.orthographic, pose.orthographic ? pose.orthoHeight : 0, seconds,
        );
        this.invalidate();
    }

    /** The camera's axes in the world: `right` and `up` of the screen, and `back`, from the model towards
     *  the camera. */
    cameraAxes(): {right: [number, number, number]; up: [number, number, number]; back: [number, number, number]} {
        const {eye, target, up} = this.renderer.cameraPose();
        const norm = (v: number[]): [number, number, number] => {
            const l = Math.hypot(v[0], v[1], v[2]) || 1;
            return [v[0] / l, v[1] / l, v[2] / l];
        };
        const cross = (a: number[], b: number[]) => [a[1] * b[2] - a[2] * b[1], a[2] * b[0] - a[0] * b[2], a[0] * b[1] - a[1] * b[0]];
        const back = norm([eye[0] - target[0], eye[1] - target[1], eye[2] - target[2]]);
        const right = norm(cross(up, back));
        return {right, up: norm(cross(back, right)), back};
    }

    /** The box of the models on screen (min xyz, max xyz), undeformed; the same object until it changes. */
    get modelBounds(): Bounds | null {
        return this.bounds;
    }

    /** Cut the model by planes (`normal . x + constant = 0`, the +normal side is kept); none removes the cut.
     *  When `capsEnabled` is true, closed solids are capped on each plane — in `capColor` (linear rgb) when
     *  given, or each instance's own geometry colour when `capColor` is null. */
    setSectionPlanes(
        planes: readonly {normal: readonly [number, number, number]; constant: number}[],
        capColor: readonly [number, number, number] | null = null,
        capsEnabled = true,
    ): void {
        // The cut through closed solids is filled when enabled: one uniform colour (a = 1) or each solid's own (a = 0).
        this.renderer.setSectionCaps(capsEnabled && planes.length > 0);
        if (capColor) this.renderer.setSectionCapColor(capColor[0], capColor[1], capColor[2], 1);
        else this.renderer.setSectionCapColor(0, 0, 0, 0);
        const used = planes.slice(0, MAX_CLIP_PLANES);
        const p = this.stageScratch(Math.max(1, used.length) * 16);
        const heap = this.module.HEAPF32;
        const base = p >>> 2;
        for (let i = 0; i < used.length; i++) {
            const plane = used[i];
            heap[base + i * 4] = plane.normal[0];
            heap[base + i * 4 + 1] = plane.normal[1];
            heap[base + i * 4 + 2] = plane.normal[2];
            heap[base + i * 4 + 3] = plane.constant;
        }
        this.renderer.setClipPlanes(p, used.length);
        this.outlinePlanes = used.map((plane) => ({normal: [plane.normal[0], plane.normal[1], plane.normal[2]], constant: plane.constant}));
        this.invalidate();
    }

    /** The models' placement: world = model + offset. */
    get sceneOffset(): Vec3 {
        return this.offset;
    }

    /** Where the view is on the page: what a point of the view (CSS pixels from its corner) is
     *  measured from. */
    viewRect(): {left: number; top: number; width: number; height: number} {
        const r = this.canvas.getBoundingClientRect();
        return {left: r.left, top: r.top, width: r.width, height: r.height};
    }

    /**
     * The feature edges of the object `key` names, in the world (six numbers per segment): the
     * boundary and the folds sharper than the outline's angle, as the renderer outlines it. The
     * renderer keeps its geometry on the GPU, so the object's triangles are read again from the file
     * the model was loaded from (utils/glb/glbObjectTriangles.ts) and the edges found by the same rule
     * the three.js viewport outlines with (utils/mesh_select/edgeCore.ts). Null for an object of a
     * result model, of a model whose parts move (node animations, a posed model), or one that draws
     * no triangles. A few are kept per model.
     */
    objectFeatureEdges(key: string): Float32Array | null {
        const at = this.where.get(key);
        const model = at?.model;
        if (!at || !model?.file || model.animations || model.pose) return null;
        const id = model.table.ids[at.index];
        model.edges ??= new Map();
        if (model.edges.has(id)) return model.edges.get(id) ?? null;
        const triangles = this.objectReader(model)?.triangles(id, this.offset) ?? null;
        const edges = triangles
            ? computeEdgeArrays(triangles.positions, triangles.indices, [[0, triangles.indices.length]], Math.cos((FEATURE_EDGE_ANGLE_DEG * Math.PI) / 180)).positions
            : null;
        if (model.edges.size >= 64) model.edges.delete(model.edges.keys().next().value!);
        model.edges.set(id, edges);
        return edges;
    }

    /**
     * The vertices of the object `key` names, in the world (three numbers each): each vertex its
     * triangles use, once, in the order the file lists them -- the vertices three.js has of the same
     * object when it loads the file. Read from the file as `objectFeatureEdges` reads it, and null in
     * the same cases.
     */
    objectVertices(key: string): Float32Array | null {
        const at = this.where.get(key);
        const model = at?.model;
        if (!at || !model?.file || model.animations || model.pose) return null;
        return this.objectReader(model)?.vertices(model.table.ids[at.index], this.offset) ?? null;
    }

    /** The objects of the model loaded from `sourceName` (./nativeSourceObjects.ts); their triangles are
     *  missing in the cases `objectVertices` is. */
    sourceObjects(sourceName: string): SourceObjects | null {
        const model = [...this.models.values()].find((m) => m.sourceName === sourceName);
        if (!model) return null;
        const still = !!model.file && !model.animations && !model.pose;
        return nativeSourceObjects(model.key, model.table, (id) => (still ? (this.objectReader(model)?.triangles(id, this.offset) ?? null) : null));
    }

    // The selection outline (nativeSelectionOutline.ts): a WebGPU canvas over this one, drawn after
    // each frame while something shown is selected.

    /** The outline's canvas and passes: undefined until first needed, null where it cannot be made. */
    private outline: NativeSelectionOutline | null | undefined = undefined;
    /** The selection (`selectionVersion`) the outline's triangles are of; null when they have to be
     *  put together again for the same selection (a model was moved, `shiftSource`). */
    private outlineFor: object | null = null;
    /** The section planes, as the mask is cut by them. */
    private outlinePlanes: OutlinePlane[] = [];
    /** Each selected object's triangles as read for the outline, with the model they were read from. */
    private readonly outlineParts = new Map<string, {model: LoadedModel; offset: Vec3; part: OutlineGeometry | null; moving: NodeTriangles[]}>();
    /** What of the outline moves on its own (./movingOutline.ts), after what stands still: from number
     *  `movingFrom` of the outline's positions on. */
    private outlineMoving: MovingPart[] = [];
    private movingFrom = 0;
    private movingPositions = new Float32Array(0);
    /** The moving parts are drawn elsewhere than the outline has them. */
    private outlineBehind = false;
    private outlineTimer: ReturnType<typeof setTimeout> | null = null;

    /**
     * Draw the selection outline at `width` x `height` (the drawing buffer's size by default), as
     * wide against it as OUTLINE_CSS_PX against the view. False, and nothing drawn, while nothing
     * shown is selected or the outline cannot be drawn here. `force`: draw it now, to be copied in
     * this task (a capture).
     */
    private drawOutline(width = this.canvas.width, height = this.canvas.height, force = false): boolean {
        if (this.selected.size === 0) {
            if (this.outline?.active) this.outline.setGeometry(null);
            this.outlineFor = this.selectionVersion;
            this.outlineParts.clear();
            this.outlineMoving = [];
            return false;
        }
        if (this.outline === undefined) {
            try {
                const {gpu} = navigator as Navigator & {gpu: GpuLike};
                this.outline = new NativeSelectionOutline(this.device as unknown as GpuDrawDevice, gpu.getPreferredCanvasFormat());
                this.canvas.after(this.outline.canvas);
            } catch (err) {
                console.warn("[adacpp-native] no selection outline:", err);
                this.outline = null;
            }
        }
        const outline = this.outline;
        if (!outline) return false;
        if (this.outlineFor !== this.selectionVersion) {
            outline.setGeometry(this.outlineGeometry());
            this.outlineFor = this.selectionVersion;
        }
        if (!outline.active || !this.followMoving(outline, force)) return false;
        const {view, proj} = this.renderer.cameraMatrices();
        const color = hexChannels(useAppearanceStore.getState().selectionOutlineColor); // the canvas takes sRGB
        return outline.draw(view, proj, this.outlinePlanes, width, height, width / Math.max(1, this.cssWidth), color, force);
    }

    /** Where the renderer has an instance now. */
    private readonly matrixOf = (instance: number): ArrayLike<number> => this.renderer.instanceMatrix(instance);

    /** Write the outline's moving parts where they are drawn now. False while there are too many of them to do so
     *  in every frame: no outline then, until they have stood still for a moment. */
    private followMoving(outline: NativeSelectionOutline, force: boolean): boolean {
        let moved = false;
        for (const part of this.outlineMoving) if (part.moved(this.matrixOf)) moved = true;
        if (moved) this.outlineBehind = true;
        if (!this.outlineBehind) return true;
        if (moved && !force && this.movingPositions.length > MAX_FOLLOWED_VERTICES * 3) {
            outline.hide();
            if (this.outlineTimer) clearTimeout(this.outlineTimer);
            this.outlineTimer = setTimeout(() => {
                this.outlineTimer = null;
                this.invalidate();
            }, OUTLINE_STILL_MS);
            return false;
        }
        this.writeMoving();
        outline.moveVertices(this.movingPositions, this.movingFrom);
        return true;
    }

    private writeMoving(): void {
        let at = 0;
        for (const part of this.outlineMoving) {
            part.write(this.movingPositions, at);
            at += part.vertexCount * 3;
        }
        this.outlineBehind = false;
    }

    /** The triangles of the selected objects that are shown, where they are drawn (`shiftSource`
     *  included), as one geometry; null for none. Read from each model's file as `objectFeatureEdges`
     *  reads them, which gives them where the model was placed. A result's elements come from its
     *  layers, and with the nodes that move they are the last of it, for `followMoving`. */
    private outlineGeometry(): OutlineGeometry | null {
        const parts: OutlineGeometry[] = [];
        const layers = new Map<NativeResultLayer, number[]>();
        const nodes = new Map<number, {fromRest: Float64Array; parts: OutlineGeometry[]}>();
        for (const key of [...this.outlineParts.keys()]) if (!this.selected.has(key)) this.outlineParts.delete(key);
        for (const key of this.selected) {
            if (this.hidden.has(key)) continue;
            const at = this.where.get(key);
            const model = at?.model;
            if (!at || !model) continue;
            if (model.resultSegments) {
                const {segmentOffsets, segments} = model.table;
                for (let s = segmentOffsets[at.index]; s < segmentOffsets[at.index + 1]; s++) {
                    const drawn = model.resultSegments.get(segments[s * 2]);
                    if (!drawn) continue;
                    const segment = segments[s * 2 + 1] * 2;
                    let ranges = layers.get(drawn.layer);
                    if (!ranges) layers.set(drawn.layer, (ranges = []));
                    ranges.push(drawn.ranges[segment], drawn.ranges[segment + 1]);
                }
                continue;
            }
            if (!model.file) continue;
            let cached = this.outlineParts.get(key);
            const offset = this.offset;
            if (!cached || cached.model !== model || cached.offset.some((v, i) => v !== offset[i])) {
                let part: OutlineGeometry | null = null;
                let moving: NodeTriangles[] = [];
                const id = model.table.ids[at.index];
                try {
                    if (model.nodeInstances) moving = this.objectReader(model)?.trianglesByNode(id, this.offset) ?? [];
                    else part = this.objectReader(model)?.triangles(id, this.offset) ?? null;
                } catch (err) {
                    console.warn("[adacpp-native] reading an object's triangles for the outline:", err);
                }
                cached = {model, offset: [offset[0], offset[1], offset[2]], part, moving};
                this.outlineParts.set(key, cached);
            }
            const still = (part: OutlineGeometry) => parts.push(model.shift ? movedBy(part, model.shift) : part);
            if (cached.part && cached.part.indices.length) still(cached.part);
            for (const part of cached.moving) {
                const node = part.nodes.find((n) => model.nodeInstances!.has(n));
                if (node === undefined) {
                    still(part);
                    continue;
                }
                const {instance, fromRest} = model.nodeInstances!.get(node)!;
                const held = nodes.get(instance);
                if (held) held.parts.push(part);
                else nodes.set(instance, {fromRest, parts: [part]});
            }
        }
        this.outlineMoving = [];
        for (const [layer, ranges] of layers) {
            const part = layerPart(layer, ranges);
            if (part) this.outlineMoving.push(part);
        }
        for (const [instance, held] of nodes) this.outlineMoving.push(new MovingPart(instance, mergeOutlineGeometry(held.parts), held.fromRest));
        this.movingFrom = parts.reduce((n, p) => n + p.positions.length, 0);
        if (!this.outlineMoving.length) return parts.length ? mergeOutlineGeometry(parts) : null;
        this.movingPositions = new Float32Array(this.outlineMoving.reduce((n, p) => n + p.vertexCount * 3, 0));
        for (const part of this.outlineMoving) part.moved(this.matrixOf);
        this.writeMoving();
        let at = 0;
        for (const part of this.outlineMoving) {
            const end = at + part.vertexCount * 3;
            parts.push({positions: this.movingPositions.subarray(at, end), indices: part.indices});
            at = end;
        }
        return mergeOutlineGeometry(parts);
    }

    /** The reader of `model`'s file, made on first use; null when the file cannot be read. */
    private objectReader(model: LoadedModel): GlbObjectReader | null {
        if (model.reader === undefined) {
            try {
                model.reader = glbObjectReader(model.file!);
            } catch (err) {
                console.warn("[adacpp-native] reading the model's objects:", err);
                model.reader = null;
            }
        }
        return model.reader;
    }

    /** Frame the whole model, along the current view (the shared fit, viewport/api/cameraFrame). */
    fit(seconds = 0): void {
        const bounds = this.framingBounds;
        if (!bounds) return;
        this.applyPose(this.orthoFit(bounds) ?? framePose(bounds, this.viewDirection(), this.fovDeg(), this.aspect()), seconds);
    }

    /** Frame a box in the world (min xyz, max xyz) with room around it; false for an empty one. */
    fitBox(box: Bounds, seconds = MOVE_SECONDS): boolean {
        return this.applyPose(
            this.orthoFit(box, ORTHO_FIT_BOX_MARGIN, FIT_BOX_MIN_RADIUS) ??
                framePose(box, this.viewDirection(), this.fovDeg(), this.aspect(), FIT_BOX_SCALE, FIT_BOX_MIN_RADIUS),
            seconds,
        );
    }

    /** The view every viewport starts from, its clip range with it. */
    home(seconds = MOVE_SECONDS): void {
        this.stopDragGlide();
        const {eye, target, fovDeg, near, far} = DEFAULT_VIEW;
        const pose = this.renderer.cameraPose();
        this.renderer.cameraSetPose(eye[0], eye[1], eye[2], target[0], target[1], target[2], WORLD_UP[0], WORLD_UP[1], WORLD_UP[2], fovDeg, pose.orthographic, 0, seconds);
        this.setClipRange({near, far});
        this.invalidate();
    }

    /** Frame the selected objects (the shared selection fit); false when none of them is drawn. */
    fitSelection(seconds = MOVE_SECONDS): boolean {
        const box: Bounds = [Infinity, Infinity, Infinity, -Infinity, -Infinity, -Infinity];
        for (const id of this.selected) {
            const own = this.boxOf(id);
            if (!own) continue;
            for (let k = 0; k < 3; k++) {
                box[k] = Math.min(box[k], own[k]);
                box[k + 3] = Math.max(box[k + 3], own[k + 3]);
            }
        }
        return this.applyPose(this.orthoFit(box) ?? selectionFramePose(box, this.viewDirection(), this.fovDeg()), seconds);
    }

    /** A replacing load: the clip range follows the model, and the camera frames it when the user
     *  has auto-fit on, as on the three.js viewport. `keepCamera`: the camera stays (the same thing
     *  loaded again), only the clip range follows. */
    private framed(keepCamera = false): void {
        const bounds = this.framingBounds;
        if (!bounds) return;
        if (!keepCamera && useOptionsStore.getState().autoFit) return this.fit(0);
        const range = clipRangeFor(boundingSphere(bounds).radius);
        if (range) this.setClipRange(range);
    }

    /** Move the camera to `pose` and fit the clip range to what it frames; false for no pose. */
    private applyPose(pose: {eye: Vec3; target: Vec3; radius: number} | null, seconds: number): boolean {
        if (!pose) return false;
        this.stopDragGlide();
        const current = this.renderer.cameraPose();
        const {eye, target} = pose;
        this.renderer.cameraSetPose(eye[0], eye[1], eye[2], target[0], target[1], target[2], WORLD_UP[0], WORLD_UP[1], WORLD_UP[2], current.fov, current.orthographic, 0, seconds);
        const range = clipRangeFor(pose.radius);
        if (range) this.setClipRange(range);
        this.invalidate();
        return true;
    }

    /** The near and far planes perspective is drawn with (clipRangeFor of what was framed last). */
    private perspectiveClip: {near: number; far: number} = {near: DEFAULT_VIEW.near, far: DEFAULT_VIEW.far};

    private setClipRange(range: {near: number; far: number}): void {
        this.perspectiveClip = range;
        this.applyClipRange();
    }

    /** The clip range for the projection drawn now. An orthographic view has no eye: what lies
     *  between the camera and its target, or behind the camera, is as much in view as what is in
     *  front of it (an orthographic fit may stand the camera inside a long model). So it takes the
     *  renderer's own range, which spans the scene's sphere on both sides of the camera; perspective
     *  keeps the range set for what was framed. */
    private applyClipRange(): void {
        if (this.renderer.cameraPose().orthographic) this.renderer.cameraSetClipRange?.(0, 0);
        else this.renderer.cameraSetClipRange?.(this.perspectiveClip.near, this.perspectiveClip.far);
    }

    /** The orthographic fit of `box` looking along `direction` (by default the current view), or null
     *  in perspective (viewport/api/cameraFrame `orthoFramePose`). Its screen axes are those of the
     *  pose it is applied with: `applyPose` stands the camera up by the world's up axis. */
    private orthoFit(
        box: Bounds, margin = ORTHO_FIT_MARGIN, minHalfHeight = 0, direction: Vec3 = this.viewDirection(),
    ): {eye: Vec3; target: Vec3; radius: number} | null {
        if (!this.renderer.cameraPose().orthographic) return null;
        return orthoFramePose(box, direction, WORLD_UP, this.fovDeg(), this.aspect(), margin, minHalfHeight);
    }

    /** Unit vector from the camera towards its target. */
    private viewDirection(): Vec3 {
        const {eye, target} = this.renderer.cameraPose();
        const d: Vec3 = [target[0] - eye[0], target[1] - eye[1], target[2] - eye[2]];
        const l = Math.hypot(d[0], d[1], d[2]) || 1;
        return [d[0] / l, d[1] / l, d[2] / l];
    }

    private fovDeg(): number {
        return this.renderer.cameraPose().fov;
    }

    private aspect(): number {
        this.syncSize();
        return this.canvas.width / Math.max(1, this.canvas.height);
    }

    /** Where a GLB in the heap is placed: in the scene frame every viewport shares
     *  (state/sceneFrameStore), joined when `reuse` (or pinned), else established from this file's
     *  box. Measured before loading, so the renderer applies the offset in double precision before
     *  positions become 32-bit. */
    private place(bytes: number, length: number, reuse: boolean): Vec3 {
        const frame = useSceneFrameStore.getState();
        const willReuse = (reuse || frame.pins.size > 0) && frame.offset !== null;
        // Skip the extra WASM GLB parse when the scene frame already has a fixed offset to reuse.
        const box = willReuse ? null : this.module.glbBounds?.(bytes, length, false);
        const known = box && box[0] <= box[3] ? (box as unknown as Box6) : null;
        return placeInSceneFrame(known, {zIsUp: true, locked: useOptionsStore.getState().lockTranslation, reuse});
    }

    /** The scene frame's offset (world = model + offset), zero when there is none. */
    private get offset(): Vec3 {
        const o = sceneOffset();
        return o ? [o[0], o[1], o[2]] : [0, 0, 0];
    }

    /** A tool draws a grid of its own: the ground grid is left out until it is done. */
    private gridHidden = false;

    setGroundGridHidden(hidden: boolean): void {
        if (hidden === this.gridHidden) return;
        this.gridHidden = hidden;
        this.addGrid();
        this.invalidate();
    }

    /** The ground grid's centre: under the models (utils/scene/groundGridPlacement). */
    private gridCentre: Vec3 = [0, 0, 0];

    setGroundGridCentre(centre: Vec3): void {
        if (centre.every((v, a) => v === this.gridCentre[a])) return;
        this.gridCentre = [centre[0], centre[1], centre[2]];
        this.addGrid();
        this.invalidate();
    }

    /** The ground grid every viewport draws (viewport/api/groundGrid), at its centre. Drawn before the
     *  faces, so the model hides it; renderer.clear() takes it with the helper lines, so it is drawn
     *  again after each. */
    private addGrid(): void {
        for (const handle of this.gridHandles) this.removeLines(handle);
        this.gridHandles = [];
        if (!useGroundGridStore.getState().visible || this.gridHidden) return;
        const flags = InstanceFlag.Unlit | InstanceFlag.NoPick | InstanceFlag.Underlay;
        const {lines, centre} = groundGridLines(true, GROUND_GRID, this.gridCentre);
        this.gridHandles = [
            this.addLineHelper(lines, linearColor(GROUND_GRID.lineColor), 1, flags),
            this.addLineHelper(centre, linearColor(GROUND_GRID.centreColor), 1, flags),
        ];
    }

    select(id: string | null, additive = false): void {
        if (!additive) this.selected.clear();
        if (id) {
            if (additive && this.selected.has(id)) this.selected.delete(id);
            else this.selected.add(id);
        }
        this.pushStates();
    }

    hideSelected(): void {
        for (const id of this.selected) this.hidden.add(id);
        this.selected.clear();
        this.pushStates();
    }

    setHidden(id: string, hidden: boolean): void {
        if (hidden) this.hidden.add(id);
        else this.hidden.delete(id);
        this.pushStates();
    }

    showAll(): void {
        this.hidden.clear();
        this.pushStates();
    }

    /** Swap what is drawn for what is hidden (GeniE's "Show complement", Alt+Q /
     *  `core:show-complement`): the new hidden set is every OLD-hidden object's complement among
     *  `objectList` -- a double call is the identity, as `isolate` already defines "hide everything
     *  but `keep`" over the same list. Clears the selection, as `hideSelected` does. */
    showComplement(): void {
        const keep = new Set(this.hidden);
        this.hidden.clear();
        for (const o of this.objects) if (!keep.has(o.id)) this.hidden.add(o.id);
        this.selected.clear();
        this.pushStates();
    }

    /** Whether anything is hidden now -- the "Nothing is hidden" disabled reason for
     *  `core:show-complement`. */
    get anyHidden(): boolean {
        return this.hidden.size > 0;
    }

    /** Whether `id` is an object that draws something itself. */
    draws(id: string): boolean {
        const at = this.where.get(id);
        return !!at && at.model.table.segmentOffsets[at.index + 1] > at.model.table.segmentOffsets[at.index];
    }

    /** Hide or show `ids`. Hiding clears the selection, whose highlight would otherwise keep drawing. */
    setHiddenMany(ids: readonly string[], hidden: boolean): void {
        for (const id of ids) {
            if (!this.draws(id)) continue;
            if (hidden) this.hidden.add(id);
            else this.hidden.delete(id);
        }
        if (hidden) this.selected.clear();
        this.pushStates();
    }

    /** Show `ids` and hide every other object. */
    isolate(ids: readonly string[]): void {
        const keep = new Set(ids);
        this.hidden.clear();
        for (const o of this.objects) if (!keep.has(o.id)) this.hidden.add(o.id);
        this.pushStates();
    }

    /** Hide every object that is not selected. */
    hideOthers(): void {
        for (const o of this.objects) if (!this.selected.has(o.id)) this.hidden.add(o.id);
        this.pushStates();
    }

    /** Look at the whole model from `direction` (the unit vector from the model to the camera, z up):
     *  the shared named view (viewport/api/cameraFrame `namedViewPose`), or in the orthographic view
     *  the shared orthographic fit from that side. */
    viewFrom(direction: readonly [number, number, number], seconds = MOVE_SECONDS): void {
        const along: Vec3 = [-direction[0], -direction[1], -direction[2]];
        const framing = this.framingBounds;
        const ortho = framing ? this.orthoFit(framing, ORTHO_FIT_MARGIN, 0, along) : null;
        if (ortho) {
            this.applyPose(ortho, seconds);
            return;
        }
        const pose = namedViewPose(framing, direction, this.fovDeg(), this.aspect(), this.renderer.cameraPose());
        // With nothing loaded there is nothing to fit the clip range to: it stays.
        this.applyPose({...pose, radius: pose.radius ?? NaN}, seconds);
    }

    /** Orbit by the given angles (radians), as a key press does. */
    orbitBy(azimuth: number, elevation: number): void {
        this.syncSize();
        // The camera takes a drag in pixels, half a turn per viewport height.
        const h = this.canvas.height;
        this.renderer.cameraOrbit((azimuth / Math.PI) * h, (elevation / Math.PI) * h);
        this.invalidate();
    }

    /** Pan by fractions of the viewport's height, as a key press does. */
    panBy(right: number, up: number): void {
        this.syncSize();
        const h = this.canvas.height;
        this.renderer.cameraPan(-right * h, up * h);
        this.invalidate();
    }

    /** Every segment's state from the two sets, and the selection's listeners told: hidden wins
     *  over selected. */
    private pushStates(): void {
        this.markStatesDirty();
        this.selectionVersion = {};
        for (const listener of this.onSelection) listener();
        // What draws visibility (the Scene tree's rows) re-reads on this; a selection alone is not one.
        if (this.hidden.changed) {
            this.hidden.changed = false;
            useVisibilityStore.getState().bump();
        }
        this.onChange?.();
    }

    /** Defer segment-state upload until the next frame (or pick/capture), coalescing bursts of
     *  colour/visibility/fade calls in the same tick into a single pass over the segments. */
    private markStatesDirty(): void {
        this.statesDirty = true;
        this.invalidate();
    }

    /** Flush any deferred segment-state updates to the renderer right now. */
    flushStates(): void {
        if (!this.statesDirty || this.disposed) return;
        this.statesDirty = false;
        this.writeStates();
    }

    /** Objects a tool marks for a while (ViewportApi.setObjectMarks), by key: a segment's colour as
     *  the renderer takes it. Drawn over the selection's colour; neither the selection nor a colour
     *  the user gave, and no undo step. */
    private marks = new Map<string, number>();

    /** Mark the objects of `marks` (key -> linear RGB, 0..1) in place of what was marked before. */
    setObjectMarks(marks: ReadonlyMap<string, readonly [number, number, number]>): void {
        if (!marks.size && !this.marks.size) return;
        this.marks = new Map(Array.from(marks, ([key, rgb]) => [key, packSegmentColor(rgb[0], rgb[1], rgb[2])]));
        this.markStatesDirty();
    }

    /** Objects a tool fades for a while (ViewportApi.setObjectFade): by source, the ids that stay
     *  as they are, and how opaque the rest of those models is drawn. Neither hidden nor selected,
     *  and no undo step. */
    private fade: {keep: ReadonlyMap<string, ReadonlySet<string>>; opacity: number} | null = null;
    /** Per instance with faded objects: the translucent instance of the same geometry that draws
     *  them. The instance itself does not draw them (as if hidden); the ghost draws only them, and
     *  is never picked, so a click goes to what is solid. */
    private readonly ghosts = new Map<number, number>();

    /** Fade every object of the models `fade` names but the ones it keeps, in place of what was
     *  faded before; null fades nothing. Opacity 0 does not draw them at all. */
    setObjectFade(fade: {keep: ReadonlyMap<string, ReadonlySet<string>>; opacity: number} | null): void {
        const next = fade && fade.keep.size ? {keep: new Map(fade.keep), opacity: Math.max(0, Math.min(1, fade.opacity || 0))} : null;
        if (!next && !this.fade) return;
        this.fade = next;
        this.markStatesDirty();
    }

    /** The renderer dropped every instance (`clear()`): the ghosts went with it, and the fade with
     *  the models it named. */
    private forgetFade(): void {
        this.ghosts.clear();
        this.fade = null;
    }

    /** Take `instance`'s ghost out of the renderer, when it has one. */
    private dropGhost(instance: number): void {
        const ghost = this.ghosts.get(instance);
        if (ghost === undefined) return;
        this.ghosts.delete(instance);
        this.renderer.removeInstance(ghost);
    }

    /** Draw the faded objects of `instance` (of `model`) with its ghost, made on first use: where the
     *  instance is, in the fade's grey at the fade's opacity, both sides, cut by the section planes. */
    private writeGhost(model: LoadedModel, instance: number, states: Uint32Array, opacity: number): void {
        let ghost = this.ghosts.get(instance);
        if (ghost === undefined) {
            const geometry = model.geometries[model.instances.indexOf(instance)];
            if (geometry === undefined) return;
            ghost = this.renderer.addInstance(geometry);
            this.ghosts.set(instance, ghost);
        }
        const p = (this.matrixRoom ||= this.module._malloc(64));
        const matrix = this.renderer.instanceMatrix?.(instance);
        // The view is taken now: the heap may have grown.
        this.module.HEAPF32.set(matrix && matrix.length >= 16 ? matrix.subarray(0, 16) : IDENTITY, p >>> 2);
        const flags = InstanceFlag.Transparent | InstanceFlag.DoubleSided | InstanceFlag.NoPick | InstanceFlag.Clipped;
        this.renderer.setInstance(ghost, p, FADE_RGB[0], FADE_RGB[1], FADE_RGB[2], opacity, flags, 0, 0, 1, false, 1, 0, 0);
        const s = this.stageScratch(states.byteLength);
        this.module.HEAPU32.set(states, s >>> 2);
        this.renderer.setSegmentStates(ghost, s, states.length / 2);
    }

    // --- Topology Output's Transparent view ------------------------------------------------------
    //
    // The SAME ghost-instance mechanism as `fade`/`writeGhost` above (a translucent sibling
    // instance of the same geometry draws the segments the main instance hides), kept in its OWN
    // state slot and its OWN ghost map so it never collides with a joint-focus fade -- the two can
    // be on at once (`writeStates` gives `fade` priority), each naming a different "keep" set on
    // the same model.
    //
    // Colour is the one real difference from `fade`'s ghost: `writeGhost` tints its ghost the flat
    // `FADE_COLOR` grey (de-emphasising is the point there). Transparent view wants the OPPOSITE --
    // each object's own colour, just see-through -- so `writeTransparentGhost` tints its ghost
    // WHITE: a segment with no colour of its own (0, the untouched default) then draws the file's
    // own material colour unmultiplied, the same colour the main instance would show it in.

    /** Topology Output's Transparent view (`ViewportApi.setTransparentView`): by source, the ids kept fully opaque (a beam, a
     *  stiffener, a girder); everything else named is drawn by the white-tinted ghost instead. */
    private transparentView: {keep: ReadonlyMap<string, ReadonlySet<string>>; opacity: number} | null = null;
    /** Per instance with a translucent object, the ghost that draws them -- see `ghosts` above,
     *  kept apart from it on purpose. */
    private readonly transparentGhosts = new Map<number, number>();

    /** Put Topology Output's Transparent view over the models `view` names (every object but
     *  `keep`), in place of what was on before; null turns it off. Opacity 0 does not draw the
     *  translucent objects at all. */
    setTransparentView(view: {keep: ReadonlyMap<string, ReadonlySet<string>>; opacity: number} | null): void {
        const next = view && view.keep.size ? {keep: new Map(view.keep), opacity: Math.max(0, Math.min(1, view.opacity || 0))} : null;
        if (!next && !this.transparentView) return;
        this.transparentView = next;
        this.markStatesDirty();
    }

    /** The renderer dropped every instance (`clear()`): the transparent ghosts went with it, and
     *  the view with the models it named. */
    private forgetTransparentView(): void {
        this.transparentGhosts.clear();
        this.transparentView = null;
    }

    /** Take `instance`'s transparent ghost out of the renderer, when it has one. */
    private dropTransparentGhost(instance: number): void {
        const ghost = this.transparentGhosts.get(instance);
        if (ghost === undefined) return;
        this.transparentGhosts.delete(instance);
        this.renderer.removeInstance(ghost);
    }

    /** Draw the translucent objects of `instance` (of `model`) with its OWN ghost -- same shape as
     *  `writeGhost`, white-tinted instead of `FADE_COLOR` (see the section comment above). */
    private writeTransparentGhost(model: LoadedModel, instance: number, states: Uint32Array, opacity: number): void {
        let ghost = this.transparentGhosts.get(instance);
        if (ghost === undefined) {
            const geometry = model.geometries[model.instances.indexOf(instance)];
            if (geometry === undefined) return;
            ghost = this.renderer.addInstance(geometry);
            this.transparentGhosts.set(instance, ghost);
        }
        const p = (this.matrixRoom ||= this.module._malloc(64));
        const matrix = this.renderer.instanceMatrix?.(instance);
        this.module.HEAPF32.set(matrix && matrix.length >= 16 ? matrix.subarray(0, 16) : IDENTITY, p >>> 2);
        const flags = InstanceFlag.Transparent | InstanceFlag.DoubleSided | InstanceFlag.NoPick | InstanceFlag.Clipped;
        this.renderer.setInstance(ghost, p, 1, 1, 1, opacity, flags, 0, 0, 1, false, 1, 0, 0);
        const s = this.stageScratch(states.byteLength);
        this.module.HEAPU32.set(states, s >>> 2);
        this.renderer.setSegmentStates(ghost, s, states.length / 2);
    }

    /** Reusable growing scratch buffers for `writeStates` (avoids ~1 MB/flush GC on large meshes). */
    private stateScratch = new Uint32Array(0);
    private ghostScratch = new Uint32Array(0);
    private transparentGhostScratch = new Uint32Array(0);

    private ensureU32Scratch(buf: Uint32Array, len: number): Uint32Array {
        if (buf.length < len) return new Uint32Array(len);
        const view = buf.subarray(0, len);
        view.fill(0);
        return view;
    }

    /** Every segment's state as the renderer takes it: hidden, else faded (drawn by the instance's
     *  ghost instead), else Transparent view (drawn by ITS OWN ghost, in its own colour --
     *  see `writeTransparentGhost`), else the colour a tool marked it with, else the selection's
     *  colour, else the colour the user gave the object, else the default colour where its file
     *  gave it none. */
    private writeStates(): void {
        // The file's grey is drawn as it is while the default colour is that grey.
        const fallback = this.defaultSegmentColor;
        const greyToo = fallback !== NativeScene.FILE_GREY;
        const anyHidden = this.hidden.size > 0, anySelected = this.selected.size > 0, anyMarked = this.marks.size > 0;
        const selectedColor = this.selectedSegmentColor, selectedEdge = this.selectedEdgeSegmentColor;
        const fade = this.fade;
        const transparent = this.transparentView;
        for (const [instance, {model, objects: segments, outline}] of this.segments) {
            const ids = model.keys;
            const colors = model.colored ? model.colors! : null;
            const uncoloured = model.uncoloured ?? null;
            const needed = segments.length * 2;
            if (this.stateScratch.length < needed) this.stateScratch = new Uint32Array(needed);
            const states = this.ensureU32Scratch(this.stateScratch, needed);
            // A result's elements are the result's: they are not faded, and not put in Transparent view.
            const keep = fade && !model.resultSegments ? fade.keep.get(model.sourceName) ?? null : null;
            const tKeep = transparent && !model.resultSegments ? transparent.keep.get(model.sourceName) ?? null : null;
            // What the ghost draws: the faded (or Transparent-view) objects, every other segment
            // hidden. Edges get neither.
            let ghost: Uint32Array | null = null;
            if (keep && !outline && fade!.opacity > 0) {
                if (this.ghostScratch.length < needed) this.ghostScratch = new Uint32Array(needed);
                ghost = this.ensureU32Scratch(this.ghostScratch, needed);
            }
            let tGhost: Uint32Array | null = null;
            if (tKeep && !outline && transparent!.opacity > 0) {
                if (this.transparentGhostScratch.length < needed) this.transparentGhostScratch = new Uint32Array(needed);
                tGhost = this.ensureU32Scratch(this.transparentGhostScratch, needed);
            }
            let ghosted = 0;
            let tGhosted = 0;
            for (let i = 0; i < segments.length; i++) {
                const object = segments[i];
                if (ghost) ghost[i * 2 + 1] = SegmentFlag.Hidden;
                if (tGhost) tGhost[i * 2 + 1] = SegmentFlag.Hidden;
                if (object < 0) continue;
                const id = ids[object];
                const keptByFade = !!keep && keep.has(model.table.ids[object]);
                if (anyHidden && this.hidden.has(id)) states[i * 2 + 1] = SegmentFlag.Hidden;
                else if (keep && !keptByFade) {
                    states[i * 2 + 1] = SegmentFlag.Hidden;
                    if (ghost) {
                        ghost[i * 2 + 1] = 0;
                        ghosted++;
                    }
                }
                // Everything the Transparent view does not name to keep (a beam, say) is
                // hidden here and drawn instead by the white-tinted transparent ghost, in its own
                // colour (segment colour 0 = the file's own) at reduced opacity -- checked AFTER
                // `fade` (an active joint-focus fade wins if, unusually, both are on at once: an
                // object fade KEEPS -- `keptByFade` -- is exempt here too, not just from fade's
                // own hiding, or it would be hidden a second time for a different reason the
                // moment it is not also a kept Transparent-view object) and BEFORE marks/
                // selection/colour (a translucent range shows its own look, not a mark or
                // selection tint -- the same priority the three.js slot uses).
                else if (tKeep && !keptByFade && !tKeep.has(model.table.ids[object])) {
                    states[i * 2 + 1] = SegmentFlag.Hidden;
                    if (tGhost) {
                        if (anyMarked && this.marks.has(id)) {
                            tGhost[i * 2] = this.marks.get(id)!;
                            tGhost[i * 2 + 1] = SegmentFlag.Matte;
                        } else if (anySelected && this.selected.has(id)) {
                            tGhost[i * 2] = selectedColor;
                            tGhost[i * 2 + 1] = SegmentFlag.Matte;
                        } else if (colors && colors[object]) {
                            tGhost[i * 2] = colors[object];
                            tGhost[i * 2 + 1] = 0;
                        } else {
                            tGhost[i * 2 + 1] = 0;
                        }
                        tGhosted++;
                    }
                } else if (outline) {
                    // Edges are unlit lines: the colour is drawn as it is. Left at 0 they have their own.
                    if (anySelected && this.selected.has(id)) states[i * 2] = selectedEdge;
                }
                else if (anyMarked && this.marks.has(id)) {
                    states[i * 2] = this.marks.get(id)!;
                    states[i * 2 + 1] = SegmentFlag.Matte;
                } else if (anySelected && this.selected.has(id)) {
                    states[i * 2] = selectedColor;
                    states[i * 2 + 1] = SegmentFlag.Matte;
                } else if (colors && colors[object]) states[i * 2] = colors[object];
                else if (uncoloured && uncoloured[object] && (greyToo || uncoloured[object] === UNCOLOURED_BLACK)) states[i * 2] = fallback;
            }
            const p = this.stageScratch(states.byteLength);
            this.module.HEAPU32.set(states, p >>> 2);
            this.renderer.setSegmentStates(instance, p, segments.length);
            if (ghost && ghosted) this.writeGhost(model, instance, ghost, fade!.opacity);
            else this.dropGhost(instance);
            if (tGhost && tGhosted) this.writeTransparentGhost(model, instance, tGhost, transparent!.opacity);
            else this.dropTransparentGhost(instance);
        }
    }

    // Colours the user gave objects (ViewportApi.setObjectColors): a colour per object, drawn as
    // the colour of its segments, so recolouring makes no geometry, material or draw call.

    /** How many objects have a colour the user gave them. */
    get objectColorCount(): number {
        let n = 0;
        for (const model of this.models.values()) n += model.colored ?? 0;
        return n;
    }

    /** Give `refs` (every object when null) the colour `rgb` (linear, 0..1), or their own colour
     *  back when it is null. The elements of an FEA result are left out: their colours are the
     *  result's. `refs` is read once and no ref is kept. Returns how many objects changed. */
    setObjectColors(refs: Iterable<{model: string; id: string}> | null, rgb: readonly [number, number, number] | null): number {
        const value = rgb ? packSegmentColor(rgb[0], rgb[1], rgb[2]) : 0;
        let changed = 0;
        const paint = (model: LoadedModel, index: number) => {
            const colors = model.colors;
            if (!colors) {
                if (!value) return;
                model.colors = new Uint32Array(model.table.count);
                model.colored = 0;
            }
            const was = model.colors![index];
            if (was === value) return;
            model.colors![index] = value;
            if (!was) model.colored!++;
            else if (!value) model.colored!--;
            changed++;
        };
        if (refs === null) {
            for (const model of this.models.values()) {
                if (model.resultSegments || (!value && !model.colored)) continue;
                const offsets = model.table.segmentOffsets;
                // Only what draws something itself: a level of the hierarchy has no colour.
                for (let i = 0; i < model.table.count; i++) if (offsets[i + 1] > offsets[i]) paint(model, i);
            }
        } else {
            // Consecutive refs are nearly always of the same model: it is looked up once per run.
            let key: string | null = null;
            let model: LoadedModel | undefined;
            let index: Map<string, number> | undefined;
            for (const ref of refs) {
                if (ref.model !== key) {
                    key = ref.model;
                    model = this.models.get(key);
                    if (model?.resultSegments) model = undefined;
                    index = model ? (model.idIndex ??= new Map(model.table.ids.map((id, i) => [id, i]))) : undefined;
                }
                const at = index?.get(ref.id);
                if (at !== undefined && model!.table.segmentOffsets[at + 1] > model!.table.segmentOffsets[at]) paint(model!, at);
            }
        }
        if (changed) {
            this.colorsVersion++;
            this.markStatesDirty();
        }
        return changed;
    }

    /** What is shown that loading the models again would lose (ViewMeasurer.lostBySwitch). */
    lostByReload(): string | null {
        if ([...this.models.values()].some((m) => m.shift)) return "a model was moved, and would be back in its old place there";
        if (this.transparentView) return "the model is shown transparent, and wouldn't be there";
        return this.marks.size || this.fade ? "objects are highlighted or faded, and wouldn't be there" : null;
    }

    /** Each object the user gave a colour, by the source of its model: what another viewport can draw. */
    coloredObjects(): {source: string; id: string; color: string}[] {
        const out: {source: string; id: string; color: string}[] = [];
        for (const {colors, colored, sourceName, table} of this.models.values()) {
            if (!colored) continue;
            colors!.forEach((packed, i) => {
                if (!packed) return;
                const channel = (shift: number) => srgbChannel(((packed >>> shift) & 0xff) / 255);
                out.push({source: sourceName, id: table.ids[i], color: srgbHexText([channel(0), channel(8), channel(16)])});
            });
        }
        return out;
    }

    /** Give objects the colours `coloredObjects` told of, here or in another viewport. */
    colorObjects(objects: readonly {source: string; id: string; color: string}[]): void {
        const keys = new Map([...this.models.values()].map((m) => [m.sourceName, m.key]));
        const byColor = new Map<string, {model: string; id: string}[]>();
        for (const {source, id, color} of objects) {
            const model = keys.get(source);
            if (model === undefined) continue;
            if (!byColor.has(color)) byColor.set(color, []);
            byColor.get(color)!.push({model, id});
        }
        for (const [color, refs] of byColor) this.setObjectColors(refs, hexLinear(color));
    }

    /** The colours the user gave objects as they are now, for the undo history. The same object
     *  until a colour changes. */
    captureObjectColors(): ObjectColorState {
        if (this.colorState?.version === this.colorsVersion) return this.colorState.state;
        const models = new Map<string, {source: string; colors: Uint32Array}>();
        let count = 0;
        for (const model of this.models.values()) {
            if (!model.colored) continue;
            models.set(model.key, {source: model.sourceName, colors: model.colors!.slice()});
            count += model.colored;
        }
        const state = new NativeColorState(this, models, count);
        this.colorState = {version: this.colorsVersion, state};
        return state;
    }

    /** Go back to a state `captureObjectColors` gave. A model that has since been removed and
     *  loaded again is found by its source; one that is gone is left out. */
    restoreObjectColors(state: ObjectColorState): void {
        if (!(state instanceof NativeColorState) || state.scene !== this) return;
        const kept = new Map<LoadedModel, Uint32Array>();
        for (const [key, {source, colors}] of state.models) {
            let model = this.models.get(key);
            if (!model && source) model = [...this.models.values()].find((m) => m.sourceName === source);
            if (model && !model.resultSegments && model.table.count === colors.length) kept.set(model, colors);
        }
        for (const model of this.models.values()) {
            const colors = kept.get(model);
            if (!colors) {
                model.colors = undefined;
                model.colored = 0;
                continue;
            }
            model.colors = colors.slice();
            let n = 0;
            for (let i = 0; i < colors.length; i++) if (colors[i]) n++;
            model.colored = n;
        }
        this.colorsVersion++;
        // The state handed in is the state now: asked again, the history sees no change.
        this.colorState = {version: this.colorsVersion, state};
        this.markStatesDirty();
    }

    /** Sees a click (client position, and whether it adds to the selection) before an object is
     *  picked; a click it answers true to is its own, and nothing is picked or selected for it. */
    clickFirst: ((clientX: number, clientY: number, additive: boolean) => Promise<boolean>) | null = null;

    /** A right-click that stayed put (a right drag moves the camera): the viewport opens the Scene's menu
     *  for what is under it. */
    contextClick: ((clientX: number, clientY: number) => void) | null = null;

    /** The object (its key) drawn at a client position that the renderer's own pick does not see,
     *  given the world point that pick found there (null for empty space); null when there is none. */
    objectOver: ((clientX: number, clientY: number, surface: [number, number, number] | null) => string | null) | null = null;

    /** The object under a client position, in the frame last drawn. */
    async pick(clientX: number, clientY: number): Promise<string | null> {
        return (await this.pickHit(clientX, clientY))?.id ?? null;
    }

    /** What is under a client position in the frame last drawn: the object (null for a surface
     *  that is no object) and the point of it in the world. Null for empty space. */
    async pickHit(clientX: number, clientY: number): Promise<{id: string | null; world: [number, number, number]} | null> {
        this.flushStates();
        const rect = this.canvas.getBoundingClientRect();
        if (rect.width <= 0 || rect.height <= 0) return null;
        const x = Math.floor(((clientX - rect.left) / rect.width) * this.canvas.width);
        const y = Math.floor(((clientY - rect.top) / rect.height) * this.canvas.height);
        if (x < 0 || y < 0 || x >= this.canvas.width || y >= this.canvas.height) return null;
        const raw = await new Promise<RawPick | null>((resolve) => {
            try {
                const pick = "pickFast" in this.renderer && typeof this.renderer.pickFast === "function" ? this.renderer.pickFast : this.renderer.pick;
                pick.call(this.renderer, x, y, this.canvas.width, this.canvas.height, (r) => resolve(r.hit ? r : null));
            } catch (err) {
                console.warn("[adacpp-native] pick failed:", err);
                resolve(null);
            }
        });
        if (!raw) return null;
        const drawn = this.segments.get(raw.instance);
        const object = drawn ? (drawn.objects[raw.segment] ?? -1) : -1;
        return {id: drawn && object >= 0 ? (drawn.model.keys[object] ?? null) : null, world: raw.world};
    }

    invalidate(): void {
        this.dirty = true;
        if (this.disposed) return;
        if (flushingFrame) {
            sameFrameQueue.add(this);
            return;
        }
        if (!this.raf) this.raf = requestAnimationFrame((frameTime) => this.tick(frameTime));
    }

    /** CSS pixels to the drawing buffer's, which is what the camera and pick count in. Capped as the
     *  three.js viewport caps its own (Performance > Pixel ratio cap): a high-DPI screen would
     *  otherwise draw up to four times the pixels here that it draws there. */
    private pixelRatio(): number {
        return Math.min(globalThis.devicePixelRatio || 1, usePerfStore.getState().pixelRatioCap || 1, MAX_PIXEL_RATIO);
    }

    // Drag smoothing: what a drag asked of the camera and was not yet applied, in drawing-buffer pixels.
    // Each frame applies a share of it, so the camera follows the pointer smoothly whatever the rate the
    // pointer reports at, and keeps going for a moment after release: OrbitControls' damping.
    private dragSmoothing = false;
    private readonly pendingOrbit = [0, 0];
    private readonly pendingPan = [0, 0];
    private lastSmoothed = 0;
    /** A pointer is down on the view (a drag may be under way). */
    private dragHeld = false;

    /** Apply a drag's orbit or pan: smoothed over the next frames when the mapping asks for a glide. */
    private dragCamera(kind: "orbit" | "pan", dx: number, dy: number): void {
        if (!this.dragSmoothing) {
            if (kind === "orbit") this.renderer.cameraOrbit(dx, dy);
            else this.renderer.cameraPan(dx, dy);
            return;
        }
        const pending = kind === "orbit" ? this.pendingOrbit : this.pendingPan;
        pending[0] += dx;
        pending[1] += dy;
    }

    /** A move to a pose (fit, a named view, a set pose) ends the glide of the last drag. */
    private stopDragGlide(): void {
        this.pendingOrbit[0] = this.pendingOrbit[1] = this.pendingPan[0] = this.pendingPan[1] = 0;
        this.lastSmoothed = 0;
    }

    /** What the drag applied in its last frame, per 1/60 s, and when: the glide a release starts from. */
    private readonly dragVelocity = {orbit: [0, 0], pan: [0, 0], at: 0};

    /** The pointer let go: with a glide asked for, the camera coasts on as far as OrbitControls' damping
     *  would have carried it -- the sum of the decaying steps after the last one, (1 - d) / d of it. */
    private releaseDrag(): void {
        const v = this.dragVelocity;
        if (!this.dragSmoothing || performance.now() - v.at > DRAG_RELEASE_WINDOW_MS) return;
        const k = (1 - DRAG_DAMPING) / DRAG_DAMPING;
        this.pendingOrbit[0] += v.orbit[0] * k;
        this.pendingOrbit[1] += v.orbit[1] * k;
        this.pendingPan[0] += v.pan[0] * k;
        this.pendingPan[1] += v.pan[1] * k;
        v.at = 0;
        this.invalidate();
    }

    /** This frame's share of the drag not yet applied; true while some of it is left. While the pointer is
     *  held the camera follows it exactly -- easing in would put the view behind the hand -- and only the
     *  glide after a release is eased out (`releaseDrag`). */
    private applyDragSmoothing(now: number): boolean {
        const o = this.pendingOrbit, p = this.pendingPan;
        if (!o[0] && !o[1] && !p[0] && !p[1]) {
            this.lastSmoothed = 0;
            return false;
        }
        const dt = this.lastSmoothed ? Math.min((now - this.lastSmoothed) / 1000, MAX_FRAME_SECONDS) : 1 / 60;
        this.lastSmoothed = now;
        if (this.dragHeld) {
            const per60 = 1 / Math.max(dt * 60, 1e-3);
            const v = this.dragVelocity;
            v.orbit[0] = o[0] * per60;
            v.orbit[1] = o[1] * per60;
            v.pan[0] = p[0] * per60;
            v.pan[1] = p[1] * per60;
            v.at = now;
            if (o[0] || o[1]) this.renderer.cameraOrbit(o[0], o[1]);
            if (p[0] || p[1]) this.renderer.cameraPan(p[0], p[1]);
            o[0] = o[1] = p[0] = p[1] = 0;
            return false;
        }
        // OrbitControls applies its factor per frame; per 1/60 s here, so a faster screen glides as long.
        const share = 1 - Math.pow(1 - DRAG_DAMPING, dt * 60);
        const step = (v: number[]): [number, number] => {
            const all = Math.hypot(v[0], v[1]) < DRAG_REST_PX;
            const sx = all ? v[0] : v[0] * share, sy = all ? v[1] : v[1] * share;
            v[0] -= sx;
            v[1] -= sy;
            return [sx, sy];
        };
        if (o[0] || o[1]) this.renderer.cameraOrbit(...step(o));
        if (p[0] || p[1]) this.renderer.cameraPan(...step(p));
        return !!(o[0] || o[1] || p[0] || p[1]);
    }

    /** The drawing buffer at the container's size; the renderer's camera takes its viewport from it. */
    private syncSize(): void {
        // An export holds the drawing buffer at its own size (`beginCapture`) until it ends.
        if (this.captureSize) {
            const [cw, ch] = this.captureSize;
            if (this.canvas.width !== cw || this.canvas.height !== ch) {
                this.canvas.width = cw;
                this.canvas.height = ch;
            }
            this.renderer.resize(cw, ch);
            return;
        }
        const ratio = this.pixelRatio();
        const w = Math.max(1, Math.floor(this.cssWidth * ratio));
        const h = Math.max(1, Math.floor(this.cssHeight * ratio));
        if (this.canvas.width !== w || this.canvas.height !== h) {
            this.canvas.width = w;
            this.canvas.height = h;
        }
        this.renderer.resize(w, h);
    }

    /** Until when the loop keeps asking for frames after it last drew (performance.now() ms). */
    private lingerUntil = 0;

    /**
     * Keep a frame requested even with nothing to draw: while a drag is held, and for LINGER_MS after
     * the last drawn frame. Something that moves the camera from an animation-frame callback of its own
     * -- the 3D mouse's pose driver writes a pose every frame -- calls invalidate() INSIDE a frame, and
     * a frame requested there is the next one; without a request already standing, each write was drawn
     * a frame late and the next write had to request again, so the viewport drew every other frame
     * (30 fps at 60 Hz). With one standing, the write lands before this frame's tick and is drawn in it.
     * An idle callback costs microseconds; once input stops, the loop is on demand again.
     */
    private keepAlive(): boolean {
        return this.dragHeld || performance.now() < this.lingerUntil;
    }

    /** Hidden panes (e.g. collapsed / display:none) skip rendering until ResizeObserver reports a
     *  non-zero size (unless an explicit capture is active). */
    private isHiddenView(): boolean {
        return !this.captureSize && (this.cssWidth <= 0 || this.cssHeight <= 0);
    }

    private tick(frameTime = 0, eager = false): void {
        this.raf = 0;
        // Two animation frames in a row are one display interval apart: the smallest gap seen is the display's.
        if (!eager) {
            const gap = frameTime - this.lastRafAt;
            this.lastRafAt = frameTime;
            if (gap > 0.5 && gap < this.displayInterval) this.displayInterval = gap;
        }
        if (flushingFrame) {
            const p = this._prepareFrame(frameTime);
            if (p) this._drawPreparedFrame(p.now, p.keepMoving);
            return;
        }
        flushingFrame = true;
        const prepared: {scene: NativeScene; now: number; keepMoving: boolean}[] = [];
        const preparedSet = new Set<NativeScene>();
        try {
            const first = this._prepareFrame(frameTime);
            if (first) {
                preparedSet.add(this);
                prepared.push({scene: this, now: first.now, keepMoving: first.keepMoving});
            }
            // Drain any linked sibling panes dirtied during `onBeforeDraw` so they render in the same frame.
            for (let pass = 0; pass < 2 && sameFrameQueue.size > 0; pass++) {
                const siblings = [...sameFrameQueue];
                sameFrameQueue.clear();
                for (const sibling of siblings) {
                    if (preparedSet.has(sibling) || sibling.disposed) continue;
                    if (sibling.raf) {
                        cancelAnimationFrame(sibling.raf);
                        sibling.raf = 0;
                    }
                    const p = sibling._prepareFrame(frameTime);
                    if (p) {
                        preparedSet.add(sibling);
                        prepared.push({scene: sibling, now: p.now, keepMoving: p.keepMoving});
                    }
                }
            }
        } finally {
            flushingFrame = false;
            // Any scenes still queued after the pass cap schedule normally for the next frame.
            if (sameFrameQueue.size > 0) {
                const leftover = [...sameFrameQueue];
                sameFrameQueue.clear();
                for (const s of leftover) if (!s.disposed && !s.raf) s.raf = requestAnimationFrame((t) => s.tick(t));
            }
        }
        for (const item of prepared) {
            item.scene._drawPreparedFrame(item.now, item.keepMoving);
        }
    }

    /** Phase 1 of a frame: update camera, run `beforeFrame` and `onBeforeDraw`. */
    _prepareFrame(frameTime = 0): {now: number; keepMoving: boolean} | null {
        this.frameCounters.callbacks++;
        this.frameCounters.lastFrameTime = frameTime;
        if (this.disposed) return null;
        if (this.isHiddenView()) {
            this.lastFrame = 0;
            return null;
        }
        if (!this.dirty) {
            if (this.keepAlive() && !this.raf) this.raf = requestAnimationFrame((t) => this.tick(t));
            return null;
        }
        // The GPU has not finished the frames already submitted: a new one would only queue behind
        // them, and the screen would show the camera as it was several frames ago. Wait instead; the
        // input meanwhile collects, and the frame drawn when the GPU is free shows where the hand is
        // then (`_drawPreparedFrame` asks for it).
        if (this.framesInFlight >= framesInFlightAllowed()) {
            this.frameCounters.gpuWaits++;
            return null;
        }
        // Covered by the loading screen: nothing is drawn, the frame asked for waits (`paused`).
        if (this._paused) return null;
        this.dirty = false;
        const now = performance.now();
        const dt = this.lastFrame ? Math.min((now - this.lastFrame) / 1000, MAX_FRAME_SECONDS) : 0;
        this.lastFrame = now;
        this.lastDrawStart = performance.now();
        try {
            this.syncSize();
            const dragging = this.applyDragSmoothing(now);
            // A move to a view runs for as long as the camera says it does.
            const moving = this.renderer.cameraUpdate(dt) || dragging;
            const playing = this.beforeFrame?.(dt) ?? false;
            // What these listeners change is in the frame drawn now: it asks for no frame of its own.
            const dirty = this.dirty;
            for (const listener of this.onBeforeDraw) listener();
            this.dirty = dirty;
            if (this.recorder) {
                this.prepared.rafTime = frameTime;
                this.prepared.prepareMs = performance.now() - now;
                this.prepared.moving = moving;
            }
            return {now, keepMoving: moving || playing};
        } catch (err) {
            this.fail(err instanceof Error ? err.message : String(err));
            return null;
        }
    }

    /** Phase 2 of a frame: flush deferred segment states, render, notify `onFrame`. */
    _drawPreparedFrame(now: number, keepMoving: boolean): void {
        if (this.disposed) return;
        try {
            const recorder = this.recorder;
            const t0 = recorder ? performance.now() : 0;
            this.flushStates();
            const t1 = recorder ? performance.now() : 0;
            const effectsMoving = this.advanceEffects(now);
            const targetsRemade = this.applySampleCount(now);
            const t2 = recorder ? performance.now() : 0;
            this.renderer.render();
            this.drawOutline();
            const t3 = recorder ? performance.now() : 0;
            this.trackInFlight();
            this.frameCounters.drawn++;
            this.drawnEpoch = this.sceneEpoch;
            this.lingerUntil = now + LINGER_MS;
            if (this.measureFrames) this.timeFrame(now);
            for (const listener of this.onFrame) listener();
            if (recorder) {
                const p = this.prepared;
                recorder.frame({
                    rafTime: p.rafTime, start: now, prepareMs: p.prepareMs, flushMs: t1 - t0, effectsMs: t2 - t1,
                    renderMs: t3 - t2, listenersMs: performance.now() - t3, moving: p.moving, dragHeld: this.dragHeld,
                    width: this.canvas.width, height: this.canvas.height, camera: this.cameraSample(),
                    samples: this.samples, ...(targetsRemade ? {targetsRemade} : {}),
                    inputAt: this.lastInputAt, submitAt: t3,
                });
            }
            if (keepMoving || effectsMoving) this.invalidate();
            else if (this.keepAlive() && !this.raf) this.raf = requestAnimationFrame((t) => this.tick(t));
            else this.lastFrame = 0;
        } catch (err) {
            this.fail(err instanceof Error ? err.message : String(err));
        }
    }

    private _paused = false;

    /** Whether the view draws nothing: under the loading screen of a large load (BulkLoadScreen.tsx), the main
     *  thread and the GPU go to the load. A frame asked for meanwhile is drawn when the pause ends. */
    get paused(): boolean {
        return this._paused;
    }

    set paused(on: boolean) {
        if (this._paused === on) return;
        this._paused = on;
        if (!on) this.invalidate();
    }

    /** Frames submitted whose GPU work has not finished (see the wait in `_prepareFrame`). */
    private framesInFlight = 0;

    /** The display's frame interval as the animation frames show it (ms), and when the last frame began: `eager`
     *  pacing never draws two frames within one interval, since the display would show only one of them. That
     *  matters for a view that keeps itself moving (an animation playing, a camera glide) over a light scene,
     *  where the GPU is done long before the next display frame. */
    private displayInterval = 1000 / 60;
    private lastRafAt = 0;
    private lastDrawStart = 0;

    /** performance.now() of the newest camera input (pointer move or replayed camera): what the frame recorder measures lag against. */
    private lastInputAt = 0;

    private trackInFlight(): void {
        const done = this.device.queue?.onSubmittedWorkDone();
        if (!done) return;
        this.framesInFlight++;
        const settle = (): void => {
            this.framesInFlight = Math.max(0, this.framesInFlight - 1);
            if (this.disposed) return;
            // A frame asked for while waiting is drawn now: at once (`eager`, when the last one began a display
            // interval ago or more), or at the next animation frame.
            const behind = performance.now() - this.lastDrawStart >= this.displayInterval - 1;
            if (this.dirty && behind && usePerfStore.getState().nativePacing === "eager" && this.framesInFlight < framesInFlightAllowed()) {
                if (this.raf) {
                    cancelAnimationFrame(this.raf);
                    this.raf = 0;
                }
                this.tick(performance.now(), true);
            } else if (this.dirty && !this.raf) this.raf = requestAnimationFrame((t) => this.tick(t));
        };
        void done.then(settle, settle);
    }

    private timeFrame(start: number): void {
        const submitted = performance.now();
        this.frameTiming.at = start;
        this.frameTiming.cpuMs = submitted - start;
        void this.device.queue?.onSubmittedWorkDone().then(() => {
            this.frameTiming.gpuMs = performance.now() - submitted;
        });
    }

    /** The renderer's counters for the last frame: clusters, triangles, draw calls, cull time. */
    renderStats(): AdacppStats {
        return this.renderer.stats();
    }

    private readonly cullCounts = new CullCounts();
    /** The `sceneEpoch` of the last frame drawn. */
    private drawnEpoch = -1;

    /** `renderStats` for the stats panel, on each of its refreshes: with GPU culling, the drawn and occluded
     *  counts are read back from the GPU, null until they are known. */
    panelStats(): PanelCounters {
        const epoch = this.drawnEpoch === this.sceneEpoch ? this.sceneEpoch : null;
        return this.cullCounts.refresh(this.renderer, this.renderStats(), this.frameCounters.drawn, epoch);
    }

    /** The stats panel was closed: a count still being read is not wanted. */
    panelClosed(): void {
        this.cullCounts.forget();
    }

    /** A frame recording in progress (the stats panel's Record): handed each drawn frame's phases. */
    recorder: FrameRecorder | null = null;
    /** The prepare phase of the frame being drawn, kept for the recorder. */
    private readonly prepared = {rafTime: 0, prepareMs: 0, moving: false};

    /** Performance > Edges and the stats panel's knobs: the renderer's feature-edge LOD and fade (where it has
     *  them), the edges shown or not, and its culling. Edges are hidden live by a fade width no face reaches:
     *  the GPU's culling then drops every chunk of them, so they cost what no edges would. */
    private applyEdgeLod(): void {
        const p = usePerfStore.getState();
        this.renderer.setEdgeLod?.(p.nativeEdgeLodPx);
        this.renderer.setEdgeMinFace?.(p.nativeEdgesShown ? p.nativeEdgeMinFacePx : EDGE_HIDDEN_FACE_PX);
        this.renderer.setCulling(p.adacppFrustumCull, p.adacppConeCull, p.adacppOcclusionCull);
        this.renderer.setGpuTiming?.(p.nativeGpuTiming);
    }

    private lastCamera: number[] = [];
    private lastCameraMove = 0;
    private samples = 4;
    private settleTimer: ReturnType<typeof setTimeout> | null = null;

    /** Samples a pixel of the frame drawn last. */
    get frameSamples(): number {
        return this.samples;
    }

    /** What the samples of the last frame followed: a frame that changes them says whether the setting did it. */
    private msaaDrawn: NativeMsaa | null = null;

    /** Performance > nativeMsaa: the frame's samples a pixel. A frame whose camera
     *  differs from the last frame's, or follows one within MSAA_SETTLE_MS, is "moving"; once the camera has
     *  rested that long, a view that is smoothed only at rest is drawn once more, antialiased.
     *  Returns why the renderer makes its targets again for this frame; null when it keeps them. */
    private applySampleCount(now: number): TargetsRemade | null {
        if (typeof this.renderer.setSampleCount !== "function") return null;
        const choice = usePerfStore.getState().nativeMsaa;
        const cam = this.cameraSample();
        const last = this.lastCamera;
        if (cam.length !== last.length || cam.some((v, i) => v !== last[i])) {
            this.lastCamera = cam;
            this.lastCameraMove = now;
        }
        const moving = now - this.lastCameraMove < MSAA_SETTLE_MS;
        const switched = this.msaaDrawn !== null && choice !== this.msaaDrawn;
        this.msaaDrawn = choice;
        const remade = this.setSamples(choice === "always" || (choice === "still" && !moving) ? 4 : 1);
        // Only a view that is to be smoothed at rest has a frame to come: any other rests as it is.
        if (choice === "still" && moving && !this.settleTimer) {
            this.settleTimer = setTimeout(() => {
                this.settleTimer = null;
                this.invalidate();
            }, MSAA_SETTLE_MS);
        } else if (choice !== "still" && this.settleTimer) {
            clearTimeout(this.settleTimer);
            this.settleTimer = null;
        }
        if (!remade) return null;
        return switched ? "setting" : moving ? "move" : "rest";
    }

    /** True when the renderer's samples changed. */
    private setSamples(samples: number): boolean {
        if (samples === this.samples) return false;
        this.renderer.setSampleCount?.(samples);
        this.samples = samples;
        return true;
    }

    /** A picture drawn outside the loop has the samples of a setting that no frame was drawn with yet (a paused
     *  view). Smoothed at rest only, it has those of the frame on screen. */
    private applyFixedSamples(): void {
        const choice = usePerfStore.getState().nativeMsaa;
        if (choice !== "still" && typeof this.renderer.setSampleCount === "function") this.setSamples(choice === "always" ? 4 : 1);
    }

    /** What a measurement of the frames works on (./nativeMeasurer.ts): the renderer and its canvas, the
     *  instances that draw edges, faces and the ground grid, and the samples a pixel last asked for. */
    drawingParts(): {renderer: WebRendererApi; module: AdacppModule; canvas: HTMLCanvasElement; edges: number[]; faces: number[]; grid: number[]; samples: number} {
        const edges: number[] = [], faces: number[] = [];
        for (const [instance, {outline}] of this.segments) (outline ? edges : faces).push(instance);
        return {renderer: this.renderer, module: this.module, canvas: this.canvas, edges, faces, grid: [...this.gridHandles], samples: this.samples};
    }

    /** For a measurement, after `renderer.render()`: the outline of the selection as a frame has it, or none on
     *  screen. Returns what it drew. */
    drawMeasuredOutline(shown: boolean): {draws: number; triangles: number} {
        if (shown && this.drawOutline()) return this.outline!.cost;
        if (!shown) this.outline?.hide();
        return {draws: 0, triangles: 0};
    }

    /** Triangles of the loaded models, hidden ones included. */
    get modelTriangles(): number {
        let n = 0;
        for (const {table} of this.models.values()) {
            // An object's count is of what it draws itself: a level of the hierarchy has none.
            for (let i = 0; i < table.count; i++) if (table.segmentOffsets[i + 1] > table.segmentOffsets[i]) n += table.triangles[i];
        }
        return n;
    }

    /** Resolves when the GPU finished what was submitted so far; null without a queue. */
    submittedWorkDone(): Promise<void> | null {
        return this.device.queue?.onSubmittedWorkDone() ?? null;
    }

    /** What a performance report says about where it ran. */
    environment(): Record<string, string | number | boolean | null> {
        const adapter = useWebGpuAdapter.getState();
        const nav = globalThis.navigator;
        return {
            adapter: adapter.label,
            userAgent: nav?.userAgent ?? null,
            hardwareConcurrency: nav?.hardwareConcurrency ?? null,
            devicePixelRatio: globalThis.devicePixelRatio ?? null,
            pixelRatio: this.pixelRatio(),
            pixelRatioCap: usePerfStore.getState().pixelRatioCap ?? null,
            canvas: `${this.canvas.width}x${this.canvas.height}`,
            models: this.models.size,
            featureEdgeAngleDeg: nativeFeatureEdgeAngle(),
            edgeLodPx: usePerfStore.getState().nativeEdgeLodPx,
            edgeMinFacePx: usePerfStore.getState().nativeEdgeMinFacePx,
            edgeLodSupported: typeof this.renderer.setEdgeLod === "function",
            edgeMinFaceSupported: typeof this.renderer.setEdgeMinFace === "function",
            dragSmoothing: this.dragSmoothing,
        };
    }

    private fail(reason: string): void {
        if (this.failure) return;
        this.failure = reason;
        this.onFailure?.(reason);
    }

    /** Drags, the wheel and touch gestures move the camera as the user's mapping says
     *  (state/cameraControlsStore); a click selects. */
    private bindInput(): void {
        const el = this.input;
        const pointers = new Map<number, {x: number; y: number}>();
        let lastPinch = 0;
        let tap: {id: number; x: number; y: number} | null = null;
        /** The click before this one, for a double-click: when it was and where. */
        let lastTap: {at: number; x: number; y: number} | null = null;
        /** What the drag in progress does: decided at the press, from its button and modifiers. */
        let action: CameraAction = "none";
        /** A drag something else took from the camera at its press (dragInterceptor). */
        let taken: ((e: PointerEvent) => void) | null = null;
        const mapping = () => useCameraControlsStore.getState().mapping;
        const camera = this.renderer;
        /** A drag of (dx, dy) CSS pixels. */
        const move = (kind: CameraAction, dx: number, dy: number) => {
            const speed = mapping().orbitSpeed;
            const px = this.pixelRatio();
            // The renderer turns half a revolution per viewport height of orbit (see orbitBy); OrbitControls
            // turns a full one. Matched here, for drags only, so both viewports orbit at the same speed.
            const orbit = speed * px * ORBIT_DRAG_SCALE;
            if (kind === "orbit") this.dragCamera("orbit", dx * orbit, dy * orbit);
            else if (kind === "pan") this.dragCamera("pan", dx * px, dy * px);
            else if (kind === "zoom") camera.cameraZoom(Math.exp(dy * 0.005 * mapping().zoomSpeed));
        };
        let rightDown: {x: number; y: number} | null = null;
        const on = <K extends keyof HTMLElementEventMap>(type: K, fn: (e: HTMLElementEventMap[K]) => void, opts?: AddEventListenerOptions) => {
            el.addEventListener(type, fn as EventListener, opts);
            this.cleanups.push(() => el.removeEventListener(type, fn as EventListener, opts));
        };
        on("pointerdown", (e) => {
            el.setPointerCapture(e.pointerId);
            taken = this.dragInterceptor?.(e) ?? null;
            if (taken) return;
            pointers.set(e.pointerId, {x: e.clientX, y: e.clientY});
            lastPinch = 0;
            tap = pointers.size === 1 && e.button === 0 ? {id: e.pointerId, x: e.clientX, y: e.clientY} : null;
            if (e.button === 2) rightDown = {x: e.clientX, y: e.clientY};
            const button = e.pointerType === "mouse" ? mouseButtonOf(e.button) : null;
            action = button ? dragAction(mapping(), button, e) : mapping().touch.one;
            this.dragHeld = true;
            if (!this.raf && !this.disposed) this.raf = requestAnimationFrame((t) => this.tick(t));
        });
        on("pointermove", (e) => {
            this.frameCounters.pointerMoves++;
            this.lastInputAt = performance.now();
            if (taken) return taken(e);
            const prev = pointers.get(e.pointerId);
            if (!prev) return;
            const dx = e.clientX - prev.x, dy = e.clientY - prev.y;
            if (tap && Math.hypot(e.clientX - tap.x, e.clientY - tap.y) > TAP_SLOP_PX) tap = null;
            pointers.set(e.pointerId, {x: e.clientX, y: e.clientY});
            if (pointers.size >= 2) {
                const two = mapping().touch.two;
                if (two === "none") return;
                const [a, b] = [...pointers.values()];
                const d = Math.hypot(a.x - b.x, a.y - b.y);
                if (lastPinch > 0 && d > 0) camera.cameraZoom(lastPinch / d);
                lastPinch = d;
                // Each finger reports its own move: half of each makes the pair's.
                move(two === "zoom-orbit" ? "orbit" : "pan", dx / 2, dy / 2);
            } else {
                move(action, dx, dy);
            }
            this.invalidate();
        });
        on("pointerup", (e) => {
            if (taken) return void (taken = null);
            const t = tap;
            tap = null;
            pointers.delete(e.pointerId);
            this.dragHeld = pointers.size > 0;
            if (!this.dragHeld) this.releaseDrag();
            lastPinch = 0;
            if (t && t.id === e.pointerId) {
                const additive = e.ctrlKey || e.metaKey || e.shiftKey;
                const {clientX, clientY} = e;
                // A second click soon after the first, in the same place: the point under it becomes
                // what the camera orbits about. The first click already selected.
                // When the tap happened, not when it is handled (a busy page handles it late).
                const now = e.timeStamp;
                // A click with a modifier adds to the selection: it is never half of a double-click.
                const second = !additive && !!lastTap && now - lastTap.at <= DOUBLE_TAP_MS && Math.hypot(clientX - lastTap.x, clientY - lastTap.y) <= DOUBLE_TAP_PX;
                // A third quick click does not pair with the second.
                lastTap = second || additive ? null : {at: now, x: clientX, y: clientY};
                void (async () => {
                    if (second) {
                        const under = await this.pickHit(clientX, clientY);
                        if (under) return this.setOrbitPivot(under.world);
                        // Nothing under it: an ordinary click.
                    }
                    if (this.clickFirst && (await this.clickFirst(clientX, clientY, additive))) return;
                    const hit = await this.pickHit(clientX, clientY);
                    // What is drawn in a way the renderer's pick does not see (a line), when it is in front.
                    const over = this.objectOver?.(clientX, clientY, hit?.world ?? null) ?? null;
                    // The hit's point belongs to the object the renderer picked: one found only as a
                    // drawn line (`over`) has no surface point to name.
                    this.pickSelect(over ?? hit?.id ?? null, additive, over ? null : (hit?.world ?? null));
                })();
            }
        });
        on("pointercancel", (e) => {
            taken = null;
            tap = null;
            pointers.delete(e.pointerId);
            this.dragHeld = pointers.size > 0;
            lastPinch = 0;
        });
        on("contextmenu", (e) => {
            e.preventDefault();
            // On Windows a right drag ends in a contextmenu event too: only a click that stayed put asks for a menu.
            const down = rightDown;
            rightDown = null;
            if (down && Math.hypot(e.clientX - down.x, e.clientY - down.y) > TAP_SLOP_PX) return;
            this.contextClick?.(e.clientX, e.clientY);
        });
        on("wheel", (e) => {
            e.preventDefault();
            const factor = wheelZoomFactor(mapping(), e.deltaY);
            if (factor === null) return;
            if (mapping().wheel.toCursor) {
                const rect = this.canvas.getBoundingClientRect();
                const px = this.pixelRatio();
                camera.cameraZoomAt(factor, (e.clientX - rect.left) * px, (e.clientY - rect.top) * px);
            } else {
                camera.cameraZoom(factor);
            }
            this.invalidate();
        }, {passive: false});
    }

    // Overlay images: what viewport/native/nativeBillboards.ts draws labels, markers and icons with.

    /** Goes up each time the renderer's scene is emptied (a load), which takes every sprite and
     *  texture made before with it. */
    sceneEpoch = 0;

    /** Whether the renderer module draws sprites at all (an older one does not). */
    get drawsSprites(): boolean {
        return typeof this.renderer.addSprite === "function" && typeof this.renderer.addTexture === "function";
    }

    /** The element the view fills, and the one its clicks arrive on. */
    get elements(): {view: HTMLElement; input: HTMLElement} {
        return {view: this.container, input: this.input};
    }

    get cameraPose(): CameraPoseInfo {
        return this.renderer.cameraPose();
    }

    /** A texture from RGBA pixels, top row first with straight alpha, as `getImageData().data`. */
    addTexture(rgba: Uint8Array | Uint8ClampedArray, width: number, height: number): number {
        const p = this.module._malloc(rgba.length);
        this.module.HEAPU8.set(rgba, p >>> 0);
        try {
            return this.renderer.addTexture(p, width, height);
        } finally {
            this.module._free(p);
        }
    }

    removeTexture(texture: number): void {
        if (this.disposed) return;
        this.renderer.removeTexture(texture);
    }

    addSprite(): number {
        return this.renderer.addSprite();
    }

    /** Place a sprite: its anchor in the world, its scale and centre as three.js' Sprite has them,
     *  SpriteFlag bits and the order it is drawn in. Untinted and unrotated. */
    setSprite(
        sprite: number, texture: number, position: readonly [number, number, number], scaleX: number, scaleY: number,
        centerX: number, centerY: number, flags: number, order: number,
    ): void {
        if (this.disposed) return;
        this.renderer.setSprite(sprite, texture, position[0], position[1], position[2], scaleX, scaleY, centerX, centerY, 0, 1, 1, 1, 1, flags, order);
        this.invalidate();
    }

    removeSprite(sprite: number): void {
        if (this.disposed) return;
        this.renderer.removeSprite(sprite);
        this.invalidate();
    }

    // Images lying in the world: what viewport/native/nativeImages.ts draws with. As sprites and
    // their textures, quads and theirs go when the renderer's scene is emptied (`sceneEpoch`).

    /** Whether the renderer module draws textured quads at all (an older one does not). */
    get drawsQuads(): boolean {
        return typeof this.renderer.addQuad === "function" && typeof this.renderer.addPlainTexture === "function";
    }

    /** Room on the module heap for pixels on their way to a texture, kept between calls. */
    private pixelRoom = {ptr: 0, bytes: 0};

    private stagePixels(rgba: Uint8Array | Uint8ClampedArray, bytes: number): number {
        if (this.pixelRoom.bytes < bytes) {
            if (this.pixelRoom.ptr) this.module._free(this.pixelRoom.ptr);
            this.pixelRoom = {ptr: this.module._malloc(bytes), bytes};
        }
        // The view is taken now: the heap may have grown.
        const heap = this.module.HEAPU8;
        if (rgba.length === bytes) heap.set(rgba, this.pixelRoom.ptr >>> 0);
        else for (let i = 0, at = this.pixelRoom.ptr >>> 0; i < bytes; i++) heap[at + i] = rgba[i];
        return this.pixelRoom.ptr;
    }

    /** A texture without a mip chain from RGBA pixels (top row first, sRGB, straight alpha): for
     *  pixels that are replaced often. */
    addPlainTexture(rgba: Uint8Array | Uint8ClampedArray, width: number, height: number): number {
        return this.renderer.addPlainTexture(this.stagePixels(rgba, width * height * 4), width, height);
    }

    /** New pixels for a texture: in place at the size it has, the same id at another. */
    updateTexture(texture: number, rgba: Uint8Array | Uint8ClampedArray, width: number, height: number): void {
        if (this.disposed) return;
        this.renderer.updateTexture(texture, this.stagePixels(rgba, width * height * 4), width, height);
        this.invalidate();
    }

    addQuad(): number {
        return this.renderer.addQuad();
    }

    /** Place a quad: `matrix` (column-major 4x4) takes the unit square to the world, `opacity` is
     *  times each pixel's own alpha, `flags` are InstanceFlag bits. Optional `color` (linear rgb)
     *  tints the texture (or fills the quad when `texture === NO_TEXTURE`). */
    setQuad(
        quad: number,
        texture: number,
        matrix: ArrayLike<number>,
        opacity: number,
        flags: number,
        color: readonly [number, number, number] = [1, 1, 1],
        renderOrder = 0,
    ): void {
        if (this.disposed) return;
        const p = (this.matrixRoom ||= this.module._malloc(64));
        this.module.HEAPF32.set(matrix, p >>> 2);
        this.renderer.setQuad(quad, texture, p, color[0], color[1], color[2], opacity, flags, renderOrder);
        this.invalidate();
    }

    removeQuad(quad: number): void {
        if (this.disposed) return;
        this.renderer.removeQuad(quad);
        this.invalidate();
    }

    /** The middle of the boxes of `ids`, averaged; null when none of them draws anything. */
    objectsCentre(ids: readonly string[]): [number, number, number] | null {
        const sum: [number, number, number] = [0, 0, 0];
        let n = 0;
        for (const id of ids) {
            const box = this.boxOf(id);
            if (!box) continue;
            for (let k = 0; k < 3; k++) sum[k] += (box[k] + box[k + 3]) / 2;
            n++;
        }
        return n ? [sum[0] / n, sum[1] / n, sum[2] / n] : null;
    }

    // Box selection: what viewport/native/nativeBoxSelection.ts asks, decided on each object's box.

    /** The camera's projection x view matrix (column-major), for the view as it is now. */
    viewProjection(): Float64Array {
        this.syncSize();
        const {view: v, proj: q} = this.renderer.cameraMatrices();
        const out = new Float64Array(16);
        for (let c = 0; c < 4; c++) {
            for (let r = 0; r < 4; r++) out[c * 4 + r] = q[r] * v[c * 4] + q[4 + r] * v[c * 4 + 1] + q[8 + r] * v[c * 4 + 2] + q[12 + r] * v[c * 4 + 3];
        }
        return out;
    }

    /** The keys of the objects drawn now whose box `takes` accepts: it is given every model's boxes
     *  (six numbers per object) and an object's index in them. Left out before it is asked: an object
     *  that draws nothing itself, a hidden one, and one `skip` names (its box and the offset in it). */
    drawnObjectsWhere(takes: (bounds: Float32Array, index: number) => boolean, skip?: (bounds: Float32Array, offset: number) => boolean): string[] {
        const out: string[] = [];
        for (const model of this.models.values()) {
            const {bounds, segmentOffsets, count} = model.table;
            for (let i = 0; i < count; i++) {
                const o = i * 6;
                if (segmentOffsets[i + 1] === segmentOffsets[i] || bounds[o] > bounds[o + 3]) continue;
                if (this.hidden.has(model.keys[i]) || skip?.(bounds, o)) continue;
                if (takes(bounds, i)) out.push(model.keys[i]);
            }
        }
        return out;
    }

    /** Draw see-through faces (xyz per point, three indices per triangle) in one linear colour, seen
     *  from both sides and behind whatever is in front of them: a helper, never picked. Returns the
     *  handle, which `removeLines` takes as it takes a line helper's. */
    addFaces(points: Float32Array, indices: Uint32Array, color: readonly [number, number, number], opacity: number): number {
        const M = this.module;
        const pPos = M._malloc(points.byteLength), pIdx = M._malloc(indices.byteLength), pMat = M._malloc(64);
        M.HEAPF32.set(points, pPos >>> 2);
        M.HEAPU32.set(indices, pIdx >>> 2);
        M.HEAPF32.set([1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1], pMat >>> 2);
        try {
            const geometry = this.renderer.addGeometry(Topology.Triangles, pPos, points.length / 3, 0, 0, 0, pIdx, indices.length, 0, 0, 0);
            const instance = this.renderer.addInstance(geometry);
            const flags = InstanceFlag.Unlit | InstanceFlag.NoPick | InstanceFlag.Transparent | InstanceFlag.DoubleSided;
            this.renderer.setInstance(instance, pMat, color[0], color[1], color[2], opacity, flags, 0, 0, 1, false, 1, 0, 0);
            this.helperLines.set(instance, geometry);
            this.invalidate();
            return instance;
        } finally {
            M._free(pPos);
            M._free(pIdx);
            M._free(pMat);
        }
    }

    /** The box (min xyz, max xyz) around the selected objects; null when none of them is drawn. */
    selectionBounds(): Bounds | null {
        const box: Bounds = [Infinity, Infinity, Infinity, -Infinity, -Infinity, -Infinity];
        for (const id of this.selected) {
            const own = this.boxOf(id);
            if (!own) continue;
            for (let k = 0; k < 3; k++) {
                box[k] = Math.min(box[k], own[k]);
                box[k + 3] = Math.max(box[k + 3], own[k + 3]);
            }
        }
        return box[0] > box[3] ? null : box;
    }

    /** Each selected object that draws something, with its box (world space, as `boxOf`), its own
     *  name (null for none) and the names above it from the model's root down, as its file has them. */
    selectedObjects(): {key: string; box: Bounds; name: string | null; path: string[]}[] {
        const out: {key: string; box: Bounds; name: string | null; path: string[]}[] = [];
        for (const key of this.selected) {
            const at = this.where.get(key);
            const box = at && this.draws(key) ? this.boxOf(key) : null;
            if (!at || !box) continue;
            const {names, ids, parents} = at.model.table;
            const path: string[] = [];
            for (let o = parents[at.index]; o >= 0; o = parents[o]) path.unshift(names[o] || ids[o]);
            out.push({key, box, name: names[at.index] || null, path});
        }
        return out;
    }

    dispose(): void {
        if (this.disposed) return;
        this.disposed = true;
        this.cullCounts.forget();
        if (this.settleTimer) clearTimeout(this.settleTimer);
        if (this.outlineTimer) clearTimeout(this.outlineTimer);
        sameFrameQueue.delete(this);
        if (this.raf) {
            cancelAnimationFrame(this.raf);
            this.raf = 0;
        }
        for (const c of this.cleanups) c();
        this.detachResultLayers();
        if (this.matrixRoom) this.module._free(this.matrixRoom);
        if (this.scratchRoom.ptr) this.module._free(this.scratchRoom.ptr);
        if (this.pixelRoom.ptr) this.module._free(this.pixelRoom.ptr);
        // The device is shared and goes on: so do the frames submitted to it.
        const drawn = this.submittedWorkDone();
        if (drawn) leaveWorkBehind(drawn);
        try {
            this.renderer.delete();
            if (this.ownsDevice) this.device.destroy();
        } catch (err) {
            console.warn("[adacpp-native] dispose:", err);
        }
        this.outline?.dispose();
        this.outline = null;
        this.canvas.remove();
    }
}
