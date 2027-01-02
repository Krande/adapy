// The three.js view while the browser has taken its WebGL context away: what is said over the view and when.
import assert from "node:assert/strict";
import {test} from "node:test";

const dom = await import("../fixtures/miniDom");
await import("../fixtures/panelRealm");
const React = (await import("react")).default;
const {act} = await import("react");
const {createRoot} = await import("react-dom/client");
const {useGraphicsState} = await import("@/components/viewer/useGraphicsState");
const {default: LostGraphicsNotice} = await import("@/components/viewer/LostGraphicsNotice");
const {RESTORE_WITHIN_MS} = await import("@/components/viewer/sceneHelpers/watchGraphicsContext");
const {selectionOutlineOf} = await import("@/utils/scene/selectionOutline");
const {consumeDirty} = await import("@/state/perfStore");

const text = (n: {nodeValue: string | null; childNodes: unknown[]}): string =>
    (n.nodeValue ?? "") + n.childNodes.map((c) => text(c as typeof n)).join("");

async function view() {
    const canvas = new EventTarget();
    const box = dom.container();
    const root = createRoot(box as unknown as Element);
    // One reference for the view's life, as the viewer's is.
    const renderer = {domElement: canvas} as never;
    const ref = {current: renderer} as never;
    const Held = () => <LostGraphicsNotice state={useGraphicsState(ref)}/>;
    await act(async () => root.render(<Held/>));
    return {
        said: () => text(box as never),
        region: () => box.querySelector('[role="status"]'),
        fire: (what: string) => act(async () => void canvas.dispatchEvent(new Event(`webglcontext${what}`))),
        renderer,
        close: () => act(async () => root.unmount()),
    };
}

test("a lost context is said over the view, with a reload once it stays away, until it is back", async (t) => {
    t.mock.timers.enable({apis: ["setTimeout"]});
    const v = await view();
    assert.ok(v.region(), "the region a screen reader follows is there before anything happens");
    assert.equal(v.said(), "");
    await v.fire("lost");
    assert.match(v.said(), /3D graphics stopped/);
    assert.doesNotMatch(v.said(), /Reload page/);
    await act(async () => t.mock.timers.tick(RESTORE_WITHIN_MS));
    assert.match(v.said(), /Reload page/);
    consumeDirty();
    const outline = selectionOutlineOf(v.renderer);
    await v.fire("restored");
    assert.equal(v.said(), "");
    assert.equal(consumeDirty(), true, "the picture is drawn again");
    assert.notEqual(selectionOutlineOf(v.renderer), outline, "the outline's mask, kept between frames, is drawn anew");
    await v.close();
});

test("a context that is back in time offers no reload later", async (t) => {
    t.mock.timers.enable({apis: ["setTimeout"]});
    const v = await view();
    await v.fire("lost");
    await v.fire("restored");
    await act(async () => t.mock.timers.tick(2 * RESTORE_WITHIN_MS));
    assert.equal(v.said(), "");
    await v.close();
});

test("a view that is gone no longer follows the context it let go of", async () => {
    const canvas = new EventTarget();
    const {watchGraphicsContext} = await import("@/components/viewer/sceneHelpers/watchGraphicsContext");
    const heard: string[] = [];
    const stop = watchGraphicsContext(canvas as never, (s) => void heard.push(s));
    stop();
    canvas.dispatchEvent(new Event("webglcontextlost"));
    assert.deepEqual(heard, []);
});
