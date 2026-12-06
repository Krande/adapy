// The timeline's tracks and the editor's selection, clipboard and snapping: what a panel or a
// plugin registers, and how the editor's edits reach a track through its own callbacks.
import assert from "node:assert/strict";
import {beforeEach, test} from "node:test";

import {keyRefId, registerTimelineTrack, removeTimelineTracksOf, timelineStore, type TimelineKey} from "@/state/animation/timelineStore";

beforeEach(() => timelineStore.reset());

/** A track that keeps its keys itself, as an owner does. */
function ownedTrack(id: string, times: number[], owner = "core") {
    let keys: TimelineKey[] = times.map((t, i) => ({id: `k${i}`, t}));
    const log: string[] = [];
    const handle = registerTimelineTrack(
        {
            id,
            label: id,
            keys,
            moveKeys: (moves) => {
                keys = keys.map((k) => (moves.has(k.id) ? {...k, t: moves.get(k.id)!} : k));
                handle.setKeys(keys);
                log.push(`move ${[...moves].map(([k, t]) => `${k}=${t}`).join(",")}`);
            },
            deleteKeys: (ids) => {
                keys = keys.filter((k) => !ids.includes(k.id));
                handle.setKeys(keys);
                log.push(`delete ${ids.join(",")}`);
            },
            copyKeys: (ids) => keys.filter((k) => ids.includes(k.id)).map((k) => k.t),
            pasteKeys: (data, at) => log.push(`paste ${JSON.stringify(data)} at ${at}`),
        },
        owner,
    );
    return {handle, log, keys: () => keys};
}

test("tracks are listed in order, replaced by id, and removed by handle or owner", () => {
    registerTimelineTrack({id: "b", label: "B", keys: [], order: 2});
    registerTimelineTrack({id: "a", label: "A", keys: [], order: 1});
    assert.deepEqual(timelineStore.get().tracks.map((t) => t.id), ["a", "b"]);
    const again = registerTimelineTrack({id: "a", label: "A2", keys: [], order: 3}, "plugin-x");
    assert.deepEqual(timelineStore.get().tracks.map((t) => t.label), ["B", "A2"]);
    again.update({label: "A3"});
    assert.equal(timelineStore.track("a")?.label, "A3");
    removeTimelineTracksOf("plugin-x");
    assert.deepEqual(timelineStore.get().tracks.map((t) => t.id), ["b"]);
});

test("a handle of a replaced track changes nothing", () => {
    const first = registerTimelineTrack({id: "a", label: "first", keys: []});
    registerTimelineTrack({id: "a", label: "second", keys: []});
    first.update({label: "stale"});
    first.remove();
    assert.equal(timelineStore.track("a")?.label, "second");
});

test("selecting: replace, add and toggle; keys that are gone leave the selection", () => {
    const t = ownedTrack("cam", [0, 1, 2]);
    timelineStore.select([{track: "cam", key: "k0"}]);
    timelineStore.select([{track: "cam", key: "k1"}], "add");
    assert.deepEqual([...timelineStore.get().selection], [keyRefId("cam", "k0"), keyRefId("cam", "k1")]);
    timelineStore.select([{track: "cam", key: "k0"}], "toggle");
    assert.deepEqual([...timelineStore.get().selection], [keyRefId("cam", "k1")]);
    t.handle.setKeys([{id: "k0", t: 0}]);
    assert.equal(timelineStore.get().selection.size, 0, "k1 is gone");
    timelineStore.selectAll();
    assert.equal(timelineStore.get().selection.size, 1);
});

test("delete, nudge, copy and paste reach each track through its own callbacks", () => {
    const a = ownedTrack("a", [0, 1, 2]);
    const b = ownedTrack("b", [5]);
    registerTimelineTrack({id: "ro", label: "read-only", keys: [{id: "x", t: 1}]});
    timelineStore.select([{track: "a", key: "k1"}, {track: "b", key: "k0"}, {track: "ro", key: "x"}]);
    assert.equal(timelineStore.nudgeSelected(0.5), true);
    assert.deepEqual(a.keys().map((k) => k.t), [0, 1.5, 2]);
    assert.deepEqual(b.keys().map((k) => k.t), [5.5]);
    assert.equal(timelineStore.copySelected(), true);
    assert.deepEqual(timelineStore.get().clipboard, {track: "a", data: [1.5]});
    assert.equal(timelineStore.paste(3), true);
    assert.deepEqual(a.log.slice(-1), ["paste [1.5] at 3"]);
    assert.equal(timelineStore.deleteSelected(), true);
    assert.deepEqual(a.keys().map((k) => k.id), ["k0", "k2"]);
    assert.equal(b.keys().length, 0);
    assert.deepEqual([...timelineStore.get().selection], [keyRefId("ro", "x")], "a read-only key stays");
    assert.equal(timelineStore.deleteSelected(), false);
});

test("the next and previous key of any track", () => {
    ownedTrack("a", [0, 2]);
    ownedTrack("b", [1, 2]);
    assert.deepEqual(timelineStore.keyTimes(), [0, 1, 2]);
    assert.equal(timelineStore.nextKeyTime(0, 1), 1);
    assert.equal(timelineStore.nextKeyTime(1.5, -1), 1);
    assert.equal(timelineStore.nextKeyTime(2, 1), null);
});
