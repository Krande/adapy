import React, {useEffect, useState} from "react";

import {stopRecording} from "@/utils/feedback/recording";
import {useRecording} from "@/utils/feedback/recordingState";

// While the Feedback panel's "Record" is on: a small bar over the viewer with the time and Stop.
// Stopping reopens the panel with the recording attached (`@/utils/feedback/recording`).

export function elapsedLabel(ms: number): string {
    const s = Math.max(0, Math.floor(ms / 1000));
    return `${Math.floor(s / 60)}:${String(s % 60).padStart(2, "0")}`;
}

export const RecordingIndicator: React.FC = () => {
    const rec = useRecording();
    const [now, setNow] = useState(() => Date.now());
    useEffect(() => {
        if (!rec.active) return;
        const t = window.setInterval(() => setNow(Date.now()), 1000);
        return () => window.clearInterval(t);
    }, [rec.active]);
    if (!rec.active || rec.startedAt === null) return null;
    return (
        <div
            className="fixed left-1/2 top-3 z-[66] flex -translate-x-1/2 items-center gap-3 rounded-full bg-gray-900/95 px-3 py-1 text-xs text-gray-100 shadow-lg ring-1 ring-red-700"
            role="status"
            data-feedback-recording-bar=""
        >
            <span aria-hidden="true" className="inline-block h-2.5 w-2.5 animate-pulse rounded-full bg-red-500" />
            <span>
                Recording {rec.screen ? "the viewer and your screen" : "what you do in the viewer"} · {elapsedLabel(now - rec.startedAt)} · {rec.events} event
                {rec.events === 1 ? "" : "s"}
            </span>
            <button type="button" className="rounded-full bg-red-700 px-2 py-0.5 text-white hover:bg-red-600" onClick={() => void stopRecording()}>
                Stop
            </button>
        </div>
    );
};
