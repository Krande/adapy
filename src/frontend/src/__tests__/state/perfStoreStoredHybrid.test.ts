// A stored choice of the removed "adacpp-webgpu" backend, read at start-up: the page opens on the
// WebGPU viewport. (The store reads storage and the URL when its module loads, so each start-up
// case has a test file, and a process, of its own.)
import assert from "node:assert/strict";
import {test} from "node:test";

const memory = new Map<string, string>();
memory.set("ada-perf", JSON.stringify({version: 1, state: {renderBackend: "adacpp-webgpu", adacppNoWebGL: true, adacppLabels: true, antialias: false}}));
const globals = globalThis as unknown as Record<string, unknown>;
globals.localStorage = {
    getItem: (k: string) => memory.get(k) ?? null,
    setItem: (k: string, v: string) => void memory.set(k, String(v)),
    removeItem: (k: string) => void memory.delete(k),
};
globals.location = {search: ""};
const warnings: string[] = [];
const warn = console.warn;
console.warn = (...args: unknown[]) => void warnings.push(args.map(String).join(" "));
const {usePerfStore, perfOptionsSnapshot} = await import("@/state/perfStore");
console.warn = warn;

test("a stored adacpp-webgpu choice opens the WebGPU viewport, with nothing left of the old switches", () => {
    const state = usePerfStore.getState();
    assert.equal(state.renderBackend, "adacpp-native");
    assert.equal(state.antialias, false, "the other stored settings are kept");
    const snapshot = perfOptionsSnapshot();
    for (const key of ["adacppNoWebGL", "adacppLabels"]) assert.ok(!(key in snapshot), `${key} is gone`);
    assert.deepEqual(warnings, [], "a stored choice moves without a notice");
});

test("and the next change is stored in the current shape", () => {
    usePerfStore.getState().setAntialias(true);
    const saved = JSON.parse(memory.get("ada-perf")!);
    assert.equal(saved.version, 2);
    assert.equal(saved.state.renderBackend, "adacpp-native");
    assert.ok(!("adacppNoWebGL" in saved.state));
});
