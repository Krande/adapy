// Whether "Capture window" of the Feedback panel is under way, and the picture it took, as a tiny
// external store with no dependencies: the dialog host follows it without loading the capture
// (`./windowCapture`).

import {useSyncExternalStore} from "react";

export interface WindowCaptureState {
    /** The browser shares a window and the bar asks for the moment. */
    active: boolean;
    /** Seconds until the picture; null while no countdown runs. */
    countdown: number | null;
    /** The picture is being taken: nothing of the capture itself may be on screen. */
    taking: boolean;
    /** The picture (a PNG data URL), until the panel has it. */
    picture: string | null;
    /** Why there is no picture, for the panel to say. */
    problem: string | null;
}

export const NO_WINDOW_CAPTURE: WindowCaptureState = {active: false, countdown: null, taking: false, picture: null, problem: null};

let state = NO_WINDOW_CAPTURE;
const listeners = new Set<() => void>();

export function setWindowCaptureState(next: Partial<WindowCaptureState>): void {
    state = {...state, ...next};
    for (const l of [...listeners]) l();
}

export function windowCaptureState(): WindowCaptureState {
    return state;
}

export function useWindowCapture(): WindowCaptureState {
    return useSyncExternalStore(
        (cb) => {
            listeners.add(cb);
            return () => listeners.delete(cb);
        },
        () => state,
        () => state,
    );
}

/** Can this browser share a window at all (phones cannot). */
export function canCaptureWindow(): boolean {
    return typeof navigator !== "undefined" && typeof navigator.mediaDevices?.getDisplayMedia === "function";
}
