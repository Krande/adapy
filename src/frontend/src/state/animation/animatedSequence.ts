// An animated sequence: what a user did over a stretch of time, kept so it plays again exactly --
// the camera they flew (a scene camera's keys) and the state of every sequence channel
// (./sequenceChannels.ts: the procedural model as it was built, its compiled result, the builder's
// view, the UI's mode) at each moment it changed.
//
// RECORDING (`SequenceRecorder`) reads each channel's state when the recording starts (the initial
// state) and again whenever it changes (a step at that time), and samples the view's camera at the
// recording rate; when it stops, the camera samples are smoothed and fitted into keys
// (./cameraSmoothing.ts) and the whole is a document (`AnimatedSequenceDoc`).
//
// PLAYING (`SequencePlayer`) puts the document on the playback clock: one track as long as the
// sequence, the camera as a scene camera the view looks through, and a read-only timeline row per
// channel. Showing a time `t` puts back, channel by channel in their order, the value of the last
// step at or before `t` (the initial value before the first): the state at `t`, whatever was shown
// before -- so a scrub to 0 is the start again, and a seek anywhere is deterministic. A value that
// takes a while to put back (a compiled result loaded from storage) holds the clock until it is
// shown, and `settled()` says when everything asked for is on screen (what an export waits for
// before it takes a frame).
//
// SAVED as JSON in the scope's storage under `animated-sequences/`, or downloaded and opened as a
// file. `ada.viewer/animated-sequence@2` (written): a channel's step keeps the changes from the step
// before it (./sequenceDiff.ts), with the whole value every `KEYFRAME_EVERY` steps, and wherever the
// whole value is the shorter of the two. A recorded model changes a little at a time, so its steps
// are a small part of the whole document each. `@1` (read too): every step its whole value. In
// memory a sequence is the same either way: every step its whole value (unchanged parts shared).
// `models` (optional, added to @2 without a new version: a reader that does not know it leaves it
// out, and a file without it replays as before) names the stored models it was recorded on.
//
// No React, no three.js.

import type {PlaybackClock, PlaybackTrackHandle} from "@/state/playbackClock";

import {copyShot, type CameraKeyframe, type CameraSample, type CameraShot} from "./cameraKeyframes";
import {recordingToKeys} from "./cameraSmoothing";
import {listSequenceChannels, sameValue, sequenceChannel, setSequenceAssetScope, type SequenceChannel} from "./sequenceChannels";
import {applyPatch, asJson, diffJson, type PatchOp} from "./sequenceDiff";
import type {SequenceModelRef} from "./sequenceModel";
import {parseStarterSpaces, type StarterSpace} from "./starterCells";

/** The format a sequence is saved in. */
export const SEQUENCE_FORMAT = "ada.viewer/animated-sequence@2";
/** The first format: every step its whole value. Still read. */
export const SEQUENCE_FORMAT_V1 = "ada.viewer/animated-sequence@1";
/** A saved channel keeps a step's whole value at least this often (the rest are changes). */
export const KEYFRAME_EVERY = 20;
export const SEQUENCE_FOLDER = "animated-sequences/";
export const SEQUENCE_CLOCK_TRACK = "core:animated-sequence";
export const SEQUENCE_TRACK_GROUP = "Sequence";

export interface SequenceStep {
    /** Seconds from the start of the sequence. */
    t: number;
    value: unknown;
    /** What changed, for a person. */
    label?: string;
}

export interface SequenceChannelTrack {
    label: string;
    /** The state when the sequence starts. */
    initial: unknown;
    /** Time-ordered. */
    steps: SequenceStep[];
}

export interface SequenceCamera {
    name: string;
    shot: CameraShot;
    keys: CameraKeyframe[];
}

export interface AnimatedSequenceDoc {
    format: typeof SEQUENCE_FORMAT;
    name: string;
    /** ISO time it was recorded. */
    createdAt: string;
    /** The scope it was recorded in: stored compiled results are found there. */
    scope?: string;
    /** Seconds. */
    duration: number;
    /** The play range, or null for all of it. */
    range: {start: number; end: number} | null;
    /** The camera that films it, or null to leave the view's camera alone. */
    camera: SequenceCamera | null;
    channels: Record<string, SequenceChannelTrack>;
    /** The view it was recorded in (CSS pixels), for an export at the same size. */
    view?: {width: number; height: number};
    /** The stored models it was recorded on (scope, id, name and revision when recorded), each
     *  once: the replay opens them before it plays (./sequences.ts). Absent in a sequence recorded
     *  before them, which replays its documents under a placeholder id. */
    models?: SequenceModelRef[];
    /** The starter spaces of the new-model seeds known when it was recorded (./starterCells.ts):
     *  left out of the replay wherever it is opened, whatever seeds are known there. */
    starterSpaces?: StarterSpace[];
}

/** The `models` of a parsed file: the well-formed references, or none. */
function parseModelRefs(raw: unknown): SequenceModelRef[] | undefined {
    if (!Array.isArray(raw)) return undefined;
    const refs = raw
        .filter((m): m is Record<string, unknown> => !!m && typeof m === "object" && typeof m.scope === "string" && typeof m.modelId === "string")
        .map((m) => ({
            scope: m.scope as string,
            modelId: m.modelId as string,
            ...(typeof m.name === "string" ? {name: m.name} : {}),
            ...(typeof m.revision === "number" && Number.isFinite(m.revision) ? {revision: m.revision} : {}),
        }));
    return refs.length ? refs : undefined;
}

// ── The document ─────────────────────────────────────────────────────────────

/** The index of the last step at or before `t` (within 1 µs), or -1 before the first. */
export function stepIndexAt(steps: readonly SequenceStep[], t: number): number {
    let lo = 0;
    let hi = steps.length;
    while (lo < hi) {
        const mid = (lo + hi) >>> 1;
        if (steps[mid].t <= t + 1e-6) lo = mid + 1;
        else hi = mid;
    }
    return lo - 1;
}

/** A channel's value at `t`. */
export function valueAt(track: SequenceChannelTrack, t: number): unknown {
    const i = stepIndexAt(track.steps, t);
    return i < 0 ? track.initial : track.steps[i].value;
}

/** A step as saved (`@2`): its whole value (a keyframe), or the changes from the step before it. */
export interface StoredSequenceStep {
    t: number;
    value?: unknown;
    patch?: PatchOp[];
    label?: string;
}

/** A channel's steps as saved: each the changes from the one before (the first, from `initial`),
 *  the whole value every `keyframeEvery` steps and wherever that is the shorter. */
export function encodeSteps(initial: unknown, steps: readonly SequenceStep[], keyframeEvery = KEYFRAME_EVERY): StoredSequenceStep[] {
    let previous = asJson(initial);
    return steps.map((s, i) => {
        const value = asJson(s.value);
        const label = s.label ? {label: s.label} : {};
        let out: StoredSequenceStep = {t: s.t, value, ...label};
        if ((i + 1) % keyframeEvery !== 0) {
            const patch = diffJson(previous, value);
            if (JSON.stringify(patch).length < JSON.stringify(value).length) out = {t: s.t, patch, ...label};
        }
        previous = value;
        return out;
    });
}

/** A channel's saved steps back as whole values, in the order saved. A step whose changes cannot be
 *  applied is left out, and so is every one after it up to the next whole value. */
export function decodeSteps(id: string, initial: unknown, stored: readonly StoredSequenceStep[]): SequenceStep[] {
    const steps: SequenceStep[] = [];
    let previous: unknown = initial;
    let broken = false;
    for (const s of stored) {
        if (!s || typeof s !== "object") continue;
        let value: unknown;
        if ("value" in s) {
            value = s.value;
            broken = false;
        } else if (Array.isArray(s.patch) && !broken) {
            try {
                value = applyPatch(previous, s.patch);
            } catch (err) {
                console.warn(`[sequence] channel ${id}: a step's changes could not be applied; its steps up to the next whole value are left out`, err);
                broken = true;
                continue;
            }
        } else {
            broken = true;
            continue;
        }
        previous = value;
        steps.push({t: s.t, value, ...(typeof s.label === "string" ? {label: s.label} : {})});
    }
    return steps;
}

/** The document as JSON text (`@2`). */
export function serialiseSequence(doc: AnimatedSequenceDoc): string {
    const channels: Record<string, {label: string; initial: unknown; steps: StoredSequenceStep[]}> = {};
    for (const [id, track] of Object.entries(doc.channels)) channels[id] = {label: track.label, initial: asJson(track.initial), steps: encodeSteps(track.initial, track.steps)};
    return JSON.stringify({...doc, format: SEQUENCE_FORMAT, keyframeEvery: KEYFRAME_EVERY, channels});
}

/** A sequence read from JSON text (`@2`, or `@1`); throws, saying what is wrong, for text that is not one. */
export function parseSequence(text: string): AnimatedSequenceDoc {
    let doc: unknown;
    try {
        doc = JSON.parse(text);
    } catch {
        throw new Error("The file is not JSON");
    }
    const d = doc as (Omit<Partial<AnimatedSequenceDoc>, "format" | "channels"> & {format?: unknown; channels?: Record<string, {label?: unknown; initial?: unknown; steps?: StoredSequenceStep[]}>}) | null;
    if (!d || typeof d !== "object" || (d.format !== SEQUENCE_FORMAT && d.format !== SEQUENCE_FORMAT_V1)) throw new Error(`Not an animated sequence (expected format "${SEQUENCE_FORMAT}")`);
    if (!(typeof d.duration === "number" && d.duration >= 0)) throw new Error("A sequence needs a duration");
    if (!d.channels || typeof d.channels !== "object") throw new Error("A sequence needs its channels");
    const channels: Record<string, SequenceChannelTrack> = {};
    for (const [id, c] of Object.entries(d.channels)) {
        if (!c || !Array.isArray(c.steps)) throw new Error(`Channel ${id} has no steps`);
        const initial = c.initial ?? null;
        // @1: every step its whole value. @2: decoded in the order saved, the order they were recorded.
        const decoded = d.format === SEQUENCE_FORMAT_V1 ? (c.steps as SequenceStep[]).filter((s) => s && typeof s === "object") : decodeSteps(id, initial, c.steps);
        const steps = decoded.filter((s) => typeof s.t === "number" && Number.isFinite(s.t)).sort((a, b) => a.t - b.t);
        channels[id] = {label: String(c.label ?? id), initial, steps};
    }
    const models = parseModelRefs((d as {models?: unknown}).models);
    const starterSpaces = parseStarterSpaces((d as {starterSpaces?: unknown}).starterSpaces);
    const camera = d.camera && Array.isArray(d.camera.keys) && d.camera.shot ? {name: String(d.camera.name ?? "Sequence camera"), shot: d.camera.shot, keys: d.camera.keys} : null;
    return {
        format: SEQUENCE_FORMAT,
        name: typeof d.name === "string" && d.name.trim() ? d.name.trim() : "Animated sequence",
        createdAt: typeof d.createdAt === "string" ? d.createdAt : new Date(0).toISOString(),
        ...(typeof d.scope === "string" ? {scope: d.scope} : {}),
        duration: d.duration,
        range: d.range && Number.isFinite(d.range.start) && Number.isFinite(d.range.end) ? {start: d.range.start, end: d.range.end} : null,
        camera,
        channels,
        ...(d.view && Number.isFinite(d.view.width) && Number.isFinite(d.view.height) ? {view: {width: d.view.width, height: d.view.height}} : {}),
        ...(models ? {models} : {}),
        ...(starterSpaces ? {starterSpaces} : {}),
    };
}

/** Every stored file the sequence's channels show (`SequenceChannel.assets`), without repeats. */
export function sequenceAssets(doc: AnimatedSequenceDoc): string[] {
    const keys = new Set<string>();
    for (const [id, track] of Object.entries(doc.channels)) {
        const channel = sequenceChannel(id);
        if (!channel?.assets) continue;
        for (const value of [track.initial, ...track.steps.map((s) => s.value)]) for (const k of channel.assets(value)) if (k) keys.add(k);
    }
    return [...keys];
}

/** The sequence with its stored files' keys renamed (where copies of them were put). */
export function withSequenceAssets(doc: AnimatedSequenceDoc, rename: (key: string) => string): AnimatedSequenceDoc {
    const channels: Record<string, SequenceChannelTrack> = {};
    for (const [id, track] of Object.entries(doc.channels)) {
        const channel = sequenceChannel(id);
        const re = channel?.withAssets ? (v: unknown) => channel.withAssets!(v, rename) : (v: unknown) => v;
        channels[id] = {...track, initial: re(track.initial), steps: track.steps.map((s) => ({...s, value: re(s.value)}))};
    }
    return {...doc, channels};
}

/** Where a saved sequence keeps its copy of a stored file: beside it, in a folder of its own. */
export function sequenceAssetKey(sequenceName: string, key: string): string {
    const base = sequenceKey(sequenceName).replace(/\.sequence\.json$/, ".files/");
    // A copy already (another sequence's, or this one's before a rename): its own name. Else the
    // whole key, flattened: two results named alike in different folders stay two files.
    const copied = key.startsWith(SEQUENCE_FOLDER) && key.includes(".files/");
    return `${base}${copied ? key.slice(key.lastIndexOf("/") + 1) : key.replace(/[^A-Za-z0-9._-]+/g, "_")}`;
}

/** The file a sequence is stored as in a scope: `animated-sequences/<name>.sequence.json`. */
export function sequenceKey(name: string): string {
    const slug = name.trim().replace(/[^A-Za-z0-9._-]+/g, "-").replace(/^-+|-+$/g, "") || "sequence";
    return `${SEQUENCE_FOLDER}${slug}.sequence.json`;
}

// ── Recording ────────────────────────────────────────────────────────────────

export interface RecorderDeps {
    /** Milliseconds, as `performance.now()`. */
    now(): number;
    /** Ask for `frame` to be called on the next display frame; returns the cancel. */
    onFrame(frame: () => void): () => void;
    /** The view's camera in the scene's coordinates, or null without a view. */
    viewShot(): CameraShot | null;
    /** The view's size in CSS pixels, when known. */
    viewSize?(): {width: number; height: number} | null;
}

export interface RecordOptions {
    name: string;
    scope?: string;
    /** Camera samples a second. */
    hz: number;
    /** The camera's smoothing (seconds) and key tolerance (scene units): cameraSmoothing.ts. */
    smoothing: number;
    tolerance: number;
    /** Record the camera too. Default true. */
    camera?: boolean;
}

/** One recording: started at construction, ended by `stop`. */
export class SequenceRecorder {
    private readonly t0: number;
    private readonly tracks = new Map<string, {channel: SequenceChannel; track: SequenceChannelTrack; last: unknown}>();
    private readonly offs: (() => void)[] = [];
    private readonly samples: CameraSample[] = [];
    private lastSample = -Infinity;
    private stopped = false;
    private cancelFrame: (() => void) | null = null;

    constructor(
        private readonly deps: RecorderDeps,
        private readonly options: RecordOptions,
        channels: readonly SequenceChannel[] = listSequenceChannels(),
    ) {
        this.t0 = deps.now();
        for (const channel of channels) {
            let initial: unknown;
            try {
                initial = channel.capture();
            } catch (err) {
                console.warn(`[sequence] channel ${channel.id} could not be read; it is not recorded`, err);
                continue;
            }
            const held = {channel, track: {label: channel.label, initial, steps: [] as SequenceStep[]}, last: initial};
            this.tracks.set(channel.id, held);
            this.offs.push(channel.subscribe(() => this.onChange(channel.id)));
        }
        if (options.camera !== false) this.frame();
    }

    /** Seconds since the recording started. */
    time(): number {
        return Math.max(0, (this.deps.now() - this.t0) / 1000);
    }

    private onChange(id: string): void {
        if (this.stopped) return;
        const held = this.tracks.get(id);
        if (!held) return;
        let value: unknown;
        try {
            value = held.channel.capture();
        } catch {
            return;
        }
        if (sameValue(held.channel, value, held.last)) return;
        const label = held.channel.describe?.(value, held.last);
        const t = this.time();
        const steps = held.track.steps;
        // Two changes in one moment are one step: the later state.
        if (steps.length && t - steps[steps.length - 1].t < 1e-6) steps[steps.length - 1] = {t, value, ...(label ? {label} : {})};
        else steps.push({t, value, ...(label ? {label} : {})});
        held.last = value;
    }

    private frame(): void {
        if (this.stopped) return;
        const t = this.time();
        if (t - this.lastSample >= 1 / Math.max(1, this.options.hz) - 1e-9) {
            const shot = this.deps.viewShot();
            if (shot) {
                this.samples.push({t, shot: copyShot(shot)});
                this.lastSample = t;
            }
        }
        this.cancelFrame = this.deps.onFrame(() => this.frame());
    }

    /** How many steps and camera samples so far (a readout while recording). */
    progress(): {seconds: number; steps: number; samples: number} {
        let steps = 0;
        for (const {track} of this.tracks.values()) steps += track.steps.length;
        return {seconds: this.time(), steps, samples: this.samples.length};
    }

    /** End the recording: the document. */
    stop(): AnimatedSequenceDoc {
        const duration = this.time();
        if (!this.stopped) {
            // The camera where it ended, so the last key is at the end.
            const shot = this.options.camera !== false ? this.deps.viewShot() : null;
            if (shot && duration - this.lastSample > 1e-6) this.samples.push({t: duration, shot: copyShot(shot)});
        }
        this.stopped = true;
        this.cancelFrame?.();
        for (const off of this.offs.splice(0)) off();
        let n = 0;
        const keys = this.samples.length ? recordingToKeys(this.samples, this.options.smoothing, this.options.tolerance, () => `k${++n}`) : [];
        const channels: Record<string, SequenceChannelTrack> = {};
        for (const [id, {channel, track}] of this.tracks) {
            const done = channel.finalize ? {...track, ...channel.finalize({initial: track.initial, steps: track.steps})} : track;
            channels[id] = done;
        }
        const size = this.deps.viewSize?.() ?? null;
        return {
            format: SEQUENCE_FORMAT,
            name: this.options.name,
            createdAt: new Date().toISOString(),
            ...(this.options.scope ? {scope: this.options.scope} : {}),
            duration,
            range: null,
            camera: keys.length ? {name: `${this.options.name} camera`, shot: copyShot(keys[0].shot), keys} : null,
            channels,
            ...(size ? {view: size} : {}),
        };
    }
}

// ── Playing ──────────────────────────────────────────────────────────────────

export interface PlayerDeps {
    clock: PlaybackClock;
    /** Put the sequence's camera in the scene (null takes it away); returns its id. */
    putCamera(camera: SequenceCamera | null): string | null;
    /** Look through the camera `id` (null: the free view). */
    lookThrough(id: string | null): void;
    /** Show the channels' steps on the timeline; returns the function that takes them off. */
    showTracks?(doc: AnimatedSequenceDoc, seek: (t: number) => void): () => void;
    /** A channel the sequence has that this app does not (a plugin that is not loaded). */
    onMissing?(ids: string[]): void;
}

/** One sequence on the clock, from `load` until `close`. */
export class SequencePlayer {
    private doc: AnimatedSequenceDoc | null = null;
    private track: PlaybackTrackHandle | null = null;
    private untrack: (() => void) | null = null;
    private readonly target = new Map<string, number>();
    private readonly applied = new Map<string, number>();
    private running: Promise<void> | null = null;
    private heldClock = false;
    private cameraId: string | null = null;
    private readonly listeners = new Set<() => void>();

    constructor(private readonly deps: PlayerDeps) {}

    /** The sequence playing, or null. */
    sequence(): AnimatedSequenceDoc | null {
        return this.doc;
    }

    subscribe(listener: () => void): () => void {
        this.listeners.add(listener);
        return () => void this.listeners.delete(listener);
    }

    private changed(): void {
        for (const l of this.listeners) l();
    }

    /** Put `doc` on the clock and show its start. */
    load(doc: AnimatedSequenceDoc): void {
        this.close();
        this.doc = doc;
        setSequenceAssetScope(doc.scope ?? null);
        const missing = Object.keys(doc.channels).filter((id) => !sequenceChannel(id));
        if (missing.length) this.deps.onMissing?.(missing);
        this.cameraId = this.deps.putCamera(doc.camera);
        if (this.cameraId) this.deps.lookThrough(this.cameraId);
        const samples = Object.values(doc.channels).flatMap((c) => c.steps.map((s) => s.t));
        this.track = this.deps.clock.addTrack({
            id: SEQUENCE_CLOCK_TRACK,
            label: doc.name,
            duration: doc.duration,
            samples: samples.length ? samples : undefined,
            show: (t) => this.show(t),
        });
        this.deps.clock.setRange(doc.range);
        this.untrack = this.deps.showTracks?.(doc, (t) => {
            this.deps.clock.pause();
            this.deps.clock.seek(t);
        }) ?? null;
        this.deps.clock.pause();
        this.deps.clock.seek(doc.range?.start ?? 0);
        this.show(this.deps.clock.time());
        this.changed();
    }

    /** Put an edited version of the sequence on the clock in place of the one there (its steps
     *  retimed or deleted), keeping the time: the state there is shown again from the new steps. */
    update(doc: AnimatedSequenceDoc): void {
        if (!this.doc) return this.load(doc);
        this.doc = doc;
        setSequenceAssetScope(doc.scope ?? null);
        const samples = Object.values(doc.channels).flatMap((c) => c.steps.map((s) => s.t));
        this.track?.setDuration(doc.duration);
        this.track?.setSamples(samples.length ? samples : null);
        this.untrack?.();
        this.untrack = this.deps.showTracks?.(doc, (t) => {
            this.deps.clock.pause();
            this.deps.clock.seek(t);
        }) ?? null;
        if (this.cameraId) this.deps.putCamera(doc.camera);
        // The steps' indices moved: every channel is put back from the new steps.
        this.applied.clear();
        this.show(this.deps.clock.time());
        this.changed();
    }

    /** Take the sequence off the clock; what it put on screen stays as it is. */
    close(): void {
        if (!this.doc) return;
        this.track?.remove();
        this.track = null;
        this.untrack?.();
        this.untrack = null;
        if (this.cameraId) {
            this.deps.lookThrough(null);
            this.deps.putCamera(null);
        }
        this.cameraId = null;
        this.deps.clock.setRange(null);
        this.target.clear();
        this.applied.clear();
        this.doc = null;
        setSequenceAssetScope(null);
        this.changed();
    }

    /** Ask for the state at `t`: each channel's value there, put back in the channels' order. */
    show(t: number): void {
        const doc = this.doc;
        if (!doc) return;
        for (const [id, track] of Object.entries(doc.channels)) this.target.set(id, stepIndexAt(track.steps, t));
        this.kick();
    }

    /** Resolves once everything asked for so far is on screen. */
    settled(): Promise<void> {
        return this.running ?? Promise.resolve();
    }

    private kick(): void {
        // Nothing to put back: no work started, so a frame that changes nothing costs nothing.
        if (this.running || !this.pending()) return;
        this.running = this.applyPending().finally(() => {
            this.running = null;
            // Asked for again while the last one went on: go again.
            if (this.pending()) this.kick();
        });
    }

    private pending(): string | null {
        const doc = this.doc;
        if (!doc) return null;
        const order = (id: string) => sequenceChannel(id)?.order ?? 0;
        const ids = Object.keys(doc.channels).filter((id) => sequenceChannel(id)).sort((a, b) => order(a) - order(b) || a.localeCompare(b));
        return ids.find((id) => this.applied.get(id) !== this.target.get(id)) ?? null;
    }

    private async applyPending(): Promise<void> {
        try {
            for (let id = this.pending(); id !== null; id = this.pending()) {
                const doc = this.doc!;
                const channel = sequenceChannel(id)!;
                const index = this.target.get(id)!;
                const track = doc.channels[id];
                const value = index < 0 ? track.initial : track.steps[index].value;
                this.applied.set(id, index);
                let result: void | Promise<void>;
                try {
                    result = channel.apply(value);
                } catch (err) {
                    console.warn(`[sequence] channel ${id} could not show its state`, err);
                    continue;
                }
                if (result && typeof (result as Promise<void>).then === "function") {
                    // Something that takes a while: the clock waits for it, so it is on screen at its time.
                    if (this.deps.clock.state().playing && !this.heldClock) {
                        this.heldClock = true;
                        this.deps.clock.pause();
                    }
                    try {
                        await result;
                    } catch (err) {
                        console.warn(`[sequence] channel ${id} could not show its state`, err);
                    }
                }
            }
        } finally {
            if (this.heldClock) {
                this.heldClock = false;
                if (this.doc) this.deps.clock.play();
            }
        }
    }
}
