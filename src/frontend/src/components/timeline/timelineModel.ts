// The arithmetic of the timeline editor (./TimelineEditor.tsx): the ruler's ticks for a zoom, where
// a dragged key snaps to, how far a drag of several keys moves them, what a box drawn over the rows
// takes, and the editor's zoom and pan of the time axis. Pure functions, no DOM, so each is tested
// on its own (__tests__/components/timelineEditor.test.tsx).

import {clampWindow, type TimeWindow} from "@/state/playbackTimeline";

import type {TimelineSnap} from "@/state/animation/timelineStore";

const STEPS = [1, 2, 5];

/** The ruler's step: the smallest 1 / 2 / 5 × 10ⁿ seconds that is at least `minPx` wide. */
export function rulerStep(view: TimeWindow, widthPx: number, minPx = 64): number {
    const span = view.end - view.start;
    if (!(span > 0) || !(widthPx > 0)) return 1;
    const perPx = span / widthPx;
    const want = perPx * minPx;
    let pow = Math.pow(10, Math.floor(Math.log10(want)));
    for (;;) {
        for (const s of STEPS) if (s * pow >= want - 1e-12) return s * pow;
        pow *= 10;
    }
}

/** The ruler's ticks: every `step` from the window's start (rounded) to its end. */
export function rulerTicks(view: TimeWindow, widthPx: number, minPx = 64): {step: number; ticks: number[]} {
    const step = rulerStep(view, widthPx, minPx);
    const ticks: number[] = [];
    const first = Math.ceil(view.start / step - 1e-9) * step;
    for (let t = first, i = 0; t <= view.end + 1e-9 && i < 1000; i++, t = first + i * step) ticks.push(Math.round(t / step) * step);
    return {step, ticks};
}

/** A tick's label: seconds with as many decimals as the step needs. */
export function tickLabel(t: number, step: number): string {
    const decimals = step >= 1 ? 0 : Math.min(3, Math.ceil(-Math.log10(step) - 1e-9));
    return `${t.toFixed(decimals)}s`;
}

/** Where a time a key is dragged to snaps: with snapping on, to the nearest of `targets` (other
 *  keys, the playhead, markers) within `thresholdPx`, else to the grid's step; off, where it is.
 *  Never before 0. */
export function snapTime(t: number, snap: TimelineSnap, targets: readonly number[], pxPerSecond: number, thresholdPx = 6): number {
    const at = Math.max(0, t);
    if (!snap.enabled) return at;
    if (snap.toKeys && pxPerSecond > 0) {
        let best: number | null = null;
        let bestPx = thresholdPx;
        for (const target of targets) {
            const px = Math.abs(target - at) * pxPerSecond;
            if (px <= bestPx) {
                bestPx = px;
                best = target;
            }
        }
        if (best !== null) return Math.max(0, best);
    }
    return snap.step > 0 ? Math.max(0, Math.round(at / snap.step) * snap.step) : at;
}

/** How far a drag moves the dragged keys: the grabbed key (at `anchor` when grabbed) goes to where
 *  the pointer took it, snapped, and the others go as far, none before 0. */
export function dragDelta(anchor: number, pointerDelta: number, earliest: number, snapped: (t: number) => number): number {
    let dt = snapped(anchor + pointerDelta) - anchor;
    if (earliest + dt < 0) dt = -earliest;
    return dt;
}

/** The keys' new times after a drag of `dt`: id to seconds. */
export function draggedTimes(start: ReadonlyMap<string, number>, dt: number): Map<string, number> {
    const out = new Map<string, number>();
    for (const [id, t] of start) out.set(id, Math.max(0, t + dt));
    return out;
}

/** The keys a box from time `t0` to `t1`, over rows `row0` to `row1` (inclusive, either way round),
 *  takes. `rows` are the tracks' keys in the order they are drawn. */
export function keysInBox(
    rows: readonly {track: string; keys: readonly {id: string; t: number}[]}[],
    t0: number,
    t1: number,
    row0: number,
    row1: number,
): {track: string; key: string}[] {
    const lo = Math.min(t0, t1), hi = Math.max(t0, t1);
    const r0 = Math.max(0, Math.min(row0, row1)), r1 = Math.min(rows.length - 1, Math.max(row0, row1));
    const out: {track: string; key: string}[] = [];
    for (let r = r0; r <= r1; r++) for (const k of rows[r].keys) if (k.t >= lo && k.t <= hi) out.push({track: rows[r].track, key: k.id});
    return out;
}

/** The window panned by `dt` seconds, kept in 0..duration. */
export function panWindow(view: TimeWindow, dt: number, duration: number): TimeWindow {
    return clampWindow({start: view.start + dt, end: view.end + dt}, duration);
}

/** The editor's time axis runs a little past the clock's end, so a key can be dragged after the last. */
export const axisLength = (duration: number): number => Math.max(1, duration * 1.05);
