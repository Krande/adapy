// The Timeline panel (core:timeline): the scene cameras and the animation timeline editor.
//
// The camera list adds a camera where the view is, steps into one (the view looks through it, and
// plays its animation) and out, shows the move / turn gizmo of the selected one, renames, hides,
// saves and opens a camera path (JSON) and deletes. The bar over the timeline keys the camera at the
// playhead, deletes keys, sets the selected keys' interpolation, records a take, goes to the next
// or previous key, sets the play range (in / out), snaps, and sets the animation's length. The
// camera options: lock camera to view (navigating while looking through a camera moves it),
// auto-key (a move keys it at the playhead), and the recording's sample rate and simplification.
//
// Its keys are the core shortcuts of the "Animation" group (layout/coreShortcutTable.ts).

import React, {useEffect, useState, useSyncExternalStore} from "react";

import {playbackClock} from "@/state/playbackClock";
import {preciseClockText} from "@/state/playbackTimeline";
import {cameraDirector} from "@/state/animation/cameraDirector";
import {
    clearRange,
    addCameraFromView,
    deleteKeys,
    downloadCameraPath,
    insertCameraKey,
    openCameraPath,
    seekKey,
    setRangePoint,
    toggleLookThrough,
    toggleRecord,
} from "@/state/animation/cameraActions";
import {INTERPOLATION_LABELS, KEY_INTERPOLATIONS, type KeyInterpolation} from "@/state/animation/cameraKeyframes";
import {
    removeCamera,
    renameCamera,
    selectCamera,
    setAnimationLength,
    setAutoKey,
    setCameraKeyInterpolation,
    setCameraVisible,
    setDefaultInterp,
    setEditing,
    setLockToView,
    setRecordSettings,
    useSceneCameras,
} from "@/state/animation/sceneCameras";
import {SNAP_STEPS, timelineStore} from "@/state/animation/timelineStore";

import AnimationExportButton from "@/components/simulation/AnimationExportButton";
import {PanelCard} from "@/components/ui/PanelFrame";
import {useTimelinePanelStore} from "@/state/animation/timelinePanelStore";

import SequenceBar from "./SequenceBar";
import TimelineEditor from "./TimelineEditor";

const BTN = "shrink-0 rounded px-1.5 py-0.5 text-xs bg-gray-700 hover:bg-gray-600 disabled:opacity-40 disabled:hover:bg-gray-700";
const BTN_ON = "shrink-0 rounded px-1.5 py-0.5 text-xs bg-blue-700 hover:bg-blue-600";
const SELECT = "shrink-0 rounded bg-gray-800 px-1 py-0.5 text-xs text-gray-100 border border-gray-600";

const useClock = () => useSyncExternalStore(playbackClock.subscribe, () => playbackClock.state(), () => playbackClock.state());
const useTimeline = () => useSyncExternalStore(timelineStore.subscribe, timelineStore.get, timelineStore.get);

/** The selected keys that are camera keys: camera id to key ids. */
function selectedCameraKeys(): Map<string, string[]> {
    const out = new Map<string, string[]>();
    for (const [track, keys] of timelineStore.selectedByTrack()) if (track.startsWith("camera:")) out.set(track.slice("camera:".length), keys);
    return out;
}

const CameraRow: React.FC<{id: string}> = ({id}) => {
    const camera = useSceneCameras((s) => s.doc.cameras.find((c) => c.id === id));
    const selected = useSceneCameras((s) => s.selectedId === id);
    const active = useSceneCameras((s) => s.activeId === id);
    const editing = useSceneCameras((s) => s.editing && s.selectedId === id);
    const recording = useSceneCameras((s) => s.recording) && cameraDirector().recordingCamera() === id;
    const [name, setName] = useState<string | null>(null);
    if (!camera) return null;
    return (
        <div
            className={`flex items-center gap-1 px-1 py-0.5 ${selected ? "bg-blue-900/50" : "hover:bg-white/5"}`}
            data-scene-camera={id}
            data-selected={selected ? "true" : "false"}
            onClick={() => selectCamera(id)}
        >
            <input
                type="checkbox"
                title="Show the camera in the view"
                aria-label={`Show ${camera.name}`}
                checked={camera.visible}
                onClick={(e) => e.stopPropagation()}
                onChange={(e) => setCameraVisible(id, e.target.checked)}
            />
            <span className="inline-block h-2.5 w-2.5 shrink-0 rounded-full" style={{background: camera.color}} />
            {name === null ? (
                <span className="min-w-0 flex-1 truncate" title="Double-click to rename" onDoubleClick={() => setName(camera.name)}>
                    {camera.name}
                    {recording && <span className="ml-1 text-red-400">● rec</span>}
                    <span className="ml-1 text-gray-500">{camera.keys.length ? `${camera.keys.length} keys` : ""}</span>
                </span>
            ) : (
                <input
                    autoFocus
                    className="min-w-0 flex-1 rounded bg-white px-1 text-black"
                    aria-label="Camera name"
                    value={name}
                    onClick={(e) => e.stopPropagation()}
                    onChange={(e) => setName(e.target.value)}
                    onKeyDown={(e) => {
                        e.stopPropagation();
                        if (e.key === "Enter") {
                            renameCamera(id, name);
                            setName(null);
                        } else if (e.key === "Escape") setName(null);
                    }}
                    onBlur={() => {
                        renameCamera(id, name);
                        setName(null);
                    }}
                />
            )}
            <button
                type="button"
                className={active ? BTN_ON : BTN}
                title={active ? "Step out: back to the free view (Alt+V)" : "Step into the camera: look through it (Alt+V)"}
                aria-pressed={active}
                data-camera-look={id}
                onClick={(e) => {
                    e.stopPropagation();
                    toggleLookThrough(id);
                }}
            >
                {active ? "Exit" : "View"}
            </button>
            <button
                type="button"
                className={editing ? BTN_ON : BTN}
                title="Move and turn the camera in the view (G move, R turn, Enter / Escape done)"
                aria-pressed={editing}
                disabled={active}
                onClick={(e) => {
                    e.stopPropagation();
                    selectCamera(id);
                    setEditing(!editing);
                }}
            >
                Move
            </button>
            <button
                type="button"
                className={BTN}
                title="Save the camera's path as JSON"
                onClick={(e) => {
                    e.stopPropagation();
                    downloadCameraPath(id);
                }}
            >
                ⤓
            </button>
            <button
                type="button"
                className={BTN}
                title="Delete the camera (undo with Ctrl+Z)"
                aria-label={`Delete ${camera.name}`}
                onClick={(e) => {
                    e.stopPropagation();
                    removeCamera(id);
                }}
            >
                ✕
            </button>
        </div>
    );
};

export const TimelinePanelBody: React.FC = () => {
    // Drawing, stepping in and recording are the director's, from the first time the panel opens.
    useEffect(() => void cameraDirector(), []);
    const clock = useClock();
    const tl = useTimeline();
    const ids = useSceneCameras((s) => s.doc.cameras.map((c) => c.id).join("\n"));
    const s = useSceneCameras();
    const [error, setError] = useState<string | null>(null);
    const range = playbackClock.range();
    const cameraKeys = selectedCameraKeys();
    const selectedInterp: KeyInterpolation | "" = (() => {
        let found: KeyInterpolation | "" = "";
        for (const [cam, keys] of cameraKeys) {
            const c = s.doc.cameras.find((x) => x.id === cam);
            for (const k of c?.keys ?? []) if (keys.includes(k.id)) found = found === "" || found === k.interp ? k.interp : found;
        }
        return found;
    })();
    void tl;
    return (
        <div className="flex h-full min-h-0 flex-col gap-1 overflow-auto bg-gray-900 p-1 text-xs text-gray-100" data-timeline-panel="true">
            <section className="rounded border border-gray-700">
                <header className="flex flex-wrap items-center gap-1 border-b border-gray-700 px-1 py-0.5">
                    <span className="font-semibold">Cameras</span>
                    <button type="button" className={BTN} title="Add a camera where the view is" data-camera-add="true" onClick={() => addCameraFromView()}>
                        + Camera
                    </button>
                    <button
                        type="button"
                        className={BTN}
                        title="Open a camera path (JSON) as a new camera"
                        onClick={() => {
                            setError(null);
                            void openCameraPath().catch((err: Error) => setError(err.message));
                        }}
                    >
                        Open path…
                    </button>
                    <label className="ml-auto flex items-center gap-1" title="Navigating while looking through a camera moves the camera; off, it steps out">
                        <input type="checkbox" checked={s.lockToView} onChange={(e) => setLockToView(e.target.checked)} />
                        Lock to view
                    </label>
                    <label className="flex items-center gap-1" title="A move of an animated camera keys it at the playhead">
                        <input type="checkbox" checked={s.autoKey} onChange={(e) => setAutoKey(e.target.checked)} />
                        Auto-key
                    </label>
                </header>
                {error && <div className="px-1 text-red-400">{error}</div>}
                {ids ? ids.split("\n").map((id) => <CameraRow key={id} id={id} />) : <div className="px-1 py-1 text-gray-500">No cameras. “+ Camera” adds one where the view is.</div>}
            </section>
            <section className="flex flex-wrap items-center gap-1" data-timeline-toolbar="true">
                <button type="button" className={BTN} title="Previous key (Alt+,)" onClick={() => seekKey(-1)}>
                    ◆◀
                </button>
                <button type="button" className={BTN} title={clock.playing ? "Pause" : "Play"} disabled={clock.tracks === 0} onClick={() => playbackClock.toggle()}>
                    {clock.playing ? "❚❚" : "▶"}
                </button>
                <button type="button" className={BTN} title="Next key (Alt+.)" onClick={() => seekKey(1)}>
                    ▶◆
                </button>
                <span className="font-mono tabular-nums" title="The playhead">
                    {preciseClockText(clock.time)}
                </span>
                <button type="button" className={s.recording ? "shrink-0 rounded bg-red-700 px-1.5 py-0.5 text-xs hover:bg-red-600" : BTN} title="Record a take: the clock plays and the view's camera is recorded into the camera (Alt+R)" aria-pressed={s.recording} data-camera-record="true" onClick={toggleRecord}>
                    ● Rec
                </button>
                <button type="button" className={BTN} title="Key the camera at the playhead (K)" data-camera-key="true" onClick={() => insertCameraKey()}>
                    ◆+ Key
                </button>
                <button type="button" className={BTN} title="Delete the selected keys, or the camera's key at the playhead (Alt+K)" onClick={() => deleteKeys()}>
                    ◆− Delete
                </button>
                <select
                    className={SELECT}
                    aria-label="Interpolation"
                    title={cameraKeys.size ? "The selected keys' interpolation" : "The interpolation new keys get"}
                    value={cameraKeys.size ? selectedInterp : s.defaultInterp}
                    onChange={(e) => {
                        const interp = e.target.value as KeyInterpolation;
                        if (!cameraKeys.size) return setDefaultInterp(interp);
                        for (const [cam, keys] of cameraKeys) setCameraKeyInterpolation(cam, keys, interp);
                    }}
                >
                    {cameraKeys.size > 0 && selectedInterp === "" && <option value="">(mixed)</option>}
                    {KEY_INTERPOLATIONS.map((i) => (
                        <option key={i} value={i}>
                            {INTERPOLATION_LABELS[i]}
                        </option>
                    ))}
                </select>
                <span className="mx-1 h-4 w-px bg-gray-700" />
                <button type="button" className={BTN} title="Set the play range's start at the playhead" onClick={() => setRangePoint("in")}>
                    In
                </button>
                <button type="button" className={BTN} title="Set the play range's end at the playhead" onClick={() => setRangePoint("out")}>
                    Out
                </button>
                {range && (
                    <button type="button" className={BTN} title={`Play range ${preciseClockText(range.start)}–${preciseClockText(range.end)}: play all of it again`} onClick={clearRange}>
                        ✕ Range
                    </button>
                )}
                <label className="flex items-center gap-1" title="Dragged keys snap to other keys, the playhead, markers, and the step">
                    <input type="checkbox" checked={tl.snap.enabled} onChange={(e) => timelineStore.setSnap({enabled: e.target.checked})} />
                    Snap
                </label>
                <select className={SELECT} aria-label="Snap step" value={tl.snap.step} onChange={(e) => timelineStore.setSnap({step: Number(e.target.value)})}>
                    {SNAP_STEPS.map((step) => (
                        <option key={step} value={step}>
                            {step} s
                        </option>
                    ))}
                </select>
                <label className="flex items-center gap-1" title="How long the camera animation is (seconds)">
                    Length
                    <input
                        type="number"
                        min={0.1}
                        step={0.5}
                        className="w-14 rounded bg-gray-800 px-1 text-gray-100"
                        aria-label="Animation length"
                        value={s.doc.length}
                        onChange={(e) => setAnimationLength(Number(e.target.value))}
                    />
                </label>
                {clock.tracks > 0 && (
                    <span title="Save the animation (the play range, else all of it) as a video or GIF, through the camera looked through">
                        <AnimationExportButton source="timeline" />
                    </span>
                )}
                <label className="flex items-center gap-1" title="Samples a second while recording">
                    Rec Hz
                    <input type="number" min={1} max={120} className="w-12 rounded bg-gray-800 px-1 text-gray-100" aria-label="Recording sample rate" value={s.recordHz} onChange={(e) => setRecordSettings({hz: Number(e.target.value)})} />
                </label>
                <label className="flex items-center gap-1" title="How far a simplified recording may stray from what was recorded (scene units); 0 keeps every sample">
                    Simplify
                    <input
                        type="number"
                        min={0}
                        step={0.005}
                        className="w-14 rounded bg-gray-800 px-1 text-gray-100"
                        aria-label="Recording tolerance"
                        value={s.recordTolerance}
                        onChange={(e) => setRecordSettings({tolerance: Number(e.target.value)})}
                    />
                </label>
                <label
                    className="flex items-center gap-1"
                    title="How much a recording is smoothed before it is made into keys (seconds): a 3D mouse's jitter goes, the motion stays where it was. 0 keeps it as sampled"
                >
                    Smooth
                    <input
                        type="number"
                        min={0}
                        max={2}
                        step={0.05}
                        className="w-14 rounded bg-gray-800 px-1 text-gray-100"
                        aria-label="Recording smoothing"
                        value={s.recordSmoothing}
                        onChange={(e) => setRecordSettings({smoothing: Number(e.target.value)})}
                    />
                </label>
                <label
                    className="flex items-center gap-1"
                    title="Whether Lock to view is on when a sequence starts (recorded or played back); you can still flip it while it runs"
                >
                    <input
                        type="checkbox"
                        aria-label="Lock to view when a sequence starts"
                        checked={s.lockToViewDefault}
                        onChange={(e) => setRecordSettings({lockToViewDefault: e.target.checked})}
                    />
                    Lock at start
                </label>
            </section>
            <SequenceBar />
            <TimelineEditor className="min-h-[96px] rounded border border-gray-700" />
        </div>
    );
};

/** The panel in the classic UI's own frame (`PanelCard`), shown while its flag is on. */
const TimelinePanel: React.FC = () => {
    const open = useTimelinePanelStore((s) => s.panelOpen);
    if (!open) return null;
    return (
        <PanelCard className="flex min-w-[520px] flex-col gap-2" heading="Timeline">
            <TimelinePanelBody />
        </PanelCard>
    );
};

export default TimelinePanel;
