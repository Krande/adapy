// `ctx.timeline` (plugin API 1.46.0): a plugin's rows of the animation timeline editor (the Timeline
// panel, components/timeline), over core's timeline store (state/animation/timelineStore.ts).
//
// A track is keys at moments of the playback clock. A plugin that says how its keys are moved,
// deleted, inserted, copied and pasted gets them edited in the editor (it keeps the keys and is
// told what changed, and does its own undo); one that does not has them shown read-only, as
// markers a person can go to. The ids are the plugin's own: core keeps them apart from every other
// plugin's. A plugin's tracks go with `ctx.scene.remove(pluginId)`, as its playback tracks do.
//
// Beside the tracks: the play range (in / out points) the clock plays and loops within, opening the
// Timeline panel, and the scene cameras, read-only, with looking through one.

import {CORE_PANEL_IDS} from "@/layout/corePanelIds";
import {playbackClock} from "@/state/playbackClock";
import {useSceneCameras} from "@/state/animation/sceneCameras";
import {registerTimelineTrack, type TimelineKey, type TimelineTrackSpec} from "@/state/animation/timelineStore";

import {own} from "./sceneLayers";

export type PluginTimelineKey = TimelineKey;

export interface PluginTimelineTrack {
    /** Unique among the plugin's tracks. */
    id: string;
    label: string;
    /** The heading its row is drawn under: the plugin's id when left out. */
    group?: string;
    color?: string;
    order?: number;
    keys: readonly PluginTimelineKey[];
    /** The id of the plugin's own playback track (`ctx.playback.addTrack`) whose samples this row
     *  draws the keys of: that track is then not listed again as a read-only row. */
    playbackTrack?: string;
    moveKeys?(moves: ReadonlyMap<string, number>): void;
    deleteKeys?(ids: readonly string[]): void;
    insertKey?(t: number): void;
    copyKeys?(ids: readonly string[]): unknown;
    pasteKeys?(data: unknown, at: number): void;
    /** A key was double-clicked; the clock has gone to its time. */
    activateKey?(id: string): void;
    /** The row's label was clicked. */
    selectTrack?(): void;
}

export interface PluginTimelineTrackHandle {
    /** Change the track; what is left out stays. */
    update(change: Partial<Omit<PluginTimelineTrack, "id">>): void;
    setKeys(keys: readonly PluginTimelineKey[]): void;
    remove(): void;
}

export interface PluginSceneCameraInfo {
    id: string;
    name: string;
    /** Its keys' times, seconds. */
    keyTimes: number[];
}

export interface PluginTimeline {
    addTrack(track: PluginTimelineTrack): PluginTimelineTrackHandle;
    /** Play (and loop) only between `start` and `end` seconds; null plays all of it. */
    setRange(range: {start: number; end: number} | null): void;
    range(): {start: number; end: number} | null;
    /** Open the Timeline panel. */
    open(): void;
    /** The scene cameras the user made. */
    cameras(): PluginSceneCameraInfo[];
    /** Look through a scene camera (its animation plays through the view), or null for the free view. */
    lookThrough(cameraId: string | null): void;
}

export function makePluginTimeline(owner: string): PluginTimeline {
    const spec = (track: Partial<PluginTimelineTrack>): Partial<TimelineTrackSpec> => {
        const {playbackTrack, ...rest} = track;
        return {...rest, ...(playbackTrack !== undefined ? {clockTrack: `${owner}:${playbackTrack}`} : {})};
    };
    return {
        addTrack: (track) => {
            const handle = registerTimelineTrack({group: owner, ...(spec(track) as TimelineTrackSpec), id: `${owner}:${track.id}`}, owner);
            const remove = own(owner, handle.remove);
            return {
                update: (change) => handle.update(spec(change)),
                setKeys: (keys) => handle.setKeys(keys),
                remove,
            };
        },
        setRange: (range) => playbackClock.setRange(range),
        range: () => playbackClock.range(),
        // Loaded on use: the panel catalogue imports every store.
        open: () => void import("@/layout/panelActions").then((m) => m.reveal(CORE_PANEL_IDS.timeline)),
        cameras: () => {
            // Read from the store without installing the director: listing draws nothing.
            const cameras = useSceneCameras.getState().doc.cameras;
            return cameras.map((c) => ({id: c.id, name: c.name, keyTimes: c.keys.map((k) => k.t)}));
        },
        lookThrough: (cameraId) => {
            void import("@/state/animation/cameraActions").then((m) => m.setLookThroughFor(cameraId));
        },
    };
}
