// Whether the Feedback panel's "Record" is on, as a tiny external store with no dependencies: the
// dialog host and the status bar follow it without loading the recorder (`./recording`).

import {useSyncExternalStore} from "react";

export interface RecordingState {
    active: boolean;
    startedAt: number | null;
    /** A screen recording runs too. */
    screen: boolean;
    events: number;
}

let state: RecordingState = {active: false, startedAt: null, screen: false, events: 0};
const listeners = new Set<() => void>();

export function setRecordingState(next: Partial<RecordingState>): void {
    state = {...state, ...next};
    for (const l of listeners) l();
}

export function recordingState(): RecordingState {
    return state;
}

export function useRecording(): RecordingState {
    return useSyncExternalStore(
        (cb) => {
            listeners.add(cb);
            return () => listeners.delete(cb);
        },
        () => state,
        () => state,
    );
}
