// Settings > Appearance: every setting that changes the picture is there, those the current renderer doesn't
// draw say so, and what was chosen is still there after a reload.
import assert from "node:assert/strict";
import {afterEach, test} from "node:test";
import React from "react";
import {renderToStaticMarkup} from "react-dom/server";

await import("../fixtures/panelRealm");

const {default: AppearanceOptions} = await import("@/components/options/AppearanceOptions");
const {default: PerformanceOptions} = await import("@/components/options/PerformanceOptions");
const {default: DisplayOptions} = await import("@/components/options/DisplayOptions");
const A = await import("@/state/appearanceStore");
const {usePerfStore} = await import("@/state/perfStore");
const {KEPT_OPTIONS, keptOptions, useOptionsStore} = await import("@/state/optionsStore");
const {useNativeViewport} = await import("@/viewport/native/nativeModel");

// Server rendering reads a store's initial state: it is given the current one.
const STORES = [usePerfStore, useNativeViewport, A.useAppearanceStore, useOptionsStore] as unknown as {getInitialState: () => object; getState: () => object}[];
const page = (body: React.FC) => {
    const pristine = STORES.map((store) => ({...store.getInitialState()}));
    STORES.forEach((store) => Object.assign(store.getInitialState(), store.getState()));
    try {
        return renderToStaticMarkup(React.createElement(body));
    } finally {
        STORES.forEach((store, i) => Object.assign(store.getInitialState(), pristine[i]));
    }
};
const control = (html: string, id: string) => html.match(new RegExp(`<(?:input|select|button)[^>]*data-option="${id}"[^>]*>`))?.[0] ?? "";

afterEach(() => {
    A.useAppearanceStore.getState().reset();
    usePerfStore.setState({renderBackend: "three"});
    useNativeViewport.setState({state: "off", error: null});
});

const EFFECTS = ["look-realistic", "environment", "bloom", "tone-mapping"];

test("three.js: the effects are there, disabled, and the page says which renderer draws them", () => {
    const html = page(AppearanceOptions);
    for (const id of EFFECTS) assert.match(control(html, id), / disabled=""/, id);
    assert.match(html, /need the WebGPU renderer/);
    assert.ok(control(html, "use-webgpu"), "a button to change to it");
    assert.ok(control(html, "geometry-edges") && control(html, "antialias"));
    assert.equal(control(html, "native-edges"), "");
});

test("WebGPU: the effects can be used, and its own edge and sharpness settings are shown", () => {
    usePerfStore.setState({renderBackend: "adacpp-native"});
    const html = page(AppearanceOptions);
    for (const id of EFFECTS) assert.doesNotMatch(control(html, id), / disabled=""/, id);
    assert.doesNotMatch(html, /appearance-renderer-note/);
    assert.ok(control(html, "native-edges") && control(html, "native-edges-load") && control(html, "edge-smoothing"));
    assert.equal(control(html, "geometry-edges"), "", "it has no effect there");
    // The strengths wait for what they belong to.
    assert.match(control(html, "bloom-strength"), / disabled=""/);
    A.useAppearanceStore.getState().setBloom(true);
    assert.doesNotMatch(control(page(AppearanceOptions), "bloom-strength"), / disabled=""/);
});

test("edge smoothing reads the same in Options and in the stats panel's knobs, with the hint of what is chosen", async () => {
    usePerfStore.setState({renderBackend: "adacpp-native"});
    const {Knobs} = await import("@/viewport/native/NativeStatsKnobs");
    const {samplesText, statsText} = await import("@/viewport/native/statsText");
    const {NATIVE_MSAA_CHOICES} = await import("@/state/perfStore");
    for (const {value, label, hint} of NATIVE_MSAA_CHOICES) {
        usePerfStore.getState().setNativeMsaa(value);
        for (const [html, name] of [[page(AppearanceOptions), "Edge smoothing"], [page(Knobs), "Edge smoothing (MSAA)"]] as const) {
            assert.ok(html.includes(`>${name}<`), name);
            const select = html.slice(html.indexOf('data-option="edge-smoothing"')).split("</select>")[0];
            assert.deepEqual([...select.matchAll(/>([^<>]+)<\/option>/g)].map((m) => m[1]), ["Off", "When still", "Always"]);
            assert.match(select, new RegExp(`selected="">${label}<`));
            assert.ok(html.includes(`>${hint}</span>`), hint);
        }
        const text = statsText({summary: null, rates: null, counters: null, heap: null, samples: 1, environment: {}});
        assert.ok(text.includes(`edge smoothing (MSAA) ${label} · last frame 1 sample\n`), text);
    }
    assert.equal(samplesText(4), "4 samples");
    usePerfStore.getState().setNativeMsaa("still");
});

test("WebGPU chosen but not available: said, without a button that can't help", () => {
    usePerfStore.setState({renderBackend: "adacpp-native"});
    useNativeViewport.setState({state: "failed", error: "no adapter"});
    const html = page(AppearanceOptions);
    assert.match(html, /WebGPU can(?:'|&#x27;)t start here/);
    assert.equal(control(html, "use-webgpu"), "");
    assert.match(control(html, "bloom"), / disabled=""/);
});

test("the realistic look can be left again on three.js", () => {
    A.useAppearanceStore.getState().applyPreset("realistic");
    const html = page(AppearanceOptions);
    assert.match(control(html, "look-realistic"), /aria-pressed="true"/);
    assert.doesNotMatch(control(html, "look-default"), / disabled=""/);
});

test("each look setting is on one page only", () => {
    const other = page(PerformanceOptions) + page(DisplayOptions);
    for (const gone of ["pixel-ratio", "point-size"]) assert.equal(control(other, gone), "", gone);
    assert.doesNotMatch(other, /Geometry Edges|antialias|shadow-sm/i);
    usePerfStore.setState({renderBackend: "adacpp-native"});
    assert.match(page(PerformanceOptions), /three\.js renderer only/);
});

test("glow strength and studio light direction reach the renderer's settings, within their limits", () => {
    const s = A.useAppearanceStore.getState();
    s.setBloom(true);
    s.setEnvironment(true);
    s.setBloomStrength(99);
    s.setEnvironmentRotation(90);
    const look = A.nativeLook();
    assert.equal(look.post.bloomStrength, A.BLOOM_STRENGTH_RANGE.max);
    assert.ok(Math.abs(look.environment.rotation - Math.PI / 2) < 1e-9);
    // Settings stored before the two existed get their defaults, and keep the rest.
    const old = A.sanitizeAppearance({background: "#102030", bloom: true});
    assert.deepEqual([old.background, old.bloom, old.bloomStrength, old.environmentRotation], ["#102030", true, 0.4, 0]);
});

test("a group's Default touches that group alone", () => {
    const s = A.useAppearanceStore.getState();
    s.setBrightness(1.5);
    s.setBackground("#102030");
    s.resetSome(A.LIGHT_SETTINGS);
    assert.equal(A.useAppearanceStore.getState().brightness, A.APPEARANCE_DEFAULTS.brightness);
    assert.equal(A.useAppearanceStore.getState().background, "#102030");
});

test("edges and point size survive a reload; a stored value that isn't valid is the default", () => {
    assert.deepEqual([...KEPT_OPTIONS], ["showEdges", "hideTessellationEdges", "pointSize", "pointSizeAbsolute"]);
    assert.deepEqual(keptOptions({showEdges: false, hideTessellationEdges: false, pointSize: 12, pointSizeAbsolute: false, autoFit: false}),
        {showEdges: false, hideTessellationEdges: false, pointSize: 12, pointSizeAbsolute: false});
    assert.deepEqual(keptOptions({showEdges: "no", pointSize: 12, pointSizeAbsolute: true}), {});
    assert.deepEqual(keptOptions(null), {});
    useOptionsStore.getState().setShowEdges(false);
    const stored = JSON.parse(globalThis.localStorage?.getItem("ada-view-options") ?? "null");
    if (stored) assert.deepEqual(Object.keys(stored.state).sort(), [...KEPT_OPTIONS].sort());
    useOptionsStore.getState().setShowEdges(true);
});
