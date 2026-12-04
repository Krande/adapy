// The app-wide file drop: which drags are its own, the overlay's enter/leave count, how a drop is
// split, which scopes the dialog offers, and that the layer is mounted once under core's root
// (every UI) and no longer bound to the 3D view.

import assert from "node:assert/strict";
import {readFileSync} from "node:fs";
import {test} from "node:test";

const {
    defaultUploadScope, dragCarriesFiles, dragDepthStep, dropIsOurs, folderChoices, splitDropped, storedKey, uploadScopes,
} = await import("@/utils/fileDrop/dropLogic");
const {getFileDropSetting, setFileDropHandler} = await import("@/utils/fileDrop/fileDropHandler");

const user = {kind: "user", id: "me", name: "My files"} as const;
const shared = {kind: "shared", id: null, name: "Shared"} as const;
const proj = {kind: "project", id: "p1", name: "Alpha"} as const;
const corpus = {kind: "corpus", id: "c1", name: "Corpus"} as const;
const providers = {kind: "providers", id: null, name: "Providers"} as const;
const all = [shared, user, proj, corpus, providers];

test("only a drag that carries Files is ours", () => {
    assert.equal(dragCarriesFiles(["Files"]), true);
    assert.equal(dragCarriesFiles(["text/plain", "Files"]), true);
    assert.equal(dragCarriesFiles(["text/plain", "application/x-ada-row"]), false);
    assert.equal(dragCarriesFiles(null), false);
    assert.equal(dragCarriesFiles(undefined), false);
});

test("a drop an inner zone already took is skipped", () => {
    assert.equal(dropIsOurs({defaultPrevented: false, types: ["Files"]}), true);
    assert.equal(dropIsOurs({defaultPrevented: true, types: ["Files"]}), false);
    assert.equal(dropIsOurs({defaultPrevented: false, types: ["text/plain"]}), false);
});

test("the overlay stays up while the pointer crosses elements and goes on leave or drop", () => {
    let d = 0;
    d = dragDepthStep(d, "enter"); // window
    d = dragDepthStep(d, "enter"); // a child
    d = dragDepthStep(d, "leave"); // left the first element, still over the window
    assert.equal(d, 1);
    d = dragDepthStep(d, "leave");
    assert.equal(d, 0);
    assert.equal(dragDepthStep(0, "leave"), 0, "never negative");
    assert.equal(dragDepthStep(3, "end"), 0, "a drop clears it");
});

test("a drop is split into refused files and the rest, and says when every file opens locally", () => {
    const plan = (name: string) =>
        name.endsWith(".glb") ? {kind: "scene" as const}
        : name.endsWith(".ifc") ? {kind: "upload" as const}
        : {kind: "refuse" as const, reason: "no"};
    const f = (name: string) => ({name});
    const mixed = splitDropped([f("a.glb"), f("b.ifc"), f("c.exe")], plan);
    assert.deepEqual(mixed.accepted.map((x) => x.name), ["a.glb", "b.ifc"]);
    assert.deepEqual(mixed.refused.map((x) => [x.file.name, x.reason]), [["c.exe", "no"]]);
    assert.equal(mixed.allLocal, false);
    const glbs = splitDropped([f("a.glb"), f("b.glb")], plan);
    assert.equal(glbs.allLocal, true);
    const none = splitDropped([f("c.exe")], plan);
    assert.equal(none.accepted.length, 0);
    assert.equal(none.allLocal, false);
});

test("only scopes a user can store in are offered", () => {
    assert.deepEqual(uploadScopes(all, user, false), [user, proj]);
    assert.deepEqual(uploadScopes(all, user, true), [shared, user, proj]);
    assert.deepEqual(uploadScopes(all, shared, false), [shared, user, proj], "the one being browsed");
    assert.deepEqual(uploadScopes([corpus, providers], corpus, true), []);
});

test("the dialog starts on the current scope when it is offered", () => {
    const offered = uploadScopes(all, user, false);
    assert.equal(defaultUploadScope(offered, proj), proj);
    assert.equal(defaultUploadScope(offered, corpus), user, "falls back to the first offered");
    assert.equal(defaultUploadScope([], user), null);
});

test("folders to choose from come from the visible keys, parents included", () => {
    assert.deepEqual(folderChoices(["a/b/c.ifc", "top.glb", "x/y.step"]), ["a", "a/b", "x"]);
    assert.deepEqual(folderChoices([]), []);
});

test("a stored file's key is its folder and name", () => {
    assert.equal(storedKey("", "m.ifc"), "m.ifc");
    assert.equal(storedKey(undefined, "m.ifc"), "m.ifc");
    assert.equal(storedKey("/a/b/", "m.ifc"), "a/b/m.ifc");
});

test("a shell can replace the drop, turn it off, and restore core's", () => {
    assert.equal(getFileDropSetting(), null);
    const fn = () => {};
    const undo = setFileDropHandler(fn);
    assert.equal(getFileDropSetting(), fn);
    const undoOff = setFileDropHandler(false);
    assert.equal(getFileDropSetting(), false);
    undoOff();
    assert.equal(getFileDropSetting(), fn);
    undo();
    assert.equal(getFileDropSetting(), null);
});

const src = (rel: string) => readFileSync(new URL(`../../${rel}`, import.meta.url), "utf8");

test("the layer is mounted once under core's root and the 3D view no longer binds a drop", () => {
    assert.match(src("app.tsx"), /<FileDropLayer\/>/);
    assert.equal((src("app.tsx").match(/<FileDropLayer\/>/g) ?? []).length, 1);
    assert.doesNotMatch(src("components/viewer/ThreeCanvas.tsx"), /bindLocalFileDrop/);
    assert.doesNotMatch(src("utils/scene/handlers/open_local_file.ts"), /bindLocalFileDrop/);
    // Window-level, bubble phase: the inner drop zones, which run first, win.
    assert.match(src("components/fileDrop/FileDropLayer.tsx"), /window\.addEventListener\("drop"/);
});

test("the three.js-free viewport imports nothing of the drop layer", () => {
    assert.doesNotMatch(src("viewport/native/NativeViewport.tsx"), /fileDrop/);
});
