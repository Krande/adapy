import {create} from "zustand";

import {emitCoreEvent} from "@/coreState/events";

import type * as THREE from "three";
import type {FeaManifest} from "@/services/viewerApi";
import type {PreloadProgress} from "@/utils/scene/fea/streaming/prefetch";
import type {ApplyStepOptions} from "@/utils/scene/fea/streaming/types";
import type {ResultMeshLayer} from "@/viewport/api/resultLayer";
import {DEFAULT_CONTOUR, normaliseLevels, type ContourSettings} from "@/utils/scene/fea/contourScale";

/** State for the streaming-FEA viewer's two-slider control surface:
 *
 *   * Slider A (step / mode index) — discrete; lives in
 *     ``stepIndex`` and is driven by the picker.
 *   * Slider B (deformation scale) — continuous; lives in ``factor``.
 *     Manual drags set ``factor`` directly, the play / pause / stop
 *     buttons drive the RAF oscillator instead.
 *
 * Range of ``factor`` follows the field's ``analysis_kind``: static
 * = [0, 1] (one-directional displacement, signed sweep isn't
 * physical), eigen = [-1, +1] (mode shape has no inherent sign).
 *
 * The RAF driver lives in ``feaAnimationDriver.ts`` and writes
 * ``mesh.morphTargetInfluences[0]`` directly — the store is just
 * the UI state. We don't go through ``THREE.AnimationMixer`` /
 * ``animationStore``: those are tied to GLTF clips and the user
 * flagged that pipeline as fragile, so this slice is standalone.
 */
export interface FeaAnimationState {
    /** Whether a streaming-FEA session is currently active in the
     * scene. Set when ``load_fea_streaming`` runs; cleared when the
     * scene is replaced or the FEA picker is closed. While false,
     * SimulationControls can fall back to its GLTF-clip path. */
    sessionActive: boolean;

    /** The mesh whose ``morphTargetInfluences[0]`` we drive. Set by
     * ``load_fea_streaming`` after applyFieldToMesh has installed
     * the morph attribute. The RAF driver reads this. */
    mesh: THREE.Mesh | null;

    /** What draws the shown result on the viewport on screen: the deformation
     * scale is its influence, which the RAF driver and the transport write.
     * On the three.js viewport it wraps ``mesh``; the three.js-free viewport
     * has a layer and no mesh. Null with a session registered by its mesh
     * alone, whose ``morphTargetInfluences[0]`` is then written directly. */
    resultLayer: ResultMeshLayer | null;

    /** Range of the deformation factor. Inferred from the active
     * field's ``analysis_kind`` at apply time. */
    range: [number, number];

    /** Current deformation factor. Slider value when paused; sweep
     * output when playing. Always in ``range``. */
    factor: number;

    /** Oscillation period in seconds. */
    period: number;

    /** True while the RAF driver is sweeping ``factor``. False
     * while paused / stopped. */
    isPlaying: boolean;

    /** Active step / mode index. The picker updates this and
     * applyFieldToMesh re-runs to swap the morph delta. */
    stepIndex: number;

    /** Total number of steps in the active field. Picker source of
     * truth; SimulationControls uses it as the slider's max. */
    nSteps: number;

    /** Source key (storage-relative path) of the active session.
     * SimulationControls' field / reduction selectors need this to
     * re-call ``load_fea_streaming`` when the user changes the
     * field. */
    sourceName: string | null;

    /** Manifest of the active source. The viewer fetches this once
     * on toggle (via ``load_fea_with_defaults``) and keeps it here
     * so SimulationControls can read field metadata + step values
     * without re-hitting the server. */
    manifest: FeaManifest | null;

    /** Currently-displayed field's canonical name. */
    fieldName: string | null;

    /** Reduction within the field — "magnitude" or a component name.
     * Drives the colour LUT in ``applyFieldToMesh``. */
    reduction: string;

    /** Active colormap ID — one of the keys in ``COLORMAPS``
     * (utils/scene/fea/colormaps.ts). Drives the per-vertex colour
     * sampling in ``applyFieldToMesh``. Changing this re-applies the
     * active step via ``applyStep`` so the displayed colours update
     * without a re-fetch. */
    colormap: string;

    /**
     * How the colour scale is drawn: how many discrete bands, and whether either
     * end of the range is pinned.
     *
     * A per-user preference like ``colormap``, and kept across ``reset()`` for
     * the same reason — someone comparing two load cases at a fixed 0–250 MPa is
     * doing exactly the thing that must survive loading the second one. The
     * BOUNDS are the exception and are dropped when the field changes: a
     * megapascal range pinned onto a displacement field colours everything one
     * colour, and nothing on screen would say why.
     */
    contour: ContourSettings;

    /** Whether to drive mesh deformation from the displacement field.
     * Default true (Abaqus CAE behaviour — stresses on the deformed
     * shape). For reaction-force fields the warp is force-off
     * regardless of this flag; for displacement the flag controls
     * whether the user sees the deformed shape at all. Persisted
     * across scene swaps like ``colormap`` — it's a per-user
     * preference, not per-session. */
    warpEnabled: boolean;

    /** Multiplier applied on top of ``factor`` before it lands on the
     *  morph influence. Default 1 (no amplification). Drives the
     *  "warp scale" knob in the transport bar — analogous to
     *  Abaqus/Paraview's deformation-scale factor. Useful when the
     *  raw displacement field is tiny (sub-mm on a 100 m structure)
     *  and the user wants to exaggerate the deformed shape without
     *  changing the underlying field values. */
    scaleFactor: number;

    /** Whether `scaleFactor` is still the loader's automatic choice.
     *  Cleared the moment the user types a scale of their own, after which the
     *  loader stops touching it -- an explicit number the viewer silently
     *  overwrites on the next model is worse than no automation at all.
     *  Kept across ``reset()`` like the other per-user preferences. */
    scaleFactorAuto: boolean;

    /** Draw the undeformed shape as a static wireframe behind the deformed one.
     *  A reference, the way every FE post-processor offers one: at any useful
     *  exaggeration the deformed shape has left the original far behind, and
     *  "far behind WHAT" is the question this answers. Persisted across
     *  ``reset()`` like the other per-user view preferences. */
    showUndeformed: boolean;
    /** Draw the element-edge wireframe over the result. */
    elementEdgesVisible: boolean;
    /** Paint the model with the result field, or show it in its base material. */
    resultColorsVisible: boolean;

    /** Layer filter for element fields with multi-IP shell stacks.
     *  ``top``/``bottom``/``mid`` pick the matching IPs out of the
     *  bucket's ``ip_layout``; ``all`` keeps every IP. Unused for
     *  single-IP solid elements (every IP carries the same ``layer``
     *  marker so the picker collapses to ``all``). Persisted across
     *  ``reset()`` — engineers picking "bottom layer for SIF" once
     *  want it sticky across model swaps. */
    layer: string;

    /** Reduction applied across the IPs inside the picked layer to
     *  collapse each element's (n_ips × n_components) block down to
     *  one scalar per element per component. ``max_abs`` matches the
     *  Sesam / Abaqus stress-output convention for "outer fibre value
     *  of interest"; ``mean`` is the engineering average; ``max`` /
     *  ``min`` are useful when the user knows the field's sign
     *  convention. Persisted across ``reset()``. */
    ipReduction: string;

    /** Smooth-shade element fields by averaging each vertex's element
     *  scalars across the elements that touch it. ``false`` (default)
     *  paints the same colour onto every vertex of an element — the
     *  raw piecewise-constant field. ``true`` gives the
     *  Abaqus/Paraview "averaged at nodes" look at the cost of
     *  hiding inter-element discontinuities. Persisted across
     *  ``reset()`` like the other per-user preferences. Unused for
     *  nodal fields (they're already smooth by construction). */
    nodalAverage: boolean;

    /** Show beam (line) elements as extruded 3D solids instead of
     *  just LineSegments. Only meaningful when the manifest carries
     *  a ``beam_solids_url`` (SIF bakes with section info). ``false``
     *  (default) preserves the existing line-only beam render — the
     *  solid mesh stays loaded but invisible. Persisted across
     *  ``reset()`` so user pref sticks across scene swaps. */
    beamSolidsVisible: boolean;

    /** Draw the beam solids' element edges (section outlines and profile corners)
     *  while the solids show. On by default: without them a lattice of solids is
     *  one shaded mass with no elements to read. Persisted like the above. */
    beamSolidEdgesVisible: boolean;

    /** Draw the result-point markers of a result-point field (one coloured point
     *  per integration / result point). On by default. Persisted like the above. */
    resultPointMarkersVisible: boolean;

    /** Why the loaded result's beam solids cannot be drawn although its
     *  manifest names them, or null when they loaded (or there are none).
     *  Set by the loader each time it builds a session. Without it the
     *  "Beams as solid" toggle was offered on the manifest's word alone and
     *  flipped `visible` on a mesh that was never built — a checkbox that
     *  did nothing, with the reason only in the console. Cleared by
     *  ``reset()``: it is a fact about one loaded model. */
    beamSolidsUnavailable: string | null;

    /** Step-change callback registered by ``load_fea_streaming``.
     * SimulationControls calls this when the user drags the step
     * slider; the closure runs another ``load_fea_streaming`` with
     * the updated stepIndex. */
    applyStep: ((stepIndex: number, opts?: ApplyStepOptions) => Promise<void>) | null;

    /** Starts loading every frame of the shown time history into memory (as many
     *  as the step-cache budget holds), or null when there is nothing to preload.
     *  Registered by the loader with ``applyStep``; play calls it. */
    startFramePreload: (() => void) | null;

    /** How far that preload got, for the transport bar; null before one starts. */
    framePreload: PreloadProgress | null;

    /** The active field is a time history (``analysis_kind`` "transient"): play
     * advances ``stepIndex`` through the frames instead of sweeping ``factor``. */
    timeHistory: boolean;

    /** What the colour scale is currently measured over (see
     * utils/scene/fea/caseSteps.ts ``legendScopeFor``): the shown step's drawn
     * elements ("shown", the default), every combination (the envelope), or,
     * where nothing coloured is drawn, the field's own range -- every step
     * ("all"), the stored cases, or the shown combination. Set by the loader
     * with each paint; the legend prints ``legendScopeLabel``. */
    legendScope: "shown" | "all" | "stored" | "case" | "envelope";
    legendScopeLabel: string | null;
    /** The automatic range the last paint measured over what is shown, or null when
     *  it followed the field's own ``scalar_range``. What an unpinned end of the
     *  scale is, so the settings dialog can say so. */
    autoRange: [number, number] | null;

    /** User preference: measure the scale over all combinations (the
     * envelope) where the server offers one. Kept across ``reset()``. */
    envelopeMode: boolean;

    setSessionActive: (active: boolean) => void;
    setMesh: (mesh: THREE.Mesh | null) => void;
    setResultLayer: (layer: ResultMeshLayer | null) => void;
    setRange: (range: [number, number]) => void;
    setFactor: (factor: number) => void;
    setPeriod: (period: number) => void;
    setIsPlaying: (playing: boolean) => void;
    setStepIndex: (i: number) => void;
    setNSteps: (n: number) => void;
    setSourceName: (s: string | null) => void;
    setManifest: (m: FeaManifest | null) => void;
    setFieldName: (n: string | null) => void;
    setReduction: (r: string) => void;
    setColormap: (c: string) => void;
    /** Set the band count, or null for a continuous ramp. */
    setContourLevels: (levels: number | null) => void;
    /** Pin either end of the colour scale. Null means "follow the field". */
    setContourBounds: (min: number | null, max: number | null) => void;
    /** Back to the field's own extremes, band count untouched. */
    resetContourBounds: () => void;
    setWarpEnabled: (enabled: boolean) => void;
    setScaleFactor: (s: number) => void;
    /** Loader-side. Applies a derived scale, but never over a user's own. */
    applyAutoScaleFactor: (s: number) => void;
    setShowUndeformed: (v: boolean) => void;
    setElementEdgesVisible: (v: boolean) => void;
    setResultColorsVisible: (v: boolean) => void;
    setLayer: (layer: string) => void;
    setIpReduction: (r: string) => void;
    setNodalAverage: (smooth: boolean) => void;
    setBeamSolidsVisible: (visible: boolean) => void;
    setBeamSolidEdgesVisible: (visible: boolean) => void;
    setResultPointMarkersVisible: (visible: boolean) => void;
    setBeamSolidsUnavailable: (reason: string | null) => void;
    setApplyStep: (cb: ((stepIndex: number, opts?: ApplyStepOptions) => Promise<void>) | null) => void;
    setTimeHistory: (timeHistory: boolean) => void;
    setStartFramePreload: (cb: (() => void) | null) => void;
    setFramePreload: (p: PreloadProgress | null) => void;
    setLegendScope: (scope: FeaAnimationState["legendScope"], label: string | null) => void;
    setAutoRange: (range: [number, number] | null) => void;
    setEnvelopeMode: (on: boolean) => void;
    /** Reset to inactive — called when the scene is replaced. */
    reset: () => void;
}

const DEFAULT_RANGE: [number, number] = [-1, 1];
const DEFAULT_PERIOD = 2.0;

/**
 * How many steps the SESSION's real result has, independent of which field is currently
 * painted. `nSteps` above tracks the CURRENTLY APPLIED field's own step count -- including a
 * `category: "property"` field (a material/section/thickness colouring, "painted like a
 * result"), which always carries `n_steps: 1` (`services/api/fea.ts`'s own doc comment on
 * `FeaFieldCategory`). Picking one as "Colour by" therefore used to collapse `nSteps` to 1 --
 * and with it, a control gated on `nSteps > 1` -- even though the session's actual result
 * still has many. Reading every non-property field's `n_steps` from the manifest instead
 * answers "does this session's RESULT have more than one step" without caring what is on
 * screen right now; `ModeToolbars.tsx`'s `PlaybackToolbar` uses this for the step slider's
 * visibility, keeping its own `nSteps` for the slider's value/max (disabled, not hidden, while
 * a property field happens to be the one shown).
 */
export function sessionResultNSteps(manifest: FeaManifest | null): number {
    if (!manifest) return 0;
    let max = 0;
    for (const f of manifest.fields) {
        if (f.category === "property") continue;
        if (f.n_steps > max) max = f.n_steps;
    }
    return max;
}

export const useFeaAnimationStore = create<FeaAnimationState>((set) => ({
    sessionActive: false,
    mesh: null,
    resultLayer: null,
    range: DEFAULT_RANGE,
    factor: 1.0,
    period: DEFAULT_PERIOD,
    isPlaying: false,
    stepIndex: 0,
    nSteps: 0,
    sourceName: null,
    manifest: null,
    fieldName: null,
    reduction: "magnitude",
    // Abaqus rainbow as the default — matches what most CAE users
    // expect from a stress / displacement plot. Viridis lives one
    // dropdown away in the SimulationControls options panel.
    colormap: "abaqus",
    // Continuous and auto-ranged until the user asks otherwise — the same scale
    // the viewer has always drawn.
    contour: DEFAULT_CONTOUR,
    // Warp on by default — most users picking a stress field want it
    // shown on the deformed shape (Abaqus / Paraview default).
    warpEnabled: true,
    // Identity until the loader derives one from the model and the field. It
    // stays 1 when there is nothing to derive from, which is the old behaviour.
    scaleFactor: 1.0,
    scaleFactorAuto: true,
    // Off by default: it doubles the line count on screen, and a user who has not
    // exaggerated anything has nothing to compare against yet.
    showUndeformed: false,
    elementEdgesVisible: true,
    resultColorsVisible: true,
    // Default layer / IP reduction mirror the bake's
    // ``default_view.layer`` / ``ip_reduction`` keys (artefacts.py
    // build_manifest). When a nodal field is active these are
    // ignored, but keeping non-null defaults means a switch from
    // nodal → element doesn't briefly render the mesh with an
    // undefined reduction.
    layer: "top",
    ipReduction: "max_abs",
    // Flat per-element shading by default — that's the raw signal.
    // Smooth averaging is an explicit opt-in because it can hide
    // inter-element discontinuities that some users want to see.
    nodalAverage: false,
    // Line-only beam render by default — matches the pre-Phase-5
    // behaviour. Users opt into the solid render via the gear panel.
    beamSolidsVisible: false,
    beamSolidEdgesVisible: true,
    resultPointMarkersVisible: true,
    beamSolidsUnavailable: null,
    applyStep: null,
    startFramePreload: null,
    framePreload: null,
    timeHistory: false,
    legendScope: "all",
    legendScopeLabel: null,
    autoRange: null,
    envelopeMode: false,

    setSessionActive: (active) => set({sessionActive: active}),
    // The layer stays with the mesh it wraps: another mesh is another result.
    setMesh: (mesh) => set((s) => ({mesh, resultLayer: mesh !== null && s.mesh === mesh ? s.resultLayer : null})),
    setResultLayer: (resultLayer) => set({resultLayer}),
    setRange: (range) => set({range}),
    setFactor: (factor) => set({factor}),
    setPeriod: (period) => set({period: Math.max(0.1, period)}),
    setIsPlaying: (isPlaying) => set({isPlaying}),
    setStepIndex: (stepIndex) => set({stepIndex}),
    setNSteps: (nSteps) => set({nSteps}),
    setSourceName: (sourceName) => set({sourceName}),
    setManifest: (manifest) => set({manifest}),
    setFieldName: (fieldName) => set({fieldName}),
    setReduction: (reduction) => set({reduction}),
    setColormap: (colormap) => set({colormap}),
    setContourLevels: (levels) =>
        set((state) => ({contour: {...state.contour, levels: normaliseLevels(levels)}})),
    setContourBounds: (min, max) => set((state) => ({contour: {...state.contour, min, max}})),
    resetContourBounds: () =>
        set((state) => ({contour: {...state.contour, min: null, max: null}})),
    setWarpEnabled: (warpEnabled) => set({warpEnabled}),
    setScaleFactor: (scaleFactor) => set({scaleFactor, scaleFactorAuto: false}),
    applyAutoScaleFactor: (scaleFactor) =>
        set((s) => (s.scaleFactorAuto ? {scaleFactor} : {})),
    setShowUndeformed: (showUndeformed) => set({showUndeformed}),
    setElementEdgesVisible: (elementEdgesVisible) => set({elementEdgesVisible}),
    setResultColorsVisible: (resultColorsVisible) => set({resultColorsVisible}),
    setLayer: (layer) => set({layer}),
    setIpReduction: (ipReduction) => set({ipReduction}),
    setNodalAverage: (nodalAverage) => set({nodalAverage}),
    setBeamSolidsVisible: (beamSolidsVisible) => set({beamSolidsVisible}),
    setBeamSolidEdgesVisible: (beamSolidEdgesVisible) => set({beamSolidEdgesVisible}),
    setResultPointMarkersVisible: (resultPointMarkersVisible) => set({resultPointMarkersVisible}),
    setBeamSolidsUnavailable: (beamSolidsUnavailable) => set({beamSolidsUnavailable}),
    setApplyStep: (cb) => set({applyStep: cb}),
    setTimeHistory: (timeHistory) => set({timeHistory}),
    setStartFramePreload: (startFramePreload) => set({startFramePreload}),
    setFramePreload: (framePreload) => set({framePreload}),
    setLegendScope: (legendScope, legendScopeLabel) => set({legendScope, legendScopeLabel}),
    setAutoRange: (autoRange) => set({autoRange}),
    setEnvelopeMode: (envelopeMode) => set({envelopeMode}),
    reset: (): void =>
        set((state) => ({
            sessionActive: false,
            mesh: null,
            resultLayer: null,
            range: DEFAULT_RANGE,
            factor: 1.0,
            isPlaying: false,
            stepIndex: 0,
            nSteps: 0,
            sourceName: null,
            manifest: null,
            fieldName: null,
            reduction: "magnitude",
            // Bands survive; pinned bounds do not. See ``contour`` above.
            contour: {...state.contour, min: null, max: null},
            // Don't reset ``colormap``, ``warpEnabled``, ``layer``,
            // ``ipReduction``, ``nodalAverage``, or
            // ``beamSolidsVisible`` on scene clear — all six are
            // per-user preferences, not per-session. Users who picked
            // Abaqus rainbow + warp-off + bottom-layer-max-abs +
            // smooth + solid-beams once want them to stick across
            // model swaps.
            beamSolidsUnavailable: null,
            applyStep: null,
            startFramePreload: null,
            framePreload: null,
            timeHistory: false,
            legendScope: "all",
            legendScopeLabel: null,
            autoRange: null,
        })),
}));

// `result.step` (@/viewer-core/state): the step slider, play, step back / forward, a pop-out's
// controls and a newly applied field all end in `stepIndex` (and its field) here.
useFeaAnimationStore.subscribe((s, prev) => {
    if (!s.sessionActive) return;
    if (s.stepIndex === prev.stepIndex && s.fieldName === prev.fieldName && s.sourceName === prev.sourceName && s.sessionActive === prev.sessionActive) return;
    emitCoreEvent("result.step", {sourceName: s.sourceName, fieldName: s.fieldName, stepIndex: s.stepIndex, stepCount: s.nSteps});
});
