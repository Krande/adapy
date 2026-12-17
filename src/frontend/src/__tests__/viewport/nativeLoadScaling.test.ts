// What a bulk load costs the three.js-free viewport's scene, counted, not timed: adding a model must
// not be work for the models already on screen. Listing and sorting every object of the scene after
// each model was 28 s of a 90 s load of 144 models; nothing failed, it was only slow. Here the scene
// is loaded with N and with 4N models over a stand-in renderer and the counts are compared: four
// times the models may be four times the work, not sixteen.
import assert from "node:assert/strict";
import {readFileSync} from "node:fs";
import {join} from "node:path";
import {test} from "node:test";

// Every comparison a collator makes is counted: the object list is sorted with one.
const sorting = {compares: 0};
const RealCollator = Intl.Collator;
(Intl as unknown as {Collator: unknown}).Collator = function (...args: ConstructorParameters<typeof Intl.Collator>) {
    const real = new RealCollator(...args);
    return {
        compare: (a: string, b: string) => (sorting.compares++, real.compare(a, b)),
        resolvedOptions: () => real.resolvedOptions(),
    };
};

await import("../fixtures/panelRealm");
const {nativeSceneStandIn} = await import("../fixtures/nativeSceneStandIn");

const BOX = [-5, -5, 0, 5, 5, 3];
const bytes = new Uint8Array(8);
const OBJECTS_PER_MODEL = 50;
const SMALL = 12;
const LARGE = 4 * SMALL;
/** Four times the models: at most this many times the work. Linear is 4, per-model-whole-scene is 16. */
const LINEAR = 6;

/** Load `models` models one after the other, as a bulk load does, reading what the viewport reads
 *  after each (the count). What it cost: reads of the per-object tables, and sort comparisons. */
function bulkLoad(models: number) {
    const stand = nativeSceneStandIn(BOX, {objectsPerModel: OBJECTS_PER_MODEL});
    sorting.compares = 0;
    stand.tableReads.n = 0;
    for (let i = 0; i < models; i++) {
        stand.scene.load(bytes, `m${i}`, {add: i > 0, sourceName: `source ${i}`});
        assert.equal(stand.scene.objectCount, (i + 1) * OBJECTS_PER_MODEL);
    }
    return {...stand, reads: stand.tableReads.n, compares: sorting.compares};
}

test("loading models sorts nothing: the object list is not made per model", () => {
    const {scene, compares} = bulkLoad(SMALL);
    assert.equal(compares, 0, "a load made and sorted the list of every object on screen");
    // Read once, it is made once: one sort of the whole scene, and none on the next read.
    const objects = SMALL * OBJECTS_PER_MODEL;
    assert.equal(scene.objects.length, objects);
    const once = sorting.compares;
    assert.ok(once > 0 && once <= 2 * objects * Math.ceil(Math.log2(objects)), `one sort of ${objects} objects, not ${once} comparisons`);
    void scene.objects;
    void scene.objects.length;
    assert.equal(sorting.compares, once, "reading the list again made it again");
});

test("the per-object work of a bulk load grows with the models loaded, not with their square", () => {
    const small = bulkLoad(SMALL);
    const large = bulkLoad(LARGE);
    assert.ok(small.reads > 0, "the stand-in counts the scene's reads of its tables");
    assert.ok(
        large.reads <= LINEAR * small.reads,
        `${LARGE} models read the object tables ${large.reads} times, ${SMALL} models ${small.reads} times: ` +
            `${(large.reads / small.reads).toFixed(1)}x the work for 4x the models`,
    );
    // The renderer is asked for nothing per model already on screen either.
    const asked = (calls: Record<string, number>) => Object.values(calls).reduce((a, b) => a + b, 0);
    assert.ok(
        asked(large.calls) <= LINEAR * asked(small.calls),
        `renderer calls: ${asked(large.calls)} for ${LARGE} models, ${asked(small.calls)} for ${SMALL}`,
    );
});

test("the viewport asks the scene how many objects it has, never for the list, when a model arrives", () => {
    // NativeViewport.tsx runs once per loaded model (its load effect, `scene.onChange`): reading
    // `scene.objects` there makes and sorts the list per model again, however lazy the scene is.
    const source = readFileSync(join(process.cwd(), "src/viewport/native/NativeViewport.tsx"), "utf8");
    assert.match(source, /scene\.objectCount/);
    assert.doesNotMatch(source, /scene\.objects\b/, "NativeViewport.tsx reads the scene's object list");
});

test("unloading models one by one is not a sort of what is left per model either", () => {
    const {scene} = bulkLoad(SMALL);
    sorting.compares = 0;
    for (let i = 0; i < SMALL - 1; i++) assert.equal(scene.unloadSource(`source ${i}`), true);
    assert.equal(sorting.compares, 0);
    assert.equal(scene.objects.length, OBJECTS_PER_MODEL);
});
