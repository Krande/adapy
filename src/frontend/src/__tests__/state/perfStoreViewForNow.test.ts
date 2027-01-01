// A viewport shown for a while in place of the chosen one: everything that asks which view draws
// follows it, and the stored choice is not touched.
import assert from "node:assert/strict";
import {test} from "node:test";

await import("../fixtures/panelRealm");

const memory = new Map<string, string>();
const STORED = JSON.stringify({version: 4, state: {renderBackend: "three", antialias: false}});
memory.set("ada-perf", STORED);
let writes = 0;
const globals = globalThis as unknown as Record<string, unknown>;
globals.localStorage = {
    getItem: (k: string) => memory.get(k) ?? null,
    setItem: (k: string, v: string) => {
        writes++;
        memory.set(k, String(v));
    },
    removeItem: (k: string) => void memory.delete(k),
};
globals.location = {search: ""};
const {drawForNow, perfOptionsSnapshot, usePerfStore, useViewForNow, viewBackend} = await import("@/state/perfStore");
const {activeRenderBackend} = await import("@/utils/scene/fea/playbackFrames");
const {optionDescriptors} = await import("@/layout/optionCommands");

test("the view shown for a while is the one that draws, and nothing is stored", () => {
    writes = 0;
    drawForNow("adacpp-native");
    assert.equal(viewBackend(), "adacpp-native");
    assert.equal(activeRenderBackend(), "adacpp-native");
    const renderer = optionDescriptors().find((o) => o.id === "renderer");
    assert.equal(renderer?.kind === "choice" && renderer.get(), "adacpp-native", "the Renderer command shows it");
    assert.equal(perfOptionsSnapshot().renderBackend, "adacpp-native", "metrics name the view that drew");
    assert.equal(usePerfStore.getState().renderBackend, "three", "the choice stays");
    drawForNow(null);
    assert.equal(viewBackend(), "three");
    assert.equal(writes, 0);
    assert.equal(memory.get("ada-perf"), STORED);
});

test("a choice made meanwhile holds, and the view changes once", () => {
    drawForNow("adacpp-native");
    const drawn: string[] = [];
    const note = () => {
        if (drawn.at(-1) !== viewBackend()) drawn.push(viewBackend());
    };
    const offs = [usePerfStore.subscribe(note), useViewForNow.subscribe(note)];
    usePerfStore.getState().setRenderBackend("adacpp-native");
    assert.equal(useViewForNow.getState().backend, null);
    assert.deepEqual(drawn, ["adacpp-native"], "never the old choice in between");
    drawForNow("adacpp-native");
    usePerfStore.getState().setRenderBackend("three");
    assert.deepEqual(drawn, ["adacpp-native", "three"]);
    offs.forEach((off) => off());
});
