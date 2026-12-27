// The three.js viewport takes over from a three.js-free one that failed: it loads every model that one
// showed, in the order they were loaded, and nothing that had been unloaded.
import assert from "node:assert/strict";
import {test} from "node:test";
import type * as THREE from "three";

const dom = await import("../fixtures/miniDom");
await import("../fixtures/panelRealm");

const React = (await import("react")).default;
const {act} = await import("react");
const {createRoot} = await import("react-dom/client");
const {AdaViewerProvider, useViewerRefs} = await import("@/state/AdaViewerContext");
const {useModelState} = await import("@/state/modelState");
const {useNativeViewport} = await import("@/viewport/native/nativeModel");
const {clearModelJournal, recordModelLoad} = await import("@/components/viewer/sceneHelpers/loadedModelJournal");
const {useNativeFallbackReload} = await import("@/components/viewer/useNativeFallbackReload");

const url = (name: string) => `http://localhost/${name}`;
const settle = (ms: number) => new Promise((resolve) => setTimeout(resolve, ms));

function load(name: string): void {
    recordModelLoad({sourceName: name, bytes: {from: "url", url: url(name)}, placement: "overlay"});
    useModelState.getState().registerLoadedSourceName(name);
}

test("every model still loaded is loaded again, in its order, once the three.js scene is there", async () => {
    // The three.js loader's own reads: a refused one fails that load, and the next must still be made.
    const read: string[] = [];
    const createObjectURL = URL.createObjectURL;
    URL.createObjectURL = (blob: Blob) => {
        // Not the script of the loader's decoder worker.
        if (blob.type === "model/gltf-binary") read.push(`${blob.size} bytes from memory`);
        return "http://localhost/memory";
    };
    const realFetch = globalThis.fetch;
    globalThis.fetch = (async (request: Request | string) => {
        const name = typeof request === "string" ? request : request.url;
        if (!name.endsWith("/memory")) read.push(name);
        return new Response("no", {status: 404});
    }) as typeof fetch;

    clearModelJournal();
    for (const name of ["a.glb", "gone.glb", "b.glb", "c.glb"]) load(name);
    useModelState.getState().unregisterLoadedSource("gone.glb");
    useNativeViewport.setState({state: "failed", model: {bytes: new Uint8Array(7), sourceName: "c.glb", placement: "overlay", seq: 4}});

    let scene: {current: THREE.Scene | null} | null = null;
    function Host() {
        scene = useViewerRefs().scene as {current: THREE.Scene | null};
        useNativeFallbackReload(true);
        return null;
    }
    const root = createRoot(dom.container() as unknown as Element);
    try {
        await act(async () => root.render(<AdaViewerProvider><Host/></AdaViewerProvider>));
        await settle(50);
        assert.deepEqual(read, [], "nothing before there is a scene");
        const {Scene} = await import("three");
        scene!.current = new Scene();
        for (let i = 0; i < 100 && read.length < 3; i++) await settle(20);
        assert.deepEqual(read, [url("a.glb"), url("b.glb"), "7 bytes from memory"]);
    } finally {
        await act(async () => root.unmount());
        globalThis.fetch = realFetch;
        URL.createObjectURL = createObjectURL;
        clearModelJournal();
        useNativeViewport.setState({state: "off", model: null});
        useModelState.getState().clearLoadedSources();
    }
});
