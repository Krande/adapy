// "Which way is up…" in the storage menus.
import assert from "node:assert/strict";
import {test} from "node:test";

const {setServerState} = await import("../fixtures/panelRealm");
void setServerState;
const {buildFileMenuItems, buildFolderMenuItems} = await import("@/components/storage/storageMenuItems");

const file = (over: object) =>
    buildFileMenuItems({name: "a/x.glb"} as never, {isLoaded: false, busy: false, canMutate: true, onToggle: () => {}, onUpAxis: () => {}, upAxisCount: 1, ...over})
        .find((i) => i.key === "up-axis");

test("a file's menu offers it to those who may change the file, and says how many files it is about", () => {
    assert.equal(file({})?.label, "Which way is up…");
    assert.equal(file({upAxisCount: 3})?.label, "Which way is up… (3 GLB files)");
    assert.equal(file({canMutate: false}), undefined);
    assert.equal(file({upAxisCount: 0}), undefined);
    assert.equal(file({onUpAxis: undefined}), undefined);
});

test("a folder's menu offers it for the GLBs under it", () => {
    const folder = (canMutate: boolean, upAxisCount: number) =>
        buildFolderMenuItems("a", {canMutate, fileCount: 5, onUpAxis: () => {}, upAxisCount}).find((i) => i.key === "up-axis");
    assert.equal(folder(true, 2)?.label, "Which way is up… (2 GLB files)");
    assert.equal(folder(true, 0), undefined);
    assert.equal(folder(false, 2), undefined);
});
