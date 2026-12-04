// The Timeline panel's Sequence bar: record an animated sequence (the modelling steps and the camera
// as they happen), then scrub it, play it, save it to the scope's storage (`animated-sequences/`),
// open one stored there or from a file, download it, close it (state/animation/sequences.ts).

import React, {useEffect, useState, useSyncExternalStore} from "react";

import {
    closeSequence,
    downloadSequence,
    listSequences,
    openStoredSequence,
    pickSequenceFile,
    recordingProgress,
    saveSequence,
    startSequenceRecording,
    stopSequenceRecording,
    useSequences,
} from "@/state/animation/sequences";

const BTN = "shrink-0 rounded px-1.5 py-0.5 text-xs bg-gray-700 hover:bg-gray-600 disabled:opacity-40 disabled:hover:bg-gray-700";
const SELECT = "shrink-0 rounded bg-gray-800 px-1 py-0.5 text-xs text-gray-100 border border-gray-600";

/** Seconds as m:ss. */
const clock = (s: number) => `${Math.floor(s / 60)}:${String(Math.floor(s % 60)).padStart(2, "0")}`;

/** Re-renders once a second while recording, for the readout. */
function useTick(on: boolean): number {
    const [n, setN] = useState(0);
    useEffect(() => {
        if (!on) return;
        const id = setInterval(() => setN((v) => v + 1), 500);
        return () => clearInterval(id);
    }, [on]);
    return n;
}

const SequenceBar: React.FC = () => {
    const s = useSyncExternalStore(useSequences.subscribe, useSequences.getState, useSequences.getState);
    const [name, setName] = useState("Animated sequence");
    const [choice, setChoice] = useState("");
    useTick(s.recording !== null);
    useEffect(() => void listSequences(), []);
    const progress = s.recording ? recordingProgress() : null;
    return (
        <section className="flex flex-wrap items-center gap-1 rounded border border-gray-700 px-1 py-0.5" data-sequence-bar="true">
            <span className="font-semibold">Sequence</span>
            <input
                className="w-40 rounded bg-gray-800 px-1 text-gray-100"
                aria-label="Sequence name"
                value={s.loaded && !s.recording ? s.loaded.name : name}
                onChange={(e) => setName(e.target.value)}
                disabled={!!s.loaded && !s.recording}
            />
            {s.recording ? (
                <button type="button" className="shrink-0 rounded bg-red-700 px-1.5 py-0.5 text-xs hover:bg-red-600" data-sequence-stop="true" onClick={() => stopSequenceRecording()}>
                    ■ Stop {progress ? `${clock(progress.seconds)} · ${progress.steps} steps` : ""}
                </button>
            ) : (
                <button
                    type="button"
                    className={BTN}
                    title="Record a sequence: from now on every modelling step and the camera are recorded, until Stop"
                    data-sequence-record="true"
                    onClick={() => startSequenceRecording(name)}
                >
                    ● Record sequence
                </button>
            )}
            {s.loaded && !s.recording && (
                <>
                    <span className="text-gray-400" title={s.loaded.key ?? "not saved"}>
                        {clock(s.loaded.duration)}
                        {s.loaded.key ? " · saved" : " · not saved"}
                    </span>
                    <button type="button" className={BTN} title="Store it in the scope (animated-sequences/)" data-sequence-save="true" disabled={!!s.busy} onClick={() => void saveSequence(s.loaded?.name)}>
                        Save
                    </button>
                    <button type="button" className={BTN} title="Save it as a JSON file" onClick={() => downloadSequence()}>
                        ⤓
                    </button>
                    <button type="button" className={BTN} title="Close the sequence: its camera and tracks go, your own model and view come back" data-sequence-close="true" onClick={() => closeSequence()}>
                        ✕
                    </button>
                </>
            )}
            <select
                className={SELECT}
                aria-label="Stored sequences"
                value={choice}
                onFocus={() => void listSequences()}
                onChange={(e) => {
                    setChoice(e.target.value);
                    if (e.target.value) void openStoredSequence(e.target.value);
                }}
                disabled={!!s.recording}
            >
                <option value="">Open stored…</option>
                {s.stored.map((f) => (
                    <option key={f.key} value={f.key}>
                        {f.name}
                    </option>
                ))}
            </select>
            <button type="button" className={BTN} title="Open a sequence from a JSON file" disabled={!!s.recording} onClick={() => void pickSequenceFile()}>
                Open file…
            </button>
            {s.busy && <span className="text-gray-400">{s.busy}</span>}
            {s.error && <span className="text-red-400">{s.error}</span>}
        </section>
    );
};

export default SequenceBar;
