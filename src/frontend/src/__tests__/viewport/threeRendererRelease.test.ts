// The three.js viewport's renderer going away: what is let go of and in which order, and that what took hold of it
// earlier (a frame export, the render profiler) does not go on with it. Stand-in renderers, no GPU here.
import {afterEach, test} from "node:test";
import assert from "node:assert/strict";
import * as THREE from "three";

import "../fixtures/panelRealm"; // the page's workers
import {releaseThreeRenderer, takeBackThreeRenderer} from "@/components/viewer/sceneHelpers/releaseThreeRenderer";
import {useMeStore} from "@/state/meStore";
import {getViewerRuntime} from "@/state/viewerRuntime";
import {useViewMetricsStore} from "@/state/viewMetricsStore";
import {selectionOutlineOf} from "@/utils/scene/selectionOutline";
import {beginThreeFrameCapture} from "@/viewport/api/threeFrameCapture";
import {workLeftBehind} from "@/viewport/api/workLeftBehind";

/** A renderer whose queued frames are drawn when the test says so. */
function standIn(context: object = {}) {
    const done: string[] = [];
    let lost = false, drawn = false;
    // As in a browser, and unlike Node's EventTarget: a listener that captures hears it before the others.
    const listeners: {hear: (e: Event) => void; capture: boolean}[] = [];
    const canvas = {
        remove: () => void done.push("remove"),
        addEventListener: (_: string, hear: (e: Event) => void, capture = false) => void listeners.push({hear, capture}),
        removeEventListener: (_: string, hear: (e: Event) => void) => void listeners.splice(listeners.findIndex((l) => l.hear === hear), 1),
    };
    const lose = () => {
        lost = true;
        let stopped = false;
        const event = {stopImmediatePropagation: () => void (stopped = true)} as Event;
        for (const l of [...listeners].sort((p, q) => Number(q.capture) - Number(p.capture))) if (!stopped) l.hear(event);
    };
    const gl = {
        SYNC_GPU_COMMANDS_COMPLETE: 1, SYNC_STATUS: 2, SIGNALED: 3, UNSIGNALED: 4,
        isContextLost: () => lost,
        fenceSync: (): object | null => (done.push("fence"), {}),
        deleteSync: () => {},
        flush: () => void done.push("flush"),
        getSyncParameter: () => (drawn ? 3 : 4),
        drawingBufferWidth: 10,
        drawingBufferHeight: 10,
        ...context,
    };
    const renderer = {
        dispose: () => void done.push("dispose"),
        forceContextLoss: () => {
            done.push("lose the context");
            lost = true;
        },
        getContext: () => gl,
        domElement: canvas,
        capabilities: {maxTextureSize: 4096},
        getSize: (v: THREE.Vector2) => v.set(10, 10),
        getPixelRatio: () => 1,
        setPixelRatio: () => {},
        setSize: () => {},
        getRenderTarget: () => null,
        render: () => void done.push("render"),
    };
    return {renderer: renderer as unknown as THREE.WebGLRenderer, done, canvas, lose, draw: () => void (drawn = true)};
}
const looks = () => new Promise((r) => setTimeout(r, 180)); // time for several

afterEach(() => {
    const runtime = getViewerRuntime();
    runtime.renderer.current = runtime.scene.current = runtime.camera.current = null;
});

test("the context goes when the queued frames are drawn, once, and three.js has stopped listening by then", async () => {
    const {renderer, done, draw} = standIn();
    const pass = selectionOutlineOf(renderer);
    pass.dispose = () => void done.push("outline");
    const released = releaseThreeRenderer(renderer);
    const atOnce = ["outline", "remove", "fence", "flush"];
    renderer.render(new THREE.Scene(), new THREE.Camera());
    assert.deepEqual(done, atOnce, "off the page at once, and nothing drawn with it any more");
    assert.equal(workLeftBehind(), true);
    await looks();
    assert.deepEqual(done, atOnce, "its context waits for its frames");
    assert.equal(releaseThreeRenderer(renderer), released, "a second release is the first one");
    draw();
    await released;
    await looks();
    assert.deepEqual(done, [...atOnce, "dispose", "lose the context"]);
    assert.equal(workLeftBehind(), false);
    assert.notEqual(selectionOutlineOf(renderer), pass);
});

test("a context lost while its frames are waited for is let go of at once, and three.js does not hear of it", async () => {
    const {renderer, done, canvas, lose} = standIn();
    canvas.addEventListener("webglcontextlost", () => void done.push("three.js reports it"));
    const released = releaseThreeRenderer(renderer);
    lose();
    await released;
    await looks();
    assert.deepEqual(done, ["remove", "fence", "flush", "dispose"]);
    assert.equal(workLeftBehind(), false);
});

test("a context that was lost before is only let go of", async () => {
    const {renderer, done, lose} = standIn();
    lose();
    await releaseThreeRenderer(renderer);
    assert.deepEqual(done, ["remove", "dispose"]);
});

test("without a fence to look at, the context goes at once", async () => {
    const {renderer, done} = standIn({fenceSync: () => null});
    await releaseThreeRenderer(renderer);
    assert.deepEqual(done, ["remove", "dispose", "lose the context"]);
});

test("of two renderers let go of in quick succession, each goes when its own frames are drawn", async () => {
    const first = standIn(), second = standIn();
    const released = [releaseThreeRenderer(first.renderer), releaseThreeRenderer(second.renderer)];
    second.draw();
    await released[1];
    await looks();
    assert.deepEqual(first.done, ["remove", "fence", "flush"]);
    assert.equal(workLeftBehind(), true, "the first is still being drawn");
    first.draw();
    await released[0];
    await looks();
    for (const {done} of [first, second]) assert.deepEqual(done, ["remove", "fence", "flush", "dispose", "lose the context"]);
    assert.equal(workLeftBehind(), false);
});

test("a view that comes back while its frames are waited for goes on with its renderer, which is released again later", async () => {
    const {renderer, done, draw} = standIn();
    assert.equal(takeBackThreeRenderer(), null);
    const released = releaseThreeRenderer(renderer);
    assert.equal(takeBackThreeRenderer(), renderer);
    await released;
    assert.equal(workLeftBehind(), false);
    draw();
    await looks();
    renderer.render(new THREE.Scene(), new THREE.Camera());
    assert.deepEqual(done, ["remove", "fence", "flush", "render"], "it draws again and keeps its context");
    assert.equal(takeBackThreeRenderer(), null);
    await releaseThreeRenderer(renderer);
    assert.deepEqual(done.slice(4), ["remove", "fence", "flush", "dispose", "lose the context"]);
    assert.equal(takeBackThreeRenderer(), null);
});

test("a frame export stops when the view it films has lost its renderer", async () => {
    const runtime = getViewerRuntime();
    const {renderer, done} = standIn();
    runtime.renderer.current = renderer;
    runtime.scene.current = new THREE.Scene();
    runtime.scene.current.background = new THREE.Color("#222222");
    runtime.camera.current = new THREE.PerspectiveCamera();
    const capture = beginThreeFrameCapture(() => [10, 10])!;
    const ctx = {fillRect: () => {}, drawImage: () => {}} as unknown as CanvasRenderingContext2D;
    assert.equal(await capture.capture(ctx, null), true);
    assert.deepEqual(done, ["render"]);
    runtime.renderer.current = null;
    assert.equal(await capture.capture(ctx, null), false);
    assert.deepEqual(done, ["render"], "nothing is drawn with it any more");
    capture.end();
});

test("the render profiler times the frames of a new renderer with that one's context", async () => {
    const {renderProfiler} = await import("@/utils/scene/renderProfiler");
    const begun: string[] = [];
    const context = (name: string) => ({
        createQuery: () => ({}),
        beginQuery: () => void begun.push(name),
        endQuery: () => {},
        deleteQuery: () => {},
        getExtension: () => ({TIME_ELAPSED_EXT: 1, GPU_DISJOINT_EXT: 2}),
        getParameter: () => false,
        getQueryParameter: () => false,
    });
    // one context a renderer, as three.js has it
    const drawnWith = (name: string) => {
        const {renderer} = standIn();
        const gl = context(name);
        renderer.getContext = () => gl as unknown as WebGL2RenderingContext;
        getViewerRuntime().renderer.current = renderer;
        for (let i = 0; i < 2; i++) {
            renderProfiler.beforeRender();
            renderProfiler.afterRender();
        }
    };
    const {isAdmin} = useMeStore.getState();
    const {collectRenderMetrics, profileCalls} = useViewMetricsStore.getState();
    useMeStore.setState({isAdmin: true});
    useViewMetricsStore.setState({collectRenderMetrics: true, profileCalls: false});
    try {
        (renderProfiler as unknown as {lastEnabledCheck: number}).lastEnabledCheck = -Infinity;
        drawnWith("first");
        drawnWith("second");
        assert.deepEqual(begun, ["first", "first", "second", "second"]);
    } finally {
        useMeStore.setState({isAdmin});
        useViewMetricsStore.setState({collectRenderMetrics, profileCalls});
        (renderProfiler as unknown as {lastEnabledCheck: number}).lastEnabledCheck = -Infinity;
        renderProfiler.beforeRender(); // off again
    }
});
