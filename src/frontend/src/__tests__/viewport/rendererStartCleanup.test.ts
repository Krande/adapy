// A renderer that fails to start must not leave its GPU device alive or its canvas in the page:
// switching the viewer backend back and forth kept piling both up.
import {test} from "node:test";
import assert from "node:assert/strict";

import {startOnCanvas, startRenderer} from "@/viewport/adacpp/rendererModule";

function fakeDevice() {
    return {destroyed: 0, lost: new Promise<never>(() => {}), destroy() { this.destroyed++; }};
}

function fakeGpu(device: ReturnType<typeof fakeDevice>) {
    const adapter = {
        limits: {maxStorageBufferBindingSize: 1 << 30, maxBufferSize: 1 << 30},
        requestDevice: async () => device,
    };
    return {requestAdapter: async () => adapter, getPreferredCanvasFormat: () => "bgra8unorm"};
}

function withGpu<T>(gpu: object, run: () => Promise<T>): Promise<T> {
    const nav = globalThis.navigator as unknown as Record<string, unknown>;
    const had = Object.getOwnPropertyDescriptor(nav, "gpu");
    Object.defineProperty(nav, "gpu", {value: gpu, configurable: true});
    return run().finally(() => {
        if (had) Object.defineProperty(nav, "gpu", had);
        else delete nav.gpu;
    });
}

test("a module that fails to load destroys the device it was given", async () => {
    const device = fakeDevice();
    await withGpu(fakeGpu(device), () =>
        assert.rejects(startRenderer("t", async () => { throw new Error("no wasm"); }), /no wasm/),
    );
    assert.equal(device.destroyed, 1);
});

function fakeContainer() {
    const children: object[] = [];
    const container = {
        firstChild: null as object | null,
        insertBefore(node: object) { children.unshift(node); container.firstChild = children[0]; },
    };
    const canvas = {
        remove() {
            const i = children.indexOf(canvas);
            if (i >= 0) children.splice(i, 1);
            container.firstChild = children[0] ?? null;
        },
    };
    return {container, canvas, children};
}

test("a renderer that throws takes its canvas and the device with it", () => {
    const device = fakeDevice();
    const {container, canvas, children} = fakeContainer();
    assert.throws(
        () => startOnCanvas(container as never, canvas as never, device as never, () => { throw new Error("too old"); }),
        /too old/,
    );
    assert.deepEqual(children, []);
    assert.equal(device.destroyed, 1);
});

test("a renderer that starts keeps its canvas first and the device alive", () => {
    const device = fakeDevice();
    const {container, canvas, children} = fakeContainer();
    const overlay = {};
    children.push(overlay);
    assert.equal(startOnCanvas(container as never, canvas as never, device as never, () => 7), 7);
    assert.deepEqual(children, [canvas, overlay]);
    assert.equal(device.destroyed, 0);
});
