import React from "react";

import {EdgeLodControls} from "@/components/options/EdgeLodControls";
import PointSizeOptions from "@/components/options/PointSizeOptions";
import {
    APPEARANCE_DEFAULTS,
    BLOOM_STRENGTH_RANGE,
    BRIGHTNESS_RANGE,
    COLOUR_SETTINGS,
    EDGE_BRIGHTNESS_RANGE,
    ENVIRONMENT_INTENSITY_RANGE,
    ENVIRONMENT_ROTATION_RANGE,
    EXPOSURE_RANGE,
    LIGHT_SETTINGS,
    LOOK_SETTINGS,
    RESULT_SETTINGS,
    TONE_MAPPINGS,
    type ToneMappingSetting,
    appearanceIsDefault,
    areDefault,
    isRealisticLook,
    selectionColorsAreDefault,
    useAppearanceStore,
} from "@/state/appearanceStore";
import {useOptionsStore} from "@/state/optionsStore";
import {requestRender, usePerfStore} from "@/state/perfStore";
import {refreshEdgeOverlays} from "@/utils/scene/refreshEdgeOverlays";
import {useWebGpuView} from "@/viewport/native/nativeModel";

// How the model looks: every setting that changes the picture, grouped by what it changes. Those of
// state/appearanceStore.ts take effect at once on the model that is on screen. A setting the current
// renderer doesn't draw stays visible, disabled, and says which renderer does.

const swatch = "h-6 w-10 shrink-0 cursor-pointer rounded-sm border border-gray-600 bg-transparent no-drag";
const slider = "w-32 shrink-0 cursor-pointer no-drag disabled:opacity-50 disabled:cursor-default";
const link = "text-xs text-blue-400 hover:text-blue-300 cursor-pointer disabled:opacity-50 disabled:cursor-default";

const WEBGPU_ONLY = "WebGPU renderer only";
const THREE_ONLY = "three.js renderer only";

const Label: React.FC<{label: string; hint?: string; off?: string}> = ({label, hint, off}) => (
    <span className="min-w-0 leading-tight">
        {label}
        {off && <span className="ml-1 text-xs text-amber-300">({off})</span>}
        {hint && <span className="block text-xs text-gray-400">{hint}</span>}
    </span>
);

/** A setting with its control on the right. `off`: why the current renderer doesn't draw it. */
const Row: React.FC<{label: string; hint?: string; off?: string; children: React.ReactNode}> = ({label, hint, off, children}) => (
    <label className="flex items-center justify-between gap-3">
        <Label label={label} hint={hint} off={off}/>
        {children}
    </label>
);

const Check: React.FC<{id: string; checked: boolean; onChange: (on: boolean) => void; label: string; hint?: string; off?: string}> = ({
    id, checked, onChange, label, hint, off,
}) => (
    <label className="flex items-start gap-2">
        <input type="checkbox" className="mt-1 no-drag" data-option={id} checked={checked} disabled={!!off} onChange={() => onChange(!checked)}/>
        <Label label={label} hint={hint} off={off}/>
    </label>
);

const Group: React.FC<{title: string; about?: string; reset?: {id: string; onClick: () => void; disabled: boolean}; children: React.ReactNode}> = ({
    title, about, reset, children,
}) => (
    <section aria-label={title} className="space-y-2 border-t border-gray-700 pt-3">
        <div className="flex items-baseline justify-between gap-2">
            <h3 className="font-semibold">{title}</h3>
            {reset && (
                <button type="button" data-option={reset.id} onClick={reset.onClick} disabled={reset.disabled} className={link}
                        aria-label={`${title}: back to the defaults`}>
                    Default
                </button>
            )}
        </div>
        {about && <p className="text-xs text-gray-400">{about}</p>}
        {children}
    </section>
);

const Looks: React.FC<{webgpu: boolean}> = ({webgpu}) => {
    const s = useAppearanceStore();
    const realistic = isRealisticLook(s);
    const setRenderBackend = usePerfStore((p) => p.setRenderBackend);
    const chosen = usePerfStore((p) => p.renderBackend === "adacpp-native");
    const button = (on: boolean) =>
        `rounded-sm border px-3 py-1.5 cursor-pointer disabled:opacity-50 disabled:cursor-default ${on ? "border-blue-400 bg-gray-700" : "border-gray-600 hover:bg-gray-800"}`;
    return (
        <section aria-label="Look" className="space-y-2">
            <h3 className="font-semibold">Look</h3>
            <div className="flex flex-wrap gap-2" role="group" aria-label="Look">
                <button type="button" data-option="look-default" aria-pressed={!realistic} className={button(!realistic)} onClick={() => s.applyPreset("default")}>
                    Standard
                </button>
                <button type="button" data-option="look-realistic" aria-pressed={realistic} disabled={!webgpu && !realistic} className={button(realistic)}
                        onClick={() => s.applyPreset("realistic")}>
                    Realistic
                </button>
            </div>
            <p className="text-xs text-gray-400">
                Realistic adds studio lighting, reflections and a soft glow. Standard brings back the settings you had before it.
            </p>
            {!webgpu && (
                <p className="text-xs text-amber-300" data-testid="appearance-renderer-note">
                    {chosen
                        ? "WebGPU can't start here, so the view is drawn by three.js: Realistic and the settings under Effects have no effect."
                        : "The view is drawn by three.js. Realistic and the settings under Effects need the WebGPU renderer."}{" "}
                    {!chosen && (
                        <button type="button" data-option="use-webgpu" className={link} onClick={() => {
                            setRenderBackend("adacpp-native");
                            requestRender();
                        }}>
                            Use WebGPU
                        </button>
                    )}
                </p>
            )}
        </section>
    );
};

const EdgeOptions: React.FC<{webgpu: boolean}> = ({webgpu}) => {
    const {showEdges, setShowEdges, hideTessellationEdges, setHideTessellationEdges} = useOptionsStore();
    const {nativeEdgesShown, setNativeEdgesShown, nativeFeatureEdges, setNativeFeatureEdges} = usePerfStore();
    if (webgpu) {
        return (
            <>
                <Check id="native-edges" checked={nativeEdgesShown} onChange={setNativeEdgesShown} label="Show the model's edges" hint="Dark lines along boundaries and folds."/>
                <Check id="native-edges-load" checked={nativeFeatureEdges} onChange={setNativeFeatureEdges} label="Load edges with models"
                       hint="Off makes very large models faster to draw. Applies to the next model you load."/>
                {nativeFeatureEdges && nativeEdgesShown && <EdgeLodControls/>}
            </>
        );
    }
    return (
        <>
            <Check id="geometry-edges" checked={showEdges} label="Show the model's edges" hint="Dark lines along boundaries and folds."
                   onChange={(on) => {
                       setShowEdges(on);
                       refreshEdgeOverlays();
                   }}/>
            <Check id="hide-tessellation-edges" checked={hideTessellationEdges} label="Hide tessellation lines"
                   hint="Leaves out the grid of triangles on curved surfaces and keeps the real edges."
                   onChange={(on) => {
                       setHideTessellationEdges(on);
                       refreshEdgeOverlays();
                   }}/>
        </>
    );
};

const QualityOptions: React.FC<{webgpu: boolean}> = ({webgpu}) => {
    const {antialias, setAntialias, nativeMsaaWhileMoving, setNativeMsaaWhileMoving, pixelRatioCap, setPixelRatioCap} = usePerfStore();
    return (
        <>
            {webgpu
                ? <Check id="smooth-while-moving" checked={nativeMsaaWhileMoving} onChange={setNativeMsaaWhileMoving} label="Smooth edges while moving"
                         hint="A view at rest is always smoothed. Off draws faster while the camera moves."/>
                : <Check id="antialias" checked={antialias} onChange={setAntialias} label="Smooth edges" hint="Off draws faster. Reload the page to apply it."/>}
            <Row label={`Highest resolution ${pixelRatioCap.toFixed(2)}×`} hint="Above 1 is sharper on a high-resolution screen and slower to draw.">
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
                    className={slider}
                />
            </Row>
        </>
    );
};

const AppearanceOptions: React.FC = () => {
    const s = useAppearanceStore();
    const webgpu = useWebGpuView();
    const smoothBeams = usePerfStore((p) => p.solidsSmoothShading);
    const setSolidsSmoothShading = usePerfStore((p) => p.setSolidsSmoothShading);
    const percent = Math.round(s.ambientShare * 100);
    const effectsOff = webgpu ? undefined : WEBGPU_ONLY;
    const noExposure = s.toneMapping === "off" && !s.bloom;
    return (
        <div className="space-y-4">
            <Looks webgpu={webgpu}/>

            <Group title="Light" reset={{id: "light-reset", onClick: () => s.resetSome(LIGHT_SETTINGS), disabled: areDefault(LIGHT_SETTINGS, s)}}>
                <Row label={`Brightness ${s.brightness.toFixed(2)}`}>
                    <input
                        type="range"
                        data-option="brightness"
                        min={BRIGHTNESS_RANGE.min}
                        max={BRIGHTNESS_RANGE.max}
                        step={BRIGHTNESS_RANGE.step}
                        value={s.brightness}
                        onChange={(e) => s.setBrightness(Number(e.target.value))}
                        className={slider}
                    />
                </Row>
                <Row label={`Even light ${percent}%, from the camera ${100 - percent}%`} hint="More light from the camera shows shapes more clearly; more even light shows colours more clearly.">
                    <input
                        type="range"
                        data-option="light-balance"
                        min={0}
                        max={1}
                        step={0.01}
                        value={s.ambientShare}
                        onChange={(e) => s.setAmbientShare(Number(e.target.value))}
                        className={slider}
                    />
                </Row>
            </Group>

            <Group title="Colours" reset={{id: "colours-reset", onClick: () => s.resetSome(COLOUR_SETTINGS), disabled: areDefault(COLOUR_SETTINGS, s)}}>
                <Row label="Background">
                    <input type="color" data-option="background-colour" value={s.background} onChange={(e) => s.setBackground(e.target.value)} className={swatch}/>
                </Row>
                <Row label="Parts without a colour">
                    <input type="color" data-option="default-colour" value={s.defaultColor} onChange={(e) => s.setDefaultColor(e.target.value)} className={swatch}/>
                </Row>
            </Group>

            <Group title="Selection" reset={{id: "selection-colours-reset", onClick: s.resetSelectionColors, disabled: selectionColorsAreDefault(s)}}>
                <Row label="Fill">
                    <input type="color" data-option="selection-colour" value={s.selectionColor} onChange={(e) => s.setSelectionColor(e.target.value)} className={swatch}/>
                </Row>
                <Row label="Outline" hint="Drawn over whatever is in front of the selected part.">
                    <input
                        type="color"
                        data-option="selection-outline-colour"
                        value={s.selectionOutlineColor}
                        onChange={(e) => s.setSelectionOutlineColor(e.target.value)}
                        className={swatch}
                    />
                </Row>
            </Group>

            <Group title="Model edges">
                <EdgeOptions webgpu={webgpu}/>
            </Group>

            <Group title="Analysis results" reset={{id: "fea-edge-reset", onClick: () => s.resetSome(RESULT_SETTINGS), disabled: areDefault(RESULT_SETTINGS, s)}}>
                <Check id="shade-results" checked={s.shadeResults} onChange={s.setShadeResults} label="Shade results"
                       hint="On shows the shape. Off shows each colour exactly as in the legend."/>
                <Row label="Element edges">
                    <input type="color" data-option="fea-edge-colour" value={s.edgeColor} onChange={(e) => s.setEdgeColor(e.target.value)} className={swatch}/>
                </Row>
                <Row label={`Element edge brightness ${s.edgeBrightness.toFixed(2)}`}>
                    <input
                        type="range"
                        data-option="fea-edge-brightness"
                        min={EDGE_BRIGHTNESS_RANGE.min}
                        max={EDGE_BRIGHTNESS_RANGE.max}
                        step={EDGE_BRIGHTNESS_RANGE.step}
                        value={s.edgeBrightness}
                        onChange={(e) => s.setEdgeBrightness(Number(e.target.value))}
                        className={slider}
                    />
                </Row>
                <Check id="beam-solids-smooth" checked={smoothBeams} onChange={setSolidsSmoothShading} label="Smooth beam surfaces"
                       hint="Rounded beams look round instead of faceted. Applies to the next result you load." off={webgpu ? THREE_ONLY : undefined}/>
            </Group>

            <Group title="Effects" reset={{id: "effects-reset", onClick: () => s.resetSome(LOOK_SETTINGS), disabled: areDefault(LOOK_SETTINGS, s)}}
                   about={webgpu ? undefined : "Drawn by the WebGPU renderer only."}>
                <Check id="environment" checked={s.environment} onChange={s.setEnvironment} label="Studio lighting" off={effectsOff}
                       hint="Lights the model from a studio around it, with reflections that make metal look like metal."/>
                <Row label={`Studio light strength ${s.environmentIntensity.toFixed(2)}`}>
                    <input
                        type="range"
                        data-option="environment-intensity"
                        min={ENVIRONMENT_INTENSITY_RANGE.min}
                        max={ENVIRONMENT_INTENSITY_RANGE.max}
                        step={ENVIRONMENT_INTENSITY_RANGE.step}
                        value={s.environmentIntensity}
                        disabled={!webgpu || !s.environment}
                        onChange={(e) => s.setEnvironmentIntensity(Number(e.target.value))}
                        className={slider}
                    />
                </Row>
                <Row label={`Studio light direction ${Math.round(s.environmentRotation)}°`}>
                    <input
                        type="range"
                        data-option="environment-rotation"
                        min={ENVIRONMENT_ROTATION_RANGE.min}
                        max={ENVIRONMENT_ROTATION_RANGE.max}
                        step={ENVIRONMENT_ROTATION_RANGE.step}
                        value={s.environmentRotation}
                        disabled={!webgpu || !s.environment}
                        onChange={(e) => s.setEnvironmentRotation(Number(e.target.value))}
                        className={slider}
                    />
                </Row>
                <Check id="bloom" checked={s.bloom} onChange={s.setBloom} label="Glow (bloom)" off={effectsOff} hint="A soft halo around very bright parts, such as sparks and highlights."/>
                <Row label={`Glow strength ${s.bloomStrength.toFixed(2)}`}>
                    <input
                        type="range"
                        data-option="bloom-strength"
                        min={BLOOM_STRENGTH_RANGE.min}
                        max={BLOOM_STRENGTH_RANGE.max}
                        step={BLOOM_STRENGTH_RANGE.step}
                        value={s.bloomStrength}
                        disabled={!webgpu || !s.bloom}
                        onChange={(e) => s.setBloomStrength(Number(e.target.value))}
                        className={slider}
                    />
                </Row>
                <Row label="Bright areas (tone mapping)" off={effectsOff} hint="Neutral and Filmic keep detail in very bright areas. Filmic also adds contrast.">
                    <select
                        data-option="tone-mapping"
                        value={s.toneMapping}
                        disabled={!webgpu}
                        onChange={(e) => s.setToneMapping(e.target.value as ToneMappingSetting)}
                        className="shrink-0 rounded-sm border border-gray-600 bg-transparent px-1 no-drag disabled:opacity-50"
                    >
                        {TONE_MAPPINGS.map((m) => (
                            <option key={m} value={m} className="bg-gray-800">
                                {m === "off" ? "Off" : m === "aces" ? "Filmic (ACES)" : "Neutral"}
                            </option>
                        ))}
                    </select>
                </Row>
                <Row label={`Exposure ${s.exposure.toFixed(2)}`} hint={webgpu && noExposure ? "Needs the glow, or Neutral or Filmic above." : undefined}>
                    <input
                        type="range"
                        data-option="exposure"
                        min={EXPOSURE_RANGE.min}
                        max={EXPOSURE_RANGE.max}
                        step={EXPOSURE_RANGE.step}
                        value={s.exposure}
                        disabled={!webgpu || noExposure}
                        onChange={(e) => s.setExposure(Number(e.target.value))}
                        className={slider}
                    />
                </Row>
            </Group>

            <Group title="Points">
                <PointSizeOptions/>
            </Group>

            <Group title="Sharpness">
                <QualityOptions webgpu={webgpu}/>
            </Group>

            <div className="flex items-center justify-between gap-3 border-t border-gray-700 pt-3">
                <span className="text-xs text-gray-400">
                    Back to the defaults for light, colours, selection, analysis results and effects.
                </span>
                <button type="button" data-option="appearance-reset" onClick={s.reset} disabled={appearanceIsDefault(s)}
                        className="shrink-0 text-blue-400 hover:text-blue-300 cursor-pointer disabled:opacity-50 disabled:cursor-default"
                        title={`Brightness ${APPEARANCE_DEFAULTS.brightness.toFixed(2)}, background ${APPEARANCE_DEFAULTS.background}, results shaded, effects off`}>
                    Reset all
                </button>
            </div>
        </div>
    );
};

export default AppearanceOptions;
