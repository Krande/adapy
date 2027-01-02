// What the graphics card reports while the WebGPU view draws: a faulty frame repeats it with every redraw,
// and the user is told once.
import assert from "node:assert/strict";
import {beforeEach, test} from "node:test";

await import("../fixtures/panelRealm");
const {useNoticeToastStore} = await import("@/state/noticeToast");
const {acquireSharedRenderer, resetSharedRenderer} = await import("@/viewport/adacpp/rendererModule");

class OutOfMemory extends Error {}
(globalThis as Record<string, unknown>).GPUOutOfMemoryError = OutOfMemory;

type Device = {onuncapturederror: ((ev: {error: Error}) => void) | null};

/** The device of a shared renderer just started. */
async function startedDevice(): Promise<Device> {
    resetSharedRenderer();
    const device = {lost: new Promise<never>(() => {}), destroy() {}, onuncapturederror: null};
    const adapter = {limits: {maxStorageBufferBindingSize: 1, maxBufferSize: 1}, requestDevice: async () => device};
    Object.defineProperty(globalThis.navigator, "gpu", {value: {requestAdapter: async () => adapter}, configurable: true});
    await acquireSharedRenderer("t", async () => ({factory: async () => ({}) as never, opts: {}, instantiationFailed: null}));
    return device;
}

const shown: string[] = [];
useNoticeToastStore.subscribe((s, p) => void (s.message && s.seq !== p.seq && shown.push(s.message)));
beforeEach(() => void (shown.length = 0));

test("a hundred errors are one message, also once that is closed; each is in the console", async (t) => {
    const log = t.mock.method(console, "error", () => {});
    const device = await startedDevice();
    for (let i = 0; i < 100; i++) {
        device.onuncapturederror!({error: new Error("invalid buffer")});
        if (i === 50) useNoticeToastStore.getState().dismiss();
    }
    assert.equal(shown.length, 1);
    assert.match(shown[0], /^The graphics card reported an error/);
    assert.equal(log.mock.callCount(), 100);
});

test("memory running out is said, also after another error, and nothing takes its place", async (t) => {
    t.mock.method(console, "error", () => {});
    const device = await startedDevice();
    for (const error of [new Error("invalid"), new OutOfMemory("no memory"), new Error("invalid"), new OutOfMemory("no memory")])
        device.onuncapturederror!({error});
    assert.equal(shown.length, 2);
    assert.match(shown[1], /^The graphics card is out of memory/);
});

test("a renderer started anew tells of its own errors", async (t) => {
    t.mock.method(console, "error", () => {});
    for (let i = 0; i < 2; i++) (await startedDevice()).onuncapturederror!({error: new Error("invalid")});
    assert.equal(shown.length, 2);
});
