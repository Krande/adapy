// A time history's steps on the animation timeline editor (components/timeline/TimelineEditor.tsx),
// in the Simulation panel's result controls: one read-only row of keys, a key per stored step at its
// time, the playhead at the shown step. A click or a drag along the ruler, or a double-click on a
// key, shows the step nearest that time. The FEA result playback is not on the playback clock, so
// the editor is given the steps' own time axis (`duration` / `time` / `onSeek`) rather than the clock's.

import React, {useMemo} from "react";

import TimelineEditor from "@/components/timeline/TimelineEditor";
import type {TimelineTrackSpec} from "@/state/animation/timelineStore";

/** The steps as a timeline track (its keys' ids are the step indices), the axis' length, and the
 *  step nearest a time. Pure, for tests. */
export function feaStepTimeline(stepValues: readonly number[]): {track: TimelineTrackSpec; duration: number; nearestStep: (t: number) => number} {
    const times = stepValues.map((v, i) => (Number.isFinite(v) ? v : i));
    const t0 = times.length ? Math.min(...times) : 0;
    // The axis starts at 0: a history that starts later is shifted to start there.
    const keys = times.map((t, i) => ({id: String(i), t: t - t0, label: `Step ${i + 1}: t = ${t}`}));
    const duration = keys.length ? Math.max(...keys.map((k) => k.t)) : 0;
    const nearestStep = (t: number): number => {
        let best = 0;
        for (let i = 1; i < keys.length; i++) if (Math.abs(keys[i].t - t) < Math.abs(keys[best].t - t)) best = i;
        return best;
    };
    return {track: {id: "fea:steps", label: "Result steps", group: "FEA", color: "#60a5fa", keys}, duration, nearestStep};
}

export const FeaResultTimeline: React.FC<{stepValues: readonly number[]; stepIndex: number; onStep: (index: number) => void}> = ({stepValues, stepIndex, onStep}) => {
    const {track, duration, nearestStep} = useMemo(() => feaStepTimeline(stepValues), [stepValues]);
    const spec = useMemo(() => ({...track, activateKey: (id: string) => onStep(Number(id))}), [track, onStep]);
    const tracks = useMemo(() => [spec], [spec]);
    if (!track.keys.length) return null;
    return (
        <TimelineEditor
            className="w-full rounded border border-gray-700 bg-gray-900"
            tracks={tracks}
            duration={duration}
            time={track.keys[Math.min(stepIndex, track.keys.length - 1)]?.t ?? 0}
            onSeek={(t) => onStep(nearestStep(t))}
            labelWidth={96}
        />
    );
};

export default FeaResultTimeline;
