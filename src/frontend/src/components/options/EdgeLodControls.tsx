// How the three.js-free viewport draws feature edges, applied live, so their cost and look can be compared on
// the model in hand (the stats panel's Record notes the setting). Shared by Settings > Appearance and the stats
// panel's knobs. No three.js here: the stats panel is part of the three.js-free viewport.
import React from "react";
import {EDGE_LOD_PLAIN, EDGE_LOD_PX_DEFAULT, NATIVE_MSAA_CHOICES, nativeMsaaChoice, usePerfStore} from "@/state/perfStore";
import {LOADING_SCREEN_MIN_MODELS, type LoadingScreenMode} from "@/state/bulkLoadStore";

export const EdgeLodControls: React.FC<{compact?: boolean}> = ({compact}) => {
    const lod = usePerfStore((s) => s.nativeEdgeLodPx);
    const setLod = usePerfStore((s) => s.setNativeEdgeLodPx);
    const minFace = usePerfStore((s) => s.nativeEdgeMinFacePx);
    const setMinFace = usePerfStore((s) => s.setNativeEdgeMinFacePx);
    const mode = lod === 0 ? "exact" : lod >= EDGE_LOD_PLAIN ? "plain" : "lod";
    const input = "bg-gray-700 text-white text-xs rounded-sm px-1 py-0.5 w-14";
    return (
        <div className={compact ? "space-y-1 pl-1" : "space-y-1 pl-6"}>
            <div className="flex items-center gap-2">
                <span className={compact ? "w-20 shrink-0" : "shrink-0"}>Edge drawing</span>
                <select
                    value={mode}
                    onChange={(e) => setLod(e.target.value === "exact" ? 0 : e.target.value === "plain" ? EDGE_LOD_PLAIN : EDGE_LOD_PX_DEFAULT)}
                    className="bg-gray-700 text-white text-xs rounded-sm px-1 py-0.5 flex-1 min-w-0"
                    data-testid="perf-edge-mode"
                >
                    <option value="lod">Exact near, plain far</option>
                    <option value="exact">Exact everywhere</option>
                    <option value="plain">Plain lines everywhere</option>
                </select>
            </div>
            {mode === "lod" && (
                <label className="flex items-center gap-2">
                    <span className={compact ? "w-20 shrink-0" : "shrink-0"}>{compact ? "Plain below" : "Plain lines where parts are smaller than"}</span>
                    <input type="number" min={1} step={4} value={lod} className={input}
                           onChange={(e) => setLod(Number(e.target.value))}/>
                    <span>px</span>
                </label>
            )}
            <label className="flex items-center gap-2">
                <span className={compact ? "w-20 shrink-0" : "shrink-0"}>{compact ? "Fade under" : "Fade out on faces smaller than"}</span>
                <input type="number" min={0} step={0.5} value={minFace} className={input}
                       onChange={(e) => setMinFace(Number(e.target.value))} data-testid="perf-edge-min-face"/>
                <span>{compact ? "px (0: off)" : "px (0: never)"}</span>
            </label>
            {!compact && (
                <div className="text-xs text-gray-400">
                    Exact edges sit at their faces' depth, so they never show through thin plates, and cost more to draw
                    than plain lines, which can bleed through at grazing angles. Far away, edges switch to plain lines,
                    and they fade out as their faces get small on screen.
                </div>
            )}
        </div>
    );
};

/** When the three.js-free viewport smooths edges; the caller brings the label and shows the choice's hint. */
export const EdgeSmoothingSelect: React.FC<{className: string}> = ({className}) => {
    const msaa = usePerfStore((s) => s.nativeMsaa);
    const setNativeMsaa = usePerfStore((s) => s.setNativeMsaa);
    return (
        <select value={msaa} onChange={(e) => setNativeMsaa(nativeMsaaChoice(e.target.value).value)} className={className} data-option="edge-smoothing">
            {NATIVE_MSAA_CHOICES.map((c) => (
                <option key={c.value} value={c.value} title={c.hint} className="bg-gray-800">{c.label}</option>
            ))}
        </select>
    );
};

/** When a bulk load covers the view with its loading screen (viewport/native/BulkLoadScreen.tsx). */
export const LoadingScreenSelect: React.FC = () => {
    const mode = usePerfStore((s) => s.loadingScreen);
    const setMode = usePerfStore((s) => s.setLoadingScreen);
    return (
        <div className="flex items-center gap-2 pl-1">
            <span className="w-20 shrink-0">Loading screen</span>
            <select
                value={mode}
                onChange={(e) => setMode(e.target.value as LoadingScreenMode)}
                className="bg-gray-700 text-white text-xs rounded-sm px-1 py-0.5 flex-1 min-w-0"
                data-testid="perf-loading-screen"
                title="Covers the view during a bulk load, which then draws nothing until the load ends"
            >
                <option value="large">{LOADING_SCREEN_MIN_MODELS}+ models</option>
                <option value="always">Every bulk load</option>
                <option value="never">Never</option>
            </select>
        </div>
    );
};
