// A file opened from disk, or a copy shared with a report, can be in the scene under the key of a stored file.
// The storage list and the Git history show the stored file as what it is, not loaded, and what is done to
// its row leaves the other model alone.
import assert from "node:assert/strict";
import {afterEach, beforeEach, test} from "node:test";

const dom = await import("../fixtures/miniDom");
await import("../fixtures/panelRealm");
const {fire, settle} = await import("../fixtures/miniFocus");
Object.assign(globalThis.window as object, {COMMS_MODE: "rest", CONVERT_ENABLED: true});
Object.assign(dom.MiniElement.prototype, {setSelectionRange() {}, select() {}});
Object.assign(globalThis, {CSS: {escape: (v: string) => v}});
Object.assign(dom.MiniElement.prototype, {scrollIntoView() {}});
const React = (await import("react")).default;
const {act} = await import("react");
const {createRoot} = await import("react-dom/client");
const {AdaViewerProvider} = await import("@/state/AdaViewerContext");
const {StorageBody} = await import("@/components/storage/StorageBrowser");
const {setDialogHost} = await import("@/plugins/dialogs");
const {useLoadQueueStore} = await import("@/state/loadQueueStore");
const {useModelState} = await import("@/state/modelState");
const {useScopeStore} = await import("@/state/scopeStore");
const {useServerInfoStore} = await import("@/state/serverInfoStore");
const {comms} = await import("@/utils/comms");
// (The listing is asked for again after a change: what it holds here stays.)
Object.assign(comms, {sendCommand: async () => {}});
const {markLocalSource, noteSharedCopy, noteStoredSource} = await import("@/utils/groups/localSources");

type El = InstanceType<typeof dom.MiniElement>;
const [ROOT, INSIDE, VERSION] = ["deck.glb", "parts/deck.glb", "versions/main/abcd1234/deck.glb"];
const KEYS = [ROOT, INSIDE, VERSION];
const body = dom.miniDocument.body;
const all = (sel: string): El[] => body.querySelectorAll(sel);
const button = (words: string, at: El = body): El =>
    at.querySelectorAll("button").find((b) => b.textContent.trim() === words) ?? assert.fail(`no button ${words}`);
const loaded = () => [...useModelState.getState().loadedSourceNames];

let requests: string[] = [];
let queued: string[] = [];
let root: ReturnType<typeof createRoot> | null = null;
const {fetch} = globalThis;
const {enqueue} = useLoadQueueStore.getState();

beforeEach(async () => {
    [requests, queued] = [[], []];
    globalThis.fetch = (async (url: unknown, init?: RequestInit) => {
        const method = init?.method ?? "GET";
        if (method !== "GET") requests.push(`${method} ${decodeURIComponent(String(url))} ${String(init?.body ?? "")}`);
        if (String(url).includes(".build.json")) return new Response("", {status: 404});
        return Response.json({files: [], models: [], templates: [], deleted: [], items: []});
    }) as typeof globalThis.fetch;
    setDialogHost({confirm: async () => true, alert: async (o) => assert.fail(`told: ${o.title} ${String(o.body)}`)});
    const current = {kind: "user" as const, id: "u1", name: "Mine"};
    useScopeStore.setState({current, available: [current]});
    useServerInfoStore.setState({serverFileObjects: KEYS.map((name) => ({name, fileType: 0, filepath: name, lastModified: ""}) as never)});
    useLoadQueueStore.setState({enqueue: (t) => void queued.push(...(t.bulk?.names ?? [t.name]))});
    useModelState.setState({loadedSourceNames: new Set(KEYS), loadedSourceName: ROOT});
    root = createRoot(dom.container() as unknown as Element);
    await act(async () => root!.render(<AdaViewerProvider><StorageBody /></AdaViewerProvider>));
    await settle();
});
afterEach(async () => {
    await act(async () => root?.unmount());
    for (const k of KEYS) noteStoredSource(k);
    useModelState.setState({loadedSourceNames: new Set(), loadedSourceName: null});
    useLoadQueueStore.setState({enqueue});
    setDialogHost(null as never);
    globalThis.fetch = fetch;
});

const row = (key: string): El => all("li").find((l) => l.getAttribute("data-rowkey") === key) ?? assert.fail(`no row ${key}`);
const ticked = (key: string) => (row(`file:${key}`).querySelectorAll("input")[0] as unknown as {checked: boolean}).checked;
async function menu(key: string, item: string) {
    await fire(row(key).querySelectorAll('[aria-haspopup="menu"]')[0] ?? assert.fail("no menu"), "onClick");
    const found = all('[role="menuitem"]').find((b) => b.textContent.includes(item)) ?? assert.fail(`no ${item} among ${all("[role]").map((b) => b.getAttribute("role") + b.textContent)}`);
    await fire(found, "onClick");
    await settle(20);
}
async function expand(folder: string) {
    if (row(`folder:${folder}`).getAttribute("aria-expanded") !== "true") await fire(row(`folder:${folder}`), "onClick");
}
async function rename(key: string, to: string) {
    await menu(key, "Rename");
    const input = all("input").find((i) => "defaultValue" in i && i.getAttribute("type") !== "checkbox" && row(key).querySelectorAll("input").includes(i))!;
    await fire(input, "onKeyDown", {key: "Enter", target: {value: to}});
    await settle(20);
}

const KINDS: [string, (name: string) => void][] = [
    ["a file from disk", (name) => void markLocalSource(name, 2048)],
    ["a shared copy", (name) => noteSharedCopy(name, true)],
];

test("a stored file that is in the scene is ticked, and deleting or renaming it takes it out", async () => {
    assert.equal(ticked(ROOT), true);
    await menu(`file:${ROOT}`, "Delete");
    assert.ok(requests.some((r) => r.startsWith("DELETE") && r.includes(ROOT)));
    assert.deepEqual(loaded(), [INSIDE, VERSION]);
    await expand("parts");
    await rename(`file:${INSIDE}`, "other.glb");
    assert.deepEqual(loaded(), [VERSION]);
});

for (const [what, mark] of KINDS) {
    const marked = (...names: string[]) => act(async () => names.forEach(mark));

    test(`${what} under its name: the stored file's row is not loaded, until the stored file takes its place`, async () => {
        await marked(ROOT);
        assert.equal(ticked(ROOT), false);
        assert.equal(row(`file:${ROOT}`).querySelectorAll('[aria-label="Loaded in scene"]').length, 0);
        assert.ok(all('[aria-label="Clear scene"]').length, "the scene is not empty");
        await act(async () => noteStoredSource(ROOT));
        assert.equal(ticked(ROOT), true);
    });

    test(`${what} under its name: a tick on the row loads the stored file`, async () => {
        await marked(ROOT);
        await fire(row(`file:${ROOT}`).querySelectorAll("input")[0], "onChange");
        assert.deepEqual([queued, loaded()], [[ROOT], KEYS]);
    });

    test(`${what} under its name stays when the stored file is renamed or deleted`, async () => {
        await marked(ROOT);
        await rename(`file:${ROOT}`, "other.glb");
        await menu(`file:${ROOT}`, "Delete");
        assert.deepEqual(requests.map((r) => r.split(" ")[0]), ["POST", "DELETE"]);
        assert.deepEqual(loaded(), KEYS);
    });

    test(`${what} under its name: its folder has a file to load, and stays when the folder is deleted`, async () => {
        await marked(INSIDE);
        await expand("parts");
        await fire(button("Load all", row("folder:parts")), "onClick");
        assert.deepEqual(queued, [INSIDE]);
        await menu("folder:parts", "Delete");
        assert.ok(requests.some((r) => r.startsWith("DELETE") && r.includes(INSIDE)));
        assert.deepEqual(loaded(), KEYS);
    });

    test(`${what} under its name: the Git history offers to load the stored file`, async () => {
        await marked(VERSION);
        await fire(button("Git history"), "onClick");
        const pill = all("button").find((b) => /add to scene|remove from scene/.test(b.getAttribute("title") ?? ""))!;
        assert.equal(pill.getAttribute("title"), "Click to add to scene");
        await fire(pill, "onClick");
        assert.deepEqual([queued, loaded()], [[VERSION], KEYS]);
    });
}
