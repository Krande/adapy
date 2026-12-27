// The line of the Feedback form that says which models and which view an item is about: what it reads,
// what can be changed with the focus never lost, and that Send sends that and nothing else.

import assert from "node:assert/strict";
import { afterEach, beforeEach, test } from "node:test";

const dom = await import("../fixtures/miniDom");
await import("../fixtures/panelRealm");
const { fire, settle } = await import("../fixtures/miniFocus");

const React = (await import("react")).default;
const { act } = await import("react");
const { createRoot } = await import("react-dom/client");
Object.assign(globalThis.window as object, { COMMS_MODE: "rest", innerWidth: 390, innerHeight: 844, devicePixelRatio: 2 });
const { default: FeedbackPanel } = await import("@/components/feedback/FeedbackPanel");
const { capabilities } = await import("@/services/capabilities");
const { resetFileUrlSync, startFileUrlSync, expectLinkedFile, linkedFileSettled } = await import("@/hooks/fileUrlSync");
const { useConsoleLogStore } = await import("@/state/consoleLogStore");
const { useModelState } = await import("@/state/modelState");
const { useScopeStore } = await import("@/state/scopeStore");
const { useSectionStore } = await import("@/state/sectionStore");
const { useServerInfoStore } = await import("@/state/serverInfoStore");
const { useViewerHistoryStore } = await import("@/state/viewerHistoryStore");
const { createDraftKeeper } = await import("@/utils/feedback/draftKeeper");
const { createDraftStore, useFeedbackConfig, useFeedbackDraft } = await import("@/utils/feedback/draftStore");
const { followOpenedModels } = await import("@/utils/feedback/openModels");
const { useFeedbackSend } = await import("@/utils/feedback/sendFeedback");
const { markLocalSource, forgetLocalSource } = await import("@/utils/groups/localSources");
const { useWebGpuAdapter } = await import("@/viewport/adacpp/rendererModule");
const { setActiveViewport } = await import("@/viewport/api/viewportApi");
type ViewportApi = import("@/viewport/api/viewportApi").ViewportApi;

const MINE = { kind: "user" as const, id: "me", name: "Personal" };
const TEAM = { kind: "project" as const, id: "p1", name: "Test project" };
const FILES: Record<string, { key: string; size: number }[]> = {
  "user:me": [{ key: "parts/bracket.glb", size: 10 }, { key: "notes.txt", size: 1 }],
  "project:p1": [{ key: "frames/portal.glb", size: 20 }, { key: "frames/truss.glb", size: 30 }],
};

let posts: any[] = [];
globalThis.fetch = (async (_url: unknown, init?: RequestInit) => {
  posts.push(JSON.parse(String(init?.body)));
  return new Response(JSON.stringify({ id: "0123abcd-ffff" }), { status: 201, headers: { "Content-Type": "application/json" } });
}) as typeof fetch;

let root: ReturnType<typeof createRoot> | null = null;
let closed = 0;
let offs: (() => void)[] = [];
const files = capabilities.files as unknown as Record<string, unknown>;
const listFiles = files.listFiles;

const all = (sel: string) => dom.miniDocument.body.querySelectorAll(sel);
const one = (sel: string) => {
  const el = all(sel)[0];
  assert.ok(el, `no ${sel}`);
  return el;
};
const line = () => one("[data-feedback-about-line]").textContent.replace(/^[▸▾]/, "");
const paths = () => all("[data-feedback-model]").map((e) => e.textContent);
const focused = () => dom.miniDocument.activeElement!;
const click = (sel: string) => fire(one(sel), "onClick");
const draft = () => useFeedbackDraft.getState();

const list = (...names: string[]) => useServerInfoStore.setState({ serverFileObjects: names.map((name) => ({ name, lastModified: "2026-01-01T00:00:00Z" })) as never });
const show = (...names: string[]) => act(async () => useModelState.setState({ loadedSourceNames: new Set(names), loadedSourceName: names.at(-1) ?? null }));
const BUG = { category: "bug" as const, summary: "A made-up title", notes: "Something is drawn in the wrong place.", expected: "The right place", steps: "Open, then close" };

async function openPanel() {
  root = createRoot(dom.container() as unknown as Element);
  await act(async () => root!.render(<FeedbackPanel onClose={() => closed++} />));
  await settle();
}
async function send(): Promise<any> {
  await act(async () => draft().set(BUG));
  const button = all("button").find((b) => b.textContent.trim() === "Send")!;
  await fire(button, "onClick");
  // (the camera's module loads on demand)
  for (let i = 0; i < 500 && !posts.length; i++) await settle(20);
  assert.equal(posts.length, 1);
  return posts[0];
}

beforeEach(async () => {
  posts = [];
  closed = 0;
  resetFileUrlSync();
  await show();
  list("parts/bracket.glb");
  useScopeStore.setState({ current: MINE, available: [MINE, TEAM] });
  offs = [
    startFileUrlSync(),
    followOpenedModels(),
    setActiveViewport({ kind: "native", cameraPose: () => ({ eye: [9, 8, 7], target: [0, 0, 0], up: [0, 0, 1] }), selectionCount: () => 0 } as unknown as ViewportApi),
  ];
  files.listFiles = async (scope: string) => FILES[scope];
  useViewerHistoryStore.setState({ past: [], future: [] } as never);
  useConsoleLogStore.setState({ entries: [] });
  useSectionStore.setState({ planes: [], activeId: null });
  useFeedbackConfig.setState({ config: { enabled: true, notes_to_tracker: false }, failed: false });
  useFeedbackSend.setState({ state: { phase: "idle" } });
  draft().reset();
});
afterEach(async () => {
  await act(async () => root?.unmount());
  root = null;
  for (const off of offs) off();
  Object.assign(files, { listFiles });
  forgetLocalSource("desk.glb");
});

test("the line follows what is open, folded until it is asked for", async () => {
  await openPanel();
  assert.equal(line(), "No model open");
  assert.equal(all("[data-feedback-about-body]").length, 0);
  await show("parts/bracket.glb");
  assert.equal(line(), "Model: bracket.glb, with the view");
  await click("[data-feedback-about-line]");
  assert.equal(one("[data-feedback-about-line]").getAttribute("aria-expanded"), "true");
  assert.deepEqual(paths(), ["parts/bracket.glb · Personal" + "Change file" + "Take out"]);
  await act(async () => useSectionStore.setState({ planes: [{ id: "a", label: "X", normal: [1, 0, 0], constant: 0, enabled: false }] }));
  const said = one("[data-feedback-view]").textContent;
  for (const words of ["Section planes1 (1 switched off)", "EngineWebGPU", "Pixel ratio2", "Window390 × 844", "Camera", "Display settings"]) assert.ok(said.includes(words), words);
  await show();
  assert.equal(line(), "No model open");
  assert.ok(one("[data-add-file]").textContent.includes("Choose"));
});

test("a model is sent with the scope it came from, also after the storage browser went elsewhere", async () => {
  expectLinkedFile({ file: "frames/portal.glb", scope: "project:p1" });
  await show("frames/portal.glb");
  linkedFileSettled();
  await act(async () => useScopeStore.setState({ current: MINE }));
  await show("frames/portal.glb", "parts/bracket.glb");
  markLocalSource("desk.glb", 2048);
  await show("frames/portal.glb", "parts/bracket.glb", "desk.glb");
  await openPanel();
  assert.equal(line(), "Model: desk.glb and 2 more, with the view");
  await click("[data-feedback-about-line]");
  assert.ok(paths()[0].startsWith("desk.glb · 2.0 KB, from your computer, not stored on the server"));
  const body = await send();
  assert.deepEqual(body.models, [
    { kind: "local", path: "desk.glb", claimed: { size: 2048 } },
    { kind: "stored", path: "parts/bracket.glb", scope: "user:me", claimed: { last_modified: "2026-01-01T00:00:00Z" } },
    { kind: "stored", path: "frames/portal.glb", scope: "project:p1" },
  ]);
  assert.deepEqual(body.view.camera.position, [9, 8, 7]);
  assert.equal(body.view.options.showEdges, true);
  assert.equal(body.model, null);
});

test("taken out: the focus goes on, and it is named nowhere in what is sent", async () => {
  await act(async () => useScopeStore.setState({ current: TEAM }));
  list("frames/portal.glb", "frames/truss.glb");
  await show("frames/truss.glb", "frames/portal.glb");
  useViewerHistoryStore.setState({ past: [{ label: "load portal.glb" }, { label: "hide truss.glb" }] } as never);
  useConsoleLogStore.setState({ entries: [{ id: 1, t: 1, level: "error", text: "GET https://h.example/scopes/project:p1/blobs/frames%2Fportal.glb failed" }] as never });
  await openPanel();
  await act(async () =>
    draft().set({
      images: [{ dataUrl: "data:image/png;base64,AAAA", name: "a.png", bytes: 3 }],
      trace: {
        format: "ada.viewer/feedback-trace@1", started_at: "", duration_ms: 1, truncated: false, env: {}, device: {},
        scene: { models: [{ kind: "stored", path: "frames/portal.glb", scope: "project:p1" }] },
        events: [{ t: 0, kind: "model", sources: ["frames/portal.glb"] }, { t: 1, kind: "console", level: "warn", message: "Portal.glb is large" }],
      },
    }),
  );
  await click("[data-feedback-about-line]");
  assert.equal(all("[data-feedback-pictures]").length, 0);
  await click('[data-take-out="0"]');
  assert.equal(line(), "Model: truss.glb, with the view");
  assert.equal(focused(), one('[data-take-out="0"]'));
  assert.ok(one("[data-feedback-about]").textContent.includes("portal.glb taken out"));
  assert.equal(all("[data-feedback-pictures]").length, 1);
  const body = await send();
  assert.ok(!/portal/i.test(JSON.stringify(body)), JSON.stringify(body));
  assert.deepEqual(body.models.map((m: { path: string }) => m.path), ["frames/truss.glb"]);
  assert.deepEqual(body.trail.map((t: { label: string }) => t.label), ["load [model]", "hide truss.glb"]);
  assert.equal(draft().about, null, "the next item follows what is open again");
});

test("the last one taken out leads to choosing; Use what is open goes back", async () => {
  await show("parts/bracket.glb");
  await openPanel();
  await click("[data-feedback-about-line]");
  await click('[data-take-out="0"]');
  assert.equal(line(), "No model");
  assert.equal(focused(), one("[data-add-file]"));
  await click("[data-follow]");
  assert.equal(line(), "Model: bracket.glb, with the view");
  assert.equal(draft().about, null);
  assert.ok(one("[data-feedback-about-body]").contains(focused()));
});

test("the view is sent only with a model that is open, and the opened line says why when it isn't", async () => {
  const useList = async (to: { models: object[]; out: object[] }) => act(async () => draft().set({ about: { ...to, leaveOut: false } as never }));
  const [mine, closed2] = [{ kind: "stored", path: "parts/bracket.glb", scope: "user:me" }, { kind: "stored", path: "frames/portal.glb", scope: "project:p1" }];
  const reason = () => all("[data-no-view]").map((e) => e.textContent);
  expectLinkedFile({ file: "parts/bracket.glb", scope: "user:me" });
  await show("parts/bracket.glb");
  linkedFileSettled();
  await openPanel();
  await click("[data-feedback-about-line]");
  for (const [to, words, why] of [
    [{ models: [closed2], out: [mine] }, "Model: portal.glb", ["The view isn't sent: this file isn't open."]],
    [{ models: [], out: [mine] }, "No model", ["The view isn't sent: no model is chosen."]],
    [{ models: [closed2, mine], out: [] }, "Model: portal.glb and 1 more, with the view", []],
  ] as const) {
    await useList(to as never);
    assert.equal(line(), words);
    assert.deepEqual(reason(), why);
    assert.equal(one("[data-feedback-view]").textContent.includes("Camera"), !why.length);
    posts = [];
    const body = await send();
    assert.equal("view" in body, !why.length, words);
    await act(async () => useFeedbackSend.setState({ state: { phase: "idle" } }));
    await settle();
    if (!all("[data-feedback-about-body]").length) await click("[data-feedback-about-line]");
  }
});

test("left out: neither model nor view is sent, the screen is and the line says so, and there is a way back", async () => {
  await show("parts/bracket.glb");
  useViewerHistoryStore.setState({ past: [{ label: "load bracket.glb" }] } as never);
  await openPanel();
  await click("[data-feedback-about-line]");
  await click("[data-leave-out]");
  assert.equal(line(), "Model and view left out");
  assert.equal(focused(), one("[data-put-back]"));
  await act(async () => useWebGpuAdapter.setState({ label: "made-up card" }));
  assert.equal(one("[data-feedback-view]").textContent, "Sent with every report:EngineWebGPUGraphics cardmade-up cardPixel ratio2Window390 × 844");
  await click("[data-put-back]");
  assert.equal(line(), "Model: bracket.glb, with the view");
  assert.equal(focused(), one("[data-leave-out]"));
  await click("[data-leave-out]");
  const body = await send();
  assert.ok(!/bracket/i.test(JSON.stringify(body)));
  assert.ok(!("view" in body) && body.models.length === 0 && body.model === null);
  assert.deepEqual([body.env.renderer, body.env.gpu, body.env.viewport], ["webgpu", "made-up card", { width: 390, height: 844, dpr: 2 }]);
});

test("another file: a scope, a search, a pick; Escape closes the picker and not the panel", async () => {
  await show("parts/bracket.glb");
  await openPanel();
  await click("[data-feedback-about-line]");
  await click('[data-change-file="0"]');
  assert.equal(focused(), one("[data-picker-search]"));
  assert.deepEqual(all("[data-picker-file]").map((e) => e.textContent), ["parts/bracket.glb"], "only what a viewer opens");
  await fire(one("[data-feedback-picker]"), "onKeyDown", { key: "Escape" });
  assert.equal(all("[data-feedback-picker]").length, 0);
  assert.deepEqual([closed, focused()], [0, one('[data-change-file="0"]')]);

  await click('[data-change-file="0"]');
  await fire(one("[data-picker-scope]"), "onChange", { target: { value: "project:p1" } });
  await settle();
  assert.equal(all("[data-picker-file]").length, 2);
  await fire(one("[data-picker-search]"), "onChange", { target: { value: "TRUSS frames" } });
  await click("[data-picker-file]");
  assert.equal(line(), "Model: truss.glb");
  assert.equal(focused(), one('[data-change-file="0"]'));
  const body = await send();
  assert.deepEqual(body.models, [{ kind: "stored", path: "frames/truss.glb", scope: "project:p1", claimed: { size: 30 } }]);
  assert.ok(!/bracket/i.test(JSON.stringify(body)), "the one it replaced is not named");
});

test("a scope that can't be listed says so", async () => {
  files.listFiles = async () => { throw new Error("raw server text"); };
  await openPanel();
  await click("[data-feedback-about-line]");
  await click("[data-add-file]");
  const said = one("[data-feedback-picker]").textContent;
  assert.ok(said.includes("could not be listed") && !said.includes("raw server text"));
});

test("the choice is part of the draft and comes back after a reload", async () => {
  const cells = new Map<string, unknown>();
  const backend = {
    get: async (k: string) => cells.get(k),
    write: async (v: Record<string, unknown>) => Object.entries(v).forEach(([k, x]) => (x === undefined ? cells.delete(k) : cells.set(k, structuredClone(x)))),
  };
  const page = async () => {
    const store = createDraftStore();
    const keeper = createDraftKeeper(store, backend as never, 1);
    await keeper.setOwner("s|u1");
    return { store, keeper };
  };
  const about = { models: [], out: [{ kind: "stored" as const, path: "parts/bracket.glb", scope: "user:me" }], leaveOut: true };
  const a = await page();
  // Nothing else in it: still kept, or a reload would send what was taken out.
  a.store.getState().set({ about });
  await a.keeper.flush();
  const b = await page();
  assert.deepEqual(b.store.getState().about, about);
  b.store.getState().reset();
  await b.keeper.flush();
  assert.equal(cells.size, 0);
});
