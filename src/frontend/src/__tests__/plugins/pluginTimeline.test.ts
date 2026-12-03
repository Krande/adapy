// `ctx.timeline` (plugin API 1.46.0): a plugin's rows of the timeline editor, kept apart from every
// other plugin's by id and removed with the plugin's other scene things; the clock's play range; the
// scene cameras, read-only.
import assert from "node:assert/strict";
import {beforeEach, test} from "node:test";

const {makePluginTimeline} = await import("@/plugins/pluginTimeline");
const {PLUGIN_API_VERSION} = await import("@/plugins/registry");
const {VIEWER_CORE_API_VERSION} = await import("@/viewer-core");
const {releaseOwnerLayers} = await import("@/plugins/sceneLayers");
const {timelineStore} = await import("@/state/animation/timelineStore");
const {playbackClock} = await import("@/state/playbackClock");
const {addCamera, keyCamera, resetSceneCameras} = await import("@/state/animation/sceneCameras");

beforeEach(() => {
    timelineStore.reset();
    resetSceneCameras();
    playbackClock.setRange(null);
});

test("the plugin API has ctx.timeline: 1.46.0 or later, the two versions in step", () => {
    const [major, minor] = PLUGIN_API_VERSION.split(".").map(Number);
    assert.ok(major > 1 || (major === 1 && minor >= 46), PLUGIN_API_VERSION);
    assert.equal(VIEWER_CORE_API_VERSION, PLUGIN_API_VERSION);
});

test("a plugin's tracks are its own: namespaced, grouped under it, and gone with scene.remove", () => {
    const a = makePluginTimeline("plug-a");
    const b = makePluginTimeline("plug-b");
    const moved: string[] = [];
    const handle = a.addTrack({id: "events", label: "Events", keys: [{id: "1", t: 1}], moveKeys: (m) => moved.push(...m.keys()), playbackTrack: "run"});
    b.addTrack({id: "events", label: "B events", keys: []});
    const tracks = timelineStore.get().tracks;
    assert.deepEqual(tracks.map((t) => [t.id, t.group, t.owner]).sort(), [["plug-a:events", "plug-a", "plug-a"], ["plug-b:events", "plug-b", "plug-b"]]);
    assert.equal(timelineStore.track("plug-a:events")?.clockTrack, "plug-a:run", "its playback track, by the namespaced id");
    timelineStore.track("plug-a:events")!.moveKeys!(new Map([["1", 2]]));
    assert.deepEqual(moved, ["1"]);
    handle.setKeys([{id: "1", t: 2}, {id: "2", t: 3}]);
    assert.equal(timelineStore.track("plug-a:events")?.keys.length, 2);
    releaseOwnerLayers("plug-a");
    assert.deepEqual(timelineStore.get().tracks.map((t) => t.id), ["plug-b:events"]);
});

test("the play range and the scene cameras", () => {
    const tl = makePluginTimeline("p");
    tl.setRange({start: 1, end: 2});
    assert.deepEqual(tl.range(), {start: 1, end: 2});
    tl.setRange(null);
    assert.equal(tl.range(), null);
    const id = addCamera({position: [0, 0, 0], target: [1, 0, 0], fovDeg: 50}, "Drone");
    keyCamera(id, 2);
    assert.deepEqual(tl.cameras(), [{id, name: "Drone", keyTimes: [2]}]);
});
