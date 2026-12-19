// The three.js-free viewport's list of pickable objects is made when it is read, not after every
// load: sorting every object of the scene once per model made a bulk load quadratic. What a load
// keeps current is the count; the list always answers for the models on screen now.
import assert from "node:assert/strict";
import {test} from "node:test";

await import("../fixtures/panelRealm");
const {nativeSceneStandIn} = await import("../fixtures/nativeSceneStandIn");
const {objectKey} = await import("@/viewport/native/nativeScene");

const BOX = [-5, -5, 0, 5, 5, 3];
const bytes = new Uint8Array(8);

test("the count follows every load and unload without the list being made", () => {
    const {scene} = nativeSceneStandIn(BOX);
    assert.equal(scene.objectCount, 0);
    assert.deepEqual(scene.objects, []);
    scene.load(bytes, "m1", {sourceName: "one"});
    assert.equal(scene.objectCount, 1);
    scene.load(bytes, "m2", {add: true, sourceName: "two"});
    scene.load(bytes, "m3", {add: true, sourceName: "three"});
    assert.equal(scene.objectCount, 3);
    assert.equal(scene.unloadSource("two"), true);
    assert.equal(scene.objectCount, 2);
    scene.clearModels();
    assert.equal(scene.objectCount, 0);
    assert.deepEqual(scene.objects, []);
});

test("the list read after several loads is every model's objects, and is made once per change", () => {
    const {scene} = nativeSceneStandIn(BOX);
    scene.load(bytes, "m1", {sourceName: "one"});
    const first = scene.objects;
    assert.deepEqual(first.map((o) => o.id), [objectKey("m1", "a")]);
    assert.equal(scene.objects, first, "nothing changed: the same list");

    scene.load(bytes, "m2", {add: true, sourceName: "two"});
    scene.load(bytes, "m3", {add: true, sourceName: "three"});
    const all = scene.objects;
    assert.notEqual(all, first, "a load makes the earlier list stale");
    assert.deepEqual(all.map((o) => o.id).sort(), ["m1", "m2", "m3"].map((m) => objectKey(m, "a")).sort());
    assert.equal(all.length, scene.objectCount);
    assert.deepEqual(all[0].path, ["a"]);

    scene.unloadSource("one");
    assert.deepEqual(scene.objects.map((o) => o.id).sort(), ["m2", "m3"].map((m) => objectKey(m, "a")).sort());
});

test("what reads the list right after a load sees the model just loaded", () => {
    const {scene} = nativeSceneStandIn(BOX);
    scene.load(bytes, "m1", {sourceName: "one"});
    scene.load(bytes, "m2", {add: true, sourceName: "two"});
    // Hide-others walks the list: the object of the second model must be in it.
    scene.select(objectKey("m1", "a"));
    scene.hideOthers();
    assert.equal(scene.isHidden(objectKey("m2", "a")), true);
    assert.equal(scene.isHidden(objectKey("m1", "a")), false);
    // A replacing load starts the list over.
    scene.load(bytes, "m9", {sourceName: "nine"});
    assert.deepEqual(scene.objects.map((o) => o.id), [objectKey("m9", "a")]);
    assert.equal(scene.objectCount, 1);
});
