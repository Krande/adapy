// A measurement of what both viewports cost (Options > Performance > "Measure both views"): under way, its result,
// or why it ended. Kept here and not in the panel, which may close meanwhile. The measuring itself
// (utils/viewCost) is loaded when one starts; nothing runs before.
import {create} from "zustand";

import type {BothViews} from "@/utils/viewCost/types";
import type {ViewportKind} from "@/viewport/api/viewportApi";

export interface ViewCostProgress {
    view: ViewportKind;
    /** 1 of 2, or of the one view there is to measure. */
    step: number;
    steps: number;
    /** What is being measured or waited for, in words. */
    part: string;
}

interface ViewCostState {
    /** Set while a measurement runs, until everything is put back. */
    progress: ViewCostProgress | null;
    /** It was told to stop and is putting things back. */
    stopping: boolean;
    result: BothViews | null;
    /** Why there is no result, or what could not be put back: sentences for the user. */
    notice: string | null;
}

/** Left by a measurement for as long as it runs: a page that finds it was reloaded in the middle of one. */
const MARKER = "ada-view-cost-running";
export const INTERRUPTED = "The measurement was interrupted. Your view is unchanged.";

const session = (): Storage | null => {
    try {
        return globalThis.sessionStorage ?? null;
    } catch {
        return null; // storage refused
    }
};

export function markViewCostRunning(running: boolean): void {
    try {
        if (running) session()?.setItem(MARKER, "1");
        else session()?.removeItem(MARKER);
    } catch {
        // Without it a reload says nothing; the view is the user's all the same.
    }
}

function interruptedBefore(): boolean {
    const found = session()?.getItem(MARKER) === "1";
    if (found) markViewCostRunning(false);
    return found;
}

export const useViewCostStore = create<ViewCostState>(() => ({
    progress: null,
    stopping: false,
    result: null,
    notice: interruptedBefore() ? INTERRUPTED : null,
}));

let running: AbortController | null = null;

/** Measure the view on screen, then the other one, and go back. Does nothing while one runs. */
export async function startViewCost(view: ViewportKind): Promise<void> {
    if (running) return;
    const controller = (running = new AbortController());
    useViewCostStore.setState({progress: {view, step: 1, steps: 2, part: "Starting"}, stopping: false, result: null, notice: null});
    try {
        const {measureBothViews} = await import("@/utils/viewCost/runBothViews");
        const {result, notice} = await measureBothViews(controller, (progress) => useViewCostStore.setState({progress}));
        useViewCostStore.setState({result, notice});
    } catch (err) {
        // Its message may name a file or a server: it stays out of the text, and out of the console.
        console.error(`The measurement of both views failed (${err instanceof Error ? err.name : "unknown error"}).`);
        useViewCostStore.setState({notice: "The measurement could not be made."});
    } finally {
        running = null;
        useViewCostStore.setState({progress: null, stopping: false});
    }
}

/** Stop the measurement; everything is put back before `progress` ends. */
export function cancelViewCost(): void {
    if (!running || running.signal.aborted) return;
    useViewCostStore.setState({stopping: true});
    running.abort("Cancelled. Your view is unchanged.");
}
