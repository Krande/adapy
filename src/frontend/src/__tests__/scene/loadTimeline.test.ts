// A load's phases as User Timing measures (utils/scene/loadTimeline.ts).
import assert from "node:assert/strict";
import { test } from "node:test";


import { loadClock, loadPhase, timedPhase } from "@/utils/scene/loadTimeline";

const mine = (phase: string) => performance.getEntriesByName(`ada-load:${phase}`, "measure") as PerformanceMeasure[];

test("a phase is one measure, named for the phase, with the model as its detail", () => {
    const start = loadClock();
    loadPhase("test-phase", start, "model-a");
    const [entry] = mine("test-phase");
    assert.ok(entry, "the measure was recorded");
    assert.equal(entry.detail, "model-a");
    assert.ok(entry.startTime >= start - 1 && entry.duration >= 0);
    performance.clearMeasures("ada-load:test-phase");
});

test("a timed phase is recorded whether its work resolves or throws, and hands the outcome on", async () => {
    assert.equal(await timedPhase("test-ok", "m", async () => 7), 7);
    await assert.rejects(
        timedPhase("test-fail", "m", async () => {
            throw new Error("no");
        }),
        /no/,
    );
    assert.equal(mine("test-ok").length, 1);
    assert.equal(mine("test-fail").length, 1);
    performance.clearMeasures("ada-load:test-ok");
    performance.clearMeasures("ada-load:test-fail");
});

test("a start in the future does not throw: timings never fail a load", () => {
    assert.doesNotThrow(() => loadPhase("test-odd", loadClock() + 60_000));
    performance.clearMeasures("ada-load:test-odd");
});

