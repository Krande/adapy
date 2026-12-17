// The Feedback button in the classic top bar: absent (no DOM at all) unless the server offers the
// panel, then pinned at the bar's end, labelled, opening the panel and pressed while it is open,
// with the recording dot while a recording runs; the palette's Feedback command offered once the
// config is read, and the panel mounted in a layout without menus.
//
// The real classic top bar, mounted with react-dom/client over fixtures/miniDom.

import assert from "node:assert/strict";
import { afterEach, test } from "node:test";

const dom = await import("../fixtures/miniDom");
await import("../fixtures/panelRealm");

const React = (await import("react")).default;
const { act } = await import("react");
const { createRoot } = await import("react-dom/client");
const { LayoutHost } = await import("@/layout/LayoutHost");
const { AdaViewerProvider } = await import("@/state/AdaViewerContext");
const { ClassicToolbar } = await import("@/layout/presets/classicToolbar");
const { CLASSIC_PRESET_ID, CLASSIC_ZONES } = await import("@/layout/layout");
const { emptyLayoutDoc } = await import("@/layout/reducers");
const { corePanelEnv, registerCorePanels } = await import("@/layout/corePanels");
const { PALETTE_DIALOGS } = await import("@/layout/ComposedLayout");
const { closeCoreDialog, currentCoreDialog } = await import("@/layout/coreDialogs");
const C = await import("@/layout/commands");
const { registerCoreCommands } = await import("@/layout/coreCommands");
const { CORE_COMMAND_IDS: ID } = await import("@/layout/coreCommandIds");
const { useFeedbackConfig } = await import("@/utils/feedback/draftStore");
const { setRecordingState } = await import("@/utils/feedback/recordingState");
type MiniNode = import("../fixtures/miniDom").MiniNode;

registerCorePanels();

const win = globalThis.window as unknown as { COMMS_MODE?: string };
const realFetch = globalThis.fetch;
let served: { enabled: boolean } = { enabled: false };
let fetched = 0;
globalThis.fetch = (async (url: unknown) => {
  if (String(url).includes("/feedback/config")) {
    fetched++;
    return new Response(JSON.stringify(served), { status: 200, headers: { "Content-Type": "application/json" } });
  }
  return realFetch(url as RequestInfo);
}) as typeof fetch;

let root: ReturnType<typeof createRoot> | null = null;
let host: MiniNode | null = null;

const flush = () =>
  act(async () => {
    for (let i = 0; i < 5; i++) await new Promise((r) => setTimeout(r, 0));
  });

/** The classic top bar alone, in the classic preset's layout host. */
async function mountToolbar(mode: "rest" | "ws", enabled: boolean): Promise<MiniNode> {
  win.COMMS_MODE = mode === "rest" ? "rest" : undefined;
  served = { enabled };
  useFeedbackConfig.setState({ config: null });
  // The classic preset's id, its frame only the top bar.
  const preset = {
    id: CLASSIC_PRESET_ID,
    label: "Classic",
    zones: [{ id: CLASSIC_ZONES.menuColumn, kind: "stack" as const, label: "Menu" }],
    defaults: () => emptyLayoutDoc(CLASSIC_PRESET_ID, []),
    frame: () => Promise.resolve({ default: ClassicToolbar }),
  };
  host = (globalThis.document as unknown as { createElement(t: string): MiniNode }).createElement("div");
  root = createRoot(host as unknown as Element);
  await act(async () => root!.render(React.createElement(AdaViewerProvider, null, React.createElement(LayoutHost, { preset, env: corePanelEnv() }))));
  await flush();
  return host;
}

const find = (pred: (n: MiniNode) => boolean, n: MiniNode | null = host): MiniNode | null => {
  for (const c of n?.childNodes ?? []) {
    if (pred(c)) return c;
    const f = find(pred, c);
    if (f) return f;
  }
  return null;
};
const attr = (n: MiniNode, k: string) => (n as unknown as { getAttribute(k: string): string | null }).getAttribute(k);
const button = () => find((n) => n.nodeType === 1 && attr(n, "data-testid") === "classic-feedback");
const toolbar = (): MiniNode => find((n) => n.nodeType === 1 && attr(n, "data-toolbar-scroll") !== null)!.parentNode!;
/** The bar's shape: each child's tag and identifying attributes. */
const shape = (n: MiniNode): string =>
  n.childNodes
    .filter((c) => c.nodeType === 1)
    .map((c) => `${c.nodeName}[${["data-toolbar-button", "data-toolbar-scroll", "data-feedback-button"].map((k) => attr(c, k) ?? "").join(",")}]`)
    .join(" ");
const click = (el: MiniNode) => {
  const key = Object.keys(el).find((k) => k.startsWith("__reactProps$"))!;
  (el as unknown as Record<string, { onClick: () => void }>)[key].onClick();
};

afterEach(async () => {
  await act(async () => root?.unmount());
  root = null;
  host = null;
  closeCoreDialog();
  setRecordingState({ active: false });
  win.COMMS_MODE = undefined;
});

test("no button, and the bar as before, while feedback is off or outside REST mode", async () => {
  fetched = 0;
  await mountToolbar("ws", true);
  assert.equal(button(), null, "WS mode: never offered");
  assert.equal(find((n) => n.nodeType === 1 && attr(n, "data-feedback-button") !== null), null);
  assert.equal(fetched, 0, "nothing asked of a server outside REST mode");
  await act(async () => root!.unmount());

  fetched = 0;
  await mountToolbar("rest", false);
  assert.ok(fetched >= 1, "the config is read in REST mode");
  assert.equal(useFeedbackConfig.getState().config?.enabled, false);
  assert.equal(button(), null, "switched off by the admin: no button");
  const off = shape(toolbar());
  await act(async () => root!.unmount());

  // Switched on, the button is the one difference in the bar.
  await mountToolbar("rest", true);
  const on = shape(toolbar());
  assert.notEqual(on, off);
  assert.equal(on.replace(/ BUTTON\[,,\]/, ""), off, "no extra DOM while it is off");
});

test("offered: a labelled button pinned at the bar's end, beside the status menu, opening the panel", async () => {
  await mountToolbar("rest", true);
  const b = button();
  assert.ok(b, "the button is drawn");
  assert.equal(attr(b!, "aria-label"), "Send feedback");
  assert.equal(attr(b!, "title"), "Send feedback, or see the status of what you sent");
  assert.notEqual(attr(b!, "data-feedback-button"), null);
  assert.match(b!.textContent, /Feedback/);
  assert.equal(attr(b!, "aria-pressed"), "false");
  // Outside the scrolling row, a direct child of the bar after it.
  const bar = toolbar();
  assert.equal(b!.parentNode, bar, "pinned, not in the scrolling row");
  const kids = bar.childNodes.filter((c) => c.nodeType === 1);
  const scroll = kids.findIndex((c) => attr(c, "data-toolbar-scroll") !== null);
  assert.ok(kids.indexOf(b!) > scroll, "at the end of the bar");

  await act(async () => click(b!));
  assert.equal(currentCoreDialog()?.kind, "feedback", "opens the Feedback panel");
  assert.equal(attr(button()!, "aria-pressed"), "true", "pressed while the panel is open");
  assert.ok(PALETTE_DIALOGS.includes("feedback" as never), "the layout without menus mounts the panel");
  assert.ok(PALETTE_DIALOGS.includes("report-issue" as never), "and the report its command falls back to");
});

test("the recording dot pulses on the button while a recording runs", async () => {
  await mountToolbar("rest", true);
  const dot = () => find((n) => n.nodeType === 1 && attr(n, "data-recording-dot") !== null, button());
  assert.equal(dot(), null);
  await act(async () => setRecordingState({ active: true }));
  assert.ok(dot(), "the dot shows while recording");
  assert.match(attr(dot()!, "class") ?? "", /animate-pulse/);
  await act(async () => setRecordingState({ active: false }));
  assert.equal(dot(), null);
});

test("the palette offers Feedback in classic once the config says it is on", async () => {
  C.resetCommands();
  registerCoreCommands();
  const offered = () => C.listCommands().some((c) => c.id === ID.feedback);
  useFeedbackConfig.setState({ config: null });
  assert.equal(offered(), false, "hidden until the config is read");
  await mountToolbar("rest", true);
  assert.equal(offered(), true);
  C.resetCommands();
});
