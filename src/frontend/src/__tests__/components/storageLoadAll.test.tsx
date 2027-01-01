// A folder's "Load all": which files it takes, and how they reach the load queue.
import assert from "node:assert/strict";
import { test } from "node:test";

const { setServerState } = await import("../fixtures/panelRealm");

const React = (await import("react")).default;
const { renderToStaticMarkup } = await import("react-dom/server");
const { default: FolderRow } = await import("@/components/storage/browser/FolderRow");
const { folderLoadTargets, loadTasksFor } = await import("@/components/storage/browser/bulkTargets");
const { buildFolderMenuItems } = await import("@/components/storage/storageMenuItems");
const { useLoadQueueStore } = await import("@/state/loadQueueStore");
void setServerState;

const none = new Set<string>();

test("a folder's targets are the models under it, subfolders included, that aren't in the scene", () => {
    const names = ["a/one.glb", "a/b/two.glb", "a/notes.txt", "ab/three.glb", "four.glb", "a/in.glb"];
    assert.deepEqual(folderLoadTargets(names, "a", new Set(["a/in.glb"])), ["a/one.glb", "a/b/two.glb"]);
});

test("a result that replaces the scene and a procedural model are left out", () => {
    const names = ["a/one.glb", "a/result.rmed", "a/model.glb"];
    assert.deepEqual(folderLoadTargets(names, "a", none, (n) => n === "a/model.glb"), ["a/one.glb"]);
});

test("several models are one task of the queue, a single one stays a plain load", () => {
    assert.deepEqual(loadTasksFor(["a/one.glb"], "shared", "a"), [{ name: "a/one.glb" }]);
    assert.deepEqual(loadTasksFor(["a/one.glb", "a/two.glb"], "shared", "a"), [
        { name: "a/", bulk: { scope: "shared", names: ["a/one.glb", "a/two.glb"], folder: "a" } },
    ]);
});

test("a selected result that replaces the scene loads before the bulk load, not over it", () => {
    const tasks = loadTasksFor(["one.glb", "result.rmed", "two.glb"], "shared");
    assert.equal(tasks[0].name, "result.rmed");
    assert.deepEqual(tasks[1].bulk?.names, ["one.glb", "two.glb"]);
});

test("the folder's menu offers it to everyone, and not when everything is in", () => {
    const item = (loadCount: number) =>
        buildFolderMenuItems("a", { canMutate: false, fileCount: 3, loadCount, onLoadAll: () => {} }).find((i) => i.key === "load-all")!;
    assert.equal(item(3).label, "Load all (3)");
    assert.equal(!!item(3).disabled, false);
    assert.equal(item(0).disabled, true);
});

test("the folder's row has the button only while something is left to load", () => {
    const row = (loadAllCount: number) =>
        renderToStaticMarkup(
            React.createElement(FolderRow, {
                folder: { kind: "folder", name: "a", path: "a", children: [] },
                depth: 0, expanded: true, fileCount: 2, isPending: false, loadedCount: 0, loadAllCount,
                onLoadAll: () => {}, onToggle: () => {}, menuItems: () => [], onOpenContextMenu: () => {},
            } as never),
        );
    assert.match(row(2), /Load all<\/button>/);
    assert.doesNotMatch(row(0), /Load all<\/button>/);
});

test("the queue holds a bulk load once", () => {
    const task = { name: "a/", bulk: { scope: "shared", names: ["a/one.glb", "a/two.glb"], folder: "a" } };
    useLoadQueueStore.setState({ current: { name: "busy.glb" }, queued: [], errors: [{ name: "a/one.glb", message: "x" }] } as never);
    useLoadQueueStore.getState().enqueue(task);
    useLoadQueueStore.getState().enqueue(task);
    assert.equal(useLoadQueueStore.getState().queued.length, 1);
    assert.deepEqual(useLoadQueueStore.getState().errors, [], "an earlier failure of one of its files is cleared");
    useLoadQueueStore.setState({ current: null, queued: [] } as never);
});
