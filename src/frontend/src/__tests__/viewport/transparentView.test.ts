// Topology Output's Transparent view on the three.js-free viewport (`ViewportApi.setTransparentView`):
// the SAME ghost-instance mechanism `objectFade.test.ts` pins for `setObjectFade`, but its own
// state slot, its own ghost, and -- the point of this file -- a WHITE tint instead of the fixed
// fade grey, so a translucent object's own colour (segment colour 0, left untouched) is what the
// ghost actually draws.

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
globals.requestAnimationFrame = () => 1;
globals.cancelAnimationFrame = () => {};

const {useViewerHistoryStore} = await import("@/state/viewerHistoryStore");
const {InstanceFlag, SegmentFlag} = await import("@/viewport/adacpp/types");
const {setActiveViewport} = await import("@/viewport/api/viewportApi");
const {NativeScene} = await import("@/viewport/native/nativeScene");
const {createNativeViewportApi} = await import("@/viewport/native/nativeViewportApi");
const {FADE_COLOR} = await import("@/viewport/api/objectFade");
const {hexLinear} = await import("@/state/appearanceStore");
const FADE_RGB = hexLinear(FADE_COLOR);
type ViewportApi = import("@/viewport/api/viewportApi").ViewportApi;
type Scene = import("@/viewport/native/nativeScene").NativeScene;

const OUTLINE = 1000;
const GHOSTS = 5000;

/** Same stand-in renderer `objectFade.test.ts` uses, extended to also capture the (r, g, b) tint
 *  `setInstance` was given -- `setObjectFade`'s own test has no need to (it is always the fixed
 *  fade grey), but distinguishing white (Transparent view) from that grey is the whole point here. */
function fakeRenderer(count: number) {
    const heap = new ArrayBuffer(1 << 20);
    const module = {_malloc: () => 1024, _free: () => {}, HEAPU8: new Uint8Array(heap), HEAPU32: new Uint32Array(heap), HEAPF32: new Float32Array(heap)};
    const states = new Map<number, Uint32Array>();
    const made = new Map<number, {geometry: number; opacity?: number; flags?: number; rgb?: [number, number, number]}>();
    let instances = 0, extra = 0;
    const own = {
        loadGlb: () => {
            const instance = ++instances;
            const ids = Array.from({length: count}, (_, i) => `o${i}`);
            const objects = Int32Array.from(ids, (_, i) => i + 1);
            return {
                bounds: [0, 0, 0, count, 1, 1],
                extras: "",
                nodeObjects: false,
                geometries: [
                    {geometry: instance, instance, segmentObjects: objects},
                    {geometry: OUTLINE + instance, instance: OUTLINE + instance, featureEdges: true, segmentObjects: objects},
                ],
                objects: {
                    count: count + 1,
                    ids: ["root", ...ids],
                    names: ["root", ...ids],
                    parents: Int32Array.from([-1, ...ids.map(() => 0)]),
                    bounds: new Float32Array((count + 1) * 6).map((_, i) => (i % 6 < 3 ? 0 : 1)),
                    triangles: new Uint32Array(count + 1),
                    segmentOffsets: Uint32Array.from([0, 0, ...ids.map((_, i) => i + 1)]),
                    segments: Uint32Array.from(ids.flatMap((_, i) => [instance, i])),
                },
            };
        },
        setSegmentStates: (instance: number, p: number, n: number) => void states.set(instance, module.HEAPU32.slice(p >> 2, (p >> 2) + n * 2)),
        addInstance: (geometry: number) => {
            const id = GHOSTS + ++extra;
            made.set(id, {geometry});
            return id;
        },
        setInstance: (instance: number, _m: number, r: number, g: number, b: number, a: number, flags: number) => {
            const m = made.get(instance);
            if (m) Object.assign(m, {opacity: a, flags, rgb: [r, g, b]});
        },
        removeInstance: (instance: number) => {
            made.delete(instance);
            states.delete(instance);
        },
        clear: () => {
            states.clear();
            made.clear();
        },
        cameraUpdate: () => false,
        cameraPose: () => ({eye: [-5, 5, 5], target: [0, 0, 0], up: [0, 0, 1], fov: 60, orthographic: false, orthoHeight: 0, azimuth: 0, elevation: 0, roll: 0, distance: 1}),
    };
    const renderer = new Proxy(own, {get: (target, name) => (target as Record<string | symbol, unknown>)[name] ?? (() => undefined)});
    return {module, renderer, states, made};
}

function makeScene(count = 4) {
    const fake = fakeRenderer(count);
    const input = {addEventListener: () => {}, removeEventListener: () => {}, setPointerCapture: () => {}};
    const container = {clientWidth: 800, clientHeight: 600};
    const canvas = {width: 0, height: 0, remove: () => {}, getBoundingClientRect: () => ({left: 0, top: 0, width: 800, height: 600})};
    const device = {lost: new Promise(() => {}), destroy: () => {}};
    const Scene = NativeScene as unknown as new (...args: unknown[]) => Scene;
    const scene = new Scene(container, input, canvas, fake.module, fake.renderer, device);
    scene.load(new Uint8Array(4), "m1", {sourceName: "one.glb"});
    return {scene, fake};
}

let h: ReturnType<typeof makeScene>;
let api: ViewportApi;
let withdraw: () => void = () => {};
const hist = () => useViewerHistoryStore.getState();

beforeEach(() => {
    withdraw();
    h = makeScene();
    api = createNativeViewportApi(h.scene);
    withdraw = setActiveViewport(api);
    hist().reset();
});

function picture(instance: number): string {
    h.scene.flushStates();
    const states = h.fake.states.get(instance);
    if (!states) return "";
    const out: string[] = [];
    for (let i = 0; i * 2 < states.length; i++) out.push(states[i * 2 + 1] & SegmentFlag.Hidden ? "hidden" : "own");
    return out.join(" ");
}

const ghosts = () => (h.scene.flushStates(), [...h.fake.made].filter(([, m]) => m.geometry !== undefined).map(([id, m]) => ({id, ...m})));
const view = (keep: Record<string, string[]>, opacity: number) => ({keep: new Map(Object.entries(keep).map(([k, v]) => [k, new Set(v)])), opacity});

test("both native and three.js viewports implement setTransparentView", async () => {
    assert.equal(typeof api.setTransparentView, "function", "native implements it");
    const {readFileSync} = await import("node:fs");
    const threeViewport = readFileSync(new URL("../../viewport/api/threeViewport.ts", import.meta.url), "utf8");
    assert.match(threeViewport, /setTransparentView/, "three.js ViewportApi implements setTransparentView");
});

test("the rest of a model goes translucent: a WHITE-tinted ghost (not the fade grey), never picked", () => {
    api.setTransparentView!(view({"one.glb": ["o1"]}, 0.3));
    assert.equal(picture(1), "hidden own hidden hidden", "the instance draws only the kept (beam) object");
    assert.equal(picture(OUTLINE + 1), "hidden own hidden hidden", "the translucent objects' edges go with them");
    const [ghost, ...more] = ghosts();
    assert.equal(more.length, 0, "one ghost, for the faces; edges get none");
    assert.equal(ghost.geometry, 1, "the model's own geometry: nothing is copied");
    assert.ok(Math.abs(ghost.opacity! - 0.3) < 1e-6);
    assert.deepEqual(ghost.rgb, [1, 1, 1], "white -- segment colour 0 then draws the object's own colour, not a fixed grey");
    for (const flag of [InstanceFlag.Transparent, InstanceFlag.NoPick, InstanceFlag.DoubleSided]) assert.ok(ghost.flags! & flag);
    assert.equal(picture(ghost.id), "own hidden own own", "the ghost draws only the translucent objects");

    // Not the user's hiding: nothing reads hidden, and no undo step was made.
    const shown = api.objectVisibility();
    assert.deepEqual(["o0", "o1", "o2"].map((id) => shown("m1", id)), ["shown", "shown", "shown"]);
    assert.equal(hist().past.length, 0);

    // Taken away: every object as it was, the ghost gone.
    api.setTransparentView!(null);
    assert.equal(picture(1), "own own own own");
    assert.equal(picture(OUTLINE + 1), "own own own own");
    assert.deepEqual(ghosts(), []);
});

test("a joint-focus fade wins outright over Transparent view when both are on at once (rare; documented priority)", () => {
    // Fade keeps o0 only; Transparent view's own keep is {o1}. Fade's rule applies first and is
    // absolute: every object NOT in ITS keep is fade-hidden (drawn by fade's own grey ghost
    // instead), whether or not Transparent view would otherwise have kept it opaque -- so o1
    // ends up fade-hidden too, never reaching Transparent view's own branch at all, and no
    // Transparent-view ghost is created (there is nothing left for it to draw).
    api.setObjectFade!({keep: new Map([["one.glb", new Set(["o0"])]]), opacity: 0.15});
    api.setTransparentView!(view({"one.glb": ["o1"]}, 0.3));
    assert.equal(picture(1), "own hidden hidden hidden", "o0: fade's own keep, shown normally; o1, o2, o3: fade-hidden");
    const all = ghosts();
    assert.equal(all.length, 1, "one ghost: the fade's");
    assert.deepEqual(all[0].rgb, [FADE_RGB[0], FADE_RGB[1], FADE_RGB[2]], "the fade's own grey, not Transparent view's white");
    assert.equal(picture(all[0].id), "hidden own own own", "the fade's ghost draws o1, o2 and o3");

    api.setObjectFade!(null);
    api.setTransparentView!(null);
    assert.deepEqual(ghosts(), []);
});

test("an empty keep set makes the whole model translucent; a model not named is left alone", () => {
    h.scene.load(new Uint8Array(4), "m2", {add: true, sourceName: "two.glb"});
    api.setTransparentView!(view({"one.glb": [], "two.glb": ["o0"]}, 0.3));
    assert.equal(picture(1), "hidden hidden hidden hidden");
    assert.equal(picture(2), "own hidden hidden hidden");
    assert.deepEqual(ghosts().map((g) => g.geometry).sort(), [1, 2]);
});

test("a load that replaces the scene forgets Transparent view: the renderer dropped its ghost", () => {
    api.setTransparentView!(view({"one.glb": ["o0"]}, 0.3));
    assert.equal(ghosts().length, 1);
    h.scene.load(new Uint8Array(4), "m1", {sourceName: "one.glb"});
    api.setSelection([{model: "m1", id: "o3"}]);
    assert.equal(picture(2), "own own own own");
    assert.deepEqual(ghosts(), []);
});

test("translucent objects keep per-object colours and custom opacity levels", () => {
    api.setObjectColors!([{model: "m1", id: "o0"}], "#22aa66");
    api.setTransparentView!(view({"one.glb": []}, 0.45));
    const [ghost] = ghosts();
    assert.ok(ghost, "ghost created");
    assert.ok(Math.abs(ghost.opacity! - 0.45) < 1e-6, "custom opacity forwarded");
    const st = h.fake.states.get(ghost.id)!;
    assert.ok(st[0] !== 0, "o0 keeps its per-object colour on the transparent ghost");
    assert.equal(st[2], 0, "o1 has no per-object override colour");
    api.setTransparentView!(view({"one.glb": []}, 0.15));
    const [updated] = ghosts();
    assert.ok(Math.abs(updated.opacity! - 0.15) < 1e-6, "opacity slider updates ghost alpha");
});
