// A copy shared with a report, or a file opened from disk, is loaded under a bare file name that can also be
// the key of another file in the scope that is browsed: nothing reads or starts work on that one for it.
import assert from "node:assert/strict";
import {afterEach, beforeEach, test} from "node:test";

const dom = await import("../fixtures/miniDom");
await import("../fixtures/panelRealm");
const {fire, settle} = await import("../fixtures/miniFocus");
Object.assign(globalThis.window as object, {COMMS_MODE: "rest", CONVERT_ENABLED: true});
const React = (await import("react")).default;
const {act} = await import("react");
const {createRoot} = await import("react-dom/client");
const {AdaViewerProvider} = await import("@/state/AdaViewerContext");
const {default: SourceSection} = await import("@/components/info_box_scene/SourceSection");
const {default: ClashesPanel} = await import("@/components/info_box_scene/ClashesPanel");
const {default: UtilitiesSection} = await import("@/components/info_box_scene/UtilitiesSection");
const {ModelActionsBar} = await import("@/components/models/ModelActionsBar");
const {useClashCheckStore} = await import("@/state/clashCheckStore");
const {useModelState} = await import("@/state/modelState");
const {useSceneInfoStore} = await import("@/state/sceneInfoStore");
const {useScopeStore} = await import("@/state/scopeStore");
const {markLocalSource, noteSharedCopy, noteStoredSource} = await import("@/utils/groups/localSources");

const NAME = "frame.ifc";
const HEADER = "ISO-10303-21;\nHEADER;\nFILE_SCHEMA(('IFC4'));\nENDSEC;";
let requests: string[] = [];
let root: ReturnType<typeof createRoot> | null = null;
const text = () => dom.miniDocument.body.textContent;
const buttons = () => dom.miniDocument.body.querySelectorAll("button");
/** The requests that name the file, and the listings of the scope. */
const about = () => requests.filter((r) => r.includes(NAME) || /\/files(\?| |$)/.test(r));

async function render(panel: React.ReactElement) {
    root = createRoot(dom.container() as unknown as Element);
    await act(async () => root!.render(<AdaViewerProvider>{panel}</AdaViewerProvider>));
    await settle();
}
const {fetch} = globalThis;
beforeEach(() => {
    requests = [];
    globalThis.fetch = (async (url: unknown, init?: RequestInit) => {
        const u = decodeURIComponent(String(url));
        requests.push(`${init?.method ?? "GET"} ${u} ${String(init?.body ?? "")}`);
        if (/\/files(\?|$)/.test(u)) return Response.json({files: [{key: NAME, size: 5 * 1024 ** 2, last_modified: null}]});
        if (u.includes("/blobs/")) return new Response(HEADER);
        return Response.json({overlays: [{key: "_overlays/frame.count.glb", size: 1, last_modified: null}], items: []});
    }) as typeof globalThis.fetch;
    const current = {kind: "project" as const, id: "p1", name: "Test project"};
    useScopeStore.setState({current, available: [current]});
    useClashCheckStore.getState().setSource(null, null);
    useModelState.setState({loadedSourceNames: new Set([NAME]), loadedSourceName: NAME});
});
afterEach(async () => {
    await act(async () => root?.unmount());
    root = null;
    noteStoredSource(NAME);
    globalThis.fetch = fetch;
});

const KINDS: [string, () => void, string][] = [
    ["a shared copy", () => noteSharedCopy(NAME, true), "A shared copy from a report"],
    ["a file from disk", () => markLocalSource(NAME, 2048), "Opened from your computer"],
];

test("a stored file: its size and schema are read, and it can be converted again", async () => {
    await render(<SourceSection />);
    assert.match(text(), /IFC \(IFC4\)/);
    assert.match(text(), /5(\.0)? MB/);
    assert.ok(buttons().some((b) => b.textContent === "Re-convert"));
    assert.ok(about().length >= 2);
});

const COUNT = {name: "count", description: "", kwargs: [], inputs: [], affects: [], returns: ""};

test("a stored file: its saved overlays are listed", async () => {
    useSceneInfoStore.setState({utilities: [COUNT], selectedUtility: "count"});
    await render(<UtilitiesSection />);
    assert.match(text(), /Saved overlays \(1\)/);
});

for (const [what, mark, words] of KINDS) {
    test(`the Source panel of ${what} asks the server nothing and offers no conversion, until a stored file takes its place`, async () => {
        mark();
        await render(<SourceSection />);
        assert.deepEqual(about(), []);
        assert.ok(text().includes(`${words}: it can't be converted again here.`));
        assert.ok(text().includes(NAME) && text().includes("IFC"));
        assert.equal(/Size/.test(text()), what === "a file from disk");
        if (what === "a file from disk") assert.match(text(), /2(\.0)? KB/);
        assert.ok(!buttons().some((b) => b.textContent === "Re-convert"));
        // The same name, so nothing of the loaded models changes.
        await act(async () => noteStoredSource(NAME));
        await settle();
        assert.match(text(), /IFC \(IFC4\)/);
        assert.ok(!text().includes(words) && buttons().some((b) => b.textContent === "Re-convert"));
    });

    test(`a clash check doesn't follow ${what}`, async () => {
        mark();
        await render(<ClashesPanel />);
        assert.deepEqual([useClashCheckStore.getState().sourceKey, about()], [null, []]);
        assert.ok(text().includes(`${words}: it can't be checked here.`));
    });

    test(`no plugin's action is offered for ${what}`, async () => {
        mark();
        await render(<ModelActionsBar />);
        assert.deepEqual(about(), []);
    });

    test(`the stored file's saved overlays are not listed for ${what}, until the stored file takes its place`, async () => {
        mark();
        useSceneInfoStore.setState({utilities: [COUNT], selectedUtility: "count"});
        await render(<UtilitiesSection />);
        assert.doesNotMatch(text(), /Saved overlays/);
        await act(async () => noteStoredSource(NAME));
        assert.match(text(), /Saved overlays \(1\)/);
    });

    test(`no utility runs on ${what}`, async () => {
        mark();
        useSceneInfoStore.setState({utilities: [COUNT], selectedUtility: "count"});
        await render(<UtilitiesSection />);
        await fire(buttons().find((b) => b.textContent.trim() === "Run") ?? assert.fail("no Run"), "onClick");
        await settle();
        assert.deepEqual(about(), []);
        assert.ok(text().includes(`${words}: it can't be used here.`));
    });
}
