// The Feedback panel at work, mounted with react-dom/client over fixtures/miniDom and a stand-in
// server: where the focus goes, what Send does and sends, how a failure and a closed panel are
// handled, the ways an image comes in, marking up a capture, and My feedback's states.

import assert from "node:assert/strict";
import { afterEach, beforeEach, test } from "node:test";

const dom = await import("../fixtures/miniDom");
await import("../fixtures/panelRealm");
const { fire, settle } = await import("../fixtures/miniFocus");

const React = (await import("react")).default;
const { act } = await import("react");
const { createRoot } = await import("react-dom/client");
const { default: FeedbackPanel } = await import("@/components/feedback/FeedbackPanel");
const { setDialogHost } = await import("@/plugins/dialogs");
const { useMeStore } = await import("@/state/meStore");
const { useViewerHistoryStore } = await import("@/state/viewerHistoryStore");
const { getViewerRuntime } = await import("@/state/viewerRuntime");
const { setActiveViewport } = await import("@/viewport/api/viewportApi");
const { useFeedbackConfig, useFeedbackDraft } = await import("@/utils/feedback/draftStore");
const { CATEGORIES, DEFAULT_LIMITS } = await import("@/utils/feedback/feedbackModel");
const { useFeedbackSend } = await import("@/utils/feedback/sendFeedback");
type ViewportApi = import("@/viewport/api/viewportApi").ViewportApi;
type El = InstanceType<typeof dom.MiniElement>;

const g = globalThis as Record<string, unknown>;
(globalThis.window as unknown as { COMMS_MODE?: string }).COMMS_MODE = "rest";
g.FileReader = class {
  result: string | null = null;
  onload: (() => void) | null = null;
  readAsDataURL(b: Blob) {
    void b.arrayBuffer().then((a) => {
      this.result = `data:${b.type};base64,${Buffer.from(a).toString("base64")}`;
      this.onload?.();
    });
  }
};

// ── A stand-in server ──

type Answer = { status: number; body: unknown };
let posts: Record<string, unknown>[] = [];
let configAnswer: () => Promise<Answer>;
let sendAnswer: () => Promise<Answer>;
let logAnswer: () => Promise<Answer>;
const ok = (body: unknown): Answer => ({ status: 200, body });
globalThis.fetch = (async (url: unknown, init?: RequestInit) => {
  const u = String(url);
  let a: Answer = { status: 404, body: { detail: "gone" } };
  if (u.endsWith("/feedback/config")) a = await configAnswer();
  else if (u.includes("/feedback/mine")) a = await logAnswer();
  else if (u.endsWith("/feedback")) {
    posts.push(JSON.parse(String(init?.body)));
    a = await sendAnswer();
  }
  return new Response(JSON.stringify(a.body), { status: a.status, headers: { "Content-Type": "application/json" } });
}) as typeof fetch;

// ── The panel ──

let root: ReturnType<typeof createRoot> | null = null;
let closed = 0;
let asked: string[] = [];
let accept = true;

const all = (sel: string) => dom.miniDocument.body.querySelectorAll(sel);
const one = (sel: string): El => {
  const el = all(sel)[0];
  assert.ok(el, `no ${sel}`);
  return el;
};
const button = (label: string): El => {
  const el = all("button").find((b) => b.textContent.trim() === label);
  assert.ok(el, `no button ${label}: ${all("button").map((b) => b.textContent).join(" | ")}`);
  return el;
};
const has = (label: string) => all("button").some((b) => b.textContent.trim() === label);
const field = (id: string) => one(`[data-field="${id}"]`);
const focused = () => dom.miniDocument.activeElement!;
const draft = () => useFeedbackDraft.getState();
const press = (label: string) => fire(button(label), "onClick");
const frame = () => one('[role="dialog"]');
const escape = () => fire(frame(), "onKeyDown", { key: "Escape" });

async function openPanel(props: { tab?: "send" | "log" } = {}) {
  const el = <FeedbackPanel onClose={() => { closed++; unmount(); }} {...props} />;
  root = createRoot(dom.container() as unknown as Element);
  await act(async () => root!.render(el));
  await settle();
}
function unmount() {
  const r = root;
  root = null;
  r?.unmount();
}

const BUG = { category: "bug" as const, summary: "A made-up title", notes: "Something is drawn in the wrong place.", expected: "The right place", steps: "Open, then close" };
const fill = (patch: Partial<Parameters<ReturnType<typeof draft>["set"]>[0]> = {}) => act(async () => draft().set({ ...BUG, ...patch }));
const TRACE = { format: "ada.viewer/feedback-trace@1" as const, started_at: "", duration_ms: 1000, truncated: false, scene: null, env: {}, device: {}, events: [] };
const png = (name = "a.png") => new File([new Uint8Array([1, 2, 3])], name, { type: "image/png" });

/** A fake answer that waits until it is let go. */
function held(a: Answer) {
  let go = () => {};
  const gate = new Promise<void>((r) => (go = r));
  return { answer: () => gate.then(() => a), go: async () => { go(); await settle(); } };
}

beforeEach(() => {
  posts = [];
  closed = 0;
  asked = [];
  accept = true;
  configAnswer = async () => ok({ enabled: true, notes_to_tracker: false });
  sendAnswer = async () => ({ status: 201, body: { id: "0123abcd-ffff" } });
  logAnswer = async () => ok({ items: [], all: false, configured: true });
  setDialogHost({ confirm: async (o) => { asked.push(o.title); return accept; } });
  dom.miniDocument.activeElement = dom.miniDocument.body;
  useFeedbackConfig.setState({ config: { enabled: true, notes_to_tracker: false }, failed: false });
  useFeedbackSend.setState({ state: { phase: "idle" } });
  draft().reset();
});
afterEach(async () => {
  await act(async () => unmount());
  setDialogHost(null);
});

test("opening puts the focus on the title, also when the settings arrive later", async () => {
  await openPanel();
  assert.equal(focused(), field("summary"));
  await act(async () => unmount());
  const slow = held(ok({ enabled: true }));
  configAnswer = slow.answer;
  useFeedbackConfig.setState({ config: null });
  await openPanel();
  assert.ok(frame().contains(focused()));
  assert.equal(all("[data-feedback-form]").length, 0);
  await slow.go();
  assert.equal(focused(), field("summary"));
});

test("Send with something missing says what, at the fields, and goes to the first", async () => {
  await openPanel();
  await fill({ notes: "short", expected: "" });
  assert.equal(button("Send").hasAttribute("disabled"), false);
  await press("Send");
  assert.equal(posts.length, 0);
  assert.equal(focused(), field("what_happened"));
  assert.deepEqual(all("[data-missing]").map((e) => e.getAttribute("data-missing")), ["what_happened", "expected"]);
  assert.equal(field("expected").getAttribute("aria-invalid"), "true");
  await fill();
  assert.equal(all("[data-missing]").length, 0);
});

test("a sent bug carries everything; then the draft is cleared and the thank-you page has the focus", async () => {
  await openPanel();
  await fill({ images: [{ dataUrl: "data:image/png;base64,AAAA", name: "a.png", bytes: 3 }], trace: TRACE, video: new Blob(["v"], { type: "video/webm" }) });
  await press("Send");
  assert.equal(posts.length, 1);
  const p = posts[0];
  assert.deepEqual([p.category, p.summary, p.expected, (p.images as string[]).length], ["bug", BUG.summary, BUG.expected, 1]);
  assert.ok(String(p.trace).includes("feedback-trace@1") && String(p.video).startsWith("data:video/webm;base64,"));
  assert.equal(focused(), one("[data-feedback-sent]"));
  assert.ok(frame().textContent.includes("0123abcd"));
  assert.deepEqual([draft().summary, draft().images.length, draft().trace, draft().video], ["", 0, null, null]);
  await press("Send more");
  assert.equal(focused(), field("summary"));
});

test("what is sent says that the logs go to the issue only when the panel said so", async () => {
  const note = () => one("[data-feedback-privacy]").textContent;
  for (const [logs, sent] of [[undefined, undefined], [false, undefined], [true, true]] as const) {
    posts = [];
    useFeedbackConfig.setState({ config: { enabled: true, notes_to_tracker: true, logs_to_tracker: logs }, failed: false });
    await openPanel();
    await fill();
    assert.equal(note().includes("are attached to the issue"), sent === true);
    assert.equal(note().includes("console lines and the model's name and path stay on this server"), sent !== true);
    await press("Send");
    assert.equal(posts[0].logs_to_tracker, sent);
    assert.equal("logs_to_tracker" in posts[0], sent === true);
    await act(async () => unmount());
    useFeedbackSend.setState({ state: { phase: "idle" } });
  }
});

const IMAGE = { dataUrl: "data:image/png;base64,AAAA", name: "a.png", bytes: 3 };
const VIDEO = new Blob(["v"], { type: "video/webm" });

for (const { id: category } of CATEGORIES) {
  const bug = category === "bug";

  test(`${category}: images and the recording are sent, a bug's own fields with a bug only, and the draft is empty after it`, async () => {
    const before = useViewerHistoryStore.getState().past;
    useViewerHistoryStore.setState({ past: [{ label: "show all" }] as never });
    try {
      await openPanel();
      await fill({ category, images: [IMAGE], trace: TRACE, video: VIDEO, recordingNote: "A note" });
      await press("Send");
    } finally {
      useViewerHistoryStore.setState({ past: before });
    }
    const p = posts[0];
    assert.deepEqual([p.category, (p.images as string[]).length], [category, 1]);
    assert.equal(JSON.parse(String(p.trace)).format, TRACE.format);
    assert.equal(p.video, "data:video/webm;base64,dg==");
    assert.deepEqual([p.expected, p.steps, (p.trail as unknown[]).length], bug ? [BUG.expected, BUG.steps, 1] : ["", "", 0]);
    const { summary, images, trace, video, recordingNote, changed } = draft();
    assert.deepEqual([summary, images.length, trace, video, recordingNote, changed], ["", 0, null, null, null, {}]);
  });

  test(`${category}: a recording without a screen video is sent as it is`, async () => {
    await openPanel();
    await fill({ category, trace: TRACE });
    await press("Send");
    assert.ok("trace" in posts[0] && !("video" in posts[0]));
  });

  test(`${category}: a recording over a limit is not sent, and the form says why`, async () => {
    const limits = { ...DEFAULT_LIMITS, trace_bytes: 1000, video_bytes: 100, attachments_bytes: 1000 };
    useFeedbackConfig.setState({ config: { enabled: true, notes_to_tracker: false, limits } });
    const long = { ...TRACE, started_at: "x".repeat(1000) };
    const film = (bytes: number) => new Blob([new Uint8Array(bytes)], { type: "video/webm" });
    await openPanel();
    for (const [trace, video, why] of [
      [long, null, /^The recording's trace is over/],
      [TRACE, film(101), /^The screen recording is over/],
      [{ ...TRACE, started_at: "x".repeat(800) }, film(100), /^The attachments are over .* together/],
    ] as const) {
      await fill({ category, trace, video });
      await press("Send");
      assert.match(one("[data-feedback-problem]").textContent, why);
    }
    assert.equal(posts.length, 0);
    assert.ok(draft().trace && draft().video);
  });

  test(`${category}: with a model taken out, a screen video brings the warning that it may show it`, async () => {
    await openPanel();
    await fill({ category, trace: TRACE, about: { models: [], out: [], leaveOut: true } });
    assert.equal(all("[data-feedback-pictures]").length, 0);
    await fill({ category, video: VIDEO });
    assert.equal(all("[data-feedback-pictures]").length, 1);
  });

  test(`${category}: the recording goes along once, and the panel names it and the console lines when they go to the issue`, async () => {
    useFeedbackConfig.setState({ config: { enabled: true, notes_to_tracker: true, logs_to_tracker: true }, failed: false });
    await openPanel();
    await fill({ category, trace: { ...TRACE, started_at: "only-once" } });
    assert.ok(one("[data-feedback-privacy]").textContent.includes("The console lines and the recording's trace are attached to the issue too"));
    await press("Send");
    assert.equal(posts[0].logs_to_tracker, true);
    assert.equal(JSON.stringify(posts[0]).split("only-once").length, 2);
  });
}

test("changing the category drops nothing", async () => {
  await openPanel();
  await fill({ images: [IMAGE], trace: TRACE, video: VIDEO });
  for (const { id } of [...CATEGORIES.slice(1), CATEGORIES[0]]) {
    await fire(one(`input[value="${id}"]`), "onChange");
    assert.equal(draft().category, id);
    assert.equal(one("[data-feedback-images]").getAttribute("data-feedback-images"), "1");
    const line = one("[data-feedback-recording]").textContent;
    assert.ok(line.startsWith("Recorded") && line.includes("+ screen video") && !line.includes("only sent with"), id);
  }
  assert.ok(draft().trace && draft().video && draft().expected === BUG.expected);
});

test("while it sends everything is locked; the panel may close, and shows how it went when it opens", async () => {
  await openPanel();
  await fill();
  const slow = held({ status: 500, body: { detail: "secret trace" } });
  sendAnswer = slow.answer;
  await press("Send");
  assert.equal(focused(), button("Sending…"));
  assert.ok(one("[data-feedback-form]").hasAttribute("disabled"));
  await press("Sending…");
  assert.equal(posts.length, 1, "a second press sends nothing");
  // An image dropped now would miss the send, and be cleared after it.
  await fire(one("[data-ada-panel-body]"), "onDrop", { dataTransfer: { types: ["Files"], files: [png()] } });
  assert.equal(draft().images.length, 0);
  await escape();
  assert.equal(closed, 1);
  await openPanel();
  assert.ok(has("Sending…"));
  await escape();
  await slow.go();
  await openPanel();
  assert.ok(has("Retry"));
  assert.equal(focused(), field("summary"));
  assert.equal(draft().summary, BUG.summary);
});

test("a failed send says so in plain words, keeps all, and Retry has the focus", async () => {
  await openPanel();
  await fill();
  sendAnswer = async () => ({ status: 500, body: { detail: "raw server text" } });
  await press("Send");
  const alert = one("[data-feedback-failed]");
  assert.equal(alert.getAttribute("role"), "alert");
  assert.equal(alert.textContent, "Not sent. The server answered with an error (500). Everything you wrote and attached is kept.");
  assert.equal(focused(), button("Retry"));
  assert.equal(draft().notes, BUG.notes);
  // Above the privacy note, in the row that stays in view.
  const notice = one("[data-modal-notice]");
  assert.ok(notice.contains(alert) && notice.textContent.indexOf("Not sent.") < notice.textContent.indexOf("issue tracker"));
  sendAnswer = async () => ({ status: 201, body: { id: "0123abcd-ffff" } });
  await press("Retry");
  assert.equal(all("[data-feedback-failed]").length, 0);
  assert.equal(draft().notes, "");
});

test("steps the server asks for although a recording is there: the field opens and says so", async () => {
  await openPanel();
  await fill({ steps: "", trace: TRACE });
  assert.equal(all('[data-field="steps"]').length, 0);
  sendAnswer = async () => ({ status: 422, body: { detail: "the report is missing: steps", missing: ["steps"] } });
  await press("Send");
  assert.equal(field("steps").getAttribute("aria-invalid"), "true");
  assert.ok(one('[data-missing="steps"]').textContent.includes("in words"));
});

test("Clear asks first, then empties the draft and goes to the title", async () => {
  await openPanel();
  assert.equal(all("[data-feedback-draft]").length, 0, "no draft, no line");
  await fill();
  accept = false;
  await press("Clear");
  assert.equal(draft().summary, BUG.summary);
  accept = true;
  await press("Clear");
  assert.deepEqual(asked, ["Clear this draft?", "Clear this draft?"]);
  assert.equal(draft().summary, "");
  assert.equal(focused(), field("summary"));
});

test("the footer claims the browser keeps the draft only when it does", async () => {
  await openPanel();
  await fill();
  for (const [keeping, said] of [["pending", false], ["browser", true], ["memory", false]] as const) {
    await act(async () => useFeedbackDraft.setState({ keeping }));
    assert.equal(one("[data-feedback-draft]").textContent.includes("kept in this browser"), said, keeping);
  }
});

// ── Images ──

const paste = async (target: unknown, files: File[], types: string[]) => {
  let prevented = false;
  await act(async () => {
    (globalThis.window as unknown as { dispatchEvent: (e: unknown) => void }).dispatchEvent({ type: "paste", target, clipboardData: { files, types }, preventDefault: () => (prevented = true) });
  });
  await settle();
  return prevented;
};

test("pasted images are added; text pasted into a field is left alone", async () => {
  await openPanel();
  assert.equal(await paste(field("summary"), [], ["text/plain"]), false);
  assert.equal(await paste(field("summary"), [png()], ["text/plain", "Files"]), false);
  assert.equal(draft().images.length, 0);
  assert.equal(await paste(field("summary"), [png()], ["Files"]), true);
  assert.equal(await paste(dom.miniDocument.body, [png()], ["Files"]), true);
  assert.equal(draft().images.length, 2);
  assert.equal(await paste(dom.container(), [png()], ["Files"]), false, "outside the dialog");
});

test("a drop is the dialog's: added within the limits, refused with the reason, never the viewer's", async () => {
  await openPanel();
  const zone = one("[data-ada-panel-body]");
  const drag = (name: string, files: File[], types = ["Files"]) => fire(zone, name, { dataTransfer: { types, files, dropEffect: "" } });
  for (const name of ["onDragEnter", "onDragOver", "onDrop"]) {
    const e = await drag(name, name === "onDrop" ? [png(), new File(["x"], "m.ifc")] : []);
    assert.ok(e.prevented && e.stopped, name);
  }
  assert.equal(draft().images.length, 1);
  assert.equal(one("[data-feedback-problem]").textContent, "m.ifc: Attach a PNG, JPEG or WebP image.");
  assert.equal(one("[data-feedback-problem]").getAttribute("role"), "alert");
  await drag("onDrop", [png("1.png"), png("2.png"), png("3.png"), png("4.png")]);
  assert.equal(draft().images.length, 4);
  assert.equal(one("[data-feedback-problem]").textContent, "4.png: At most 4 images.");
  // Dragged text is a field's own business.
  const text = await drag("onDrop", [], ["text/plain"]);
  assert.ok(!text.prevented && !text.stopped);
  // My feedback takes no images, and the browser must not open the file either.
  await press("My feedback");
  const log = await drag("onDrop", [png()]);
  assert.ok(log.prevented && log.stopped);
  assert.equal(draft().images.length, 4);
});

// ── Marking up ──

/** A view to capture: a renderer that draws nothing, and canvases that give a small picture. */
function withView() {
  const rt = getViewerRuntime() as unknown as Record<string, { current: unknown }>;
  const size = { x: 10, y: 10 };
  rt.renderer.current = { getRenderTarget: () => null, getSize: () => size, setSize() {}, setRenderTarget() {}, render() {}, readRenderTargetPixels() {} };
  rt.scene.current = {};
  rt.camera.current = {};
  const ctx = new Proxy({}, { get: (_t, k) => (k === "createImageData" ? () => ({ data: new Uint8ClampedArray(960 * 540 * 4) }) : () => {}), set: () => true });
  Object.assign(dom.MiniElement.prototype, { getContext: () => ctx, toDataURL: () => "data:image/png;base64,AAAA", setPointerCapture() {} });
  g.Image = class {
    naturalWidth = 960;
    naturalHeight = 540;
    onload: (() => void) | null = null;
    set src(_: string) {
      queueMicrotask(() => this.onload?.());
    }
  };
}
/** Wait for `sel` behind a module loaded on demand, whose first load can take seconds on a busy machine. */
async function appears(sel: string, ms = 10_000) {
  const end = Date.now() + ms;
  while (!all(sel).length) {
    assert.ok(Date.now() < end, `no ${sel} after ${ms / 1000} s`);
    await settle(10);
  }
}
const canvas = () => one("[data-markup-editor]").querySelectorAll("canvas")[0];
async function drawBox() {
  const at = (x: number) => ({ clientX: x, clientY: x, pointerId: 1 });
  await fire(canvas(), "onPointerDown", at(1));
  await fire(canvas(), "onPointerMove", at(50));
  await fire(canvas(), "onPointerUp", at(50));
}
const capture = async () => {
  await press("Capture view");
  await appears("[data-markup-editor]");
};

test("a capture takes the picture of the viewport on screen, whichever renderer draws it", async () => {
  withView();
  const rt = getViewerRuntime() as unknown as Record<string, { current: unknown }>;
  // No three.js view: the viewport on screen draws its own picture.
  rt.renderer.current = rt.scene.current = rt.camera.current = null;
  const sizes: number[][] = [];
  let picture: unknown = { toDataURL: () => "data:image/png;base64,AAAA" };
  const leave = setActiveViewport({ kind: "native", picture: (w: number, h: number) => (sizes.push([w, h]), picture) } as unknown as ViewportApi);
  try {
    await openPanel();
    await fill();
    await capture();
    assert.deepEqual(sizes, [[960, 540]]);
    await escape();

    // On screen, but it can't be drawn: that is what the message says, not that there is no view.
    picture = null;
    await press("Capture view");
    await settle(10);
    assert.ok(one("[data-feedback-problem]").textContent.startsWith("The 3D view could not be captured."));
  } finally {
    leave();
  }
  await import("@/utils/takeScreenshot"); // loaded on demand: its first load can take a while
  await press("Capture view");
  await settle(10);
  assert.equal(one("[data-feedback-problem]").textContent, "There is no 3D view to capture.");
});

test("leaving a capture: at once with nothing drawn, after a question otherwise, never closing the dialog", async () => {
  withView();
  await openPanel();
  await fill();
  await capture();
  assert.ok(!has("Send") && has("Back") && has("Attach picture"));
  assert.ok(frame().contains(focused()));
  await escape();
  assert.deepEqual(asked, []);
  assert.equal(focused(), one("[data-feedback-capture]"));

  const outside = () => {
    const overlay = frame().parentNode as El;
    return fire(overlay, "onMouseDown");
  };
  const ways: [string, () => Promise<unknown>][] = [["Escape", escape], ["a click outside", outside], ["Back", () => press("Back")], ["the other tab", () => press("My feedback")]];
  await capture();
  await drawBox();
  accept = false;
  for (const [name, leave] of ways) {
    asked = [];
    await leave();
    assert.deepEqual(asked, ["Throw your drawing away?"], name);
    assert.equal(all("[data-markup-editor]").length, 1, name);
  }
  accept = true;
  for (const [name, leave] of ways) {
    await leave();
    assert.equal(all("[data-markup-editor]").length, 0, name);
    if (name === "the other tab") break;
    assert.equal(all("[data-feedback-form]").length, 1, name);
    await capture();
    await drawBox();
  }
  assert.equal(one('[data-feedback-tab="log"]').getAttribute("aria-selected"), "true");
  assert.equal(closed, 0);
  assert.equal(draft().summary, BUG.summary);
});

test("an attached picture is in the draft; at the limit capturing says so instead", async () => {
  withView();
  await openPanel();
  await capture();
  await drawBox();
  await press("Attach picture");
  assert.deepEqual(asked, []);
  assert.equal(draft().images.length, 1);
  assert.equal(focused(), one("[data-feedback-capture]"));
  const one4 = draft().images[0];
  await act(async () => draft().set({ images: [one4, one4, one4, one4] }));
  await press("Capture view");
  await appears("[data-feedback-problem]");
  assert.equal(all("[data-markup-editor]").length, 0);
  assert.equal(one("[data-feedback-problem]").textContent, "At most 4 images.");
});

// ── The settings, and My feedback ──

test("a failed read of the settings offers Retry and is no 'not switched on'", async () => {
  configAnswer = async () => ({ status: 500, body: {} });
  useFeedbackConfig.setState({ config: null });
  await openPanel();
  assert.ok(frame().textContent.includes("could not be loaded") && !frame().textContent.includes("not switched on"));
  configAnswer = async () => ok({ enabled: false });
  await press("Retry");
  assert.ok(frame().textContent.includes("Feedback is not switched on for this server."));
  assert.ok(frame().contains(focused()));
});

const ITEM = { kind: "feedback", at: "2026-01-01T00:00:00Z", category: "bug", user: "User Two", issue: null, status: { code: "open", label: "Open", release: [], tags: [] } };

test("My feedback: loading, could not load with Retry, empty with a way to send", async () => {
  const slow = held({ status: 500, body: { detail: "raw" } });
  logAnswer = slow.answer;
  await openPanel({ tab: "log" });
  assert.ok(frame().textContent.includes("Loading…"));
  await slow.go();
  assert.ok(one("[data-feedback-log-error]").textContent.includes("could not be loaded") && !frame().textContent.includes("raw"));
  logAnswer = async () => ok({ items: [], all: false, configured: true });
  await press("Retry");
  assert.ok(one("[data-feedback-log-empty]").textContent.includes("Nothing here yet."));
  assert.ok(frame().contains(focused()));
  await fire(one("[data-feedback-log-empty]").querySelectorAll("button")[0], "onClick");
  assert.equal(focused(), field("summary"));
});

test("an attachment that will not open says so in its own row", async () => {
  logAnswer = async () => ok({ items: [{ ...ITEM, id: "a", title: "First", attachments: ["image-1.png"] }, { ...ITEM, id: "b", title: "Second", attachments: ["trace.json"] }], all: false, configured: true });
  await openPanel({ tab: "log" });
  await press("trace.json");
  const rows = all("li");
  assert.equal(rows[0].querySelectorAll("[data-asset-problem]").length, 0);
  assert.ok(rows[1].querySelectorAll("[data-asset-problem]")[0].textContent.startsWith("trace.json could not be opened."));
});

test("an admin's switch asks for everyone's items and names the senders", async () => {
  await act(async () => useMeStore.setState({ isAdmin: true }));
  const urls: string[] = [];
  const inner = globalThis.fetch;
  globalThis.fetch = ((u: string, i?: RequestInit) => (urls.push(String(u)), inner(u, i))) as typeof fetch;
  try {
    logAnswer = async () => ok({ items: [{ ...ITEM, id: "a", title: "First" }], all: true, configured: true });
    await openPanel({ tab: "log" });
    assert.ok(!frame().textContent.includes("by User Two"));
    await fire(one('input[type="checkbox"]'), "onChange", { target: { checked: true } });
    assert.ok(urls.at(-1)!.endsWith("/feedback/mine?all=1"));
    assert.ok(frame().textContent.includes("by User Two"));
  } finally {
    globalThis.fetch = inner;
    await act(async () => useMeStore.setState({ isAdmin: false }));
  }
});

test("the trail's line counts the viewer's steps, and unticking it asks for written ones", async () => {
  const before = useViewerHistoryStore.getState().past;
  useViewerHistoryStore.setState({ past: [{ label: "hide 1 object" }, { label: "show all" }] as never });
  try {
    await openPanel();
    await fill({ steps: "" });
    assert.ok(one("[data-feedback-trail]").textContent.includes("Send my last 2 steps in the viewer along"));
    await press("Send");
    assert.equal((posts[0].trail as unknown[]).length, 2);
    await press("Send more");
    await fill({ steps: "", includeTrail: false });
    await press("Send");
    assert.equal(posts.length, 1);
    assert.equal(focused(), field("steps"));
  } finally {
    useViewerHistoryStore.setState({ past: before });
  }
});
