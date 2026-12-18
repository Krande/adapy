import React from "react";
import {usePerfStore, requestRender} from "@/state/perfStore";
import {EdgeLodControls, LoadingScreenSelect} from "./EdgeLodControls";
import {useOptionsStore} from "@/state/optionsStore";
import {useViewMetricsStore} from "@/state/viewMetricsStore";
import {useAdacppRenderStatus} from "@/viewport/adacpp/adacppViewport";
import {useWebGpuAdapter} from "@/viewport/adacpp/rendererModule";
import {useNativeViewport} from "@/viewport/native/nativeModel";
import {useFeaAnimationStore} from "@/state/feaAnimationStore";
import { useIsAdmin } from "@/state/role";

// Phase A perf-toggle panel. Each row is an opt-in A/B switch for one
// rendering-cost lever. Defaults reproduce the pre-toggle behaviour so
// the user starts on a known baseline; flipping a row should produce a
// visible change in the Stats / draw-call panel without a reload
// unless explicitly noted.

const Row: React.FC<{
    checked: boolean;
    onChange: () => void;
    title: string;
    blurb?: string;
    reloadHint?: boolean;
}> = ({checked, onChange, title, blurb, reloadHint}) => (
    <label className="flex items-start space-x-2">
        <input type="checkbox" className="mt-1" checked={checked} onChange={onChange}/>
        <span className="leading-tight">
            {title}
            {reloadHint && (
                <span className="ml-1 text-[10px] uppercase tracking-wide text-amber-300">
                    (reload required)
                </span>
            )}
            {blurb && (
                <span className="block text-xs text-gray-400">{blurb}</span>
            )}
        </span>
    </label>
);

/** The GPU the WebGPU renderer got, and why it may not be the fast one. Chrome on Windows ignores the
 *  "high-performance" request (crbug.com/369219127): on a machine with two GPUs the browser's Windows
 *  graphics setting decides. */
const AdapterLine: React.FC = () => {
    const gpu = useWebGpuAdapter();
    if (!gpu.label) return null;
    const windows = typeof navigator !== "undefined" && /Windows/i.test(navigator.userAgent);
    return (
        <>
            <div>GPU: <span className="font-mono" title={gpu.description ?? undefined}>{gpu.label}</span></div>
            {gpu.fallback && (
                <div className="text-amber-300">A software adapter: WebGPU is running on the CPU, so drawing is slow.</div>
            )}
            {windows && (
                <div>
                    On Windows the browser picks its default GPU. To use a discrete GPU, set the browser to
                    "High performance" in Windows Settings › Display › Graphics and restart it.
                </div>
            )}
        </>
    );
};

const fmt = (n: number) => n >= 1e6 ? `${(n / 1e6).toFixed(2)}M` : n >= 1e3 ? `${(n / 1e3).toFixed(1)}k` : `${n}`;

/** Renderer backend switch + live state of the experimental adacpp WebGPU renderer. */
const RendererBackendOptions: React.FC = () => {
    const renderBackend = usePerfStore((s) => s.renderBackend);
    const setRenderBackend = usePerfStore((s) => s.setRenderBackend);
    const adacppFrustumCull = usePerfStore((s) => s.adacppFrustumCull);
    const setAdacppFrustumCull = usePerfStore((s) => s.setAdacppFrustumCull);
    const adacppConeCull = usePerfStore((s) => s.adacppConeCull);
    const setAdacppConeCull = usePerfStore((s) => s.setAdacppConeCull);
    const adacppOcclusionCull = usePerfStore((s) => s.adacppOcclusionCull);
    const setAdacppOcclusionCull = usePerfStore((s) => s.setAdacppOcclusionCull);
    const adacppLabels = usePerfStore((s) => s.adacppLabels);
    const setAdacppLabels = usePerfStore((s) => s.setAdacppLabels);
    const adacppPointPick = usePerfStore((s) => s.adacppPointPick);
    const setAdacppPointPick = usePerfStore((s) => s.setAdacppPointPick);
    const adacppCapture = usePerfStore((s) => s.adacppCapture);
    const setAdacppCapture = usePerfStore((s) => s.setAdacppCapture);
    const adacppNoWebGL = usePerfStore((s) => s.adacppNoWebGL);
    const setAdacppNoWebGL = usePerfStore((s) => s.setAdacppNoWebGL);
    const nativeFeatureEdges = usePerfStore((s) => s.nativeFeatureEdges);
    const setNativeFeatureEdges = usePerfStore((s) => s.setNativeFeatureEdges);
    const status = useAdacppRenderStatus();
    const st = status.stats;
    const native = useNativeViewport();
    // A result shown through result layers is not a model handed over as bytes: it is named here.
    const nativeResult = useFeaAnimationStore((s) => (s.resultLayer ? s.sourceName : null));

    return (
        <div className="space-y-1">
            <div className="text-xs text-gray-300">Renderer</div>
            <select
                value={renderBackend}
                onChange={(e) => {
                    setRenderBackend(e.target.value as typeof renderBackend);
                    requestRender();
                }}
                className="bg-gray-700 text-white text-xs rounded-sm px-2 py-1 w-full"
            >
                <option value="three">three.js (WebGL)</option>
                <option value="adacpp-webgpu">adacpp WebGPU (experimental)</option>
                <option value="adacpp-native">adacpp WebGPU, no three.js (experimental)</option>
            </select>
            {renderBackend === "adacpp-native" && (
                <div className="text-xs text-gray-400 space-y-1">
                    {native.state === "failed"
                        ? <div className="text-amber-300">Not available, the three.js viewport is shown: {native.error}</div>
                        : <div>A separate viewport with a small feature set: load, orbit, pick, select, hide and an object list.</div>}
                    {native.state === "starting" && <div>Starting WebGPU…</div>}
                    {native.loadError && <div className="text-amber-300">{native.loadError}</div>}
                    {native.state === "active" && <AdapterLine/>}
                    {native.state === "active" && (native.model
                        ? <div className="truncate" title={native.model.sourceName}>{native.model.sourceName || "model"} · {native.objectCount} objects</div>
                        : nativeResult
                            ? <div className="truncate" title={nativeResult}>{nativeResult} · result</div>
                            : <div>No model loaded.</div>)}
                    <Row
                        checked={nativeFeatureEdges}
                        onChange={() => setNativeFeatureEdges(!nativeFeatureEdges)}
                        title="Feature edges"
                        blurb="The black outline on boundaries and folds. Every edge is drawn every frame, hidden or not, so on very large scenes it costs more than the faces. Takes effect on the next loaded model."
                    />
                    {nativeFeatureEdges && <EdgeLodControls/>}
                    <LoadingScreenSelect/>
                    <div className="h-1"/>
                </div>
            )}
            {renderBackend === "adacpp-webgpu" && (
                <div className="text-xs text-gray-400 space-y-1">
                    {status.state === "starting" && <div>Starting WebGPU…</div>}
                    {status.webglFallback && (
                        <div className="text-amber-300">WebGPU-only mode started WebGL after all: {status.webglFallback}</div>
                    )}
                    {status.state === "failed" && (
                        <div className="text-amber-300">Not available, three.js is drawing: {status.error}</div>
                    )}
                    {status.state === "active" && (
                        <>
                            <AdapterLine/>
                            {st && (
                                <div className="font-mono leading-tight">
                                    clusters {fmt(st.clustersDrawn)} / {fmt(st.clustersTotal)}<br/>
                                    triangles {fmt(st.trianglesDrawn)} / {fmt(st.trianglesTotal)}<br/>
                                    {st.gpuCulled && <>occluded {fmt(st.clustersOccluded)} clusters (GPU culled)<br/></>}
                                    draws {st.drawCalls} · cull {st.cullMs.toFixed(2)} ms · sync {(st.syncMs ?? 0).toFixed(2)} ms
                                </div>
                            )}
                            <Row
                                checked={adacppFrustumCull}
                                onChange={() => { setAdacppFrustumCull(!adacppFrustumCull); requestRender(); }}
                                title="Cluster frustum culling"
                            />
                            <Row
                                checked={adacppConeCull}
                                onChange={() => { setAdacppConeCull(!adacppConeCull); requestRender(); }}
                                title="Cluster back-face cone culling"
                                blurb="Single-sided materials only; double-sided shells are never cone-culled."
                            />
                            <Row
                                checked={adacppOcclusionCull}
                                onChange={() => { setAdacppOcclusionCull(!adacppOcclusionCull); requestRender(); }}
                                title="Occlusion culling (GPU)"
                                blurb="Skips clusters hidden behind others. Used on models of 2M+ triangles; smaller ones cull on the CPU."
                            />
                            <div className="pt-1 text-gray-300">Handed over from three.js (opt-in)</div>
                            <Row
                                checked={adacppLabels || adacppNoWebGL}
                                onChange={() => { setAdacppLabels(!adacppLabels); requestRender(); }}
                                title="Labels, markers and icons"
                                blurb="Drawn by adacpp and hidden behind the model where it covers them. Off: a three.js pass draws them on top of everything."
                            />
                            {status.labelsError && (
                                <div className="text-amber-300">Labels are back on the three.js pass: {status.labelsError}</div>
                            )}
                            <Row
                                checked={adacppPointPick || adacppNoWebGL}
                                onChange={() => setAdacppPointPick(!adacppPointPick)}
                                title="Point picking"
                                blurb="Points are picked in adacpp's id buffer. Off: three.js' point picker."
                            />
                            <Row
                                checked={adacppCapture || adacppNoWebGL}
                                onChange={() => setAdacppCapture(!adacppCapture)}
                                title="Screenshots and animation export"
                                blurb="Taken from the WebGPU image, so they show what is on screen. Off: re-rendered by three.js."
                            />
                            <Row
                                checked={adacppNoWebGL}
                                onChange={() => setAdacppNoWebGL(!adacppNoWebGL)}
                                title="WebGPU only: no WebGL renderer"
                                blurb="Constructs no WebGL renderer for the main viewport and turns the three switches above on. If WebGPU cannot start, WebGL is started instead and the reason is shown here."
                                reloadHint
                            />
                        </>
                    )}
                </div>
            )}
        </div>
    );
};

const PerformanceOptions: React.FC = () => {
    const {
        materialMode, setMaterialMode,
        solidsBackfaceCull, setSolidsBackfaceCull,
        solidsSmoothShading, setSolidsSmoothShading,
        disableShadowMap, setDisableShadowMap,
        antialias, setAntialias,
        pixelRatioCap, setPixelRatioCap,
        adaptivePixelRatio, setAdaptivePixelRatio,
        onDemandRender, setOnDemandRender,
        hideBeamSolids, setHideBeamSolids,
        hideElementEdges, setHideElementEdges,
        useFlatPicker, setUseFlatPicker,
        gpuFacePicking, setGpuFacePicking,
        timeSlicedLoad, setTimeSlicedLoad,
    } = usePerfStore();

    // Most toggles re-affect on next mesh load (material / content) or
    // are picked up live by the render loop. Material + content toggles
    // need a fresh mesh; surface that as an inline hint instead of a
    // modal so users can keep iterating.

    const {showPerf, setShowPerf} = useOptionsStore();

    return (
        <div className="space-y-2">
            {/* Top-level Stats toggle — primary diagnosis lever and
                the most common reason someone opens this section.
                Belongs above the A/B knobs. */}
            <label className="flex items-center space-x-2">
                <input
                    type="checkbox"
                    checked={showPerf}
                    onChange={() => setShowPerf(!showPerf)}
                />
                <span>Show Stats (FPS / draw calls)</span>
            </label>

            <hr className="border-gray-600 my-1"/>

            <RendererBackendOptions/>

            <hr className="border-gray-600 my-1"/>

            <div className="font-semibold text-xs uppercase tracking-wide text-gray-400">
                Performance (A/B)
            </div>

            <div className="space-y-1">
                <div className="text-xs text-gray-300">Material</div>
                <select
                    value={materialMode}
                    onChange={(e) => setMaterialMode(e.target.value as any)}
                    className="bg-gray-700 text-white text-xs rounded-sm px-2 py-1 w-full"
                >
                    <option value="standard">MeshStandard (PBR, baseline)</option>
                    <option value="lambert">MeshLambert (cheap fragment, no PBR)</option>
                </select>
                <div className="text-xs text-gray-400">
                    Takes effect on the next loaded model.
                </div>
            </div>

            <Row
                checked={solidsBackfaceCull}
                onChange={() => setSolidsBackfaceCull(!solidsBackfaceCull)}
                title="Backface-cull beam solids"
                blurb="FrontSide instead of DoubleSide for feaBeamSolids — roughly halves rasterised fragments on the solid path."
            />
            <Row
                checked={solidsSmoothShading}
                onChange={() => setSolidsSmoothShading(!solidsSmoothShading)}
                title="Smooth-shade beam solids"
                blurb="Drops flatShading on feaBeamSolids. Smoother look on swept beams, also slightly cheaper fragment work."
            />

            <hr className="border-gray-600 my-1"/>

            <Row
                checked={disableShadowMap}
                onChange={() => setDisableShadowMap(!disableShadowMap)}
                title="Disable shadow-sm map"
                blurb="renderer.shadowMap.enabled = false. No shadow-casting lights today, so this is mostly free anyway."
            />
            <Row
                checked={!antialias}
                onChange={() => setAntialias(!antialias)}
                title="Disable antialias (MSAA)"
                blurb="WebGLRenderer's MSAA is the heaviest fragment-side knob on iGPUs."
                reloadHint
            />

            <div className="space-y-1">
                <div className="text-xs text-gray-300">
                    Pixel ratio cap: <span className="font-mono">{pixelRatioCap.toFixed(2)}</span>
                </div>
                <input
                    type="range"
                    data-option="pixel-ratio"
                    min={0.5}
                    max={2.0}
                    step={0.25}
                    value={pixelRatioCap}
                    onChange={(e) => {
                        setPixelRatioCap(parseFloat(e.target.value));
                        requestRender();
                    }}
                    className="w-full"
                />
                <div className="text-xs text-gray-400">
                    Final DPR = min(devicePixelRatio, cap). Lower = fewer fragments.
                </div>
            </div>

            <Row
                checked={adaptivePixelRatio}
                onChange={() => setAdaptivePixelRatio(!adaptivePixelRatio)}
                title="Adaptive DPR while orbiting"
                blurb="Drops to DPR=1.0 while controls are in motion, restores the cap on release."
            />

            <Row
                checked={onDemandRender}
                onChange={() => setOnDemandRender(!onDemandRender)}
                title="On-demand render"
                blurb="Only renders on controls/animation activity. Big idle win; if a step-change appears stale, nudge the view."
            />

            <Row
                checked={timeSlicedLoad}
                onChange={() => setTimeSlicedLoad(!timeSlicedLoad)}
                title="Time-sliced (non-blocking) load"
                blurb="Process the model in small per-frame batches during load, yielding to the browser between them. The viewer stays interactive and geometry streams in instead of freezing in one long stall. Total load time is about the same. Takes effect on next model load."
            />

            <hr className="border-gray-600 my-1"/>

            <Row
                checked={hideBeamSolids}
                onChange={() => setHideBeamSolids(!hideBeamSolids)}
                title="Skip beam-solid load"
                blurb="Falls back to line elements for beams. The ultimate 'is this what's killing my fps' switch. Takes effect on next FEA load."
            />
            <Row
                checked={useFlatPicker}
                onChange={() => setUseFlatPicker(!useFlatPicker)}
                title="Flat-varying GPU picker"
                blurb="Indexed picker with one provoking vertex per triangle (GLSL3 flat varying). Auto-applies only on meshes with high vertex sharing (α<1.55) — CAD models gain ~30-40%; FEA bakes with per-element vertex sets fall back to non-indexed since flat would cost more there. Takes effect on next model load."
            />
            <Row
                checked={gpuFacePicking}
                onChange={() => setGpuFacePicking(!gpuFacePicking)}
                title="GPU face picking"
                blurb="Resolve the clicked face directly from the GPU picker (per-face pick ids baked from the GLB's face_ranges) instead of a CPU raycast. Instant on merged-by-colour meshes with millions of triangles, where the raycast lags and above ~8M tris returns no face at all. Off = the raycast path. Takes effect on next model load."
            />
            <Row
                checked={hideElementEdges}
                onChange={() => setHideElementEdges(!hideElementEdges)}
                title="Skip element-edge wireframe"
                blurb="Drops one LineSegments per FEA mesh + saves the AFEG fetch. Takes effect on next FEA load."
            />

            <AdminMetricsRows/>
        </div>
    );
};

// Admin-only instrumentation toggles. Default OFF; when on, the viewer
// times each model load (IO / network / CPU / GPU split) and/or samples
// the render loop, posting rows to the backend that the admin "Frontend
// Loads" tab aggregates. Hidden entirely for non-admins.
const AdminMetricsRows: React.FC = () => {
    const isAdmin = useIsAdmin();
    const {
        collectLoadMetrics, setCollectLoadMetrics,
        profileCalls, setProfileCalls,
        collectRenderMetrics, setCollectRenderMetrics,
    } = useViewMetricsStore();

    if (!isAdmin) return null;

    return (
        <>
            <hr className="border-gray-600 my-1"/>
            <div className="font-semibold text-xs uppercase tracking-wide text-purple-300">
                Frontend metrics (admin)
            </div>
            <Row
                checked={collectLoadMetrics}
                onChange={() => setCollectLoadMetrics(!collectLoadMetrics)}
                title="Record model-load metrics"
                blurb="Times each load phase (TTFB / download / parse / prepare / first-render) plus payload + device, and posts it to the Frontend Loads admin dashboard. Default off."
            />
            <Row
                checked={profileCalls}
                onChange={() => setProfileCalls(!profileCalls)}
                title="Profile calls during load (TS + WASM)"
                blurb="Runs the JS Self-Profiling API during a load to capture per-function self-time hotspots. Needs the Document-Policy: js-profiling header (Chromium); silently skipped otherwise. Only used when load metrics are on."
            />
            <Row
                checked={collectRenderMetrics}
                onChange={() => setCollectRenderMetrics(!collectRenderMetrics)}
                title="Record render metrics (FPS / draw calls / GPU)"
                blurb="Samples the render loop and posts a rolling window: FPS, CPU frame time, draw calls, and true GPU ms (timer query) so CPU-bound vs GPU-bound is clear, main-thread long tasks, and a connected 3D mouse's report cadence. Adds per-frame cost — default off."
            />
        </>
    );
};

export default PerformanceOptions;
