// A `?file=` link and the restore of the last scene, on a page that has just started: both load into
// whichever viewport comes up, and a link that cannot be opened says so in one notice.
import assert from "node:assert/strict";
import {afterEach, mock, test} from "node:test";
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
const {useModelState} = await import("@/state/modelState");
const {useNoticeToastStore} = await import("@/state/noticeToast");
const {setActiveViewport} = await import("@/viewport/api/viewportApi");
const {useNativeFallbackReload} = await import("@/components/viewer/useNativeFallbackReload");
const {clearModelJournal} = await import("@/components/viewer/sceneHelpers/loadedModelJournal");
const {currentFileLink, resetFileUrlSync} = await import("@/hooks/fileUrlSync");
const {resetPageRestore} = await import("@/hooks/pageRestore");
const {resetUrlParamLoad, useUrlParamLoad} = await import("@/hooks/useUrlParamLoad");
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
    useNoticeToastStore.setState({message: null});
    useModelState.getState().clearLoadedSources();
    clearModelJournal();
    // The next test is a page just opened.
    resetUrlParamLoad();
    resetPageRestore();
    resetFileUrlSync();
});

const notice = () => useNoticeToastStore.getState().message;
/** The file the address names. */
const addressed = () => new URL(g.window.location.href).searchParams.get("file");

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
        await until(() => currentFileLink()?.file === "box.glb", "the address settled on the file");
        assert.ok(useModelState.getState().loadedSourceNames.has("box.glb"));
        assert.equal(notice(), null, "it opened: nothing to say");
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
        // (three bytes are no model: its end, so that it does not reach into the next test)
        await until(() => notice() !== null, "the load's end");
    } finally {
        await unmount();
    }
});

test("a link whose file does not load says so, once", async () => {
    serve(false);
    useScopeStore.setState({current: SHARED, available: [SHARED]});
    dom.setLocation("http://localhost/?file=gone.glb&scope=shared");
    const unmount = await mount();
    try {
        useNativeViewport.setState({state: "active"});
        await until(() => notice() !== null, "the notice");
        assert.match(notice()!, /^gone\.glb could not be opened/);
        assert.deepEqual(useLoadQueueStore.getState().errors, [], "not in the activity toast as well");
        await until(() => addressed() === null, "the address without the file");
    } finally {
        await unmount();
    }
});

test("a link says so when no viewport comes up, and when its file cannot be converted here", async () => {
    serve(true);
    useScopeStore.setState({current: SHARED, available: [SHARED]});
    dom.setLocation("http://localhost/?file=box.glb&scope=shared");
    let unmount = await mount();
    try {
        // The wait is over: no need to sit it out.
        mock.timers.enable({apis: ["Date"], now: Date.now() + 60_000});
        await pause(60);
        mock.timers.reset();
        await until(() => notice() !== null, "the notice");
        assert.match(notice()!, /^box\.glb .*the 3D view did not start/);
        assert.ok(!asked.some((u) => u.includes("download-url")), "nothing was loaded");
    } finally {
        mock.timers.reset();
        await unmount();
    }

    useNoticeToastStore.setState({message: null});
    resetUrlParamLoad();
    useNativeViewport.setState({state: "active"});
    dom.setLocation("http://localhost/?file=box.step&scope=shared");
    unmount = await mount();
    try {
        await until(() => notice() !== null, "the notice");
        assert.match(notice()!, /^box\.step .*does not convert files/);
        assert.deepEqual(useLoadQueueStore.getState().errors, []);
    } finally {
        await unmount();
    }
});

test("a link's camera is set on the three.js-free viewport, last after the model is in", async () => {
    serve(true);
    useScopeStore.setState({current: SHARED, available: [SHARED]});
    dom.setLocation("http://localhost/?file=box.glb&scope=shared&view=1,2,3,4,5,6,0,0,1");
    const poses: {eye: readonly number[]; target: readonly number[]; loaded: boolean}[] = [];
    const withdraw = setActiveViewport({
        kind: "adacpp-native",
        clearModels: () => undefined,
        setCameraPose: (eye: readonly number[], target: readonly number[]) =>
            void poses.push({eye, target, loaded: useModelState.getState().loadedSourceNames.has("box.glb")}),
    } as never);
    const unmount = await mount();
    try {
        useNativeViewport.setState({state: "active"});
        // That viewport frames the first model itself: the link's camera has to come after.
        await until(() => !!poses.at(-1)?.loaded, "the camera after the model");
        assert.deepEqual({eye: poses.at(-1)!.eye, target: poses.at(-1)!.target}, {eye: [1, 2, 3], target: [4, 5, 6]});
        await until(() => currentFileLink()?.file === "box.glb", "the address settled on the file");
        assert.equal(addressed(), "box.glb");
        assert.equal(notice(), null);
    } finally {
        await unmount();
        withdraw();
    }
});

test("the address keeps the link's file when the viewport fails and the three.js one takes over", async () => {
    serve(true);
    useScopeStore.setState({current: SHARED, available: [SHARED]});
    // Stored, but in no listing this page has read: only the link knows its scope and its blob.
    dom.setLocation("http://localhost/?file=box.step&scope=shared&derived=_derived/box.glb");
    const link = {file: "box.step", scope: "shared", derived: "_derived/box.glb"};
    let fail!: (failed: boolean) => void;
    function Fallback() {
        const [failed, setFailed] = React.useState(false);
        fail = setFailed;
        useNativeFallbackReload(failed);
        return null;
    }
    const root = createRoot(dom.container() as unknown as Element);
    await act(async () => root.render(<AdaViewerProvider><Hooks/><Fallback/></AdaViewerProvider>));
    const scene = getViewerRuntime().scene as {current: THREE.Scene | null};
    const sizes: number[] = [];
    const off = useModelState.subscribe((s, prev) => {
        if (s.loadedSourceNames === prev.loadedSourceNames) return;
        sizes.push(s.loadedSourceNames.size);
        // Reading a GLB into a scene needs a browser's workers. Without a scene the replace does the
        // rest: it has emptied the scene by now, and lists the model again.
        if (!s.loadedSourceNames.size) scene.current = null;
    });
    try {
        useNativeViewport.setState({state: "active"});
        await until(() => currentFileLink() !== null, "the address settled on the file");
        assert.deepEqual(currentFileLink(), link);
        sizes.length = 0;
        useNativeViewport.setState({state: "failed"});
        await act(async () => fail(true));
        const {Scene} = await import("three");
        scene.current = new Scene();
        await until(() => sizes.length > 1 && useModelState.getState().loadedSourceNames.has("box.step"), "the file in the three.js scene");
        assert.equal(sizes[0], 0, "the reload empties the scene first");
        await pause(250); // the address is written a moment after a change
        assert.deepEqual(currentFileLink(), link);
        assert.equal(addressed(), "box.step");
        assert.equal(notice(), null);
    } finally {
        off();
        await act(async () => root.unmount());
    }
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
