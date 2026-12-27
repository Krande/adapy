import {test} from "node:test";
import assert from "node:assert/strict";

import {useGalleryStore} from "@/state/galleryStore";
import {walkReason, walkScopeInGallery} from "@/services/galleryFolder";
import {buildFolderMenuItems} from "@/components/storage/storageMenuItems";

test("Walk this folder: opens the files walk over the scope on show, without a folder filter", () => {
    const g = useGalleryStore.getState();
    g.setEnabled(false);
    g.setWalk("geoms");
    g.setFolderFilter({scope: "user:me", folder: "old"});
    walkScopeInGallery();
    const after = useGalleryStore.getState();
    assert.equal(after.enabled, true);
    assert.equal(after.walk, "files");
    assert.equal(after.folderFilter, null);
});

test("Walk this folder: why it can't start, judged by what the walk would step through", () => {
    const keys = ["a/model.glb", "a/notes.txt", "b/notes.txt", "ab/x.glb"];
    assert.equal(walkReason(keys, null), null);
    assert.equal(walkReason(keys, "a"), null);
    assert.equal(walkReason(keys, "b"), "Nothing here can be shown in 3D");
    assert.equal(walkReason(keys, "c"), "Nothing is stored here yet");
    assert.equal(walkReason([], null), "Nothing is stored here yet");
});

test("a folder's menu offers the walk either way, disabled with its reason", () => {
    const item = (walkDisabledReason: string | null) =>
        buildFolderMenuItems("a", {canMutate: false, fileCount: 1, onOpenInGallery: () => {}, walkDisabledReason})[0];
    assert.equal(item(null).label, "Walk this folder");
    assert.equal(item(null).disabled, false);
    assert.equal(item("Nothing here can be shown in 3D").disabled, true);
    assert.equal(item("Nothing here can be shown in 3D").title, "Nothing here can be shown in 3D");
});
