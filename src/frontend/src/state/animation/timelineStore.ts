// The animation timeline's tracks and what the timeline editor (components/timeline/
// TimelineEditor.tsx) has selected, copied and how it snaps. Anything that has keys at moments on
// the playback clock (state/playbackClock.ts) shows them by registering a track: the scene cameras
// (./sceneCameras.ts), an FEA panel's result steps, a plugin's own events (`ctx.timeline`, plugin
// API 1.46.0). A track that says how keys are moved, deleted, inserted, copied and pasted can be
// edited from the editor; one that does not is shown read-only. The editor works on the keys
// through the track: the track's owner keeps the keys and does its own undo.
//
// The clock's own tracks (a replay, a timed layer) appear in the editor as read-only rows with their
// sample ticks without registering here: the editor reads them from the clock.
//
// A tiny external store, no React and no three.js, so a panel, a command and a plugin use it alike.

import {TIME_EPSILON} from "@/state/playbackTimeline";

export interface TimelineKey {
    /** Unique within its track. */
    id: string;
    /** Seconds on the playback clock. */
    t: number;
    /** What the key is, for its tooltip. */
    label?: string;
}

export interface TimelineTrackSpec {
    /** Unique among the tracks; registering an id in use replaces that track. */
    id: string;
    label: string;
    /** Rows of one group are drawn together under its name ("Cameras", "FEA", a plugin's name). */
    group?: string;
    /** The keys' colour, as CSS. */
    color?: string;
    /** Order among the tracks, lower first. Default 0. */
    order?: number;
    keys: readonly TimelineKey[];
    /** The id of the playback clock's track that this one draws the keys of: that clock track is
     *  then not listed again as a read-only row. */
    clockTrack?: string;
    /** Move keys to new times (seconds, id to time). Left out: keys cannot be dragged. */
    moveKeys?(moves: ReadonlyMap<string, number>): void;
    deleteKeys?(ids: readonly string[]): void;
    /** Put a key at `t` (the editor's "+" on the row). */
    insertKey?(t: number): void;
    /** What the clipboard holds for these keys; with `pasteKeys`, keys can be copied and pasted. */
    copyKeys?(ids: readonly string[]): unknown;
    /** Paste what `copyKeys` returned, its first key at `at`. */
    pasteKeys?(data: unknown, at: number): void;
    /** A key was double-clicked (the editor has gone to its time already). */
    activateKey?(id: string): void;
    /** The row's label was clicked. */
    selectTrack?(): void;
    /** Whether the row is the one its owner has chosen (drawn highlighted). */
    active?: boolean;
}

export interface TimelineTrackHandle {
    /** Change what the track is (keys, label, callbacks); what is left out stays. */
    update(change: Partial<Omit<TimelineTrackSpec, "id">>): void;
    setKeys(keys: readonly TimelineKey[]): void;
    remove(): void;
}

export interface TimelineSnap {
    enabled: boolean;
    /** The grid a dragged key snaps to, seconds; 0: no grid. */
    step: number;
    /** Snap to other keys, the playhead and the markers too. */
    toKeys: boolean;
}

/** A selected key: its track and its id. */
export interface KeyRef {
    track: string;
    key: string;
}

export interface TimelineState {
    readonly tracks: readonly (TimelineTrackSpec & {owner: string})[];
    /** Selected keys, as `keyRefId` strings. */
    readonly selection: ReadonlySet<string>;
    readonly snap: TimelineSnap;
    /** What was copied last: the track it came from and the track's own data. */
    readonly clipboard: {track: string; data: unknown} | null;
}

const SEP = "\u0001";
export const keyRefId = (track: string, key: string): string => `${track}${SEP}${key}`;
export const parseKeyRef = (id: string): KeyRef => {
    const at = id.indexOf(SEP);
    return {track: id.slice(0, at), key: id.slice(at + 1)};
};

export const SNAP_STEPS: readonly number[] = [0.01, 0.05, 0.1, 0.25, 0.5, 1];

let state: TimelineState = {tracks: [], selection: new Set(), snap: {enabled: true, step: 0.1, toKeys: true}, clipboard: null};
const listeners = new Set<() => void>();

function set(next: Partial<TimelineState>): void {
    state = {...state, ...next};
    for (const l of listeners) l();
}

const byOrder = (a: TimelineTrackSpec, b: TimelineTrackSpec) =>
    (a.order ?? 0) - (b.order ?? 0) || (a.group ?? "").localeCompare(b.group ?? "") || a.label.localeCompare(b.label);

/** The selection kept to keys that still exist. */
function pruned(tracks: TimelineState["tracks"], selection: ReadonlySet<string>): ReadonlySet<string> {
    if (!selection.size) return selection;
    const live = new Set<string>();
    for (const t of tracks) for (const k of t.keys) live.add(keyRefId(t.id, k.id));
    let same = true;
    for (const id of selection) if (!live.has(id)) same = false;
    if (same) return selection;
    return new Set([...selection].filter((id) => live.has(id)));
}

function replaceTracks(tracks: TimelineState["tracks"]): void {
    const sorted = [...tracks].sort(byOrder);
    set({tracks: sorted, selection: pruned(sorted, state.selection)});
}

/** Add (or replace) a track of the timeline. `owner` is who registered it ("core", a plugin id). */
export function registerTimelineTrack(spec: TimelineTrackSpec, owner = "core"): TimelineTrackHandle {
    let current = {...spec, owner};
    replaceTracks([...state.tracks.filter((t) => t.id !== spec.id), current]);
    const live = () => state.tracks.some((t) => t === current);
    return {
        update(change) {
            if (!live()) return;
            const next = {...current, ...change, id: current.id, owner};
            replaceTracks(state.tracks.map((t) => (t === current ? next : t)));
            current = next;
        },
        setKeys(keys) {
            this.update({keys});
        },
        remove() {
            if (!live()) return;
            replaceTracks(state.tracks.filter((t) => t !== current));
        },
    };
}

/** Take every track `owner` registered off the timeline (a plugin unloading). */
export function removeTimelineTracksOf(owner: string): void {
    if (state.tracks.some((t) => t.owner === owner)) replaceTracks(state.tracks.filter((t) => t.owner !== owner));
}

export const timelineStore = {
    get: (): TimelineState => state,
    subscribe(listener: () => void): () => void {
        listeners.add(listener);
        return () => void listeners.delete(listener);
    },
    track: (id: string) => state.tracks.find((t) => t.id === id) ?? null,

    // ── Selection ──────────────────────────────────────────────────────────
    /** Select `refs`; `mode` "add" adds them, "toggle" flips each, "replace" (default) selects only them. */
    select(refs: readonly KeyRef[], mode: "replace" | "add" | "toggle" = "replace"): void {
        const next = new Set(mode === "replace" ? [] : state.selection);
        for (const r of refs) {
            const id = keyRefId(r.track, r.key);
            if (mode === "toggle" && next.has(id)) next.delete(id);
            else next.add(id);
        }
        set({selection: next});
    },
    clearSelection(): void {
        if (state.selection.size) set({selection: new Set()});
    },
    selectAll(): void {
        set({selection: new Set(state.tracks.flatMap((t) => t.keys.map((k) => keyRefId(t.id, k.id))))});
    },
    isSelected: (track: string, key: string): boolean => state.selection.has(keyRefId(track, key)),
    /** The selection grouped by track: track id to key ids. */
    selectedByTrack(): Map<string, string[]> {
        const out = new Map<string, string[]>();
        for (const id of state.selection) {
            const {track, key} = parseKeyRef(id);
            out.set(track, [...(out.get(track) ?? []), key]);
        }
        return out;
    },

    // ── Edits, through each track ──────────────────────────────────────────
    /** Delete the selected keys of every track that deletes keys. True when one did. */
    deleteSelected(): boolean {
        let done = false;
        for (const [trackId, ids] of this.selectedByTrack()) {
            const track = this.track(trackId);
            if (track?.deleteKeys && ids.length) {
                track.deleteKeys(ids);
                done = true;
            }
        }
        if (done) set({selection: pruned(state.tracks, state.selection)});
        return done;
    },
    /** Move the selected keys by `dt` seconds (each track that moves keys). True when one did. */
    nudgeSelected(dt: number): boolean {
        let done = false;
        for (const [trackId, ids] of this.selectedByTrack()) {
            const track = this.track(trackId);
            if (!track?.moveKeys) continue;
            const moves = new Map<string, number>();
            for (const k of track.keys) if (ids.includes(k.id)) moves.set(k.id, Math.max(0, k.t + dt));
            if (moves.size) {
                track.moveKeys(moves);
                done = true;
            }
        }
        return done;
    },
    /** Copy the selected keys of one track (the first selected that copies). True when it did. */
    copySelected(): boolean {
        for (const [trackId, ids] of this.selectedByTrack()) {
            const track = this.track(trackId);
            if (!track?.copyKeys || !track.pasteKeys) continue;
            const data = track.copyKeys(ids);
            if (data === null || data === undefined) continue;
            set({clipboard: {track: trackId, data}});
            return true;
        }
        return false;
    },
    /** Paste the clipboard at `at`, into the track it was copied from or `into`. True when it did. */
    paste(at: number, into?: string): boolean {
        const clip = state.clipboard;
        if (!clip) return false;
        const track = this.track(into ?? clip.track) ?? this.track(clip.track);
        if (!track?.pasteKeys) return false;
        track.pasteKeys(clip.data, at);
        return true;
    },
    setSnap(change: Partial<TimelineSnap>): void {
        set({snap: {...state.snap, ...change}});
    },

    // ── Reading keys ───────────────────────────────────────────────────────
    /** Every key's time, of every track, ascending without repeats. */
    keyTimes(): number[] {
        const all = state.tracks.flatMap((t) => t.keys.map((k) => k.t)).sort((a, b) => a - b);
        return all.filter((t, i) => i === 0 || t - all[i - 1] > TIME_EPSILON);
    },
    /** The next key's time after (`direction` 1) or the last before (-1) `t`, of any track; null for none. */
    nextKeyTime(t: number, direction: 1 | -1): number | null {
        const times = this.keyTimes();
        if (direction > 0) return times.find((k) => k > t + 1e-4) ?? null;
        for (let i = times.length - 1; i >= 0; i--) if (times[i] < t - 1e-4) return times[i];
        return null;
    },

    /** Back to nothing (tests). */
    reset(): void {
        state = {tracks: [], selection: new Set(), snap: {enabled: true, step: 0.1, toKeys: true}, clipboard: null};
        for (const l of listeners) l();
    },
};
