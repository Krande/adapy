// A `?file=` link whose file the viewport cannot read: the one notice names the file and says why,
// whichever way the file was loaded, and the activity toast does not say it again.
import assert from "node:assert/strict";
import {afterEach, beforeEach, test} from "node:test";

const dom = await import("../fixtures/miniDom");
await import("../fixtures/panelRealm");
const g = globalThis as Record<string, any>;
g.window.COMMS_MODE = "rest";

const React = (await import("react")).default;
const {act} = await import("react");
const {createRoot} = await import("react-dom/client");
const {AdaViewerProvider} = await import("@/state/AdaViewerContext");
const {capabilities} = await import("@/services/capabilities");
const {useScopeStore} = await import("@/state/scopeStore");
const {useLoadQueueStore} = await import("@/state/loadQueueStore");
const {answerForModel, attachNativeViewport, useNativeViewport} = await import("@/viewport/native/nativeModel");
const {useModelState} = await import("@/state/modelState");
const {useNoticeToastStore} = await import("@/state/noticeToast");
const {resetFileUrlSync} = await import("@/hooks/fileUrlSync");
const {resetPageRestore} = await import("@/hooks/pageRestore");
const {resetUrlParamLoad, useUrlParamLoad} = await import("@/hooks/useUrlParamLoad");
const {useSceneRestore} = await import("@/hooks/useSceneRestore");
const {EMPTY_SCENE_RECORD, writeSceneRecord} = await import("@/utils/scene/sceneRecord");

const SHARED = {kind: "shared" as const, id: null, name: "Shared"};
const REASON = "The renderer could not read this file.";
const files = capabilities.files as unknown as Record<string, unknown>;
const saved = {listFiles: files.listFiles, requestDownloadUrl: files.requestDownloadUrl, blobUrl: files.blobUrl};
const realFetch = globalThis.fetch;
const notice = () => useNoticeToastStore.getState().message;

function Hooks({restore}: {restore: boolean}) {
    useUrlParamLoad();
    if (restore) useSceneRestore();
    return null;
}

/** Open the page at `search` and wait for its notice. */
async function noticeAt(search: string, restore = false): Promise<string> {
    dom.setLocation(`http://localhost/${search}`);
    const root = createRoot(dom.container() as unknown as Element);
    await act(async () => root.render(<AdaViewerProvider>{restore ? <Hooks key="r" restore/> : <Hooks key="l" restore={false}/>}</AdaViewerProvider>));
    try {
        const deadline = Date.now() + 4_000;
        while (notice() === null) {
            if (Date.now() > deadline) assert.fail("timed out waiting for the notice");
            await new Promise((resolve) => setTimeout(resolve, 10));
        }
        return notice()!;
    } finally {
        await act(async () => root.unmount());
    }
}

let detach: () => void = () => undefined;
beforeEach(() => {
    globalThis.fetch = (async () => new Response(new Uint8Array(8))) as typeof fetch;
    files.listFiles = async () => [{key: "broken.glb"}, {key: "broken.step"}];
    files.requestDownloadUrl = async () => null;
    files.blobUrl = (_scope: string, key: string) => `http://localhost/${key}`;
    useScopeStore.setState({current: SHARED, available: [SHARED]});
    // A viewport that is up and reads none of the files it is given.
    const close = attachNativeViewport();
    const off = useNativeViewport.subscribe((s, p) => {
        if (s.model && s.model !== p.model) setTimeout(answerForModel, 0, s.model, new Error(REASON));
    });
    detach = () => (off(), close());
    useNativeViewport.setState({state: "active", model: null});
});
afterEach(() => {
    detach();
    globalThis.fetch = realFetch;
    Object.assign(files, saved);
    useNativeViewport.setState({state: "off", model: null, error: null});
    useLoadQueueStore.setState({errors: []});
    useNoticeToastStore.setState({message: null});
    useModelState.getState().clearLoadedSources();
    writeSceneRecord("shared", EMPTY_SCENE_RECORD);
    dom.setLocation("http://localhost/");
    resetUrlParamLoad();
    resetPageRestore();
    resetFileUrlSync();
});

test("loaded through the queue", async () => {
    assert.equal(await noticeAt("?file=broken.glb&scope=shared"), `broken.glb could not be opened: ${REASON}`);
    assert.deepEqual(useLoadQueueStore.getState().errors, []);
});

test("loaded from the converted blob the link names", async () => {
    assert.equal(await noticeAt("?file=broken.step&scope=shared&derived=_derived/broken.glb"), `broken.step could not be opened: ${REASON}`);
    assert.deepEqual(useLoadQueueStore.getState().errors, []);
});

test("a file that is not in storage any more is said to be gone, whatever its load failed with", async () => {
    files.listFiles = async () => [];
    assert.match(await noticeAt("?file=broken.glb&scope=shared"), /^broken\.glb is no longer in storage/);
});

// Last: a page restores once.
test("loaded by the restore of the last scene", async () => {
    writeSceneRecord("shared", {...EMPTY_SCENE_RECORD, models: [{kind: "file", name: "broken.glb"}]});
    assert.equal(await noticeAt("?file=broken.glb&scope=shared", true), `broken.glb could not be opened: ${REASON}`);
    assert.deepEqual(useLoadQueueStore.getState().errors, []);
});
