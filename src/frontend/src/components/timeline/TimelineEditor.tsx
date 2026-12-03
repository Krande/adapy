// The animation timeline editor: one row per track of the timeline (state/animation/timelineStore.ts)
// -- the scene cameras' keys, an FEA panel's steps, a plugin's events -- and, read-only, the playback
// clock's own tracks with their samples. A ruler over the rows shows the time, the clock's markers
// and its play range; the playhead is the clock's time.
//
// Keys are diamonds: a click selects one (Shift adds, Ctrl / ⌘ toggles), a drag over empty space
// selects what the box covers, a drag of a selected key moves every selected key (snapping to the
// other keys, the playhead and the markers, else to the snap step; Alt drags without snapping), a
// double-click goes to its time. A click or a drag on the ruler or on empty space moves the
// playhead. The wheel zooms about the pointer, Shift+wheel pans; the ⤢ button shows it all.
// With the editor focused: Delete removes the selected keys, Ctrl+C / Ctrl+V copy them and paste
// them at the playhead, Ctrl+A selects all, Escape clears the selection.
//
// A reusable component: a panel shows all of it (components/timeline/TimelinePanel.tsx); another
// panel (an FEA result's) can show only its own tracks with `trackFilter`.

import React, {useCallback, useEffect, useMemo, useRef, useState, useSyncExternalStore} from "react";

import {playbackClock} from "@/state/playbackClock";
import {timeToFraction, wheelZoomFactor, xToTime, zoomAt, type TimeWindow} from "@/state/playbackTimeline";
import {keyRefId, timelineStore, type TimelineKey, type TimelineTrackSpec} from "@/state/animation/timelineStore";

import {axisLength, dragDelta, draggedTimes, keysInBox, panWindow, rulerTicks, snapTime, tickLabel} from "./timelineModel";

export interface TimelineEditorProps {
    /** Which registered tracks to show; all when left out. */
    trackFilter?: (track: TimelineTrackSpec) => boolean;
    /** Show the playback clock's own tracks as read-only rows. Default true. */
    showClockTracks?: boolean;
    /** Draw these tracks instead of the registered ones (a panel with keys of its own, on a time
     *  axis of its own: give `duration`, `time` and `onSeek` too). */
    tracks?: readonly TimelineTrackSpec[];
    /** The time axis' length, seconds: the playback clock's duration when left out. */
    duration?: number;
    /** The playhead, seconds: the playback clock's time when left out. */
    time?: number;
    /** Go to a time (a click or a drag on the ruler, a double-click on a key); with it the editor
     *  has a time axis of its own and leaves the playback clock alone. */
    onSeek?: (t: number) => void;
    /** Width of the label column, px. */
    labelWidth?: number;
    className?: string;
}

/** A row as drawn: a registered track, or a clock track read-only. */
export interface TimelineRow {
    id: string;
    label: string;
    group: string;
    color: string;
    keys: readonly TimelineKey[];
    track: TimelineTrackSpec | null;
    /** A read-only clock track's extent, seconds. */
    span?: number;
}

const ROW_H = 24;
const RULER_H = 22;
const MAX_TICKS_PER_ROW = 600;
const DEFAULT_COLOR = "#93c5fd";

/** The rows the editor draws: registered tracks (filtered), then the clock's tracks no registered
 *  track draws already. Pure, for tests. */
export function timelineRows(
    tracks: readonly TimelineTrackSpec[],
    clockTracks: readonly {id: string; label: string; duration: number}[],
    samplesOf: (id: string) => ArrayLike<number> | null,
    filter?: (t: TimelineTrackSpec) => boolean,
    showClock = true,
): TimelineRow[] {
    const shown = filter ? tracks.filter(filter) : tracks;
    const rows: TimelineRow[] = shown.map((t) => ({id: t.id, label: t.label, group: t.group ?? "", color: t.color ?? DEFAULT_COLOR, keys: t.keys, track: t}));
    if (!showClock) return rows;
    const drawn = new Set(tracks.map((t) => t.clockTrack).filter(Boolean));
    for (const c of clockTracks) {
        if (drawn.has(c.id)) continue;
        const samples = samplesOf(c.id);
        const keys: TimelineKey[] = [];
        if (samples) {
            const every = Math.max(1, Math.ceil(samples.length / MAX_TICKS_PER_ROW));
            for (let i = 0; i < samples.length; i += every) keys.push({id: String(i), t: samples[i]});
        }
        rows.push({id: `clock:${c.id}`, label: c.label, group: "Playback", color: "#9ca3af", keys, track: null, span: c.duration});
    }
    return rows;
}

interface Drag {
    kind: "keys" | "box" | "scrub";
    pointerId: number;
    x0: number;
    y0: number;
    t0: number;
    /** keys: each dragged key's time at the start, per track. */
    start?: Map<string, Map<string, number>>;
    anchor?: number;
    earliest?: number;
    dt?: number;
    moved?: boolean;
    x1?: number;
    y1?: number;
    mode?: "replace" | "add" | "toggle";
}

const useClock = () => useSyncExternalStore(playbackClock.subscribe, () => playbackClock.state(), () => playbackClock.state());
const useTimeline = () => useSyncExternalStore(timelineStore.subscribe, timelineStore.get, timelineStore.get);

const TimelineEditor: React.FC<TimelineEditorProps> = ({trackFilter, showClockTracks = true, labelWidth = 128, className, tracks, duration, time, onSeek}) => {
    const clockState = useClock();
    const tl = useTimeline();
    // Its own axis and playhead, or the clock's.
    const clock = {...clockState, duration: duration ?? clockState.duration, time: time ?? clockState.time};
    const ownAxis = onSeek !== undefined;
    const area = useRef<HTMLDivElement | null>(null);
    const [width, setWidth] = useState(600);
    const length = axisLength(clock.duration);
    const [view, setView] = useState<TimeWindow>({start: 0, end: length});
    const [drag, setDrag] = useState<Drag | null>(null);
    // The whole axis grows with the clock: an unzoomed view follows it.
    const lastLength = useRef(length);
    useEffect(() => {
        setView((v) => (Math.abs(v.end - lastLength.current) < 1e-9 && v.start === 0 ? {start: 0, end: length} : v));
        lastLength.current = length;
    }, [length]);
    useEffect(() => {
        const el = area.current;
        if (!el || typeof ResizeObserver === "undefined") return;
        const ro = new ResizeObserver(() => setWidth(Math.max(50, el.clientWidth)));
        ro.observe(el);
        setWidth(Math.max(50, el.clientWidth));
        return () => ro.disconnect();
    }, []);

    const rows = useMemo(
        () => timelineRows(tracks ?? tl.tracks, playbackClock.trackList(), (id) => playbackClock.trackSamples(id), trackFilter, showClockTracks && !ownAxis),
        // The clock's track list changes with its state.
        // eslint-disable-next-line react-hooks/exhaustive-deps
        [tracks, tl.tracks, clock.tracks, clock.duration, trackFilter, showClockTracks, ownAxis],
    );
    const pxPerSecond = width / Math.max(1e-9, view.end - view.start);
    const xOf = (t: number) => timeToFraction(t, view) * width;
    const markers = ownAxis ? [] : playbackClock.markers();
    const range = ownAxis ? null : playbackClock.range();
    const ruler = rulerTicks(view, width);

    const local = (e: {clientX: number; clientY: number}) => {
        const rect = area.current?.getBoundingClientRect() ?? {left: 0, top: 0};
        return {x: e.clientX - rect.left, y: e.clientY - rect.top};
    };
    const timeAt = (x: number) => xToTime(x, width, view);
    const rowAt = (y: number) => Math.floor((y - RULER_H) / ROW_H);

    const snapTargets = useCallback(
        (exclude: Set<string>) => [
            clock.time,
            ...markers.map((m) => m.t),
            ...rows.flatMap((r) => (r.track ? r.keys.filter((k) => !exclude.has(keyRefId(r.id, k.id))).map((k) => k.t) : [])),
        ],
        [clock.time, markers, rows],
    );

    const seek = (t: number) => {
        const at = Math.max(0, Math.min(clock.duration, t));
        if (onSeek) onSeek(at);
        else playbackClock.seek(at);
    };
    const pause = () => {
        if (!ownAxis) playbackClock.pause();
    };

    const onPointerDown = (e: React.PointerEvent) => {
        if (e.button !== 0) return;
        const {x, y} = local(e);
        (e.currentTarget as HTMLElement).focus?.();
        const keyEl = (e.target as HTMLElement).closest?.("[data-timeline-key]") as HTMLElement | null;
        (e.currentTarget as HTMLElement).setPointerCapture?.(e.pointerId);
        if (y < RULER_H) {
            pause();
            seek(timeAt(x));
            return setDrag({kind: "scrub", pointerId: e.pointerId, x0: x, y0: y, t0: timeAt(x)});
        }
        if (keyEl) {
            const track = keyEl.dataset.track!, key = keyEl.dataset.key!;
            const id = keyRefId(track, key);
            const mode = e.ctrlKey || e.metaKey ? "toggle" : e.shiftKey ? "add" : "replace";
            if (mode !== "replace" || !tl.selection.has(id)) timelineStore.select([{track, key}], mode);
            const selected = timelineStore.get().selection;
            if (!selected.has(id)) return;
            const start = new Map<string, Map<string, number>>();
            let earliest = Infinity;
            for (const r of rows) {
                if (!r.track?.moveKeys) continue;
                for (const k of r.keys) {
                    if (!selected.has(keyRefId(r.id, k.id))) continue;
                    if (!start.has(r.id)) start.set(r.id, new Map());
                    start.get(r.id)!.set(k.id, k.t);
                    earliest = Math.min(earliest, k.t);
                }
            }
            const anchor = rows.find((r) => r.id === track)?.keys.find((k) => k.id === key)?.t ?? 0;
            return setDrag({kind: "keys", pointerId: e.pointerId, x0: x, y0: y, t0: timeAt(x), start, anchor, earliest, dt: 0});
        }
        const mode = e.ctrlKey || e.metaKey ? "toggle" : e.shiftKey ? "add" : "replace";
        setDrag({kind: "box", pointerId: e.pointerId, x0: x, y0: y, t0: timeAt(x), x1: x, y1: y, mode});
    };

    const onPointerMove = (e: React.PointerEvent) => {
        if (!drag || e.pointerId !== drag.pointerId) return;
        const {x, y} = local(e);
        const moved = drag.moved || Math.hypot(x - drag.x0, y - drag.y0) > 3;
        if (drag.kind === "scrub") return seek(timeAt(x));
        if (drag.kind === "keys" && drag.start) {
            const exclude = new Set<string>();
            for (const [track, keys] of drag.start) for (const k of keys.keys()) exclude.add(keyRefId(track, k));
            const targets = snapTargets(exclude);
            const snap = e.altKey ? {...tl.snap, enabled: false} : tl.snap;
            const dt = dragDelta(drag.anchor ?? 0, (x - drag.x0) / pxPerSecond, drag.earliest ?? 0, (t) => snapTime(t, snap, targets, pxPerSecond));
            return setDrag({...drag, dt, moved});
        }
        setDrag({...drag, x1: x, y1: y, moved});
    };

    const onPointerUp = (e: React.PointerEvent) => {
        if (!drag || e.pointerId !== drag.pointerId) return;
        (e.currentTarget as HTMLElement).releasePointerCapture?.(e.pointerId);
        setDrag(null);
        if (drag.kind === "keys" && drag.start && drag.moved && drag.dt) {
            for (const [trackId, start] of drag.start) rows.find((r) => r.id === trackId)?.track?.moveKeys?.(draggedTimes(start, drag.dt));
        } else if (drag.kind === "box") {
            if (!drag.moved) {
                if (drag.mode === "replace") timelineStore.clearSelection();
                pause();
                seek(drag.t0);
                return;
            }
            const taken = keysInBox(
                rows.map((r) => ({track: r.id, keys: r.track ? r.keys : []})),
                drag.t0,
                timeAt(drag.x1 ?? drag.x0),
                rowAt(drag.y0),
                rowAt(drag.y1 ?? drag.y0),
            );
            timelineStore.select(taken, drag.mode ?? "replace");
        }
    };

    const onDoubleClick = (e: React.MouseEvent) => {
        const keyEl = (e.target as HTMLElement).closest?.("[data-timeline-key]") as HTMLElement | null;
        if (!keyEl) return;
        const row = rows.find((r) => r.id === keyEl.dataset.track);
        const key = row?.keys.find((k) => k.id === keyEl.dataset.key);
        if (!row || !key) return;
        pause();
        seek(key.t);
        row.track?.activateKey?.(key.id);
    };

    const onWheel = (e: React.WheelEvent) => {
        e.stopPropagation();
        const {x} = local(e);
        if (e.shiftKey) return setView((v) => panWindow(v, ((e.deltaY || e.deltaX) / 400) * (v.end - v.start), length));
        setView((v) => zoomAt(v, xToTime(x, width, v), wheelZoomFactor(e.deltaY), length));
    };

    const onKeyDown = (e: React.KeyboardEvent) => {
        const mod = e.ctrlKey || e.metaKey;
        let done = true;
        if (e.key === "Delete" || e.key === "Backspace") done = timelineStore.deleteSelected();
        else if (mod && e.key.toLowerCase() === "c") done = timelineStore.copySelected();
        else if (mod && e.key.toLowerCase() === "v") done = timelineStore.paste(clock.time);
        else if (mod && e.key.toLowerCase() === "a") timelineStore.selectAll();
        else if (e.key === "Escape") timelineStore.clearSelection();
        else done = false;
        if (done) {
            e.preventDefault();
            e.stopPropagation();
        }
    };

    const dragDt = (track: string, key: string): number => (drag?.kind === "keys" && drag.start?.get(track)?.has(key) ? (drag.dt ?? 0) : 0);
    const height = RULER_H + rows.length * ROW_H;
    let lastGroup: string | null = null;

    return (
        <div className={`flex min-h-0 select-none text-xs text-gray-200 ${className ?? ""}`} data-timeline-editor="true">
            <div className="shrink-0 border-r border-gray-700" style={{width: labelWidth}}>
                <div className="flex items-center justify-between px-1" style={{height: RULER_H}}>
                    <span className="text-gray-400">Tracks</span>
                    <button
                        type="button"
                        className="rounded px-1 hover:bg-white/10"
                        title="Show the whole timeline"
                        aria-label="Zoom to fit"
                        data-timeline-fit="true"
                        onClick={() => setView({start: 0, end: length})}
                    >
                        ⤢
                    </button>
                </div>
                {rows.map((r) => {
                    const head = r.group !== lastGroup ? r.group : null;
                    lastGroup = r.group;
                    return (
                        <button
                            key={r.id}
                            type="button"
                            className={`flex w-full items-center gap-1 truncate px-1 text-left hover:bg-white/10 ${r.track?.active ? "bg-blue-900/60" : ""}`}
                            style={{height: ROW_H}}
                            title={head ? `${head}: ${r.label}` : r.label}
                            data-timeline-row-label={r.id}
                            onClick={() => r.track?.selectTrack?.()}
                        >
                            <span className="inline-block h-2 w-2 shrink-0 rounded-full" style={{background: r.color}} />
                            <span className="truncate">{r.label}</span>
                            {!r.track && <span className="ml-auto text-[10px] text-gray-500">read-only</span>}
                            {r.track?.insertKey && (
                                <span
                                    role="button"
                                    tabIndex={-1}
                                    className="ml-auto rounded px-1 text-gray-300 hover:bg-white/20"
                                    title="Insert a key at the playhead"
                                    data-timeline-insert={r.id}
                                    onClick={(e) => {
                                        e.stopPropagation();
                                        r.track?.insertKey?.(clock.time);
                                    }}
                                >
                                    +
                                </span>
                            )}
                        </button>
                    );
                })}
                {rows.length === 0 && <div className="px-1 py-2 text-gray-500">No tracks</div>}
            </div>
            <div
                ref={area}
                className="relative min-w-0 flex-1 cursor-default overflow-hidden outline-none focus-visible:ring-1 focus-visible:ring-blue-400"
                style={{height: Math.max(height, RULER_H + ROW_H)}}
                tabIndex={0}
                role="application"
                aria-label="Timeline"
                data-timeline-area="true"
                onPointerDown={onPointerDown}
                onPointerMove={onPointerMove}
                onPointerUp={onPointerUp}
                onPointerCancel={onPointerUp}
                onDoubleClick={onDoubleClick}
                onWheel={onWheel}
                onKeyDown={onKeyDown}
            >
                {range && (
                    <div
                        className="pointer-events-none absolute bottom-0 top-0 bg-blue-400/10 ring-1 ring-inset ring-blue-400/40"
                        style={{left: xOf(Math.min(range.start, clock.duration)), width: Math.max(0, xOf(Math.min(range.end, clock.duration)) - xOf(range.start))}}
                        data-timeline-range={`${range.start}-${range.end}`}
                    />
                )}
                <div className="absolute inset-x-0 top-0 border-b border-gray-700 bg-gray-800" style={{height: RULER_H}} data-timeline-ruler="true">
                    {ruler.ticks.map((t) => (
                        <div key={t} className="absolute top-0 h-full border-l border-gray-600 pl-0.5 text-[10px] text-gray-400" style={{left: xOf(t)}}>
                            {tickLabel(t, ruler.step)}
                        </div>
                    ))}
                    {markers.map((m, i) => (
                        <div
                            key={`${m.source}:${i}`}
                            className="absolute bottom-0 h-2 w-0.5"
                            style={{left: xOf(m.t), background: m.color ?? (m.kind === "error" ? "#f87171" : m.kind === "warning" ? "#facc15" : "#a78bfa")}}
                            title={m.label}
                        />
                    ))}
                </div>
                {rows.map((r, i) => (
                    <div key={r.id} className={`absolute inset-x-0 border-b border-gray-800 ${i % 2 ? "bg-white/[0.02]" : ""}`} style={{top: RULER_H + i * ROW_H, height: ROW_H}} data-timeline-row={r.id}>
                        {r.span !== undefined && (
                            <div className="absolute top-1/2 h-1 -translate-y-1/2 rounded bg-gray-600" style={{left: xOf(0), width: Math.max(0, xOf(r.span) - xOf(0))}} />
                        )}
                        {r.keys.map((k) => {
                            const t = k.t + (r.track ? dragDt(r.id, k.id) : 0);
                            const x = xOf(t);
                            if (x < -8 || x > width + 8) return null;
                            if (!r.track) {
                                return <div key={k.id} className="absolute top-1/4 h-1/2 w-px bg-gray-400" style={{left: x}} />;
                            }
                            const selected = tl.selection.has(keyRefId(r.id, k.id));
                            return (
                                <div
                                    key={k.id}
                                    className={`absolute top-1/2 h-2.5 w-2.5 -translate-x-1/2 -translate-y-1/2 rotate-45 border ${selected ? "border-white bg-amber-300" : "border-black/60"}`}
                                    style={{left: x, ...(selected ? {} : {background: r.color})}}
                                    title={`${k.label ?? r.label} @ ${t.toFixed(3)}s`}
                                    data-timeline-key="true"
                                    data-track={r.id}
                                    data-key={k.id}
                                    data-selected={selected ? "true" : "false"}
                                />
                            );
                        })}
                    </div>
                ))}
                {drag?.kind === "box" && drag.moved && (
                    <div
                        className="pointer-events-none absolute border border-blue-300 bg-blue-300/10"
                        style={{
                            left: Math.min(drag.x0, drag.x1 ?? drag.x0),
                            top: Math.min(drag.y0, drag.y1 ?? drag.y0),
                            width: Math.abs((drag.x1 ?? drag.x0) - drag.x0),
                            height: Math.abs((drag.y1 ?? drag.y0) - drag.y0),
                        }}
                    />
                )}
                <div className="pointer-events-none absolute bottom-0 top-0 w-px bg-red-500" style={{left: xOf(clock.time)}} data-timeline-playhead={clock.time.toFixed(3)} />
            </div>
        </div>
    );
};

export default TimelineEditor;
