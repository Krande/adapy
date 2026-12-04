// The animation timeline editor: the ruler's steps, where a dragged key snaps, how a drag of several
// keys moves them, what a box takes, the rows it draws (registered tracks, then the clock's own
// tracks read-only), and its markup -- keys where their times are, the selected ones marked, the
// playhead and the play range. Also the FEA result steps as a timeline track.
import assert from "node:assert/strict";
import {beforeEach, test} from "node:test";
import React from "react";
import {renderToStaticMarkup} from "react-dom/server";

import TimelineEditor, {timelineRows} from "@/components/timeline/TimelineEditor";
import {axisLength, dragDelta, draggedTimes, keysInBox, panWindow, rulerStep, rulerTicks, snapTime, tickLabel} from "@/components/timeline/timelineModel";
import {feaStepTimeline} from "@/components/simulation/FeaResultTimeline";
import {registerTimelineTrack, timelineStore} from "@/state/animation/timelineStore";
import {playbackClock} from "@/state/playbackClock";
import {planTimelineFrames, MAX_TIMELINE_FRAMES} from "@/utils/scene/fea/animationExport/framePlan";

beforeEach(() => timelineStore.reset());

test("the ruler's step is the smallest 1 / 2 / 5 that leaves room for a label", () => {
    assert.equal(rulerStep({start: 0, end: 10}, 640), 1);
    assert.equal(rulerStep({start: 0, end: 10}, 300), 5);
    assert.equal(rulerStep({start: 0, end: 1}, 640), 0.1);
    assert.equal(rulerStep({start: 0, end: 100}, 640), 10);
    const {ticks, step} = rulerTicks({start: 0.25, end: 2.1}, 600, 60);
    assert.equal(step, 0.2);
    assert.equal(ticks[0], 0.4);
    assert.ok(ticks[ticks.length - 1] <= 2.1);
    assert.equal(tickLabel(0.4, 0.2), "0.4s");
    assert.equal(tickLabel(3, 1), "3s");
});

test("a dragged key snaps to a nearby key, the playhead or a marker, else to the step; off, nowhere", () => {
    const snap = {enabled: true, step: 0.5, toKeys: true};
    assert.equal(snapTime(1.03, snap, [1, 4], 100), 1, "3 px from a key");
    assert.equal(snapTime(1.2, snap, [1, 4], 100), 1, "20 px off: the step");
    assert.equal(snapTime(1.3, snap, [1, 4], 100), 1.5);
    assert.equal(snapTime(1.3, {...snap, toKeys: false}, [1.31], 100), 1.5);
    assert.equal(snapTime(1.3, {...snap, enabled: false}, [1.31], 100), 1.3);
    assert.equal(snapTime(-2, {...snap, enabled: false}, [], 100), 0, "never before 0");
});

test("a drag of several keys moves them all as far as the grabbed one, none before 0", () => {
    const noSnap = (t: number) => t;
    assert.ok(Math.abs(dragDelta(2, 0.7, 1, noSnap) - 0.7) < 1e-12);
    assert.equal(dragDelta(2, -5, 1, noSnap), -1, "the earliest stops at 0");
    assert.ok(Math.abs(dragDelta(2, 0.74, 1, (t) => Math.round(t * 2) / 2) - 0.5) < 1e-12, "snapped by the grabbed key");
    assert.deepEqual([...draggedTimes(new Map([["a", 1], ["b", 2]]), 0.5)], [["a", 1.5], ["b", 2.5]]);
});

test("a box takes the keys inside its time span and rows; panning stays inside the axis", () => {
    const rows = [
        {track: "a", keys: [{id: "1", t: 1}, {id: "2", t: 3}]},
        {track: "b", keys: [{id: "3", t: 2}]},
        {track: "c", keys: [{id: "4", t: 2}]},
    ];
    assert.deepEqual(keysInBox(rows, 2.5, 0.5, 1, 0), [{track: "a", key: "1"}, {track: "b", key: "3"}]);
    assert.deepEqual(keysInBox(rows, 0, 10, 5, 2), [{track: "c", key: "4"}]);
    assert.deepEqual(panWindow({start: 0, end: 2}, -1, 10), {start: 0, end: 2});
    assert.deepEqual(panWindow({start: 0, end: 2}, 9, 10), {start: 8, end: 10});
    assert.equal(axisLength(0), 1);
});

test("the rows: the registered tracks, then the clock's tracks no row draws already, read-only", () => {
    const tracks = [
        {id: "camera:1", label: "Cam", keys: [{id: "k", t: 1}], clockTrack: "core:camera-animation", group: "Cameras"},
        {id: "fea", label: "FEA", keys: [], group: "FEA"},
    ];
    const clockTracks = [
        {id: "core:camera-animation", label: "Camera animation", duration: 10},
        {id: "robot:run", label: "Replay", duration: 4},
    ];
    const samples = new Float64Array(5000).map((_, i) => i / 1000);
    const rows = timelineRows(tracks, clockTracks, (id) => (id === "robot:run" ? samples : null));
    assert.deepEqual(rows.map((r) => r.id), ["camera:1", "fea", "clock:robot:run"]);
    const replay = rows[2];
    assert.equal(replay.track, null, "read-only");
    assert.equal(replay.span, 4);
    assert.ok(replay.keys.length <= 600, `${replay.keys.length} ticks: thinned`);
    assert.deepEqual(timelineRows(tracks, clockTracks, () => null, (t) => t.group === "FEA", false).map((r) => r.id), ["fea"]);
});

test("the editor draws each key where its time is, the selected ones marked, and the playhead", () => {
    registerTimelineTrack({id: "cam", label: "Camera 1", group: "Cameras", keys: [{id: "a", t: 0}, {id: "b", t: 5}], moveKeys: () => {}, insertKey: () => {}});
    registerTimelineTrack({id: "events", label: "Events", keys: [{id: "e", t: 2}]});
    timelineStore.select([{track: "cam", key: "b"}]);
    const html = renderToStaticMarkup(<TimelineEditor tracks={undefined} duration={10} time={2.5} onSeek={() => {}} />);
    assert.equal((html.match(/data-timeline-key="true"/g) ?? []).length, 3);
    assert.match(html, /data-track="cam" data-key="b" data-selected="true"/);
    assert.match(html, /data-track="cam" data-key="a" data-selected="false"/);
    assert.match(html, /data-timeline-insert="cam"/, "an editable row offers +");
    assert.doesNotMatch(html, /data-timeline-insert="events"/);
    assert.match(html, /data-timeline-playhead="2.500"/);
    // 600 px wide (no layout in a static render) over 10.5 s: a key at 5 s is at 285.7 px.
    assert.match(html, /left:285\.71/);
    assert.match(html, /Camera 1/);
});

test("on the clock's axis the editor shows the play range", () => {
    const track = playbackClock.addTrack({id: "t", duration: 8, show: () => {}});
    try {
        playbackClock.setRange({start: 2, end: 4});
        const html = renderToStaticMarkup(<TimelineEditor />);
        assert.match(html, /data-timeline-range="2-4"/);
        assert.match(html, /data-timeline-row="clock:t"/, "the clock's own track, read-only");
    } finally {
        playbackClock.setRange(null);
        track.remove();
    }
});

test("an FEA time history's steps as a track: from 0, and the step nearest a time", () => {
    const {track, duration, nearestStep} = feaStepTimeline([0.5, 1, 2, 4]);
    assert.deepEqual(track.keys.map((k) => k.t), [0, 0.5, 1.5, 3.5]);
    assert.equal(duration, 3.5);
    assert.equal(nearestStep(1.4), 2);
    assert.equal(nearestStep(99), 3);
    assert.equal(track.moveKeys, undefined, "read-only");
    assert.equal(feaStepTimeline([]).track.keys.length, 0);
});

test("a timeline export renders the range at the frame rate, its end included", () => {
    assert.deepEqual(planTimelineFrames(1, 2, 4), [1, 1.25, 1.5, 1.75, 2]);
    assert.deepEqual(planTimelineFrames(0, 0.3, 10).length, 4);
    const odd = planTimelineFrames(0, 0.35, 10);
    assert.equal(odd.length, 5, "0, 0.1, 0.2, 0.3 and the end");
    assert.equal(odd[odd.length - 1], 0.35);
    assert.equal(planTimelineFrames(0, 1e6, 30).length, MAX_TIMELINE_FRAMES);
    assert.deepEqual(planTimelineFrames(3, 1, 10), [3]);
});
