// The WebGPU view's device lost while it draws: the three.js view takes over, and the user is told why. Nothing is
// said when the view or its device went on purpose, or when it stopped for another reason.
import assert from "node:assert/strict";
import {beforeEach, test} from "node:test";

await import("../fixtures/panelRealm");
const {nativeSceneStandIn} = await import("../fixtures/nativeSceneStandIn");
const {useNoticeToastStore} = await import("@/state/noticeToast");
const {startRenderer} = await import("@/viewport/adacpp/rendererModule");
const {tellDeviceLost} = await import("@/viewport/native/tellDeviceLost");

const BOX = [0, 0, 0, 1, 1, 1];
const notice = () => useNoticeToastStore.getState().message;
beforeEach(() => useNoticeToastStore.getState().dismiss());

/** A scene wired as the viewport wires it, and the loss of its device. */
function running() {
    let lose!: (info: {message: string; reason?: string}) => void;
    const {scene} = nativeSceneStandIn(BOX, {lost: new Promise((resolve) => (lose = resolve))});
    const failures: string[] = [];
    scene.onFailure = (reason) => void failures.push(reason);
    scene.onDeviceLost = tellDeviceLost;
    return {scene, failures, lose: async (reason?: string) => {
        lose({message: "gone", reason});
        await new Promise((r) => setTimeout(r, 0));
    }};
}

test("a device lost while it draws is told, with the names the options have for the views", async () => {
    const {failures, lose} = running();
    await lose("unknown");
    assert.deepEqual(failures, ["WebGPU device lost: gone"]);
    assert.equal(
        notice(),
        "The graphics card stopped responding. The model is now shown with three.js (WebGL). Reload the page to use adacpp WebGPU again.",
    );
});

test("a device destroyed on purpose fails the view without a notice", async () => {
    const {failures, lose} = running();
    await lose("destroyed");
    assert.equal(failures.length, 1);
    assert.equal(notice(), null);
});

test("a view the user has left says nothing of its device", async () => {
    const {scene, failures, lose} = running();
    scene.dispose();
    await lose("unknown");
    assert.deepEqual(failures, []);
    assert.equal(notice(), null);
});

/** A scene whose device went before the viewport had it, as the viewport takes such a one over. */
async function lostBefore(reason: string, meanwhile: (scene: ReturnType<typeof nativeSceneStandIn>["scene"]) => void = () => {}) {
    const {scene} = nativeSceneStandIn(BOX, {lost: Promise.resolve({message: "gone", reason})});
    await new Promise((r) => setTimeout(r, 0));
    meanwhile(scene);
    let told = 0;
    scene.onDeviceLost = () => void told++;
    scene.onDeviceLost = () => void told++;
    return {scene, told};
}

test("a device lost before the viewport had its scene is told once, to the first who asks", async () => {
    const {scene, told} = await lostBefore("unknown");
    assert.equal(told, 1);
    assert.equal(scene.failure, "WebGPU device lost: gone");
});

test("one lost before, but on purpose, or with a scene that was given up, is not told", async () => {
    assert.equal((await lostBefore("destroyed")).told, 0);
    assert.equal((await lostBefore("unknown", (scene) => scene.dispose())).told, 0);
});

test("one told as it happened is not told again to who comes later", async () => {
    const {scene, lose} = running();
    await lose("unknown");
    let told = 0;
    scene.onDeviceLost = () => void told++;
    assert.equal(told, 0);
});

test("a browser without WebGPU says nothing at start-up", async () => {
    Object.defineProperty(globalThis.navigator, "gpu", {value: undefined, configurable: true});
    await assert.rejects(startRenderer("t"), /no WebGPU/);
    assert.equal(notice(), null);
});
