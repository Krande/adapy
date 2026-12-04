// The animation export's frame loop, whichever viewport is on screen: each frame is put on the scene,
// captured by the viewport at the export's size -- filmed from the looked-through scene camera's pose
// at the frame's moment -- decorated, and encoded; the capture is always ended, and a failed or
// cancelled export cancels the encoder. Against a fake viewport with a frame capture, as both the
// three.js viewport and the three.js-free (WebGPU) one implement it.
import assert from "node:assert/strict";
import {beforeEach, test} from "node:test";

import {runFrameLoop, type FrameLoopDeps, type FrameSource} from "@/utils/scene/fea/animationExport/frameLoop";
import {normaliseExportSettings} from "@/utils/scene/fea/animationExport/framePlan";
import {lookedThroughPose} from "@/utils/scene/fea/animationExport/sceneCameraShot";
import type {CaptureLimits, CapturePose} from "@/viewport/api/frameCapture";
import {addCamera, keyCamera, resetSceneCameras, setLookThrough} from "@/state/animation/sceneCameras";
import {useSceneFrameStore} from "@/state/sceneFrameStore";

beforeEach(() => {
    resetSceneCameras();
    useSceneFrameStore.setState({offset: null});
});

/** A viewport whose capture records what it was asked to draw; `kind` as the real ones say. */
function fakeViewport(kind: "three" | "native", opts: {failAt?: number} = {}) {
    const log: string[] = [];
    const poses: (CapturePose | null | undefined)[] = [];
    let limits: CaptureLimits | null = null;
    let ended = 0;
    const viewport = {
        kind,
        beginFrameCapture: (size: (l: CaptureLimits) => [number, number]) => {
            limits = {width: 800, height: 600, maxEdge: 4096};
            const [width, height] = size(limits);
            log.push(`begin ${width}x${height}`);
            return {
                width,
                height,
                capture: async (_ctx: CanvasRenderingContext2D, pose?: CapturePose | null) => {
                    poses.push(pose);
                    log.push(`capture`);
                    return opts.failAt === undefined || poses.length - 1 !== opts.failAt;
                },
                end: () => void (ended++, log.push("end")),
            };
        },
    };
    return {viewport, log, poses, ended: () => ended};
}

function deps(viewport: FrameLoopDeps["viewport"], log: string[]): FrameLoopDeps & {saved: string[]; cancelled: () => number} {
    const saved: string[] = [];
    let cancelled = 0;
    return {
        viewport,
        canvas: (w, h) => ({canvas: {width: w, height: h} as HTMLCanvasElement, ctx: {} as CanvasRenderingContext2D}),
        sink: async () => ({
            add: async (i) => void log.push(`add ${i}`),
            finish: async () => new Blob(["x"]),
            cancel: async () => void cancelled++,
        }),
        pose: lookedThroughPose,
        decorate: () => void log.push("gizmo"),
        save: (_blob, name) => void saved.push(name),
        saved,
        cancelled: () => cancelled,
    };
}

const source = (count: number, log: string[], clock = true): FrameSource => ({
    count,
    fps: 10,
    prepare: (i) => void log.push(`prepare ${i}`),
    overlay: () => void log.push("legend"),
    clockTime: (i) => (clock ? i / 10 : null),
    fileName: "out.mp4",
});

for (const kind of ["three", "native"] as const) {
    test(`${kind}: each frame is prepared, captured, decorated and encoded at the export's size`, async () => {
        const fake = fakeViewport(kind);
        const d = deps(fake.viewport, fake.log);
        const settings = normaliseExportSettings({format: "mp4", resolution: 720, aspect: "16:9", legend: true});
        await runFrameLoop(source(2, fake.log), settings, {}, d);
        assert.deepEqual(fake.log, [
            "begin 1280x720",
            "prepare 0", "capture", "gizmo", "legend", "add 0",
            "prepare 1", "capture", "gizmo", "legend", "add 1",
            "end",
        ]);
        assert.deepEqual(d.saved, ["out.mp4"]);
        assert.deepEqual(fake.poses, [null, null], "no camera looked through: the view's camera");
    });
}

test("looking through an animated scene camera, each frame is filmed from its pose at the frame's moment, in the world", async () => {
    useSceneFrameStore.setState({offset: [100, 0, 0]});
    const id = addCamera({position: [0, 0, 0], target: [0, 1, 0], fovDeg: 30});
    keyCamera(id, 0, {position: [0, 0, 0], target: [0, 1, 0], fovDeg: 30});
    keyCamera(id, 0.2, {position: [2, 0, 0], target: [2, 1, 0], fovDeg: 50});
    setLookThrough(id);
    const fake = fakeViewport("native");
    await runFrameLoop(source(3, fake.log), normaliseExportSettings({legend: false}), {}, deps(fake.viewport, fake.log));
    assert.deepEqual(fake.poses.map((p) => p && [Math.round(p.eye[0] * 1000) / 1000, Math.round(p.fovDeg)]), [[100, 30], [101, 40], [102, 50]]);
    assert.ok(!fake.log.includes("legend"), "no legend unless asked for");
    // A source with no clock time (none) is filmed from the view's camera.
    const still = fakeViewport("three");
    await runFrameLoop(source(1, still.log, false), normaliseExportSettings({}), {}, deps(still.viewport, still.log));
    assert.deepEqual(still.poses, [null]);
});

test("a frame the viewport cannot draw stops the export: the encoder is cancelled and the capture ended", async () => {
    const fake = fakeViewport("native", {failAt: 1});
    const d = deps(fake.viewport, fake.log);
    await assert.rejects(runFrameLoop(source(3, fake.log), normaliseExportSettings({}), {}, d), /WebGPU renderer could not draw/);
    assert.equal(fake.ended(), 1);
    assert.equal(d.cancelled(), 1);
    assert.deepEqual(d.saved, []);
});

test("a cancelled export stops before the next frame and ends the capture", async () => {
    const fake = fakeViewport("three");
    const d = deps(fake.viewport, fake.log);
    const controller = new AbortController();
    const src = source(5, fake.log);
    const prepare = src.prepare;
    src.prepare = (i) => {
        if (i === 1) controller.abort();
        return prepare(i);
    };
    await assert.rejects(runFrameLoop(src, normaliseExportSettings({}), {signal: controller.signal}, d), /cancelled/);
    assert.equal(fake.log.filter((l) => l === "capture").length, 2);
    assert.equal(fake.ended(), 1);
});

test("no view, or a viewport without a frame capture, says so", async () => {
    await assert.rejects(runFrameLoop(source(1, []), normaliseExportSettings({}), {}, deps(null, [])), /no 3D view/);
    await assert.rejects(runFrameLoop(source(1, []), normaliseExportSettings({}), {}, deps({kind: "native"}, [])), /cannot capture/);
    const notReady = {kind: "three" as const, beginFrameCapture: () => null};
    await assert.rejects(runFrameLoop(source(1, []), normaliseExportSettings({}), {}, deps(notReady, [])), /not ready/);
});
