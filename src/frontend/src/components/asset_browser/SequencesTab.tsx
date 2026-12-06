// The Scene panel's Sequences tab: the animated sequences of the scope you are working in (its
// `animated-sequences/` folder), refreshed when the scope changes or one is saved. A row is a
// sequence: its name, length, how many steps and camera keys it holds, when it was last saved; ▶
// plays it from its start (the model as it was then; ■ again pauses it, and one plays at a time),
// double-click or ✎ Timeline opens it on the timeline editor (the Timeline panel), and it can be
// renamed, downloaded as JSON and deleted. Above the list: record a new sequence (with the camera
// recording's settings: rate, smoothing, tolerance) and import one from a JSON file. The sequence on
// the clock is summed up under it: back to start, play, save, save as, download, close, and each
// track's steps (a click goes to its time, ✕ deletes it; one undo step each, as on the timeline).
// State and actions: state/animation/sequences.ts.

import React, {useEffect, useState, useSyncExternalStore} from "react";

import {playbackClock} from "@/state/playbackClock";
import {preciseClockText} from "@/state/playbackTimeline";
import {setRecordSettings, useSceneCameras} from "@/state/animation/sceneCameras";
import {sequenceSummary, type SequenceSummary} from "@/state/animation/sequenceEdits";
import {
    backToStart,
    closeSequence,
    deleteSequenceSteps,
    deleteStoredSequence,
    downloadSequence,
    downloadStored,
    editStoredInTimeline,
    isPlayingStored,
    listSequences,
    loadedSequence,
    pickSequenceFile,
    recordingProgress,
    renameStoredSequence,
    saveSequence,
    saveSequenceAs,
    sequenceNameRefusal,
    sequenceWriteRefusal,
    startSequenceRecording,
    stopSequenceRecording,
    storedSequenceSummary,
    togglePlayStored,
    useSequences,
    watchScopeSequences,
} from "@/state/animation/sequences";

const BTN = "shrink-0 rounded px-1.5 py-0.5 text-xs bg-gray-700 hover:bg-gray-600 disabled:opacity-40 disabled:hover:bg-gray-700";
const ICON = "shrink-0 rounded px-1 text-xs text-gray-300 hover:bg-white/10 disabled:opacity-40";
const NUM = "w-12 rounded bg-gray-800 px-1 text-gray-100";

const mmss = (s: number) => `${Math.floor(s / 60)}:${String(Math.floor(s % 60)).padStart(2, "0")}`;
const useClock = () => useSyncExternalStore(playbackClock.subscribe, () => playbackClock.state(), () => playbackClock.state());

/** A row's length and counts, read once per saved version of the file. */
function useSummary(key: string, lastModified: string | null): SequenceSummary | null {
    const [summary, setSummary] = useState<SequenceSummary | null>(null);
    useEffect(() => {
        let live = true;
        void storedSequenceSummary(key, lastModified).then((s) => live && setSummary(s));
        return () => void (live = false);
    }, [key, lastModified]);
    return summary;
}

const SequenceRow: React.FC<{entry: {key: string; name: string; lastModified: string | null}; refusal: string | null}> = ({entry, refusal}) => {
    useClock();
    const loaded = useSequences((s) => s.loaded?.key === entry.key);
    const summary = useSummary(entry.key, entry.lastModified);
    const playing = isPlayingStored(entry.key);
    const [renaming, setRenaming] = useState<string | null>(null);
    const renameProblem = renaming === null || renaming.trim() === entry.name ? null : sequenceNameRefusal(renaming, entry.key);
    return (
        <li
            className={`flex items-center gap-1 px-1 py-0.5 ${loaded ? "bg-blue-900/50" : "hover:bg-white/5"}`}
            data-sequence-row={entry.key}
            data-loaded={loaded ? "true" : "false"}
            onDoubleClick={() => void editStoredInTimeline(entry.key)}
        >
            <button
                type="button"
                className={ICON}
                aria-label={playing ? `Pause ${entry.name}` : `Play ${entry.name}`}
                title={playing ? "Pause" : "Play from its start: the model as it was then, built again step by step"}
                data-sequence-play={entry.key}
                onClick={() => void togglePlayStored(entry.key)}
            >
                {playing ? "❚❚" : "▶"}
            </button>
            {renaming === null ? (
                <span className="min-w-0 flex-1 truncate" title={`${entry.name} -- double-click to open it on the timeline`}>
                    {entry.name}
                </span>
            ) : (
                <input
                    autoFocus
                    className={`min-w-0 flex-1 rounded px-1 text-black ${renameProblem ? "bg-red-100 ring-1 ring-red-400" : "bg-white"}`}
                    aria-label={`New name for ${entry.name}`}
                    title={renameProblem ?? "Enter renames, Escape cancels"}
                    value={renaming}
                    onChange={(e) => setRenaming(e.target.value)}
                    onDoubleClick={(e) => e.stopPropagation()}
                    onKeyDown={(e) => {
                        e.stopPropagation();
                        if (e.key === "Escape") setRenaming(null);
                        else if (e.key === "Enter" && !renameProblem) {
                            if (renaming.trim() !== entry.name) void renameStoredSequence(entry.key, renaming);
                            setRenaming(null);
                        }
                    }}
                    onBlur={() => setRenaming(null)}
                />
            )}
            <span className="shrink-0 font-mono tabular-nums text-gray-400" title="Length">
                {summary ? mmss(summary.duration) : "…"}
            </span>
            <span className="shrink-0 text-gray-500" title="Steps recorded / camera keys">
                {summary ? `${summary.steps} steps · ${summary.cameraKeys} keys` : ""}
            </span>
            <span className="hidden shrink-0 text-gray-500 sm:inline" title="Last saved">
                {entry.lastModified ? new Date(entry.lastModified).toLocaleString() : ""}
            </span>
            <button type="button" className={ICON} title="Open it on the timeline editor" aria-label={`Edit ${entry.name} in the timeline`} onClick={() => void editStoredInTimeline(entry.key)}>
                ✎
            </button>
            <button
                type="button"
                className={ICON}
                title={refusal ?? "Rename"}
                aria-label={`Rename ${entry.name}`}
                disabled={!!refusal}
                data-sequence-rename={entry.key}
                onClick={() => setRenaming(entry.name)}
            >
                Aa
            </button>
            <button type="button" className={ICON} title="Download it as JSON" aria-label={`Download ${entry.name}`} onClick={() => void downloadStored(entry.key)}>
                ⤓
            </button>
            <button
                type="button"
                className={ICON}
                title={refusal ?? "Delete it and the results it keeps"}
                aria-label={`Delete ${entry.name}`}
                disabled={!!refusal}
                data-sequence-delete={entry.key}
                onClick={() => {
                    if (window.confirm(`Delete the sequence "${entry.name}" and the compiled results kept with it?`)) void deleteStoredSequence(entry.key);
                }}
            >
                ✕
            </button>
        </li>
    );
};

/** The stored models the sequence on the clock was recorded on: opened (shown under their own ids,
 *  read-only while it plays), or why not (deleted, not readable here: replayed as recorded). */
const SequenceModels: React.FC = () => {
    const models = useSequences((s) => s.models);
    const notice = useSequences((s) => s.modelsNotice);
    if (!models.length) return null;
    return (
        <div className="mt-1" data-sequence-models="true">
            <ul aria-label="Models of the sequence">
                {models.map((m) => (
                    <li key={`${m.ref.scope}|${m.ref.modelId}`} className="flex items-center gap-1" data-sequence-model={m.status}>
                        <span className="min-w-0 flex-1 truncate" title={`${m.ref.scope} · ${m.ref.modelId}`}>
                            {m.name ?? m.ref.name ?? m.ref.modelId}
                            {m.ref.revision !== undefined ? <span className="text-gray-400"> · recorded at r{m.ref.revision}</span> : null}
                        </span>
                        <span className={m.status === "loaded" ? "text-lime-400" : "text-amber-400"}>
                            {m.status === "loaded" ? "opened, read-only" : m.status === "gone" ? "deleted" : "not readable here"}
                        </span>
                    </li>
                ))}
            </ul>
            {notice && (
                <p className="mt-1 text-amber-400" role="status" data-sequence-models-notice="true">
                    {notice}
                </p>
            )}
        </div>
    );
};

/** The sequence on the clock: its controls and its tracks' steps. */
const LoadedSequence: React.FC<{refusal: string | null}> = ({refusal}) => {
    const clock = useClock();
    const loaded = useSequences((s) => s.loaded);
    const [open, setOpen] = useState<string | null>(null);
    const doc = loaded ? loadedSequence() : null;
    if (!loaded || !doc) return null;
    const summary = sequenceSummary(doc);
    return (
        <section className="rounded border border-gray-700 p-1" data-sequence-loaded="true">
            <div className="flex flex-wrap items-center gap-1">
                <span className="min-w-0 flex-1 truncate font-semibold" title={loaded.key ?? "not saved"}>
                    {loaded.name}
                    {loaded.edited || !loaded.key ? <span className="ml-1 text-amber-400">· not saved</span> : null}
                </span>
                <span className="font-mono tabular-nums text-gray-400">
                    {preciseClockText(clock.time)} / {mmss(summary.duration)}
                </span>
            </div>
            <div className="mt-1 flex flex-wrap items-center gap-1">
                <button type="button" className={BTN} title="Back to the start: the model as it was then" aria-label="Back to start" data-sequence-start="true" onClick={() => void backToStart()}>
                    ⏮
                </button>
                <button type="button" className={BTN} title={clock.playing ? "Pause" : "Play"} aria-label={clock.playing ? "Pause" : "Play"} onClick={() => playbackClock.toggle()}>
                    {clock.playing ? "❚❚" : "▶"}
                </button>
                <button type="button" className={BTN} title={refusal ?? "Save it in this scope"} disabled={!!refusal} data-sequence-save="true" onClick={() => void saveSequence()}>
                    Save
                </button>
                <button
                    type="button"
                    className={BTN}
                    title={refusal ?? "Save a copy under another name in this scope"}
                    disabled={!!refusal}
                    onClick={() => {
                        const name = window.prompt("Save the sequence as", `${loaded.name} copy`);
                        if (name && name.trim()) void saveSequenceAs(name);
                    }}
                >
                    Save as…
                </button>
                <button type="button" className={BTN} title="Download it as JSON" onClick={() => downloadSequence()}>
                    ⤓
                </button>
                <button type="button" className={BTN} title="Open it on the timeline editor" onClick={() => void editStoredInTimeline(loaded.key ?? "")} disabled={!loaded.key}>
                    ✎ Timeline
                </button>
                <button type="button" className={BTN} title="Take it off the clock: your own model comes back" aria-label="Close the sequence" onClick={() => closeSequence()}>
                    ✕
                </button>
            </div>
            <SequenceModels />
            <ul className="mt-1">
                <li className="flex items-center gap-1 text-gray-400">
                    <span className="flex-1">Camera</span>
                    <span>{summary.cameraKeys} keys</span>
                </li>
                {summary.tracks.map((t) => (
                    <li key={t.id}>
                        <button type="button" className="flex w-full items-center gap-1 text-left hover:bg-white/5" aria-expanded={open === t.id} onClick={() => setOpen(open === t.id ? null : t.id)}>
                            <span className="flex-1">
                                {open === t.id ? "▾" : "▸"} {t.label}
                            </span>
                            <span className="text-gray-400">{t.steps} steps</span>
                        </button>
                        {open === t.id && (
                            <ol className="max-h-40 overflow-auto pl-3" data-sequence-steps={t.id}>
                                {doc.channels[t.id].steps.map((s, i) => (
                                    <li key={i} className="flex items-center gap-1">
                                        <button
                                            type="button"
                                            className="flex-1 truncate text-left hover:bg-white/10"
                                            title="Go to this step"
                                            onClick={() => {
                                                playbackClock.pause();
                                                playbackClock.seek(s.t);
                                            }}
                                        >
                                            <span className="font-mono tabular-nums text-gray-400">{preciseClockText(s.t)}</span> {s.label ?? ""}
                                        </button>
                                        <button type="button" className={ICON} title="Delete this step (Ctrl+Z undoes it)" aria-label="Delete step" onClick={() => deleteSequenceSteps(t.id, [i])}>
                                            ✕
                                        </button>
                                    </li>
                                ))}
                            </ol>
                        )}
                    </li>
                ))}
            </ul>
        </section>
    );
};

/** Record a new sequence, with the camera recording's settings. */
const RecordBar: React.FC = () => {
    const recording = useSequences((s) => s.recording);
    const cam = useSceneCameras();
    const [name, setName] = useState("Animated sequence");
    const [, tick] = useState(0);
    useEffect(() => {
        if (!recording) return;
        const id = setInterval(() => tick((n) => n + 1), 500);
        return () => clearInterval(id);
    }, [recording]);
    const progress = recording ? recordingProgress() : null;
    return (
        <div className="flex flex-wrap items-center gap-1">
            {recording ? (
                <button type="button" className="shrink-0 rounded bg-red-700 px-1.5 py-0.5 text-xs hover:bg-red-600" data-sequence-stop="true" onClick={() => stopSequenceRecording()}>
                    ■ Stop {progress ? `${mmss(progress.seconds)} · ${progress.steps} steps` : ""}
                </button>
            ) : (
                <>
                    <input className="w-36 rounded bg-gray-800 px-1 text-gray-100" aria-label="New sequence name" value={name} onChange={(e) => setName(e.target.value)} />
                    <button
                        type="button"
                        className={BTN}
                        title="Record a new sequence: every modelling step and the camera from now on, until Stop"
                        data-sequence-record="true"
                        onClick={() => startSequenceRecording(name)}
                    >
                        ● Record
                    </button>
                </>
            )}
            <details className="text-gray-300">
                <summary className="cursor-pointer select-none" title="How the camera is recorded">
                    Settings
                </summary>
                <div className="flex flex-wrap items-center gap-1 py-0.5">
                    <label title="Camera samples a second">
                        Hz <input type="number" min={1} max={120} className={NUM} aria-label="Recording sample rate" value={cam.recordHz} onChange={(e) => setRecordSettings({hz: Number(e.target.value)})} />
                    </label>
                    <label title="How much the camera's motion is smoothed (seconds): a 3D mouse's jitter goes, the motion stays where it was. 0: as sampled">
                        Smooth <input type="number" min={0} max={2} step={0.05} className={NUM} aria-label="Recording smoothing" value={cam.recordSmoothing} onChange={(e) => setRecordSettings({smoothing: Number(e.target.value)})} />
                    </label>
                    <label title="How far the played-back camera path may stray from the smoothed motion (scene units)">
                        Tolerance <input type="number" min={0} step={0.005} className={NUM} aria-label="Recording tolerance" value={cam.recordTolerance} onChange={(e) => setRecordSettings({tolerance: Number(e.target.value)})} />
                    </label>
                    <label className="flex items-center gap-1" title="Whether Lock to view is on when a sequence starts (recorded or played back): navigating while looking through its camera moves the camera. You can still flip it while it runs">
                        <input
                            type="checkbox"
                            aria-label="Lock to view when a sequence starts"
                            checked={cam.lockToViewDefault}
                            onChange={(e) => setRecordSettings({lockToViewDefault: e.target.checked})}
                        />
                        Lock to view at start
                    </label>
                </div>
            </details>
        </div>
    );
};

const SequencesTab: React.FC = () => {
    const stored = useSequences((s) => s.stored);
    const busy = useSequences((s) => s.busy);
    const error = useSequences((s) => s.error);
    useEffect(() => watchScopeSequences(), []);
    const refusal = sequenceWriteRefusal();
    return (
        <div className="flex min-h-0 flex-1 flex-col gap-1 overflow-auto p-1 text-xs text-gray-100" data-sequences-tab="true">
            <RecordBar />
            <div className="flex items-center gap-1">
                <span className="flex-1 font-semibold">In this scope</span>
                <button type="button" className={BTN} title="Import a sequence from a JSON file" onClick={() => void pickSequenceFile()}>
                    Import…
                </button>
                <button type="button" className={BTN} title="List them again" aria-label="Refresh" onClick={() => void listSequences()}>
                    ↻
                </button>
            </div>
            {busy && <div className="text-gray-400">{busy}</div>}
            {error && <div className="text-red-400">{error}</div>}
            {stored.length ? (
                <ul className="rounded border border-gray-700" aria-label="Sequences">
                    {stored.map((s) => (
                        <SequenceRow key={s.key} entry={s} refusal={refusal} />
                    ))}
                </ul>
            ) : (
                <div className="px-1 py-2 text-gray-500">No sequences in this scope yet. ● Record makes one; a saved one is kept in animated-sequences/.</div>
            )}
            <LoadedSequence refusal={refusal} />
        </div>
    );
};

export default SequencesTab;
