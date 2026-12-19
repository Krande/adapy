// A link with the removed backend's name, ?renderer=adacpp: the page opens on the WebGPU viewport
// and says once that the name is deprecated. (The store reads storage and the URL when its module
// loads, so each start-up case has a test file, and a process, of its own.)
import assert from "node:assert/strict";
import {test} from "node:test";

const memory = new Map<string, string>();
memory.set("ada-perf", JSON.stringify({version: 2, state: {renderBackend: "three"}}));
const globals = globalThis as unknown as Record<string, unknown>;
globals.localStorage = {
    getItem: (k: string) => memory.get(k) ?? null,
    setItem: (k: string, v: string) => void memory.set(k, String(v)),
    removeItem: (k: string) => void memory.delete(k),
};
globals.location = {search: "?renderer=adacpp"};
const warnings: string[] = [];
const warn = console.warn;
console.warn = (...args: unknown[]) => void warnings.push(args.map(String).join(" "));
const {usePerfStore} = await import("@/state/perfStore");
console.warn = warn;

test("?renderer=adacpp opens the WebGPU viewport over the stored choice, with one deprecation notice", () => {
    assert.equal(usePerfStore.getState().renderBackend, "adacpp-native");
    assert.equal(warnings.length, 1);
    assert.match(warnings[0], /renderer=adacpp is deprecated/);
    assert.equal(JSON.parse(memory.get("ada-perf")!).state.renderBackend, "adacpp-native", "remembered, like a toggle");
});
