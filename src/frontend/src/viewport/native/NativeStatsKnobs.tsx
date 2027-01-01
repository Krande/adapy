// The knobs of the three.js-free viewport's stats panel (NativeStats.tsx).
import React from "react";
import {EdgeLodControls, EdgeSmoothingSelect, LoadingScreenSelect} from "@/components/options/EdgeLodControls";
import {useCameraControlsStore} from "@/state/cameraControlsStore";
import {nativeMsaaChoice, usePerfStore} from "@/state/perfStore";

const Check: React.FC<{checked: boolean; onChange: (v: boolean) => void; title: string; hint?: string; testId?: string}> = ({checked, onChange, title, hint, testId}) => (
    <label className="flex items-center gap-1.5" title={hint}>
        <input type="checkbox" checked={checked} onChange={(e) => onChange(e.target.checked)} data-testid={testId}/>
        <span>{title}</span>
    </label>
);

/** The settings this viewport reads, at hand while watching what they cost: every one applies live, except
 *  loading feature edges at all, which takes the next loaded model. The same settings as Options > Performance
 *  and Options > Camera; changed here, they are changed there. */
export const Knobs: React.FC = () => {
    const p = usePerfStore();
    const damping = useCameraControlsStore((s) => s.mapping.damping);
    const setDamping = useCameraControlsStore((s) => s.setCameraDamping);
    const smoothing = nativeMsaaChoice(p.nativeMsaa);
    const dpr = globalThis.devicePixelRatio || 1;
    return (
        <div className="space-y-1 font-sans" data-testid="native-stats-knobs">
            <div className="text-gray-400">Edges</div>
            <Check checked={p.nativeEdgesShown} onChange={p.setNativeEdgesShown} title="Draw edges" testId="knob-edges-shown"
                   hint="Live: hidden edges are dropped by the GPU's culling and cost nothing"/>
            <Check checked={p.nativeFeatureEdges} onChange={p.setNativeFeatureEdges} title="Load edges (next model)"
                   hint="Whether a model is loaded with its feature edges at all: takes the next loaded model"/>
            {p.nativeEdgesShown && <EdgeLodControls compact/>}
            <div className="pt-1 text-gray-400">Culling</div>
            <div className="flex flex-wrap gap-x-3 gap-y-0.5">
                <Check checked={p.adacppFrustumCull} onChange={p.setAdacppFrustumCull} title="Frustum"/>
                <Check checked={p.adacppConeCull} onChange={p.setAdacppConeCull} title="Back-face cone"/>
                <Check checked={p.adacppOcclusionCull} onChange={p.setAdacppOcclusionCull} title="Occlusion"/>
            </div>
            <div className="pt-1 text-gray-400">Resolution</div>
            <label className="flex items-center gap-2">
                <input type="range" min={0.5} max={2} step={0.25} value={p.pixelRatioCap} className="flex-1 min-w-0"
                       onChange={(e) => p.setPixelRatioCap(parseFloat(e.target.value))} data-testid="knob-pixel-ratio"/>
                <span className="font-mono w-24 text-right">cap {p.pixelRatioCap.toFixed(2)} · {Math.min(dpr, p.pixelRatioCap).toFixed(2)}×</span>
            </label>
            <label className="block" title={smoothing.hint}>
                <span className="flex items-center gap-2">
                    <span className="shrink-0">Edge smoothing (MSAA)</span>
                    <EdgeSmoothingSelect className="bg-gray-700 text-white text-xs rounded-sm px-1 py-0.5 flex-1 min-w-0"/>
                </span>
                <span className="block text-gray-400">{smoothing.hint}</span>
            </label>
            <label className="flex items-center gap-2" title="Frames allowed to queue on the GPU: 1 is the least lag; 2 keeps the GPU busy, more fps when a frame takes longer than one screen refresh, for at most one frame more lag">
                <span className="w-20 shrink-0">GPU queue</span>
                <select value={p.nativeFramesInFlight} onChange={(e) => p.setNativeFramesInFlight(Number(e.target.value))}
                        className="bg-gray-700 text-white text-xs rounded-sm px-1 py-0.5 flex-1 min-w-0" data-testid="knob-frames-in-flight">
                    <option value={1}>1 frame (least lag)</option>
                    <option value={2}>2 frames (more fps)</option>
                    <option value={3}>3 frames</option>
                </select>
            </label>
            <div className="pt-1 text-gray-400">Camera</div>
            <Check checked={damping} onChange={setDamping} title="Glide after release"
                   hint="The camera follows the pointer exactly while held; this keeps it coasting for a moment after letting go"/>
            <div className="pt-1 text-gray-400">Loading</div>
            <LoadingScreenSelect/>
        </div>
    );
};
