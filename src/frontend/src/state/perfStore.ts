import {create} from "zustand";
import {persist} from "zustand/middleware";
import type {LoadingScreenMode} from "./bulkLoadStore";

// Perf toggles for A/B-testing the Phase A render-cost changes
// (material choice, backface culling, MSAA, DPR, on-demand render,
// content hides). Persisted to localStorage so a chosen config
// survives reloads while the user is benchmarking.
//
// Each flag's default reproduces the pre-toggle behaviour so flipping
// none of them leaves the viewer exactly as it was.

export type MaterialMode = "standard" | "lambert";

// Which viewport is on screen. "three" is the three.js (WebGL) viewport. "adacpp-native" is the
// WebGPU one: the adacpp renderer (wasm, /wasm/adacpp_render.js) in a viewport of its own that
// has no three.js (viewport/native). When WebGPU or the renderer cannot start, the three.js
// viewport is shown instead, with the reason (CanvasWrapper).
// `?renderer=webgpu` / `?renderer=three` in the URL overrides the stored choice
// (`renderBackendFromUrl`).
export type RenderBackend = "three" | "adacpp-native";

/** What the two are called wherever the user reads of them. */
export const RENDER_BACKEND_NAMES: Record<RenderBackend, string> = {
    three: "three.js (WebGL)",
    "adacpp-native": "adacpp WebGPU",
};

export type NativeMsaa = "off" | "still" | "always";

/** The choices of `nativeMsaa` as every place that offers them words them. */
export const NATIVE_MSAA_CHOICES: readonly {value: NativeMsaa; label: string; hint: string}[] = [
    {value: "off", label: "Off", hint: "Off: fastest, jagged edges."},
    {value: "still", label: "When still", hint: "When still: smooth at rest, faster while the camera moves."},
    {value: "always", label: "Always", hint: "Always: smooth while moving too, slower."},
];

/** The choice `value` names; the default for a value that names none. */
export function nativeMsaaChoice(value: unknown): (typeof NATIVE_MSAA_CHOICES)[number] {
    return NATIVE_MSAA_CHOICES.find((c) => c.value === value) ?? NATIVE_MSAA_CHOICES[1];
}

export interface PerfState {
    // Renderer backend -------------------------------------------------------
    /** The user's own choice, which is stored. What draws now is `viewBackend()` / `useViewBackend()`. */
    renderBackend: RenderBackend;
    // Cluster culling levers of the adacpp renderer, read by the WebGPU viewport (no effect on three.js).
    adacppFrustumCull: boolean;
    adacppConeCull: boolean;
    // GPU two-pass occlusion culling; the renderer applies it to large scenes (2M+ triangles) only.
    adacppOcclusionCull: boolean;
    // The three.js-free viewport draws each model's feature edges (boundaries and folds over 30 degrees)
    // as a line overlay. The renderer draws every edge segment every frame, hidden or not, so on a scene
    // of tens of millions of triangles the edges cost more than the faces. Read when a model is loaded.
    nativeFeatureEdges: boolean;
    // How the renderer draws those edges, for A/B-ing their cost and their flicker (both apply live):
    // edge chunks smaller on screen than `nativeEdgeLodPx` are plain lines instead of the depth-exact
    // strips that keep edges from showing through thin plates (0: strips everywhere; EDGE_LOD_PLAIN:
    // plain lines everywhere, the cost before the strips); edges whose faces are both narrower than
    // `nativeEdgeMinFacePx` are left out (0: none are).
    nativeEdgeLodPx: number;
    nativeEdgeMinFacePx: number;
    /** The loaded models' feature edges drawn (live; `nativeFeatureEdges` decides whether a model loads them). */
    nativeEdgesShown: boolean;
    /** When the native view is antialiased (4 samples a pixel; WebGPU has only 1 and 4). "still", the default:
     *  frames drawn while the camera moves take 1 sample -- about a fifth more of them where the GPU is the
     *  limit -- and the view is drawn again antialiased once it rests. */
    nativeMsaa: NativeMsaa;
    /** GPU pass timing in the native viewport's stats (timestamp queries, where the device has them): 0 off (the default),
     *  1 each pass, 2 also the last pass split into triangles and the rest (a diagnosis: it adds a pass). */
    nativeGpuTiming: number;
    /** A loading screen over the view during a bulk load, which stops drawing until it ends: for loads of
     *  LOADING_SCREEN_MIN_MODELS or more ("large"), every bulk load, or none. */
    loadingScreen: LoadingScreenMode;
    /** Frames the WebGPU viewport lets queue on the GPU (1-3): 1 the least lag, 2 the GPU kept busy -- more fps
     *  when a frame costs more than one vsync, for at most a frame more lag. */
    nativeFramesInFlight: number;
    /** How the next frame starts once the GPU has room: `eager` (the default) the moment the GPU's done-signal
     *  arrives, `raf` at the next animation frame. As many frames either way where the GPU is the limit; the
     *  slowest ones come sooner with `eager`, which never draws two frames within one display interval. */
    nativePacing: "raf" | "eager";

    // FEA material gating ----------------------------------------------------
    materialMode: MaterialMode;
    solidsBackfaceCull: boolean;
    solidsSmoothShading: boolean;

    // Renderer gating --------------------------------------------------------
    disableShadowMap: boolean;
    // ``antialias`` requires renderer recreation; the Performance panel
    // shows a "(reload required)" badge next to this toggle and the
    // ThreeCanvas reads the value at construction time only.
    antialias: boolean;
    // ``pixelRatioCap`` is applied via setPixelRatio on every render
    // setup and during the adaptive-DPR transitions.
    pixelRatioCap: number;
    adaptivePixelRatio: boolean;
    onDemandRender: boolean;

    // FEA content gating -----------------------------------------------------
    hideBeamSolids: boolean;
    hideElementEdges: boolean;
    // Zoomed out, the shell element grid fades so the result colours under it stay readable:
    // full strength while its edges are at least `edgeFadeFullPx` CSS px apart on screen, gone at
    // 3/8 of that. Off: always full strength.
    edgeFade: boolean;
    edgeFadeFullPx: number;

    // Picking ---------------------------------------------------------------
    // Flat-varying picker: builds an INDEXED picker geometry where
    // each triangle has its three corners' picked color taken from a
    // single newly-duplicated "provoking" vertex (using GLSL3 flat
    // varying). Original mesh vertices are reused for the other two
    // corners — cuts picker memory roughly 30-50% vs the default
    // non-indexed-per-triangle layout. Takes effect on next mesh
    // load; existing picker meshes keep whichever mode they were
    // built with.
    useFlatPicker: boolean;

    // Resolve the clicked FACE directly from the GPU picker (per-face pick ids
    // baked from the GLB's face_ranges) instead of a CPU raycast against the
    // picked mesh. O(1) pixel read vs an O(triangles) raycast, so face picking
    // stays instant on merged-by-colour meshes with millions of triangles (the
    // raycast path lags there and is capped by MAX_REFINE_TRIS). Default ON;
    // flip OFF to fall back to the raycast path.
    gpuFacePicking: boolean;

    // Loading ---------------------------------------------------------------
    // Time-slice the per-mesh model-prepare loop: process a few-ms budget of
    // meshes per animation frame, yielding to the browser between batches so
    // the main thread never blocks in one long stall. The model streams into
    // the scene progressively and the viewer stays interactive during load
    // (no freeze). Total work is unchanged; only its scheduling.
    timeSlicedLoad: boolean;

    // Setters ----------------------------------------------------------------
    setRenderBackend: (v: RenderBackend) => void;
    setAdacppFrustumCull: (v: boolean) => void;
    setAdacppConeCull: (v: boolean) => void;
    setAdacppOcclusionCull: (v: boolean) => void;
    setNativeFeatureEdges: (v: boolean) => void;
    setNativeEdgeLodPx: (v: number) => void;
    setNativeEdgeMinFacePx: (v: number) => void;
    setNativeEdgesShown: (v: boolean) => void;
    setNativeMsaa: (v: NativeMsaa) => void;
    setNativeGpuTiming: (v: number) => void;
    setLoadingScreen: (v: LoadingScreenMode) => void;
    setNativeFramesInFlight: (v: number) => void;
    setMaterialMode: (v: MaterialMode) => void;
    setSolidsBackfaceCull: (v: boolean) => void;
    setSolidsSmoothShading: (v: boolean) => void;
    setDisableShadowMap: (v: boolean) => void;
    setAntialias: (v: boolean) => void;
    setPixelRatioCap: (v: number) => void;
    setAdaptivePixelRatio: (v: boolean) => void;
    setOnDemandRender: (v: boolean) => void;
    setHideBeamSolids: (v: boolean) => void;
    setHideElementEdges: (v: boolean) => void;
    setEdgeFade: (v: boolean) => void;
    setEdgeFadeFullPx: (v: number) => void;
    setUseFlatPicker: (v: boolean) => void;
    setGpuFacePicking: (v: boolean) => void;
    setTimeSlicedLoad: (v: boolean) => void;
}

/** Edge-fade full-strength spacing, CSS px. */
export const EDGE_FADE_FULL_PX_DEFAULT = 5;
/** The renderer's own default for the feature-edge LOD (adacpp renderer.h). */
export const EDGE_LOD_PX_DEFAULT = 48;
/** Feature edges fade out as their faces shrink on screen: gone under this many pixels, whole from three times it
 *  (adacpp's edge_fade). Above the renderer's own 1.5: the edges of small parts far away cost most of a frame. */
export const EDGE_MIN_FACE_PX_DEFAULT = 3;
/** An edge LOD radius no chunk reaches: plain lines everywhere. */
export const EDGE_LOD_PLAIN = 1e6;
/** A fade width no face reaches on screen: every feature edge is left out, by the chunk on the GPU. */
export const EDGE_HIDDEN_FACE_PX = 1e9;

/** Stored perf settings from an older version, brought up to date. */
export function migratePerfState(persisted: unknown, version: number): Record<string, unknown> {
    const state = {...((persisted ?? {}) as Record<string, unknown>)};
    // v1: the edge-fade default went 8 -> 5 px. A stored 8 is the old default,
    // not a choice, so it moves with it.
    if (version < 1 && state.edgeFadeFullPx === 8) state.edgeFadeFullPx = EDGE_FADE_FULL_PX_DEFAULT;
    // v2: feature edges fade instead of dropping, from 3 px faces up; a stored 1.5 is the old default.
    if (version < 2 && state.nativeEdgeMinFacePx === 1.5) state.nativeEdgeMinFacePx = EDGE_MIN_FACE_PX_DEFAULT;
    // v3: the "adacpp-webgpu" backend (adacpp drawing a mirror of the three.js scene) is gone.
    // Whoever chose it gets the WebGPU viewport there is now, and its hand-over switches go with
    // it. The three culling switches stay: the WebGPU viewport reads them.
    if (version < 3) {
        if (state.renderBackend === "adacpp-webgpu") state.renderBackend = "adacpp-native";
        for (const key of REMOVED_IN_V3) delete state[key];
    }
    // v4: "smooth edges while moving", on or off, became one of three choices.
    if (version < 4 && "nativeMsaaWhileMoving" in state) {
        state.nativeMsaa = state.nativeMsaaWhileMoving === true ? "always" : "still";
        delete state.nativeMsaaWhileMoving;
    }
    return state;
}

/** The hand-over switches of the removed "adacpp-webgpu" backend, dropped from a stored state. */
const REMOVED_IN_V3 = [
    "adacppLabels",
    "adacppPointPick",
    "adacppCapture",
    "adacppNoWebGL",
] as const;

/** The backend a `?renderer=` value names, and whether that name is a deprecated one; null for
 *  a value that names none (the stored choice stays).
 *
 *  `adacpp` and `adacpp-webgpu` named a backend that was removed (adacpp drawing a mirror of
 *  the three.js scene). Links that carry them open the WebGPU viewport instead. */
export function renderBackendFromUrl(param: string | null | undefined): {backend: RenderBackend; deprecated: boolean} | null {
    switch (param) {
        case "three":
            return {backend: "three", deprecated: false};
        case "webgpu":
        case "native":
        case "adacpp-native":
            return {backend: "adacpp-native", deprecated: false};
        case "adacpp":
        case "adacpp-webgpu":
            return {backend: "adacpp-native", deprecated: true};
        default:
            return null;
    }
}

/** What the console says, once per page load, about a deprecated `?renderer=` value. */
export function deprecatedRendererNotice(param: string): string {
    return `?renderer=${param} is deprecated: that backend was removed. The adacpp WebGPU viewport is shown instead; use ?renderer=webgpu.`;
}

/** A viewport shown for a while in place of the chosen one (a measurement of both). In a store of its own that
 *  nothing persists: the stored choice is not even written again, so after a reload, a crash or a closed tab
 *  the user's choice draws, with nothing to repair. */
export const useViewForNow = create<{backend: RenderBackend | null}>(() => ({backend: null}));

/** Draw with `backend` for now, whatever is chosen; null goes back to the choice. */
export function drawForNow(backend: RenderBackend | null): void {
    if (useViewForNow.getState().backend !== backend) useViewForNow.setState({backend});
}

/** The backend that is to draw now: the one shown for a while, else the user's choice. */
export function viewBackend(): RenderBackend {
    return useViewForNow.getState().backend ?? usePerfStore.getState().renderBackend;
}

/** `viewBackend` for a component. */
export function useViewBackend(): RenderBackend {
    const forNow = useViewForNow((s) => s.backend);
    const chosen = usePerfStore((s) => s.renderBackend);
    return forNow ?? chosen;
}

export const usePerfStore = create<PerfState>()(
    persist(
        (set) => ({
            renderBackend: "three",
            adacppFrustumCull: true,
            adacppConeCull: true,
            adacppOcclusionCull: true,
            nativeFeatureEdges: true,
            nativeEdgeLodPx: EDGE_LOD_PX_DEFAULT,
            nativeEdgeMinFacePx: EDGE_MIN_FACE_PX_DEFAULT,
            nativeEdgesShown: true,
            nativeMsaa: "still",
            nativeGpuTiming: 0,
            loadingScreen: "large",
            nativeFramesInFlight: 2,
            nativePacing: "eager",

            materialMode: "standard",
            solidsBackfaceCull: false,
            solidsSmoothShading: false,

            disableShadowMap: false,
            antialias: true,
            pixelRatioCap: 1.0,
            adaptivePixelRatio: false,
            onDemandRender: false,

            hideBeamSolids: false,
            hideElementEdges: false,
            edgeFade: true,
            edgeFadeFullPx: EDGE_FADE_FULL_PX_DEFAULT,

            useFlatPicker: false,
            gpuFacePicking: true,

            timeSlicedLoad: false,

            setRenderBackend: (v) => {
                set({renderBackend: v});
                // After the choice, so the view changes once: a choice ends what was shown for a while.
                drawForNow(null);
            },
            setAdacppFrustumCull: (v) => set({adacppFrustumCull: v}),
            setAdacppConeCull: (v) => set({adacppConeCull: v}),
            setAdacppOcclusionCull: (v) => set({adacppOcclusionCull: v}),
            setNativeFeatureEdges: (v) => set({nativeFeatureEdges: v}),
            setNativeEdgeLodPx: (v) => set({nativeEdgeLodPx: Number.isFinite(v) && v >= 0 ? v : EDGE_LOD_PX_DEFAULT}),
            setNativeEdgeMinFacePx: (v) => set({nativeEdgeMinFacePx: Number.isFinite(v) && v >= 0 ? Math.min(v, 50) : EDGE_MIN_FACE_PX_DEFAULT}),
            setNativeEdgesShown: (v) => set({nativeEdgesShown: v}),
            setNativeMsaa: (v) => set({nativeMsaa: nativeMsaaChoice(v).value}),
            setNativeGpuTiming: (v) => set({nativeGpuTiming: Number.isFinite(v) ? Math.min(2, Math.max(0, Math.round(v))) : 0}),
            setLoadingScreen: (v) => set({loadingScreen: v}),
            setNativeFramesInFlight: (v) => set({nativeFramesInFlight: Number.isFinite(v) ? Math.min(3, Math.max(1, Math.round(v))) : 2}),
            setMaterialMode: (v) => set({materialMode: v}),
            setSolidsBackfaceCull: (v) => set({solidsBackfaceCull: v}),
            setSolidsSmoothShading: (v) => set({solidsSmoothShading: v}),
            setDisableShadowMap: (v) => set({disableShadowMap: v}),
            setAntialias: (v) => set({antialias: v}),
            setPixelRatioCap: (v) => set({pixelRatioCap: v}),
            setAdaptivePixelRatio: (v) => set({adaptivePixelRatio: v}),
            setOnDemandRender: (v) => set({onDemandRender: v}),
            setHideBeamSolids: (v) => set({hideBeamSolids: v}),
            setHideElementEdges: (v) => set({hideElementEdges: v}),
            setEdgeFade: (v) => set({edgeFade: v}),
            setEdgeFadeFullPx: (v) => set({edgeFadeFullPx: Number.isFinite(v) ? Math.min(100, Math.max(1, v)) : EDGE_FADE_FULL_PX_DEFAULT}),
            setUseFlatPicker: (v) => set({useFlatPicker: v}),
            setGpuFacePicking: (v) => set({gpuFacePicking: v}),
            setTimeSlicedLoad: (v) => set({timeSlicedLoad: v}),
        }),
        {
            name: "ada-perf",
            version: 4,
            migrate: (persisted, version) => migratePerfState(persisted, version) as unknown as PerfState,
            merge: (persisted, current) => {
                const merged = {...current, ...(persisted as Partial<PerfState> | undefined)};
                return {...merged, nativeMsaa: nativeMsaaChoice(merged.nativeMsaa).value};
            },
        },
    ),
);

// `?renderer=webgpu|three` picks the backend for this page load (and is remembered like a toggle).
(() => {
    try {
        const param = new URLSearchParams(globalThis.location?.search ?? "").get("renderer");
        const choice = renderBackendFromUrl(param);
        if (!choice) return;
        if (choice.deprecated && param) console.warn(deprecatedRendererNotice(param));
        usePerfStore.getState().setRenderBackend(choice.backend);
    } catch {
        // no location (tests, workers): keep the stored choice
    }
})();

// Snapshot of every performance option (the data fields of the store, setters
// excluded) for the frontend load/render audit logs — so a metrics row records
// exactly which perf toggles were active. Auto-collects new options, so adding a
// field to PerfState includes it here without touching the audit code.
export function perfOptionsSnapshot(): Record<string, unknown> {
    const state = usePerfStore.getState() as unknown as Record<string, unknown>;
    const out: Record<string, unknown> = {};
    for (const [key, value] of Object.entries(state)) {
        if (typeof value !== "function") out[key] = value; // skip the set* actions
    }
    out.renderBackend = viewBackend(); // the one that drew
    return out;
}

// Imperative dirty-flag helper for on-demand render mode. Modules
// that mutate scene state outside of OrbitControls / animation
// drivers (e.g. field-apply, manifest swap) can call this to nudge
// the next frame even if no controls event fires. The render loop
// reads + clears the flag once per animate tick.
let _dirty = true;
const renderRequestListeners = new Set<() => void>();
export function requestRender(): void {
    _dirty = true;
    if (renderRequestListeners.size) for (const listener of renderRequestListeners) listener();
}
/** Called on each `requestRender`: what draws a three.js scene through a viewport that has no
 *  three.js render loop to read the flag (the cell builder's on the three.js-free viewport).
 *  Returns the unsubscribe function. */
export function onRenderRequest(listener: () => void): () => void {
    renderRequestListeners.add(listener);
    return () => void renderRequestListeners.delete(listener);
}
export function consumeDirty(): boolean {
    const wasDirty = _dirty;
    _dirty = false;
    return wasDirty;
}

// Suspends the render loop's own draws while something else owns the renderer --
// the animation export resizes the drawing buffer and renders through its own
// camera, and a loop draw in between would flash a distorted frame on screen.
// The loop keeps ticking (controls, stats); only renderer.render is skipped.
let _renderSuspended = false;
export function setRenderSuspended(suspended: boolean): void {
    _renderSuspended = suspended;
    if (!suspended) _dirty = true;
}
export function isRenderSuspended(): boolean {
    return _renderSuspended;
}
