import React from "react";

import {cancelViewCost, INTERRUPTED, startViewCost, useViewCostStore} from "@/state/viewCostStore";
import {onMeasurableChange, whyNotMeasure} from "@/utils/viewCost/canMeasure";
import {VIEW_NAMES} from "@/utils/viewCost/types";
import {activeViewport} from "@/viewport/api/viewportApi";

const MeasureResult = React.lazy(() => import("./MeasureResult"));

// 44 px high: pressed with a finger too.
export const measureButton = "min-h-11 rounded-sm bg-gray-700 px-3 py-2 text-sm text-white hover:bg-gray-600 cursor-pointer disabled:cursor-default disabled:opacity-50 no-drag";

/** "Measure both views": what the open model costs to draw in either renderer, side by side. */
const MeasureViews: React.FC = () => {
    const {progress, stopping, result, notice} = useViewCostStore();
    const why = React.useSyncExternalStore(onMeasurableChange, whyNotMeasure, whyNotMeasure);
    const start = () => {
        const view = activeViewport()?.kind;
        if (view) void startViewCost(view);
    };
    if (progress) {
        return (
            <div className="space-y-2" data-testid="measure-views">
                <div role="status" aria-live="polite" className="text-xs text-gray-300">
                    <div>View {progress.step} of {progress.steps}: {VIEW_NAMES[progress.view]}</div>
                    <div>{progress.part}…</div>
                </div>
                <button type="button" className={measureButton} disabled={stopping} onClick={cancelViewCost}>
                    {stopping ? "Stopping…" : "Cancel"}
                </button>
            </div>
        );
    }
    return (
        <div className="space-y-2" data-testid="measure-views">
            {notice && <div role="status" className="text-xs text-amber-300">{notice}</div>}
            <button type="button" className={measureButton} disabled={why !== null} aria-describedby="measure-views-about" onClick={start}>
                {result || notice === INTERRUPTED ? "Measure both views again" : "Measure both views"}
            </button>
            <div id="measure-views-about" className="text-xs text-gray-400">
                {why ?? "Takes about a minute, longer for a large model or when drawn in software. The view turns by itself, and the model is loaded into the other renderer and back. Your view, hidden parts, colours, selection and measurements come back; the undo history doesn't. If anything else on screen would change, such as a moved model going back, only this view is measured."}
            </div>
            {result && (
                <React.Suspense fallback={null}>
                    <MeasureResult result={result}/>
                </React.Suspense>
            )}
        </div>
    );
};

export default MeasureViews;
