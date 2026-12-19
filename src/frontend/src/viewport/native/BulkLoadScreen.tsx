// The loading screen of a large bulk load (state/bulkLoadStore): over the WebGPU view, with the load's
// progress, while the view draws nothing (`NativeScene.paused`) so the main thread and the GPU go to the
// load. Up for loads of LOADING_SCREEN_MIN_MODELS models or more by default (Options > Performance:
// every bulk load, or never). "Show view" puts it away for this load, the models then arriving on screen
// as before; Cancel stops the load. No three.js here.
import React from "react";
import {dismissBulkLoadScreen, loadingScreenShown, useBulkLoadStore} from "@/state/bulkLoadStore";
import {usePerfStore} from "@/state/perfStore";
import {cancelOperation} from "@/services/operationTracking";
import type {NativeScene} from "./nativeScene";

const seconds = (ms: number) => {
    const s = Math.max(0, Math.round(ms / 1000));
    return s >= 60 ? `${Math.floor(s / 60)} min ${s % 60} s` : `${s} s`;
};

export const BulkLoadScreen: React.FC<{scene: NativeScene}> = ({scene}) => {
    const mode = usePerfStore((s) => s.loadingScreen);
    const load = useBulkLoadStore();
    const shown = loadingScreenShown(load, mode);
    // The elapsed time ticks on its own, between models too.
    const [now, setNow] = React.useState(() => performance.now());

    React.useEffect(() => {
        scene.paused = shown;
        return () => {
            scene.paused = false;
        };
    }, [scene, shown]);

    React.useEffect(() => {
        if (!shown) return;
        const timer = setInterval(() => setNow(performance.now()), 1000);
        return () => clearInterval(timer);
    }, [shown]);

    if (!shown) return null;
    const settled = load.done + load.failed;
    const fraction = load.total > 0 ? Math.min(1, settled / load.total) : 0;
    const elapsed = now - load.startedAt;
    // From the rate so far, once a few models are in.
    const left = settled >= 3 && settled < load.total ? (elapsed / settled) * (load.total - settled) : null;
    const btn = "rounded-sm px-3 py-1 text-sm";
    return (
        <div
            className="absolute inset-0 z-[2] flex items-center justify-center bg-gray-900/90 text-gray-100"
            data-testid="bulk-load-screen"
            role="status"
            aria-live="polite"
        >
            <div className="w-[min(420px,calc(100%-32px))] space-y-3">
                <div className="text-base">Loading {load.label}</div>
                <div className="h-2 w-full overflow-hidden rounded-sm bg-gray-700">
                    <div className="h-full bg-sky-400 transition-[width] duration-300" style={{width: `${(fraction * 100).toFixed(1)}%`}}/>
                </div>
                <div className="flex justify-between text-xs text-gray-300">
                    <span>
                        {settled} of {load.total}
                        {load.failed > 0 && <span className="text-amber-300"> · {load.failed} failed</span>}
                    </span>
                    <span>{seconds(elapsed)}{left !== null && ` · about ${seconds(left)} left`}</span>
                </div>
                <div className="text-xs text-gray-400">
                    The view is paused so the load has the browser to itself. It comes back when the load ends.
                </div>
                <div className="flex gap-2">
                    <button type="button" className={`${btn} bg-gray-700 hover:bg-gray-600`} onClick={dismissBulkLoadScreen}
                            data-testid="bulk-load-show-view">Show view</button>
                    {load.opKey && (
                        <button type="button" className={`${btn} bg-gray-700 text-red-300 hover:bg-gray-600`}
                                onClick={() => load.opKey && cancelOperation(load.opKey)} data-testid="bulk-load-cancel">Cancel</button>
                    )}
                </div>
            </div>
        </div>
    );
};
