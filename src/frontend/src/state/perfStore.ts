import {create} from "zustand";
import {persist} from "zustand/middleware";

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

export interface PerfState {
    // Renderer backend -------------------------------------------------------
    renderBackend: RenderBackend;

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

/** Stored perf settings from an older version, brought up to date. */
export function migratePerfState(persisted: unknown, version: number): Record<string, unknown> {
    const state = {...((persisted ?? {}) as Record<string, unknown>)};
    // v1: the edge-fade default went 8 -> 5 px. A stored 8 is the old default,
    // not a choice, so it moves with it.
    if (version < 1 && state.edgeFadeFullPx === 8) state.edgeFadeFullPx = EDGE_FADE_FULL_PX_DEFAULT;
    // v2: the "adacpp-webgpu" backend (adacpp drawing a mirror of the three.js scene) is gone.
    // Whoever chose it gets the WebGPU viewport there is now, and its switches go with it.
    if (version < 2) {
        if (state.renderBackend === "adacpp-webgpu") state.renderBackend = "adacpp-native";
        for (const key of REMOVED_IN_V2) delete state[key];
    }
    return state;
}

/** Settings of the removed "adacpp-webgpu" backend, dropped from a stored state. */
const REMOVED_IN_V2 = [
    "adacppFrustumCull",
    "adacppConeCull",
    "adacppOcclusionCull",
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

export const usePerfStore = create<PerfState>()(
    persist(
        (set) => ({
            renderBackend: "three",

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

            setRenderBackend: (v) => set({renderBackend: v}),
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
            version: 2,
            migrate: (persisted, version) => migratePerfState(persisted, version) as unknown as PerfState,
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
