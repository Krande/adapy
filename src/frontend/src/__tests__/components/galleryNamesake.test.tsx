// The gallery walks the stored files. A file opened from disk, or a copy shared with a report, can be in the
// scene under the key of one of them: it is not that stop, so the stored file is loaded.
import assert from "node:assert/strict";
import {afterEach, test} from "node:test";

const dom = await import("../fixtures/miniDom");
await import("../fixtures/panelRealm");
const {fire, settle} = await import("../fixtures/miniFocus");
const React = (await import("react")).default;
const {act} = await import("react");
const {createRoot} = await import("react-dom/client");
const {default: GalleryControls} = await import("@/components/viewer/GalleryControls");
const {useGalleryStore} = await import("@/state/galleryStore");
const {useLoadQueueStore} = await import("@/state/loadQueueStore");
const {useModelState} = await import("@/state/modelState");
const {useServerInfoStore} = await import("@/state/serverInfoStore");
const {markLocalSource, noteSharedCopy, noteStoredSource} = await import("@/utils/groups/localSources");

const NAMES = ["a.glb", "b.glb"];
let queued: string[] = [];
useLoadQueueStore.setState({enqueue: (t) => void queued.push(t.name)});
useServerInfoStore.setState({serverFileObjects: NAMES.map((name) => ({name, fileType: 0, filepath: name, lastModified: ""}) as never)});

let root: ReturnType<typeof createRoot> | null = null;
/** The walk over the files is started with `name` in the scene. */
async function walk(name: string) {
    queued = [];
    useModelState.setState({loadedSourceNames: new Set([name]), loadedSourceName: name});
    root = createRoot(dom.container() as unknown as Element);
    await act(async () => root!.render(<GalleryControls />));
    await act(async () => useGalleryStore.setState({enabled: true, walk: "files"}));
    await settle(20);
}
afterEach(async () => {
    await act(async () => (useGalleryStore.setState({enabled: false}), root?.unmount()));
    for (const n of NAMES) noteStoredSource(n);
});

test("a stored file in the scene is the stop the walk starts at, and is not loaded again", async () => {
    await walk("b.glb");
    assert.deepEqual(queued, []);
    await fire(dom.miniDocument.querySelectorAll('[aria-label="Next"]')[0], "onClick");
    assert.deepEqual(queued, ["a.glb"]);
});

for (const [what, mark] of [
    ["a file from disk", (n: string) => void markLocalSource(n)],
    ["a shared copy", (n: string) => noteSharedCopy(n, true)],
] as const) {
    test(`${what} under the name of a stop: the walk loads its own file`, async () => {
        mark("b.glb");
        await walk("b.glb");
        assert.deepEqual(queued, ["a.glb"], "it starts at its first stop");
        // Still on screen when the walk comes to the stop of its name.
        await act(async () => useModelState.setState({loadedSourceNames: new Set(["b.glb"]), loadedSourceName: "b.glb"}));
        await fire(dom.miniDocument.querySelectorAll('[aria-label="Next"]')[0], "onClick");
        await settle(20);
        assert.deepEqual(queued, ["a.glb", "b.glb"]);
    });
}
