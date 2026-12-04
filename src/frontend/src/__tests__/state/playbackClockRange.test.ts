// The playback clock's play range (in / out points, as the timeline editor sets them): playing
// starts at its in point, stops or loops at its out point, and a seek may still go outside it.
import assert from "node:assert/strict";
import {test} from "node:test";

import {PlaybackClock} from "@/state/playbackClock";

function clockWith(duration: number) {
    const clock = new PlaybackClock();
    const shown: number[] = [];
    clock.addTrack({id: "a", duration, show: (t) => void shown.push(t), samples: [0, 1, 2]});
    return {clock, shown};
}

/** Tick the clock `seconds` on from `at` ms, in 50 ms frames; the last frame's time in ms. */
function run(clock: PlaybackClock, seconds: number, at = 1000): number {
    let now = at;
    clock.tick(now);
    for (let i = 0; i < Math.round(seconds / 0.05); i++) {
        now += 50;
        clock.tick(now);
    }
    return now;
}

test("a range is kept tidy: either way round, inside 0, and none for no length", () => {
    const {clock} = clockWith(10);
    assert.equal(clock.range(), null);
    clock.setRange({start: 6, end: 2});
    assert.deepEqual(clock.range(), {start: 2, end: 6});
    clock.setRange({start: -3, end: 1});
    assert.deepEqual(clock.range(), {start: 0, end: 1});
    clock.setRange({start: 4, end: 4});
    assert.equal(clock.range(), null);
});

test("playing starts at the in point and stops at the out point", () => {
    const {clock} = clockWith(10);
    clock.setRange({start: 2, end: 4});
    clock.play();
    assert.equal(clock.time(), 2, "from before the range: its start");
    run(clock, 3);
    assert.equal(clock.time(), 4);
    assert.equal(clock.state().playing, false, "stopped at the out point");
    clock.play();
    assert.equal(clock.time(), 2, "play from the out point starts over at the in point");
});

test("looping goes round inside the range", () => {
    const {clock} = clockWith(10);
    clock.setRange({start: 1, end: 2});
    clock.setLoop(true);
    clock.play();
    run(clock, 2.5);
    assert.equal(clock.state().playing, true);
    assert.ok(clock.time() >= 1 && clock.time() < 2, `${clock.time()} within the range`);
});

test("a seek may go outside the range; from past it, playing runs to the end", () => {
    const {clock} = clockWith(5);
    clock.setRange({start: 1, end: 2});
    clock.seek(3);
    assert.equal(clock.time(), 3);
    clock.play();
    assert.equal(clock.time(), 1, "play from outside the range starts at its in point");
    clock.seek(3);
    run(clock, 3);
    assert.equal(clock.time(), 5, "past the out point it plays to the end");
});

test("a range past the duration ends where the tracks end; clearing it plays all", () => {
    const {clock} = clockWith(3);
    clock.setRange({start: 1, end: 9});
    clock.play();
    run(clock, 4);
    assert.equal(clock.time(), 3);
    clock.setRange(null);
    clock.play();
    assert.equal(clock.time(), 0);
});

test("a track's samples are read back for the timeline", () => {
    const {clock} = clockWith(3);
    assert.deepEqual(Array.from(clock.trackSamples("a") ?? []), [0, 1, 2]);
    assert.equal(clock.trackSamples("nope"), null);
});
