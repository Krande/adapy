// "Capture window" of the Feedback panel: a picture of the whole window, menus and panels included.
// Which categories offer it and where, what the browser's answers lead to, the bar that waits for
// the moment and is gone from the picture, the countdown, and the picture on the panel's drawing board.

import assert from "node:assert/strict";
import {afterEach, beforeEach, test} from "node:test";

const dom = await import("../fixtures/miniDom");
await import("../fixtures/panelRealm");
const {fire, settle} = await import("../fixtures/miniFocus");

const React = (await import("react")).default;
const {act} = await import("react");
const {createRoot} = await import("react-dom/client");
const {default: FeedbackPanel} = await import("@/components/feedback/FeedbackPanel");
const {WindowCaptureBar} = await import("@/components/feedback/WindowCaptureBar");
const {currentCoreDialog, closeCoreDialog} = await import("@/layout/coreDialogs");
const {useFeedbackConfig, useFeedbackDraft} = await import("@/utils/feedback/draftStore");
const W = await import("@/utils/feedback/windowCapture");
const S = await import("@/utils/feedback/windowCaptureState");
type El = InstanceType<typeof dom.MiniElement>;

(globalThis.window as unknown as {COMMS_MODE?: string}).COMMS_MODE = "rest";
globalThis.fetch = (async () => new Response(JSON.stringify({enabled: true, notes_to_tracker: false}), {status: 200, headers: {"Content-Type": "application/json"}})) as typeof fetch;

(globalThis as Record<string, unknown>).Image = class { onload = null; src = ""; };

const all = (sel: string) => dom.miniDocument.body.querySelectorAll(sel);
const labels = () => all("button").map((b) => b.textContent.trim());
const press = (label: string) => fire(all("button").find((b) => b.textContent.trim() === label) as El, "onClick");
const problem = () => all("[data-feedback-problem]")[0]?.textContent ?? null;

// ── A stand-in for the browser's window sharing ──

let asks: Record<string, unknown>[] = [];
let refuse: string | null = null;
let stopped = 0;
let endSharing: () => void = () => {};
let frame = {w: 5120, h: 2560};
let barWhenDrawn: number | null = null;
let drawn: number[] = [];

const md = {
  getDisplayMedia: async (o: Record<string, unknown>) => {
    asks.push(o);
    if (refuse) throw Object.assign(new Error("no"), {name: refuse});
    const track = {stop: () => void stopped++, addEventListener: (_: string, cb: () => void) => void (endSharing = cb)};
    return {getTracks: () => [track], getVideoTracks: () => [track]};
  },
};
const nav = globalThis.navigator as unknown as {mediaDevices?: unknown};
const realCreate = document.createElement.bind(document);

let roots: ReturnType<typeof createRoot>[] = [];
async function mount(el: React.ReactElement) {
  const root = createRoot(dom.container() as unknown as Element);
  roots.push(root);
  await act(async () => root.render(el));
  await settle();
}
async function unmountAll() {
  await act(async () => roots.forEach((r) => r.unmount()));
  roots = [];
}

beforeEach(() => {
  asks = [];
  refuse = null;
  stopped = 0;
  frame = {w: 5120, h: 2560};
  barWhenDrawn = null;
  drawn = [];
  Object.defineProperty(nav, "mediaDevices", {value: md, configurable: true, writable: true});
  document.createElement = ((tag: string) => {
    if (tag === "video") return {play: async () => {}, get videoWidth() { return frame.w; }, get videoHeight() { return frame.h; }};
    if (tag === "canvas" && S.windowCaptureState().active)
      return {
        width: 0,
        height: 0,
        getContext: () => ({drawImage: (_v: unknown, _x: number, _y: number, w: number, h: number) => { barWhenDrawn = all("[data-feedback-window-bar]").length; drawn = [w, h]; }}),
        toDataURL: () => "data:image/png;base64,AAAA",
      };
    return realCreate(tag);
  }) as typeof document.createElement;
  useFeedbackConfig.setState({config: {enabled: true, notes_to_tracker: false}, failed: false} as never);
  useFeedbackDraft.getState().reset();
  S.setWindowCaptureState(S.NO_WINDOW_CAPTURE);
});
afterEach(async () => {
  W.cancelWindowCapture();
  await unmountAll();
  document.createElement = realCreate;
  Object.defineProperty(nav, "mediaDevices", {value: undefined, configurable: true, writable: true});
  closeCoreDialog();
});

const panel = () => mount(<FeedbackPanel onClose={() => {}} />);
const category = (c: "docs" | "bug") => act(async () => useFeedbackDraft.getState().set({category: c}));
const wait = (ms: number) => act(async () => void (await new Promise((r) => setTimeout(r, ms))));

test("Docs / UX offers the window first, the others after the view; without window sharing it says what to do instead", async () => {
  await panel();
  const order = () => labels().filter((l) => l.startsWith("Capture"));
  await category("docs");
  assert.deepEqual(order(), ["Capture window", "Capture view"]);
  await category("bug");
  assert.deepEqual(order(), ["Capture view", "Capture window"]);
  await unmountAll();
  Object.defineProperty(nav, "mediaDevices", {value: undefined, configurable: true, writable: true});
  await panel();
  await category("docs");
  assert.deepEqual(order(), ["Capture view"]);
  assert.match(all("[data-feedback-attachments]")[0].textContent, /cannot take a picture of the menus and panels/);
});

test("shared: the panel steps aside, the bar is not in the picture, sharing ends, and the panel opens to draw on it", async () => {
  await panel();
  await category("docs");
  await press("Capture window");
  await settle();
  assert.equal(asks[0].preferCurrentTab, true);
  assert.equal(currentCoreDialog(), null);
  await unmountAll();
  await mount(<WindowCaptureBar />);
  assert.deepEqual(labels(), ["Take picture", "In 5 seconds", "Cancel"]);
  await press("Take picture");
  await wait(450);
  assert.equal(barWhenDrawn, 0);
  assert.deepEqual(drawn, [2560, 1280], "scaled to the widest a picture may be");
  assert.equal(stopped, 1);
  assert.equal(currentCoreDialog()?.kind, "feedback");
  await unmountAll();
  await panel();
  assert.equal(all("[data-markup-editor]").length, 1);
  assert.equal(S.windowCaptureState().picture, null, "handed over once");
  await press("Attach picture");
  const {images, category: kept} = useFeedbackDraft.getState();
  assert.deepEqual([images.map((i) => i.name), kept], [["window.png"], "docs"]);
});

test("refused, or failed: the panel stays and says why", async () => {
  await panel();
  refuse = "NotAllowedError";
  await press("Capture window");
  await settle();
  assert.match(problem()!, /not allowed to share the window/);
  refuse = "NotFoundError";
  await press("Capture window");
  await settle();
  assert.match(problem()!, /could not be captured/);
  assert.equal(S.windowCaptureState().active, false);
});

test("the countdown leaves time to open a menu; Cancel and the browser's own stop bring the panel back without a picture", async () => {
  let back = 0;
  await W.startWindowCapture(() => void back++);
  await mount(<WindowCaptureBar />);
  await act(async () => W.takeWindowPicture(1));
  assert.match(all("[data-feedback-window-bar]")[0].textContent, /Picture in 1 s/);
  assert.deepEqual(labels(), ["Cancel"]);
  await press("Cancel");
  assert.deepEqual([back, stopped, S.windowCaptureState().picture], [1, 1, null]);
  await wait(1100);
  assert.equal(barWhenDrawn, null, "a cancelled countdown takes nothing");

  await act(async () => void (await W.startWindowCapture(() => void back++)));
  await act(async () => endSharing());
  assert.deepEqual([back, S.windowCaptureState().active], [2, false]);

  await act(async () => void (await W.startWindowCapture(() => void back++)));
  await act(async () => W.takeWindowPicture(1));
  await wait(1500);
  assert.equal(back, 3);
  assert.match(S.windowCaptureState().picture!, /^data:image\/png/);
});

test("a shared window without a frame is said, not attached", async () => {
  frame = {w: 0, h: 0};
  await W.startWindowCapture(() => {});
  W.takeWindowPicture();
  await wait(450);
  assert.match(S.windowCaptureState().problem!, /could not be captured/);
  await panel();
  assert.match(problem()!, /could not be captured/);
});
