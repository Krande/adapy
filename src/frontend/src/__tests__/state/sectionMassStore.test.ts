// The mass on each side of the active section plane, from the stores to the numbers, on both viewports:
// the same for either, for a model far from the origin too, and nothing at all while it is off.
import assert from "node:assert/strict";
import {afterEach, test} from "node:test";

const stored = new Map<string, string>();
const storage = {getItem: (k: string) => stored.get(k) ?? null, setItem: (k: string, v: string) => void stored.set(k, v), removeItem: (k: string) => void stored.delete(k)};
const globals = globalThis as unknown as Record<string, unknown>;
globals.sessionStorage = storage;
globals.localStorage = storage;
// A canvas that draws nothing: the labels of the markers are images.
const context = new Proxy({}, {
    get: (_, name) => (name === "measureText" ? () => ({width: 10}) : name === "getImageData" ? (_x: number, _y: number, w: number, h: number) => ({data: new Uint8ClampedArray(w * h * 4)}) : () => {}),
    set: () => true,
});
globals.document = {createElement: () => ({width: 0, height: 0, getContext: () => context})};
let frames: (() => void)[] = [];
globals.requestAnimationFrame = (run: () => void) => frames.push(run);
globals.cancelAnimationFrame = (n: number) => void (frames[n - 1] = () => {});

const {boxObject, showModel, MODEL_KEY} = await import("../fixtures/objectModel");
const {useFemConceptsStore} = await import("@/state/femConceptsStore");
const {useLineageStore} = await import("@/state/lineageStore");
const {massTakeoffNow, useMassOverlayStore} = await import("@/state/massStore");
const {massPlane, useSectionMassStore} = await import("@/state/sectionMassStore");
const {setSceneOffset, useSceneFrameStore} = await import("@/state/sceneFrameStore");
const {setSectionDrag, useSectionDragStore, useSectionStore} = await import("@/state/sectionStore");
const {setActiveViewport} = await import("@/viewport/api/viewportApi");
type V3 = [number, number, number];
type Result = NonNullable<ReturnType<typeof useSectionMassStore.getState>["result"]>;

const store = () => useSectionMassStore.getState();
/** On, with what works it out loaded. */
const switchOn = async () => {
    store().setEnabled(true);
    await import("@/state/sectionMassSession");
    await new Promise((done) => setTimeout(done));
};
const frame = () => {
    const due = frames;
    frames = [];
    due.forEach((run) => run());
};
const near = (got: number, want: number, eps = 1e-6) => assert.ok(Math.abs(got - want) <= eps * Math.max(1, Math.abs(want)), `${got} is not ${want}`);

let withdraw = () => {};

/** Two columns, a plate, a solid without a mass and a weld, with an equipment box and a point mass, about `at`. */
function show(kind: "three" | "native", at: V3, offset: V3) {
    const p = (x: number, y: number, z: number): V3 => [at[0] + x, at[1] + y, at[2] + z];
    const objects = [
        boxObject("1", "col_a", p(0, 0, 0), p(0.25, 0.25, 6)),
        boxObject("2", "col_b", p(4, 0, 0), p(4.25, 0.25, 6)),
        boxObject("3", "plate", p(0, 0, 6), p(4.25, 2, 6.125)),
        boxObject("4", "solid", p(8, 0, 0), p(9, 1, 1)),
        boxObject("5", "weld", p(0, 0, 5.9), p(0.1, 0.1, 6)),
    ];
    const shown = showModel(kind, "model.glb", objects, offset, at);
    const metadataByName = new Map<string, unknown>([
        ["col_a", {type: "Beam", mass: 300, cog: p(0.125, 0.125, 3)}],
        ["col_b", {type: "Beam", mass: 300, cog: p(4.125, 0.125, 3)}],
        ["plate", {type: "Plate", mass: 80, cog: p(2.125, 1, 6.0625)}],
        ["weld", {type: "weld"}],
    ]);
    useLineageStore.setState({entries: new Map([["g", {assemblyGuid: "g", cad: {fileName: "model.glb", metadataByName}, fea: []}]])} as never);
    useFemConceptsStore.setState({
        masses: [{name: "m", kind: "point", mass: 10, position: p(1, 1, 2)}],
        equipment: [{name: "unit", mass: 500, origin: p(2, 0, 1), axes: [[1, 0, 0], [0, 1, 0], [0, 0, 1]], box_min: [0, 0, 0], box_max: [1, 1, 2]}],
    } as never);
    withdraw = setActiveViewport(shown.viewport);
    return shown.viewport;
}

function plane(normal: V3, position: number, id = "sp"): void {
    const o = useSceneFrameStore.getState().offset ?? [0, 0, 0];
    const constant = -(position + normal[0] * o[0] + normal[1] * o[1] + normal[2] * o[2]);
    useSectionStore.setState({planes: [{id, label: "Z", normal, constant, enabled: true}], activeId: id});
}

afterEach(() => {
    store().setEnabled(false);
    useSectionMassStore.setState({way: "precise", partlySide: "upper"});
    useMassOverlayStore.setState({included: {}});
    useSectionStore.setState({planes: [], activeId: null});
    useLineageStore.setState({entries: new Map()} as never);
    useFemConceptsStore.setState({masses: [], equipment: []});
    setSectionDrag(null);
    withdraw();
    withdraw = () => {};
    setSceneOffset(null);
    frames = [];
});

const FAR: V3 = [400000, 6500000, 100];
const numbers = (r: Result, at: V3) =>
    [r.sides.above, r.sides.below].flatMap((s) => [s.totalMass, ...s.totalCog!.map((v, k) => v - at[k])]);

test("the same numbers on both viewports, near the origin and with a moved scene origin", async () => {
    const all: number[][] = [];
    for (const kind of ["three", "native"] as const) {
        for (const [at, offset] of [[[0, 0, 0], [0, 0, 0]], [[0, 0, 0], [-2, -1, 0]], [FAR, [-400002, -6500001, -100]]] as [V3, V3][]) {
            show(kind, at, offset);
            plane([0, 0, 1], at[2] + 2);
            await switchOn();
            frame();
            const r = store().result!;
            near(r.position, at[2] + 2);
            assert.deepEqual([r.shown, r.otherPlanes, r.withoutMass, r.sides.cut, r.sides.rough, r.sides.whole], ["above", 0, 1, 3, 0, 0]);
            // Columns 200 + 200, the plate 80, half the equipment 250, and the mass in the plane 10.
            near(r.sides.above.totalMass, 740);
            near(r.sides.below.totalMass, 450);
            near(r.overview.totalMass, 1190);
            assert.deepEqual(r.overview, massTakeoffNow());
            all.push(numbers(r, at));
            store().setEnabled(false);
            withdraw();
        }
    }
    for (const other of all.slice(1)) other.forEach((v, i) => near(v, all[0][i], 2e-6));
});

test("a flip changes only which side is shown, and each way of counting adds up to the overview", async () => {
    show("native", [0, 0, 0], [0, 0, 0]);
    plane([0, 0, 1], 2);
    await switchOn();
    frame();
    const before = store().result!;
    useSectionStore.getState().flip("sp");
    frame();
    assert.deepEqual(store().result, {...before, shown: "below"});

    store().setWay("within");
    frame();
    let s = store().result!.sides;
    assert.deepEqual([s.above.totalMass, s.below.totalMass, s.notCounted.totalMass, s.cut], [90, 0, 1100, 3]);
    store().setWay("partly");
    store().setPartlySide("lower");
    frame();
    s = store().result!.sides;
    assert.deepEqual([s.above.totalMass, s.below.totalMass, s.notCounted.totalMass], [90, 1100, 0]);
});

test("a new session starts with it off, split at the plane and the upper side, and nothing of it is stored", async () => {
    const {enabled, way, partlySide} = useSectionMassStore.getInitialState();
    assert.deepEqual([enabled, way, partlySide], [false, "precise", "upper"]);
    assert.ok(!("persist" in useSectionMassStore));
    const kept = new Map(stored);
    store().setWay("partly");
    store().setPartlySide("lower");
    await switchOn();
    assert.deepEqual(stored, kept);
});

test("a flip changes no number in any way of counting, across an axis or sloped", async () => {
    show("native", [0, 0, 0], [0, 0, 0]);
    for (const [normal, at] of [[[0, 0, 1], 2], [[1, 0, 0], 0.1], [[0.6, 0, 0.8], 3]] as [V3, number][]) {
        for (const way of ["precise", "within", "partly"] as const) for (const side of ["upper", "lower"] as const) {
            plane(normal, at);
            store().setWay(way);
            store().setPartlySide(side);
            await switchOn();
            frame();
            const before = store().result!;
            assert.equal(before.shown, "above");
            assert.ok(before.sides.cut > 0);
            useSectionStore.getState().flip("sp");
            frame();
            assert.deepEqual(store().result, {...before, shown: "below"});
        }
    }
});

test("the three ways give the same numbers when the plane cuts nothing, and only one of them leaves anything out", async () => {
    show("native", [0, 0, 0], [0, 0, 0]);
    await switchOn();
    const numbersOf = (way: "precise" | "within" | "partly", side: "upper" | "lower") => {
        store().setWay(way);
        store().setPartlySide(side);
        frame();
        return store().result!.sides;
    };
    plane([0, 0, 1], 6);
    const split = numbersOf("precise", "upper");
    assert.deepEqual([split.cut, split.above.totalMass, split.below.totalMass], [0, 80, 1110]);
    for (const way of ["within", "partly"] as const) for (const side of ["upper", "lower"] as const) assert.deepEqual(numbersOf(way, side), split);
    plane([0, 0, 1], 2);
    assert.equal(numbersOf("precise", "upper").notCounted.totalMass, 0);
    assert.equal(numbersOf("partly", "upper").notCounted.totalMass, 0);
    assert.equal(numbersOf("partly", "lower").notCounted.totalMass, 0);
    assert.equal(numbersOf("within", "upper").notCounted.totalMass, 1100);
});

test("ticks and a selection are the overview's, and clearing the selection brings the whole model back", async () => {
    const viewport = show("native", [0, 0, 0], [0, 0, 0]);
    plane([0, 0, 1], 2);
    await switchOn();
    frame();
    useMassOverlayStore.getState().setIncluded("equipment", false);
    frame();
    near(store().result!.sides.above.totalMass, 490);
    assert.equal(store().result!.sides.cut, 2);
    assert.equal(store().result!.overview.totalMass, 690);
    viewport.setSelection([{model: MODEL_KEY, id: "1"}, {model: MODEL_KEY, id: "4"}]);
    frame();
    const r = store().result!;
    near(r.sides.above.totalMass, 200);
    assert.deepEqual(r.overview, massTakeoffNow(), "the overview's own scope and ticks");
    assert.deepEqual([r.overview.totalMass, r.overview.scoped, r.withoutMass], [300, true, 1]);
    const categories = ["beams", "equipment", "plates", "pointMasses"];
    assert.deepEqual([...r.present].sort(), categories, "the whole model's, unticked or not selected too");
    store().setEnabled(false);
    await switchOn();
    frame();
    assert.deepEqual([...store().result!.present].sort(), categories, "with something selected from the start");
    viewport.clearSelection();
    frame();
    near(store().result!.sides.above.totalMass, 490);
});

test("a drag is followed before the plane is let go, once a frame", async () => {
    show("three", [0, 0, 0], [0, 0, 0]);
    plane([0, 0, 1], 2);
    await switchOn();
    frame();
    let told = 0;
    const off = useSectionMassStore.subscribe(() => told++);
    for (const at of [2.5, 3, 4]) setSectionDrag({id: "sp", constant: -at});
    assert.equal(told, 0);
    frame();
    off();
    assert.equal(told, 1);
    assert.equal(store().result!.position, 4);
    near(store().result!.sides.above.totalMass, 100 + 100 + 80);
});

test("the active plane counts, the others are said; turned off it keeps its numbers and shows neither side; none active, no numbers", async () => {
    show("native", [0, 0, 0], [0, 0, 0]);
    const one = {id: "a", label: "Z", normal: [0, 0, 1] as V3, constant: -2, enabled: true};
    const two = {id: "b", label: "X", normal: [1, 0, 0] as V3, constant: -100, enabled: true};
    useSectionStore.setState({planes: [one, two], activeId: "a"});
    await switchOn();
    frame();
    assert.deepEqual([store().result!.planeId, store().result!.otherPlanes, massPlane()?.id], ["a", 1, "a"]);
    near(store().result!.sides.above.totalMass, 740);
    for (const [way, want] of [["within", [90, 0, 1100]], ["partly", [1190, 0, 0]], ["precise", [740, 450, 0]]] as const) {
        store().setWay(way);
        frame();
        const {above, below, notCounted} = store().result!.sides;
        [above, below, notCounted].forEach((s, k) => near(s.totalMass, want[k]));
    }
    useSectionStore.getState().setActive("b");
    frame();
    assert.equal(store().result!.planeId, "b");
    near(store().result!.sides.below.totalMass, 1190);
    useSectionStore.getState().setActive("a");
    frame();
    const on = store().result!;
    useSectionStore.setState({planes: [{...one, enabled: false}, two]});
    frame();
    assert.deepEqual(store().result, {...on, shown: null});
    useSectionStore.setState({activeId: null});
    frame();
    assert.deepEqual([store().result, massPlane()], [null, undefined]);
});

test("while it is off no mesh is read, nothing is asked of a frame and nothing listens", async () => {
    const viewport = show("native", [0, 0, 0], [0, 0, 0]);
    let reads = 0;
    const read = viewport.sourceObjects!;
    viewport.sourceObjects = (name) => (reads++, read(name));
    let listeners = 0;
    const undo: (() => void)[] = [];
    for (const s of [useSectionStore, useSectionDragStore, useMassOverlayStore, useLineageStore, useFemConceptsStore, useSceneFrameStore] as {subscribe: unknown}[]) {
        const real = s.subscribe as (l: () => void) => () => void;
        s.subscribe = (l: () => void) => {
            listeners++;
            const off = real(l);
            return () => (listeners--, off());
        };
        undo.push(() => void (s.subscribe = real));
    }
    try {
        const change = () => {
            plane([0, 0, 1], 2 + Math.random());
            setSectionDrag({id: "sp", constant: -3});
            useMassOverlayStore.getState().setIncluded("beams", false);
        };
        viewport.setSelection([{model: MODEL_KEY, id: "1"}]); // the viewport asks for frames of its own
        frames = [];
        change();
        assert.deepEqual([reads, frames.length, listeners], [0, 0, 0]);
        await switchOn();
        frame();
        assert.ok(reads > 0 && listeners === 6);
        store().setEnabled(false);
        reads = 0;
        frames = [];
        change();
        assert.deepEqual([reads, frames.length, listeners, store().result], [0, 0, 0, null]);
    } finally {
        undo.forEach((u) => u());
    }
});

test("with no model left on screen there are no numbers, and with it back they are as before", async () => {
    show("native", [0, 0, 0], [0, 0, 0]);
    plane([0, 0, 1], 2);
    await switchOn();
    frame();
    const before = store().result!;
    withdraw();
    withdraw = () => {};
    frame();
    assert.deepEqual([store().result, store().failed, store().enabled], [null, null, true]);
    show("three", [0, 0, 0], [0, 0, 0]);
    frame();
    near(store().result!.sides.above.totalMass, before.sides.above.totalMass);
});

test("what goes wrong is said, and gone when it is put right", async (t) => {
    const logged = t.mock.method(console, "error", () => {});
    const viewport = show("native", [0, 0, 0], [0, 0, 0]);
    const read = viewport.sourceObjects!;
    viewport.sourceObjects = () => {
        throw new Error("no such file");
    };
    plane([0, 0, 1], 2);
    await switchOn();
    frame();
    assert.deepEqual([store().result, store().failed], [null, "no such file"]);
    assert.equal(logged.mock.callCount(), 1);
    viewport.sourceObjects = read;
    plane([0, 0, 1], 3);
    frame();
    assert.equal(store().failed, null);
    assert.ok(store().result);
});

test("switched off while it is still loading, nothing starts; off and on again, one does", async () => {
    show("native", [0, 0, 0], [0, 0, 0]);
    plane([0, 0, 1], 2);
    store().setEnabled(true);
    store().setEnabled(false);
    await new Promise((done) => setTimeout(done));
    frame();
    assert.equal(store().result, null);
    store().setEnabled(true);
    store().setEnabled(false);
    await switchOn();
    frame();
    assert.ok(store().result);
});

/** The weights over a plane at Z `at` of one object of 100 kg, "bar", as `box` and `options` have it drawn. */
async function barAt(kind: "three" | "native", at: number, box: [V3, V3], cog: V3, options: Parameters<typeof showModel>[5], before = () => {}) {
    const {viewport} = showModel(kind, "model.glb", [boxObject("1", "bar", ...box)], [0, 0, 0], [0, 0, 0], options);
    const metadataByName = new Map<string, unknown>([["bar", {type: "Beam", mass: 100, cog}]]);
    useLineageStore.setState({entries: new Map([["g", {assemblyGuid: "g", cad: {fileName: "model.glb", metadataByName}, fea: []}]])} as never);
    withdraw = setActiveViewport(viewport);
    before();
    plane([0, 0, 1], at);
    await switchOn();
    frame();
    const {result, failed} = store();
    assert.equal(failed, null);
    store().setEnabled(false);
    withdraw();
    return result!.sides;
}

test("a part that moves counts where it rests, whatever moment is shown, and is said to be split roughly, on both viewports", async () => {
    const {activeViewport} = await import("@/viewport/api/viewportApi");
    for (const kind of ["three", "native"] as const) {
        for (const t of [0, 0.5, 1]) {
            const s = await barAt(kind, 2, [[0, 0, 0], [1, 1, 6]], [0.5, 0.5, 3], {moves: true}, () => {
                const animation = activeViewport()!.modelAnimation();
                assert.ok(animation, `${kind}: the part moves`);
                animation.showTime(t);
            });
            near(s.below.totalMass, 100 / 3);
            near(s.above.totalMass, 200 / 3);
            assert.ok(Math.abs(s.below.totalCog![2] - 1) < 1e-6 && Math.abs(s.above.totalCog![2] - 4) < 1e-6);
            assert.deepEqual([s.cut, s.rough, s.whole], [1, 1, 0], `${kind} at ${t} s`);
        }
    }
});

test("an object placed twice is split by both of its bodies, on both viewports", async () => {
    // From 0 to 2 and from 10 to 12: a plane at 1 has a quarter of it below.
    for (const kind of ["three", "native"] as const) {
        const s = await barAt(kind, 1, [[0, 0, 0], [1, 1, 2]], [0.5, 0.5, 6], {again: [0, 0, 10]});
        near(s.below.totalMass, 25);
        near(s.above.totalMass, 75);
        near(s.below.totalCog![2], 0.5);
        near(s.above.totalCog![2], (1.5 * 25 + 11 * 50) / 75);
        assert.deepEqual([s.cut, s.rough, s.whole], [1, 0, 0], kind);
        const between = await barAt(kind, 5, [[0, 0, 0], [1, 1, 2]], [0.5, 0.5, 6], {again: [0, 0, 10]});
        near(between.below.totalMass, 50);
        near(between.above.totalMass, 50);
    }
});
