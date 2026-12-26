// A `?file=` link and the restore of the last scene, on a page that has just started: both load into
// whichever viewport comes up, and a link that cannot be opened says so in the activity toast.
import assert from "node:assert/strict";
import {afterEach, test} from "node:test";
import type * as THREE from "three";

const dom = await import("../fixtures/miniDom");
await import("../fixtures/panelRealm");
const g = globalThis as Record<string, any>;
g.window.COMMS_MODE = "rest";

const React = (await import("react")).default;
const {act} = await import("react");
const {createRoot} = await import("react-dom/client");
const {AdaViewerProvider} = await import("@/state/AdaViewerContext");
const {getViewerRuntime} = await import("@/state/viewerRuntime");
const {useScopeStore} = await import("@/state/scopeStore");
const {useLoadQueueStore} = await import("@/state/loadQueueStore");
const {useNativeViewport} = await import("@/viewport/native/nativeModel");
const {useUrlParamLoad} = await import("@/hooks/useUrlParamLoad");
const {useSceneRestore} = await import("@/hooks/useSceneRestore");
const {EMPTY_SCENE_RECORD, readSceneRecord, writeSceneRecord} = await import("@/utils/scene/sceneRecord");

const SHARED = {kind: "shared" as const, id: null, name: "Shared"};
const realFetch = globalThis.fetch;
const pause = (ms: number) => new Promise((resolve) => setTimeout(resolve, ms));

async function until(check: () => boolean, what: string, ms = 4_000): Promise<void> {
    const deadline = Date.now() + ms;
    while (!check()) {
        if (Date.now() > deadline) assert.fail(`timed out waiting for ${what}`);
        await pause(10);
    }
}

/** What the page asked the server for. */
let asked: string[] = [];
function serve(ok: boolean): void {
    asked = [];
    globalThis.fetch = (async (url: unknown) => {
        asked.push(String(url));
        return ok ? new Response(new Uint8Array([1, 2, 3])) : new Response("missing", {status: 404});
    }) as typeof fetch;
}

function Hooks({restore}: {restore?: boolean}) {
    useUrlParamLoad();
    if (restore) useSceneRestore();
    return null;
}

async function mount(restore = false) {
    const root = createRoot(dom.container() as unknown as Element);
    await act(async () => root.render(<AdaViewerProvider><Hooks restore={restore}/></AdaViewerProvider>));
    return () => act(async () => root.unmount());
}

afterEach(() => {
    globalThis.fetch = realFetch;
    useNativeViewport.setState({state: "off", model: null, error: null});
    useLoadQueueStore.setState({errors: []});
    writeSceneRecord("shared", EMPTY_SCENE_RECORD);
    dom.setLocation("http://localhost/");
});

test("a link opens its file on the three.js-free viewport, once that has started", async () => {
    serve(true);
    useScopeStore.setState({current: SHARED, available: [SHARED]});
    dom.setLocation("http://localhost/?file=box.glb&scope=shared");
    const unmount = await mount();
    try {
        useNativeViewport.setState({state: "starting"});
        await pause(60);
        assert.equal(useNativeViewport.getState().model, null, "not before it is up: it may still fail");
        useNativeViewport.setState({state: "active"});
        await until(() => useNativeViewport.getState().model?.sourceName === "box.glb", "the linked file in the viewport");
    } finally {
        await unmount();
    }
});

test("a link opens its file when the three.js viewport comes up", async () => {
    serve(true);
    useScopeStore.setState({current: SHARED, available: [SHARED]});
    dom.setLocation("http://localhost/?file=box.glb&scope=shared");
    const unmount = await mount();
    try {
        await pause(60);
        assert.ok(!asked.some((u) => u.includes("download-url")), "nothing is loaded before a viewport is up");
        (getViewerRuntime().scene as {current: THREE.Scene | null}).current = {} as THREE.Scene;
        await until(() => asked.some((u) => u.includes("download-url")), "the linked file being asked for");
    } finally {
        await unmount();
    }
});

test("a link whose file does not load says so in the activity toast", async () => {
    serve(false);
    useScopeStore.setState({current: SHARED, available: [SHARED]});
    dom.setLocation("http://localhost/?file=gone.glb&scope=shared");
    const unmount = await mount();
    try {
        useNativeViewport.setState({state: "active"});
        await until(() => useLoadQueueStore.getState().errors.length > 0, "the error");
        assert.equal(useLoadQueueStore.getState().errors[0].name, "gone.glb");
        assert.match(useLoadQueueStore.getState().errors[0].message, /404/);
    } finally {
        await unmount();
    }
});

test("a link says so when no viewport comes up, and when its file cannot be converted here", async () => {
    const {openLinkedFile} = await import("@/hooks/openLinkedFile");
    await openLinkedFile("box.glb", undefined, 40);
    assert.match(useLoadQueueStore.getState().errors[0].message, /the 3D view did not start/);

    useNativeViewport.setState({state: "active"});
    await openLinkedFile("box.step", undefined, 40);
    const errors = useLoadQueueStore.getState().errors;
    assert.deepEqual(errors.map((e) => e.name), ["box.glb", "box.step"]);
    assert.match(errors[1].message, /does not convert files/);
});

// Last: a page restores once.
test("the last scene is restored on the three.js-free viewport", async () => {
    serve(true);
    writeSceneRecord("shared", {...EMPTY_SCENE_RECORD, models: [{kind: "file", name: "last.glb"}]});
    assert.equal(readSceneRecord("shared").models.length, 1);
    useScopeStore.setState({current: SHARED, available: [SHARED]});
    const unmount = await mount(true);
    try {
        useNativeViewport.setState({state: "active"});
        await until(() => useNativeViewport.getState().model?.sourceName === "last.glb", "the restored file in the viewport");
    } finally {
        await unmount();
    }
});
