// Saving what a presentation shows: a picture, or a film on the presentation's own clock.
import assert from "node:assert/strict";
import {test} from "node:test";

const {MAX_FILM_FRAMES, savePresentation} = await import("@/utils/scene/presentationExport");
type FrameLoopDeps = import("@/utils/scene/fea/animationExport/frameLoop").FrameLoopDeps;
type ViewportPresentation = import("@/viewport/api/viewportPresentation").ViewportPresentation;

/** Everything `savePresentation` touches; the log has the clock, the frames and the file. */
function stage({fails = false} = {}) {
    const log: unknown[] = [];
    const shown = {time: () => 40, holdTime: (t: number | null) => void log.push(t)} as unknown as ViewportPresentation;
    const deps = {
        viewport: {
            kind: "native",
            beginFrameCapture: (size: (limits: {width: number; height: number; maxEdge: number}) => [number, number]) => ({
                ...Object.fromEntries(size({width: 800, height: 400, maxEdge: 8192}).map((edge, i) => [["width", "height"][i], edge])),
                capture: async () => (log.push("drawn"), !fails),
                end: () => void log.push("end"),
            }),
        },
        canvas: (width: number, height: number) => (log.push(`${width}x${height}`), {canvas: {}, ctx: {}}),
        sink: async () => ({add: async () => {}, finish: async () => ({}), cancel: async () => {}}),
        pose: () => null,
        save: (_: Blob, name: string) => void log.push(name),
    } as unknown as FrameLoopDeps;
    return {log, shown, deps};
}

test("a film: evenly spaced moments from the one on screen, then the clock runs again", async () => {
    const {log, shown, deps} = stage();
    const done: number[] = [];
    await savePresentation(shown, {seconds: 0.75, fps: 4, resolution: 720, aspect: "16:9", fileName: "storm", onProgress: (p) => done.push(p.done / p.total)}, deps);
    assert.deepEqual(log, ["1280x720", 40, "drawn", 40.25, "drawn", 40.5, "drawn", "storm.mp4", "end", null]);
    assert.equal(done.at(-1), 1);
});

test("a picture: one frame as it stands, also when nothing is presented", async () => {
    const {log, deps} = stage();
    await savePresentation(null, {}, deps);
    assert.deepEqual(log, ["2160x1080", "drawn", "view.png", "end"]);
});

test("the clock runs again after a film that failed or was cancelled, and nothing is saved", async () => {
    const failed = stage({fails: true});
    await assert.rejects(savePresentation(failed.shown, {seconds: 1}, failed.deps), /could not draw/);
    assert.deepEqual(failed.log.slice(-2), ["end", null]);
    const stopped = stage();
    await assert.rejects(savePresentation(stopped.shown, {seconds: 1, signal: AbortSignal.abort()}, stopped.deps), {name: "AbortError"});
    assert.deepEqual(stopped.log.slice(-2), ["end", null]);
});

test("a film needs something to film and a length, and has an end", async () => {
    const {shown, deps, log} = stage();
    await assert.rejects(savePresentation(null, {seconds: 5}, deps), /nothing to film/);
    await assert.rejects(savePresentation(shown, {seconds: 0}, deps), /length/);
    await savePresentation(shown, {seconds: 1e6, fps: 1}, deps);
    assert.equal(log.filter((entry) => entry === "drawn").length, MAX_FILM_FRAMES);
});
