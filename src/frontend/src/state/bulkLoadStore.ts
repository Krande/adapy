// Whether a bulk load (utils/scene/loadingView.ts `beginBulkLoad`) is running, for the panels -- and, for a
// load that says how many models it brings, how far it has got, for the loading screen
// (viewport/native/BulkLoadScreen.tsx).
//
// The session itself lives with the camera code, which imports three.js and is not something a
// panel can subscribe to. A panel that redraws per loaded model -- the Scene tree builds a row
// object for every node of every model each time its data changes -- reads this to do that work
// a few times during a load of many models instead of once per model. Such a panel selects
// `active` alone: the counts change once per model.
import {create} from "zustand";

export interface BulkLoadInfo {
    /** How many models the load brings: 0 when the caller cannot say (then there is no loading screen). */
    total: number;
    /** What is loading, as the screen names it. */
    label: string;
    /** The operation the load runs under, which the screen's Cancel stops (services/operationTracking). */
    opKey: string | null;
}

interface BulkLoadState extends BulkLoadInfo {
    active: boolean;
    /** Models in the scene, and models that failed or had nothing to draw: the screen's progress. */
    done: number;
    failed: number;
    startedAt: number;
    /** The user put the loading screen away for this load ("Show view"). */
    dismissed: boolean;
}

const IDLE: Omit<BulkLoadState, "active"> = {total: 0, label: "", opKey: null, done: 0, failed: 0, startedAt: 0, dismissed: false};

export const useBulkLoadStore = create<BulkLoadState>(() => ({active: false, ...IDLE}));

/** A bulk load started (with what it brings, when the caller knows) or ended. Starting one while another
 *  runs -- a second load taking the session over -- takes its counts when it says what it brings, and
 *  otherwise leaves the first one's. */
export function setBulkLoadActive(active: boolean, info?: BulkLoadInfo): void {
    const s = useBulkLoadStore.getState();
    if (!active) {
        if (s.active) useBulkLoadStore.setState({active: false, ...IDLE});
        return;
    }
    if (info && info.total > 0) useBulkLoadStore.setState({active: true, ...IDLE, ...info, startedAt: performance.now()});
    else if (!s.active) useBulkLoadStore.setState({active: true, ...IDLE, startedAt: performance.now()});
}

/** One model of the running bulk load went in (`ok`), or failed or had nothing to draw. */
export function noteBulkLoadStep(ok: boolean): void {
    const s = useBulkLoadStore.getState();
    if (!s.active || s.total <= 0) return;
    useBulkLoadStore.setState(ok ? {done: s.done + 1} : {failed: s.failed + 1});
}

/** Put the loading screen away until the next bulk load. */
export function dismissBulkLoadScreen(): void {
    if (useBulkLoadStore.getState().active) useBulkLoadStore.setState({dismissed: true});
}

export type LoadingScreenMode = "large" | "always" | "never";

/** The fewest models a load has for the loading screen to come up by itself ("large" loads). */
export const LOADING_SCREEN_MIN_MODELS = 20;

/** Whether the loading screen is up for the load in `s`, under the user's choice. */
export function loadingScreenShown(s: Pick<BulkLoadState, "active" | "total" | "dismissed">, mode: LoadingScreenMode): boolean {
    if (!s.active || s.dismissed || s.total <= 0 || mode === "never") return false;
    return mode === "always" || s.total >= LOADING_SCREEN_MIN_MODELS;
}
