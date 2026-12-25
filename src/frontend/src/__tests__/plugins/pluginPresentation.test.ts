// `ctx.presentation` (plugin API 1.53.0): what a plugin applies is kept and handed to whichever viewport is on
// screen, one presentation at a time.
import assert from "node:assert/strict";
import {beforeEach, test} from "node:test";

const {makePluginPresentation, resetPluginPresentation} = await import("@/plugins/pluginPresentation");
const {setActiveViewport} = await import("@/viewport/api/viewportApi");
type ViewportApi = import("@/viewport/api/viewportApi").ViewportApi;
type PresentationDescription = import("@/viewport/api/viewportPresentation").PresentationDescription;

/** A viewport that records what it shows (null: nothing any more); `draws` false is one that cannot. */
function fakeViewport(draws = true) {
    const log: (PresentationDescription | null)[] = [];
    const viewport = {
        kind: draws ? "native" : "three",
        ...(draws
            ? {
                  drawsPresentation: () => true,
                  applyPresentation: (spec: PresentationDescription) => {
                      log.push(spec);
                      return {
                          update: (next: PresentationDescription) => void log.push(next),
                          remove: () => void log.push(null),
                          unresolved: () => [],
                      };
                  },
              }
            : {}),
    } as unknown as ViewportApi;
    return {viewport, log};
}

const SEA: PresentationDescription = {ocean: {}};
const SUN: PresentationDescription = {appearance: {}};

let withdraw: (() => void)[] = [];
beforeEach(() => {
    resetPluginPresentation();
    for (const off of withdraw) off();
    withdraw = [];
});

test("shown on the viewport on screen, changed in place, and taken off", () => {
    const native = fakeViewport();
    withdraw.push(setActiveViewport(native.viewport));
    const p = makePluginPresentation("a");
    assert.ok(p.drawn());
    p.apply(SEA);
    p.apply(SUN);
    p.clear();
    p.clear();
    assert.deepEqual(native.log, [SEA, SUN, null]);
});

test("kept while a viewport that cannot show it is on screen, and shown on the next that can", () => {
    const three = fakeViewport(false);
    withdraw.push(setActiveViewport(three.viewport));
    const p = makePluginPresentation("a");
    const told: boolean[] = [];
    withdraw.push(p.subscribe((drawn) => told.push(drawn)));
    assert.equal(p.drawn(), false);
    p.apply(SEA);
    const native = fakeViewport();
    withdraw.push(setActiveViewport(native.viewport));
    assert.equal(told.at(-1), true);
    assert.deepEqual(native.log, [SEA]);
    withdraw.push(setActiveViewport(three.viewport));
    assert.equal(told.at(-1), false);
    assert.deepEqual(native.log, [SEA, null]);
});

test("of several plugins the one that came last is shown; the one before it is back when that is cleared", () => {
    const native = fakeViewport();
    withdraw.push(setActiveViewport(native.viewport));
    const a = makePluginPresentation("a");
    const b = makePluginPresentation("b");
    a.apply(SEA);
    b.apply(SUN);
    assert.equal(native.log.at(-1), SUN);
    const calmer = {ocean: {windSpeed: 3}};
    a.apply(calmer);
    assert.equal(native.log.at(-1), SUN, "a change of the one behind does not bring it in front");
    b.clear();
    assert.equal(native.log.at(-1), calmer);
    a.clear();
    assert.equal(native.log.at(-1), null);
});
