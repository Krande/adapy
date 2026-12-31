// "Measure both views" in Options > Performance: the button while there is nothing to measure, and the result.
import assert from "node:assert/strict";
import {test} from "node:test";

const {setServerState} = await import("../fixtures/panelRealm");
const React = (await import("react")).default;
const {renderToStaticMarkup} = await import("react-dom/server");
const {default: MeasureResult} = await import("@/components/options/MeasureResult");
const {default: MeasureViews} = await import("@/components/options/MeasureViews");
const {useViewCostStore} = await import("@/state/viewCostStore");
type BothViews = import("@/utils/viewCost/types").BothViews;

const RESULT: BothViews = {
    views: [{
        view: "three", card: {name: null, software: false}, power: null, pixelRatio: 1, window: [360, 740], pixels: [360, 740],
        samples: {moving: 4, resting: 4}, counts: {draws: 2, triangles: 24, culling: "none"}, modelTriangles: 24,
        parts: {"as-is": {median: 5, low: 4, high: 6, processor: 1}}, turning: null, zooming: null,
    }],
    notMeasured: "Only one view.", at: "2026-01-31 14:05", cores: null, platform: null,
};
const show = (result = RESULT) => renderToStaticMarkup(React.createElement(MeasureResult, {result}));

test("Share is offered only where the browser can share; Copy always", () => {
    const own = Object.getOwnPropertyDescriptor(globalThis, "navigator");
    try {
        Object.defineProperty(globalThis, "navigator", {value: {}, configurable: true});
        assert.doesNotMatch(show(), />Share</);
        assert.match(show(), />Copy</);
        Object.defineProperty(globalThis, "navigator", {value: {share: async () => undefined}, configurable: true});
        assert.match(show(), />Share</);
    } finally {
        if (own) Object.defineProperty(globalThis, "navigator", own);
    }
});

test("the result says which view was measured first, whichever it was, and nothing of it with one view", () => {
    const three = RESULT.views[0];
    const native = {...three, view: "native" as const};
    const of = (views: BothViews["views"]) => show({...RESULT, views, notMeasured: null});
    assert.match(of([three, native]), />three\.js \(WebGL\) was measured first, adacpp WebGPU second\.</);
    assert.match(of([native, three]), />adacpp WebGPU was measured first, three\.js \(WebGL\) second\.</);
    assert.doesNotMatch(show(), /measured first/);
});

test("with nothing to measure the button is disabled and says why", () => {
    const html = renderToStaticMarkup(React.createElement(MeasureViews));
    assert.match(html, /<button[^>]* disabled=""[^>]*>Measure both views</);
    assert.match(html, /There is no 3D view to measure\./);
});

test("before it starts it says how long it takes, and when longer", async () => {
    const {useModelState} = await import("@/state/modelState");
    const {setActiveViewport} = await import("@/viewport/api/viewportApi");
    const off = setActiveViewport({kind: "three", measurer: async () => ({})} as never);
    useModelState.getState().registerLoadedSourceName("a.glb");
    assert.match(renderToStaticMarkup(React.createElement(MeasureViews)), /about a minute, longer for a large model or when drawn in software\./);
    useModelState.getState().clearLoadedSources();
    off();
});

test("while it runs it says which view and which part, and offers Cancel", () => {
    setServerState(useViewCostStore, {progress: {view: "native", step: 2, steps: 2, part: "Without edges"}});
    const html = renderToStaticMarkup(React.createElement(MeasureViews));
    assert.match(html, /View 2 of 2: adacpp WebGPU/);
    assert.match(html, /Without edges/);
    assert.match(html, />Cancel</);
});
