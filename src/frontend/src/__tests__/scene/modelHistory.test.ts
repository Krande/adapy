// Models loaded and removed, selection boxes and section planes as undo / redo steps, against a
// headless scene. Loading again is faked here (the real one is the page-restore path): it builds
// a new group with the same element ids, as a reload of the same file would.
import assert from "node:assert/strict";
import {beforeEach, test} from "node:test";
import * as THREE from "three";

import {useBBoxSelectionStore} from "@/state/bboxSelectionStore";
import {loadedSourceGroups, useModelState} from "@/state/modelState";
import {useNoticeToastStore} from "@/state/noticeToast";
import {useSectionStore} from "@/state/sectionStore";
import {useSelectedObjectStore} from "@/state/useSelectedObjectStore";
import {useViewerHistoryStore} from "@/state/viewerHistoryStore";
import {createViewerRuntime, mountViewerRuntime} from "@/state/viewerRuntime";
import {markLocalSource, noteSharedCopy, noteStoredSource, shownSource, STORED_SOURCE} from "@/utils/groups/localSources";
import {CustomBatchedMesh} from "@/utils/mesh_select/CustomBatchedMesh";
import {BUILT_IN_MODEL} from "@/utils/scene/builtInModel";
import {bindModelHistory, type ModelHistoryDeps} from "@/utils/scene/modelHistory";
import {modelViews} from "@/utils/scene/modelViews";
import type {RecordedModel} from "@/utils/scene/sceneRecord";
import {recordViewerAction, redoViewerAction, undoViewerAction} from "@/utils/scene/viewerHistory";
import {createThreeViewport} from "@/viewport/api/threeViewport";
import {setActiveViewport} from "@/viewport/api/viewportApi";
import {hideSelectedRanges} from "@/utils/scene/visibility";

const IDS = ["e0", "e1", "e2", "e3"];
const runtime = createViewerRuntime();
mountViewerRuntime(runtime);
// The history asks the viewport on screen what is selected and hidden: the three.js one, over this scene.
setActiveViewport(createThreeViewport({} as never));
let scene: THREE.Scene;

function mesh(ids: string[]): CustomBatchedMesh {
    const pos: number[] = [];
    ids.forEach((_, i) => pos.push(i, 0, 0, i + 1, 0, 0, i + 1, 1, 0));
    const g = new THREE.BufferGeometry();
    g.setAttribute("position", new THREE.BufferAttribute(new Float32Array(pos), 3));
    g.setIndex(new THREE.BufferAttribute(new Uint32Array(pos.length / 3).map((_, i) => i), 1));
    return new CustomBatchedMesh(g, new THREE.MeshBasicMaterial(), new Map(ids.map((id, i) => [id, [i * 3, 3]])), "m", true, null);
}

/** Put a model in the scene the way a load does. */
function addModel(name: string): void {
    const group = new THREE.Group();
    group.add(mesh(IDS));
    scene.add(group);
    useModelState.getState().registerLoadedSource(name, group);
}

const meshOf = (name: string): CustomBatchedMesh => loadedSourceGroups.get(name)!.children[0] as CustomBatchedMesh;
const hist = () => useViewerHistoryStore.getState();
const settle = async () => {
    while (hist().pending) await hist().pending;
};

let reloadable = true;
/** Names that do not load now. */
const offline = new Set<string>();
/** Putting back what was hidden and selected fails now. */
let viewFails = false;
const loads: string[] = [];
const deps: ModelHistoryDeps = {
    describe: (name) => (reloadable ? ({kind: "file", name} as RecordedModel) : null),
    load: async (m) => {
        await new Promise((r) => setTimeout(r, 5));
        const name = (m as {name: string}).name;
        loads.push(name);
        if (offline.has(name)) return false;
        addModel(name);
        return true;
    },
    unload: (name) => {
        const group = useModelState.getState().unregisterLoadedSource(name);
        group?.removeFromParent();
    },
    ...modelViews,
    applyView: async (name, view) => {
        if (viewFails) throw new Error("no view");
        await modelViews.applyView(name, view);
    },
    shouldRecord: () => true,
};
bindModelHistory(deps);

beforeEach(() => {
    for (const name of [...useModelState.getState().loadedSourceNames]) deps.unload(name);
    scene = new THREE.Scene();
    (runtime.scene as {current: THREE.Scene | null}).current = scene;
    useSelectedObjectStore.getState().clearSelectedObjects();
    useBBoxSelectionStore.setState({boxes: [], activeId: null, menu: null});
    useSectionStore.setState({planes: [], activeId: null});
    reloadable = true;
    offline.clear();
    noteStoredSource("a.glb");
    viewFails = false;
    useNoticeToastStore.getState().dismiss();
    loads.length = 0;
    hist().reset();
});

test("a copy shared with a report is no step, loaded or removed", () => {
    noteSharedCopy("a.glb", true);
    // (as describeLoadedModel answers for a copy)
    reloadable = false;
    addModel("a.glb");
    deps.unload("a.glb");
    assert.deepEqual(hist().past, []);
    noteSharedCopy("a.glb", false);
});

test("loading a model is one step: undo removes it, redo loads it again", async () => {
    addModel("models/a.glb");
    assert.deepEqual(hist().past.map((e) => e.label), ["load a.glb"]);
    undoViewerAction();
    await settle();
    assert.ok(!useModelState.getState().loadedSourceNames.has("models/a.glb"));
    redoViewerAction();
    await settle();
    assert.ok(useModelState.getState().loadedSourceNames.has("models/a.glb"));
    assert.deepEqual(loads, ["models/a.glb"], "loaded again through the reload path");
    assert.equal(hist().past.length, 1, "the reload records nothing of its own");
});

for (const order of [[BUILT_IN_MODEL, "models/a.glb"], ["models/a.glb", BUILT_IN_MODEL]]) {
    test(`the model built into the page is no step, a user's one is: ${order.join(", then ")}`, async () => {
        const loaded = () => [...useModelState.getState().loadedSourceNames].sort();
        for (const name of order) addModel(name);
        assert.deepEqual(hist().past.map((e) => e.label), ["load a.glb"]);
        undoViewerAction();
        await settle();
        assert.deepEqual(loaded(), [BUILT_IN_MODEL]);
        assert.equal(undoViewerAction(), null, "nothing more to undo");
        redoViewerAction();
        await settle();
        assert.deepEqual(loaded(), [BUILT_IN_MODEL, "models/a.glb"]);
    });
}

test("the built-in model and a user's one listed in one change: only the user's is a step", async () => {
    useModelState.setState({loadedSourceNames: new Set([BUILT_IN_MODEL, "models/a.glb"])});
    assert.deepEqual(hist().past.map((e) => e.label), ["load a.glb"]);
    undoViewerAction();
    await settle();
    assert.deepEqual([...useModelState.getState().loadedSourceNames], [BUILT_IN_MODEL]);
});

test("undoing a removal loads the model again with what was hidden and selected in it", async () => {
    addModel("models/a.glb");
    const first = meshOf("models/a.glb");
    recordViewerAction("select", () => useSelectedObjectStore.getState().addBatchofMeshes([[first, "e0"]]));
    hideSelectedRanges(); // e0 hidden
    recordViewerAction("select", () => useSelectedObjectStore.getState().addBatchofMeshes([[first, "e2"]]));
    deps.unload("models/a.glb");
    assert.equal(hist().past[hist().past.length - 1].label, "remove a.glb");

    undoViewerAction();
    await settle();
    const again = meshOf("models/a.glb");
    assert.notEqual(again, first, "a new mesh, loaded again");
    assert.deepEqual([...again.getHiddenRanges()], ["e0"]);
    assert.deepEqual([...(useSelectedObjectStore.getState().selectedObjects.get(again) ?? [])], ["e2"]);

    // The steps before the removal name the model, not its old mesh: they work on the new one.
    undoViewerAction(); // the selection of e2
    undoViewerAction(); // the hide of e0
    assert.deepEqual([...again.getHiddenRanges()], []);
    assert.deepEqual([...(useSelectedObjectStore.getState().selectedObjects.get(again) ?? [])], ["e0"]);
});

test("no other undo or redo starts while a model is loading again", async () => {
    addModel("models/a.glb");
    recordViewerAction("select", () => useSelectedObjectStore.getState().addBatchofMeshes([[meshOf("models/a.glb"), "e1"]]));
    deps.unload("models/a.glb");
    assert.ok(undoViewerAction(), "the removal's undo starts");
    assert.ok(hist().applying);
    assert.equal(undoViewerAction(), null, "a second undo is ignored while loading");
    assert.equal(redoViewerAction(), null, "and so is a redo");
    await settle();
    assert.ok(!hist().applying);
    assert.equal(undoViewerAction(), "select 1 object", "the next undo runs once it settled");
});

test("a model that cannot be loaded again leaves no removal step", () => {
    addModel("dropped.glb");
    reloadable = false;
    deps.unload("dropped.glb");
    assert.deepEqual(hist().past.map((e) => e.label), ["load dropped.glb"]);
});

test("selection boxes: adding, editing and deleting are steps; a drag's moves are one", () => {
    const st = () => useBBoxSelectionStore.getState();
    const id = st().add({min: [0, 0, 0], max: [1, 1, 1]});
    for (let i = 1; i <= 5; i++) st().update(id, {max: [1 + i, 1, 1]});
    st().remove(id);
    assert.deepEqual(hist().past.map((e) => e.label), ["add selection box", "edit selection box", "delete selection box"]);

    undoViewerAction();
    assert.deepEqual(st().boxes.map((b) => b.max[0]), [6], "deleting undone");
    undoViewerAction();
    assert.deepEqual(st().boxes.map((b) => b.max[0]), [1], "the whole drag undone");
    undoViewerAction();
    assert.equal(st().boxes.length, 0, "adding undone");
    redoViewerAction();
    redoViewerAction();
    redoViewerAction();
    assert.equal(st().boxes.length, 0);
    assert.equal(hist().past.length, 3);
});

test("section planes: add, move and remove are steps", () => {
    const st = () => useSectionStore.getState();
    st().addPlane("z");
    const id = st().planes[0].id;
    st().setConstant(id, -1);
    st().setConstant(id, -2);
    st().removePlane(id);
    assert.deepEqual(hist().past.map((e) => e.label), ["add section plane", "edit section plane", "remove section plane"]);
    undoViewerAction();
    assert.equal(st().planes[0].constant, -2);
    undoViewerAction();
    assert.equal(st().planes[0].constant, -0);
    undoViewerAction();
    assert.equal(st().planes.length, 0);
});

const notice = () => useNoticeToastStore.getState().message;
const inScene = () => [...useModelState.getState().loadedSourceNames].sort();

test("undoing a removal whose model does not load says so, and can be tried again", async () => {
    addModel("models/a.glb");
    recordViewerAction("select", () => useSelectedObjectStore.getState().addBatchofMeshes([[meshOf("models/a.glb"), "e0"]]));
    hideSelectedRanges();
    deps.unload("models/a.glb");
    offline.add("models/a.glb");
    undoViewerAction();
    await settle();
    assert.equal(notice(), "Could not undo: remove a.glb. You can try Undo again.");
    assert.equal(hist().past.at(-1)?.label, "remove a.glb");
    assert.equal(hist().future.length, 0);

    offline.clear();
    undoViewerAction();
    await settle();
    assert.deepEqual(inScene(), ["models/a.glb"]);
    assert.deepEqual([...meshOf("models/a.glb").getHiddenRanges()], ["e0"], "as it was left");
});

test("of several models, those that loaded are not loaded again by the next try", async () => {
    const names = ["a.glb", "b.glb", "c.glb"];
    names.forEach(addModel);
    const groups = names.map((n) => loadedSourceGroups.get(n)!);
    useModelState.getState().clearLoadedSources();
    groups.forEach((group) => group.removeFromParent());
    assert.equal(hist().past.at(-1)?.label, "remove 3 models");
    offline.add("b.glb");
    undoViewerAction();
    await settle();
    assert.deepEqual(inScene(), ["a.glb", "c.glb"], "one that fails does not keep the others away");
    offline.clear();
    loads.length = 0;
    undoViewerAction();
    await settle();
    assert.deepEqual([inScene(), loads], [names, ["b.glb"]]);
});

test("a model that came back without what was hidden in it gets that by the next try", async () => {
    addModel("a.glb");
    recordViewerAction("select", () => useSelectedObjectStore.getState().addBatchofMeshes([[meshOf("a.glb"), "e0"]]));
    hideSelectedRanges();
    deps.unload("a.glb");
    viewFails = true;
    undoViewerAction();
    await settle();
    assert.equal(hist().past.at(-1)?.label, "remove a.glb");
    viewFails = false;
    undoViewerAction();
    await settle();
    assert.deepEqual([...meshOf("a.glb").getHiddenRanges()], ["e0"]);
    assert.deepEqual(loads, ["a.glb"]);
});

test("a removal that fails half-way still knows the models it removed", async () => {
    useModelState.setState({loadedSourceNames: new Set(["a.glb", "b.glb"])});
    const {unload} = deps;
    deps.unload = (name) => {
        if (name === "b.glb") throw new Error("busy");
        return unload(name);
    };
    undoViewerAction();
    await settle();
    deps.unload = unload;
    assert.deepEqual([inScene(), hist().past.length], [["b.glb"], 1]);
    // Only what is in the scene can be described.
    const {describe} = deps;
    deps.describe = (name) => (inScene().includes(name) ? describe(name) : null);
    undoViewerAction();
    await settle();
    redoViewerAction();
    await settle();
    deps.describe = describe;
    assert.deepEqual(inScene(), ["a.glb", "b.glb"]);
});

test("a model that can't be loaded again from where it came is named, and holds no other step up", async () => {
    reloadable = false;
    addModel("dropped.glb");
    undoViewerAction();
    await settle();
    redoViewerAction();
    await settle();
    assert.equal(notice(), "dropped.glb cannot be loaded again from here. Open its file again.");
    assert.equal(hist().future.length, 0);
});

// A stored file, a file from disk and a shared copy, all named "a.glb".

const A = "a.glb";
/** The load of one of them finishing. A file from disk is marked before, with what it replaces still there. */
function open(kind: "stored" | "disk" | "copy"): void {
    if (kind === "disk") markLocalSource(A, 8, {name: A} as File);
    if (useModelState.getState().loadedSourceNames.has(A)) deps.unload(A);
    if (kind === "stored") noteStoredSource(A);
    else noteSharedCopy(A, kind === "copy");
    addModel(A);
}
const undo = async () => (undoViewerAction(), await settle());
const redo = async () => (redoViewerAction(), await settle());
const steps = () => hist().past.map((e) => e.label);
const CLASH = "Could not undo: remove a.glb. Another model named a.glb is open: remove it first. You can try Undo again.";

test("a file from disk that was removed is not replaced by the stored file of its name", async () => {
    noteStoredSource(A);
    open("disk");
    deps.unload(A);
    assert.deepEqual(steps(), ["load a.glb"], "its removal can't be undone");
    await undo();
    assert.deepEqual([inScene(), loads], [[], []]);
    assert.equal(notice(), "a.glb was opened from your computer and cannot be loaded again from here. Open its file again.");
    useNoticeToastStore.getState().dismiss();
    await redo();
    assert.deepEqual([inScene(), loads], [[], []]);
    assert.match(notice()!, /cannot be loaded again from here/);
});

test("a shared copy that was removed is not replaced by the stored file of its name", async () => {
    noteStoredSource(A);
    open("copy");
    deps.unload(A);
    assert.equal(undoViewerAction(), null, "no step, loaded or removed");
    assert.deepEqual([inScene(), loads], [[], []]);
});

for (const kind of ["disk", "copy"] as const) {
    test(`a stored file whose name a ${kind} model has now: kept once, skipped the second time`, async () => {
        addModel("first.glb");
        open("stored");
        deps.unload(A);
        open(kind);
        if (kind === "disk") useViewerHistoryStore.setState((s) => ({past: s.past.slice(0, -1)})); // its own load step
        const there = shownSource(A), before = steps();
        assert.deepEqual(before, ["load first.glb", "load a.glb", "remove a.glb"]);
        await undo();
        assert.equal(notice(), CLASH);
        assert.deepEqual(steps(), before);
        await undo();
        assert.match(notice()!, /^Could not undo again, so this step was skipped: remove a\.glb\./);
        assert.deepEqual(steps(), ["load first.glb", "load a.glb"]);
        await undo();
        assert.deepEqual([inScene(), loads, shownSource(A)], [[A, "first.glb"], [], there], "the load undone is not this model's");
    });

    test(`once the ${kind} model is removed, the stored file comes back`, async () => {
        open("stored");
        deps.unload(A);
        open(kind);
        if (kind === "disk") useViewerHistoryStore.setState((s) => ({past: s.past.slice(0, -1)}));
        await undo();
        deps.unload(A);
        noteStoredSource(A); // as its load does
        await undo();
        assert.deepEqual([inScene(), loads, steps()], [[A], [A], ["load a.glb"]]);
    });
}

test("a stored file replaced by one from disk of its name is the one an undo brings back", async () => {
    open("stored");
    open("disk");
    assert.deepEqual(steps(), ["load a.glb", "remove a.glb", "load a.glb"]);
    await undo();
    assert.deepEqual(inScene(), []);
    noteStoredSource(A); // as its load does
    await undo();
    assert.deepEqual([inScene(), loads, shownSource(A)], [[A], [A], STORED_SOURCE]);
});

test("a second file from disk of one name is not the first one", async () => {
    open("disk");
    deps.unload(A);
    open("disk");
    await undo();
    assert.deepEqual(inScene(), []);
    open("disk");
    useViewerHistoryStore.setState((s) => ({past: s.past.slice(0, -1)}));
    await undo();
    assert.deepEqual(inScene(), [A], "the load of the first is undone, and the one on screen stays");
});
