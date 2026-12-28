// The presentation mode on the three.js-free viewport (`NativeScene.applyPresentation`, what `ctx.presentation`
// reaches): what the renderer is told when it is shown, changed and taken off, and that the viewer's own look
// is back afterwards. The real scene, with a stand-in for the renderer that records what it is told.
import assert from "node:assert/strict";
import {beforeEach, test} from "node:test";

const memory = new Map<string, string>();
const storage = {
    getItem: (k: string) => memory.get(k) ?? null,
    setItem: (k: string, v: string) => void memory.set(k, String(v)),
    removeItem: (k: string) => void memory.delete(k),
};
const globals = globalThis as unknown as Record<string, unknown>;
globals.sessionStorage = storage;
globals.localStorage = storage;
globals.ResizeObserver = class {
    observe() {}
    disconnect() {}
};
let frame: ((t: number) => void) | null = null;
globals.requestAnimationFrame = (cb: (t: number) => void) => {
    frame = cb;
    return 1;
};
globals.cancelAnimationFrame = () => {};

const {NativeScene} = await import("@/viewport/native/nativeScene");
const {APPEARANCE_DEFAULTS, useAppearanceStore} = await import("@/state/appearanceStore");
const {EDGE_HIDDEN_FACE_PX} = await import("@/state/perfStore");
const {sceneOffset} = await import("@/state/sceneFrameStore");
type Scene = import("@/viewport/native/nativeScene").NativeScene;
type PresentationDescription = import("@/viewport/api/viewportPresentation").PresentationDescription;

type Call = [name: string, ...args: unknown[]];
const MODE = ["setPresentationMode", "setOcean", "setAppearance", "setSteelMaterials", "setSegmentMaterial", "setSegmentFinish", "setInstanceFloating"];
const RECORDED = ["setPresentationMode", "setOcean", "setAppearance", "setSteelMaterials", "setPost", "setEnvironment", "setBackground", "setEdgeMinFace", "setTime", "setInstanceFloating"];

/** A model of three objects: a root "o0" (instance a, segment 0), its child "o1" (instance a, segment 1) and "o2"
 *  under "o1" (instance b, segment 0). Each load gets new instance numbers. `older`: without the mode. */
function makeScene({older = false} = {}) {
    const heap = new ArrayBuffer(1 << 16);
    let next = 1024;
    const module = {_malloc: (n: number) => ((next += n + 16), next - n - 16), _free: () => {}, HEAPU8: new Uint8Array(heap), HEAPU32: new Uint32Array(heap), HEAPF32: new Float32Array(heap)};
    const calls: Call[] = [];
    let instances = 0;
    let presenting = false;
    let sea = false;
    const segments = (name: string) => (instance: number, p: number, n: number, value: number) =>
        void calls.push([name, instance, Array.from(new Uint32Array(heap, p, n)).sort(), value]);
    const own: Record<string, unknown> = {
        ...Object.fromEntries(
            RECORDED.map((name) => [
                name,
                (...args: unknown[]) => {
                    if (name === "setPresentationMode") presenting = args[0] as boolean;
                    if (name === "setOcean") sea = (args[0] as {enabled: boolean}).enabled;
                    calls.push([name, ...args]);
                },
            ]),
        ),
        animating: () => presenting && sea,
        setSegmentMaterial: segments("setSegmentMaterial"),
        setSegmentFinish: segments("setSegmentFinish"),
        loadGlb: () => {
            const a = ++instances;
            const b = ++instances;
            return {
                bounds: [0, 0, 0, 1, 1, 1],
                extras: "",
                nodeObjects: false,
                geometries: [
                    {geometry: a, instance: a, segmentObjects: Int32Array.from([0, 1])},
                    {geometry: b, instance: b, segmentObjects: Int32Array.from([2])},
                ],
                objects: {
                    count: 3,
                    ids: ["o0", "o1", "o2"],
                    names: ["o0", "o1", "o2"],
                    parents: Int32Array.from([-1, 0, 1]),
                    bounds: Float32Array.from([0, 0, 0, 1, 1, 1, 0, 0, 0, 1, 1, 1, 0, 0, 0, 1, 1, 1]),
                    triangles: new Uint32Array(3),
                    segmentOffsets: Uint32Array.from([0, 1, 2, 3]),
                    segments: Uint32Array.from([a, 0, a, 1, b, 0]),
                },
            };
        },
        cameraUpdate: () => false,
        cameraPose: () => ({eye: [-5, 5, 5], target: [0, 0, 0], up: [0, 0, 1], fov: 60, orthographic: false, orthoHeight: 0, azimuth: 0, elevation: 0, roll: 0, distance: 1}),
    };
    const renderer = new Proxy(own, {
        get: (target, name) => (older && MODE.includes(String(name)) ? undefined : (target[String(name)] ?? (() => undefined))),
    });
    const input = {addEventListener: () => {}, removeEventListener: () => {}, setPointerCapture: () => {}};
    const container = {clientWidth: 800, clientHeight: 600};
    const canvas = {width: 0, height: 0, remove: () => {}, getBoundingClientRect: () => ({left: 0, top: 0, width: 800, height: 600})};
    const device = {lost: new Promise(() => {}), destroy: () => {}};
    const S = NativeScene as unknown as new (...args: unknown[]) => Scene;
    const scene = new S(container, input, canvas, module, renderer, device);
    const named = (name: string) => calls.filter((c) => c[0] === name);
    /** The calls of a paint setter without its name, by instance. */
    const paints = (name: string) => named(name).map((c) => c.slice(1)).sort((a, b) => (a[0] as number) - (b[0] as number));
    return {
        scene,
        calls,
        named,
        paints,
        last: (name: string) => named(name).at(-1)?.[1] as Record<string, unknown>,
        /** Per call: the instance and what it was given. */
        given: (name: string) => paints(name).map((c) => [c[0], c[2]]),
        forget: () => void (calls.length = 0),
        load: (key = "m1", options = {}) => scene.load(new Uint8Array(4), key, {sourceName: `${key}.glb`, ...options}),
    };
}

function runFrame(): boolean {
    const f = frame;
    frame = null;
    f?.(0);
    return frame !== null;
}

beforeEach(() => {
    frame = null;
    useAppearanceStore.setState({...APPEARANCE_DEFAULTS});
});

const PAINT = {color: [0.9, 0.5, 0.02] as const, roughness: 0.6};
const SPEC: PresentationDescription = {
    ocean: {levelZ: 2, windSpeed: 12},
    appearance: {weatheringStrength: 0.5},
    materials: [PAINT],
    objects: [
        {model: "m1.glb", material: 0},
        {model: "m1.glb", ids: ["o1", "nope"], roughness: 0.2},
    ],
};

test("an older renderer shows none, and is told nothing of it", () => {
    const s = makeScene({older: true});
    s.load();
    s.forget();
    assert.equal(s.scene.drawsPresentation, false);
    assert.equal(s.scene.applyPresentation(SPEC), null);
    assert.deepEqual(s.calls, []);
});

test("shown: the settings, the paints with everything below them, and the mode last", () => {
    const s = makeScene();
    s.load();
    s.forget();
    const shown = s.scene.applyPresentation(SPEC)!;
    const names = s.calls.map((c) => c[0]);
    assert.deepEqual(names.slice(0, names.indexOf("setPresentationMode") + 1), [
        "setAppearance",
        "setOcean",
        "setSteelMaterials",
        "setSegmentMaterial",
        "setSegmentMaterial",
        "setSegmentFinish",
        "setSegmentFinish",
        "setPresentationMode",
    ]);
    const dz = sceneOffset()?.[2] ?? 0;
    assert.deepEqual(s.last("setOcean"), {levelZ: 2 + dz, windSpeed: 12, enabled: true});
    // Steel weathers at the sea's level unless told otherwise.
    assert.deepEqual(s.last("setAppearance"), {weatheringStrength: 0.5, realistic: true, waterlineZ: 2 + dz});
    assert.deepEqual(s.last("setSteelMaterials"), [PAINT]);
    // The whole model in paint 0; "o1" and "o2" under it with a finish of their own.
    assert.deepEqual(s.paints("setSegmentMaterial"), [[1, [0, 1], 0], [2, [0], 0]]);
    assert.deepEqual(s.paints("setSegmentFinish"), [[1, [1], 0.2], [2, [0], 0.2]]);
    assert.deepEqual(shown.unresolved(), ["nope"]);
});

test("a slider sends only the setting it changes; other objects are painted in place of the first", () => {
    const s = makeScene();
    s.load();
    const shown = s.scene.applyPresentation(SPEC)!;
    s.forget();
    const windier = {...SPEC, ocean: {...SPEC.ocean, windSpeed: 20}};
    shown.update(windier);
    assert.deepEqual(s.calls.map((c) => c[0]).filter((n) => n !== "setPost"), ["setOcean"]);
    s.forget();
    shown.update({...windier, objects: [{model: "m1.glb", ids: ["o2"], material: 0}]});
    assert.equal(s.named("setPresentationMode").length, 0, "it stays on");
    const materials = s.named("setSegmentMaterial");
    assert.deepEqual(materials.pop(), ["setSegmentMaterial", 2, [0], 0]);
    assert.ok(materials.length > 0 && materials.every((c) => c[3] === -1), "what was painted has its own look first");
    assert.ok(s.given("setSegmentFinish").every(([, v]) => v === -1));
});

test("a load puts the paints on the new instances, and touches none that are gone", () => {
    const s = makeScene();
    s.scene.applyPresentation(SPEC);
    assert.deepEqual(s.given("setSegmentMaterial"), [], "the model is not on screen yet");
    s.load();
    assert.deepEqual(s.given("setSegmentMaterial"), [[1, 0], [2, 0]]);
    s.forget();
    s.load();
    assert.deepEqual(s.given("setSegmentMaterial"), [[3, 0], [4, 0]]);
    // One beside it, which has no paint.
    s.forget();
    s.load("m2", {add: true});
    assert.deepEqual(s.given("setSegmentMaterial").filter(([, v]) => v !== -1), [[3, 0], [4, 0]]);
    assert.ok(s.given("setSegmentMaterial").every(([instance]) => (instance as number) <= 4));
    s.forget();
    s.scene.unloadSource("m1.glb");
    assert.deepEqual(s.given("setSegmentMaterial"), []);
    assert.equal(s.named("setPresentationMode").length, 0, "still shown");
});

test("the grid and the edges are left out while it is shown, and the viewer's own look is back after", () => {
    const s = makeScene();
    s.load();
    useAppearanceStore.setState({toneMapping: "neutral", exposure: 1.5, environment: true});
    const post = s.last("setPost");
    const edges = s.last("setEdgeMinFace");
    const grid = () => (s.scene as unknown as {gridHandles: number[]}).gridHandles.length;
    const lines = grid();
    assert.ok(lines > 0);

    const shown = s.scene.applyPresentation(SPEC)!;
    assert.ok(s.scene.presenting);
    assert.equal(grid(), 0);
    assert.equal(s.last("setEdgeMinFace"), EDGE_HIDDEN_FACE_PX);
    assert.equal(s.last("setPost").toneMapping, "aces");
    assert.equal(s.last("setEnvironment").enabled, false, "the sea's own sky");
    // The background the user picks meanwhile does not replace the sky; it is there afterwards.
    s.forget();
    useAppearanceStore.setState({background: "#ffffff"});
    assert.equal(s.named("setBackground").length, 0);

    shown.remove();
    shown.remove();
    assert.ok(!s.scene.presenting);
    assert.deepEqual(s.named("setPresentationMode"), [["setPresentationMode", false]]);
    assert.equal(grid(), lines);
    assert.equal(s.last("setEdgeMinFace"), edges);
    assert.deepEqual(s.last("setPost"), post);
    assert.equal(s.last("setEnvironment").enabled, true);
    assert.deepEqual(s.named("setBackground"), [["setBackground", 1, 1, 1]]);
    assert.ok(s.given("setSegmentMaterial").every(([, v]) => v === -1));
});

test("an environment nobody switched on is never set: the sea lights the model with its own sky", () => {
    const s = makeScene();
    s.load();
    s.scene.applyPresentation(SPEC)!.remove();
    assert.equal(s.named("setEnvironment").length, 0);
});

test("the loop draws on while there is a sea, and only then", () => {
    const s = makeScene();
    s.load();
    const shown = s.scene.applyPresentation(SPEC)!;
    s.forget();
    assert.ok(runFrame());
    assert.equal(s.named("setTime").length, 1);
    shown.update({appearance: {}});
    s.forget();
    runFrame();
    assert.equal(s.named("setTime").length, 0);
});

test("models float together or apart, also after a load, and stand still again without the sea", () => {
    const s = makeScene();
    s.load("hull");
    s.load("deck", {add: true});
    s.forget();
    const floating = [{model: "hull.glb"}, {model: "deck.glb", body: 7}];
    const shown = s.scene.applyPresentation({ocean: {}, floating})!;
    assert.deepEqual(s.paints("setInstanceFloating"), [[1, 1], [2, 1], [3, 3], [4, 3]], "three bodies at most");
    s.forget();
    shown.update({ocean: {windSpeed: 9}, floating: [{model: "hull.glb"}]});
    assert.deepEqual(s.paints("setInstanceFloating"), [[3, 0], [4, 0]], "only what differs");
    s.forget();
    s.load("hull");
    assert.deepEqual(s.paints("setInstanceFloating"), [[5, 1], [6, 1]]);
    s.forget();
    shown.update({floating});
    assert.deepEqual(s.paints("setInstanceFloating"), [[5, 0], [6, 0]]);
});

test("the clock held for a film: told at once, no frames in between, and running on from there", () => {
    const s = makeScene();
    s.load();
    const shown = s.scene.applyPresentation(SPEC)!;
    s.forget();
    shown.holdTime(500);
    assert.deepEqual(s.named("setTime"), [["setTime", 500]]);
    assert.equal(shown.time(), 500);
    runFrame();
    s.forget();
    runFrame();
    assert.deepEqual(s.named("setTime"), [], "nothing moves");
    shown.holdTime(null);
    assert.ok(shown.time() >= 500 && shown.time() < 510);
    assert.ok(runFrame());
});

test("one is shown at a time: the one applied last, and the one before it no longer changes anything", () => {
    const s = makeScene();
    const first = s.scene.applyPresentation(SPEC)!;
    s.scene.applyPresentation({appearance: {}});
    s.forget();
    first.update(SPEC);
    first.remove();
    assert.deepEqual(s.calls, []);
    assert.ok(s.scene.presenting);
});
