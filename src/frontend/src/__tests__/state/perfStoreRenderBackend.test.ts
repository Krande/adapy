// Two render backends remain: three.js and the adacpp WebGPU viewport. A choice of the removed
// "adacpp-webgpu" backend, stored or in a link, lands on the WebGPU viewport.
import assert from "node:assert/strict";
import {test} from "node:test";

import {deprecatedRendererNotice, migratePerfState, renderBackendFromUrl} from "@/state/perfStore";

const REMOVED = ["adacppLabels", "adacppPointPick", "adacppCapture", "adacppNoWebGL"];

test("a stored adacpp-webgpu choice becomes the WebGPU viewport, and its hand-over switches are dropped", () => {
    const stored = {
        renderBackend: "adacpp-webgpu",
        adacppFrustumCull: false,
        adacppConeCull: true,
        adacppOcclusionCull: true,
        adacppLabels: true,
        adacppPointPick: true,
        adacppCapture: false,
        adacppNoWebGL: true,
        antialias: false,
        pixelRatioCap: 1.5,
    };
    for (const version of [0, 1, 2]) {
        const state = migratePerfState(stored, version);
        assert.equal(state.renderBackend, "adacpp-native", `from version ${version}`);
        for (const key of REMOVED) assert.ok(!(key in state), `${key} is gone`);
        assert.equal(state.adacppFrustumCull, false, "the culling switches stay: the WebGPU viewport reads them");
        assert.equal(state.adacppConeCull, true);
        assert.equal(state.antialias, false, "other settings stay as chosen");
        assert.equal(state.pixelRatioCap, 1.5);
    }
    assert.equal(stored.renderBackend, "adacpp-webgpu", "the stored object itself is not written to");
});

test("the other stored choices stay, with the removed switches dropped all the same", () => {
    for (const backend of ["three", "adacpp-native"]) {
        const state = migratePerfState({renderBackend: backend, adacppLabels: true, adacppFrustumCull: false}, 1);
        assert.equal(state.renderBackend, backend);
        for (const key of REMOVED) assert.ok(!(key in state));
    }
    assert.deepEqual(migratePerfState(undefined, 1), {}, "nothing stored: the defaults apply");
    assert.deepEqual(migratePerfState({renderBackend: "adacpp-native"}, 3), {renderBackend: "adacpp-native"}, "a current state is left alone");
});

test("the earlier migration step still runs on the way to the current version", () => {
    const state = migratePerfState({edgeFadeFullPx: 8, renderBackend: "adacpp-webgpu"}, 0);
    assert.equal(state.edgeFadeFullPx, 5);
    assert.equal(state.renderBackend, "adacpp-native");
    assert.equal(migratePerfState({edgeFadeFullPx: 8}, 1).edgeFadeFullPx, 8, "and only from before it");
});

test("?renderer= names: three, and webgpu / native / adacpp-native for the WebGPU viewport", () => {
    assert.deepEqual(renderBackendFromUrl("three"), {backend: "three", deprecated: false});
    for (const name of ["webgpu", "native", "adacpp-native"]) {
        assert.deepEqual(renderBackendFromUrl(name), {backend: "adacpp-native", deprecated: false}, name);
    }
});

test("?renderer=adacpp and ?renderer=adacpp-webgpu open the WebGPU viewport, as deprecated names", () => {
    for (const name of ["adacpp", "adacpp-webgpu"]) {
        assert.deepEqual(renderBackendFromUrl(name), {backend: "adacpp-native", deprecated: true}, name);
        assert.match(deprecatedRendererNotice(name), new RegExp(`renderer=${name} is deprecated.*renderer=webgpu`));
    }
});

test("no ?renderer=, or a value that names no backend, leaves the stored choice", () => {
    for (const value of [null, undefined, "", "webgl", "WEBGPU", "adacpp-only"]) assert.equal(renderBackendFromUrl(value), null, String(value));
});
