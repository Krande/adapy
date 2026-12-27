/// <reference path="../../../embed-webgpu/virtual.d.ts" />
// A WebGPU figure that stops working after it was shown -- its device is lost, or a frame fails --
// shows its poster with the reason and tells its host once, as one that never started does.
import assert from "node:assert/strict";
import {register} from "node:module";
import {beforeEach, test} from "node:test";

// The renderer's two files are inlined by the embed's own build: here, an empty wasm module and a
// factory that answers with the test's stand-in.
const b64 = (bytes: string | Uint8Array) => Buffer.from(bytes as Uint8Array).toString("base64");
const FACTORY = "export default async () => globalThis.__rendererModule";
const INLINE = `export default {js: "${b64(FACTORY)}", wasm: "${b64(Uint8Array.of(0, 0x61, 0x73, 0x6d, 1, 0, 0, 0))}"}`;
register(
    "data:text/javascript," +
        encodeURIComponent(`export async function resolve(name, context, next) {
            if (name === "virtual:adacpp-render-inline") return {url: "data:text/javascript," + ${JSON.stringify(encodeURIComponent(INLINE))}, shortCircuit: true};
            return next(name, context);
        }`),
);
URL.createObjectURL = () => `data:text/javascript,${encodeURIComponent(FACTORY)}`; // Node imports no blob: URL
URL.revokeObjectURL = () => {};

/** Enough of an element for the figure, its toolbar and its poster. */
class El {
    children: El[] = [];
    parent: El | null = null;
    style: Record<string, unknown> = {setProperty() {}};
    dataset: Record<string, string> = {};
    className = "";
    id = "";
    textContent = "";
    src = "";
    clientWidth = 400;
    clientHeight = 300;
    classList = {add() {}, remove() {}, toggle() {}};
    set innerHTML(_: string) {
        this.children = [];
    }
    append(...els: El[]) {
        for (const el of els) this.appendChild(el);
    }
    appendChild(el: El) {
        el.parent = this;
        this.children.push(el);
        return el;
    }
    remove() {
        if (this.parent) this.parent.children = this.parent.children.filter((c) => c !== this);
    }
    addEventListener() {}
    removeEventListener() {}
    setAttribute() {}
}
let frames: ((t: number) => void)[] = [];
const g = globalThis as Record<string, unknown>;
g.document = {createElement: () => new El()};
let resized: () => void = () => {};
g.ResizeObserver = class {
    constructor(callback: () => void) {
        resized = callback;
    }
    observe() {}
    disconnect() {}
};
g.requestAnimationFrame = (fn: (t: number) => void) => frames.push(fn);
g.cancelAnimationFrame = () => void (frames = []);

const {FALLBACK_CLASS, mountViewer} = await import("../../../embed-webgpu/index");

let lose: (info: {message: string}) => void;
let destroyed = 0;
let render: () => void;
beforeEach(() => {
    frames = [];
    destroyed = 0;
    render = () => {};
    const device = {
        lost: new Promise<{message: string}>((resolve) => (lose = resolve)),
        destroy: () => {
            destroyed++;
            lose({message: "destroyed"}); // as a browser does
        },
    };
    const adapter = {limits: {}, requestDevice: async () => device};
    Object.defineProperty(globalThis, "navigator", {configurable: true, value: {gpu: {requestAdapter: async () => adapter, getPreferredCanvasFormat: () => "rgba8unorm"}}});
    const heap = new ArrayBuffer(4096);
    const loaded = {bounds: [0, 0, 0, 1, 1, 1], geometries: [{geometry: 1, instance: 1}], featureEdges: 0};
    g.__rendererModule = {
        _malloc: () => 1024,
        _free: () => {},
        HEAPU8: new Uint8Array(heap),
        HEAPF32: new Float32Array(heap),
        WebRenderer: class {
            loadGlb = () => loaded;
            segmentCount = () => 0;
            setBackground() {}
            resize() {}
            setCamera() {}
            render() {
                render();
            }
            delete() {
                throw new Error("a failed renderer cannot be deleted");
            }
        },
    };
});

const settle = () => new Promise((resolve) => setTimeout(resolve, 10));
const nextFrame = () => frames.splice(0).forEach((fn) => fn(0));

async function mounted() {
    const element = new El();
    const errors: string[] = [];
    let ready!: () => void;
    const shown = new Promise<void>((resolve) => (ready = resolve));
    const viewer = mountViewer(element as unknown as HTMLElement, {
        modelBytes: new Uint8Array(4),
        camera: {} as never,
        posterUrl: "poster.png",
        onReady: ready,
        onError: (err) => errors.push(err.message),
    });
    await shown;
    nextFrame();
    assert.deepEqual(errors, []);
    return {element, errors, viewer};
}

/** The poster is what `element` shows, with `reason` on it. */
function assertPoster(element: El, reason: string): void {
    assert.equal(element.children.length, 1);
    const [poster] = element.children;
    assert.equal(poster.className, FALLBACK_CLASS);
    assert.equal(poster.dataset.reason, reason);
    assert.equal(poster.children[0].src, "poster.png");
    assert.match(poster.children[1].textContent, /3D view unavailable/);
}

test("a lost device: the poster with the reason, and the host told once", async () => {
    const {element, errors} = await mounted();
    lose({message: "GPU reset"});
    await settle();
    assert.deepEqual(errors, ["the GPU device was lost (GPU reset)"]);
    assertPoster(element, errors[0]);
});

test("a failed frame: the same, and no error leaves the frame callback or follows it", async () => {
    const {element, errors} = await mounted();
    render = () => {
        throw new Error("out of memory");
    };
    resized(); // asks for a frame
    nextFrame();
    await settle();
    assert.deepEqual(errors, ["drawing failed (out of memory)"]);
    assertPoster(element, errors[0]);
    assert.equal(destroyed, 1, "the device goes even when the failed renderer cannot be deleted");
    assert.equal(frames.length, 0, "and no further frame is asked for");
});

test("a figure its host disposes of reports nothing", async () => {
    const {element, errors, viewer} = await mounted();
    viewer.dispose();
    await settle();
    assert.deepEqual(errors, []);
    assert.equal(element.children.length, 0);
});
