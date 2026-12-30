// Opening the viewer draws its layout without a Suspense fallback on the way: the entry has loaded the
// parts (`@/firstPicture`), and nothing between the page's root and the 3D view suspends. Each such
// fallback holds the view back for up to 300 ms.
//
// The real root, layouts and panels over a minimal DOM; the 3D canvas is stood in for (WebGL).

import assert from "node:assert/strict";
import { register } from "node:module";
import { test } from "node:test";

register(
  "data:text/javascript," +
    encodeURIComponent(`
export async function load(url, context, next) {
  if (/components\\/viewer\\/CanvasWrapper\\.tsx$/.test(url))
    return { format: "module", shortCircuit: true, source: "import React from 'react'; export default function CanvasWrapper() { return React.createElement('div', {'data-canvas-stand-in': ''}); }" };
  return next(url, context);
}
`),
);

// React tells the developer tools of every commit: the only place a fallback of a boundary inside the
// viewer can be seen from. Before react-dom loads.
type Fiber = { tag: number; memoizedState: unknown; child: Fiber | null; sibling: Fiber | null };
const SUSPENSE = 13;
let fallbackCommits = 0;
let commits = 0;
function showsFallback(root: Fiber): boolean {
  const todo: (Fiber | null)[] = [root];
  while (todo.length) {
    const f = todo.pop();
    if (!f) continue;
    if (f.tag === SUSPENSE && f.memoizedState !== null) return true;
    todo.push(f.sibling, f.child);
  }
  return false;
}
(globalThis as Record<string, unknown>).__REACT_DEVTOOLS_GLOBAL_HOOK__ = {
  supportsFiber: true,
  renderers: new Map(),
  inject: () => 1,
  checkDCE() {},
  onScheduleFiberRoot() {},
  onCommitFiberUnmount() {},
  onPostCommitFiberRoot() {},
  onCommitFiberRoot(_id: number, root: { current: Fiber }) {
    commits++;
    if (showsFallback(root.current)) fallbackCommits++;
  },
};

const dom = await import("../fixtures/miniDom");
await import("../fixtures/panelRealm");
{
  const g = globalThis as Record<string, unknown>;
  g.ResizeObserver ??= class { observe() {} unobserve() {} disconnect() {} };
  g.getComputedStyle ??= (dom.miniDocument as unknown as { defaultView: { getComputedStyle: unknown } }).defaultView.getComputedStyle;
  g.MutationObserver ??= class { observe() {} disconnect() {} takeRecords() { return []; } };
  Object.defineProperty(dom.MiniElement.prototype, "children", {
    configurable: true,
    get(this: InstanceType<typeof dom.MiniElement>) {
      return this.childNodes.filter((n) => n instanceof dom.MiniElement);
    },
  });
}

const React = (await import("react")).default;
const { act } = await import("react");
const { createRoot } = await import("react-dom/client");
const { registerCoreUiShell } = await import("@/plugins/coreUiShell");
const { registerDesktopUiShell } = await import("@/layout/desktop/desktopShell");
const { default: UiShellHost } = await import("@/plugins/UiShellHost");
const Parts = await import("@/layout/firstPictureParts");
const { WANTED_WAIT_MS, firstPictureParts, loadFirstPicture } = await import("@/firstPicture");
const { resetStartupPreset } = await import("@/layout/presets/presetFlag");
const { registerCommand, unregisterCommand, commandsOwnedBy } = await import("@/layout/commands");
const { registerUiShell, resetUiShells, setActiveUiShell, setUiShellSwitchHost } = await import("@/plugins/uiShells");
const { usePerfStore } = await import("@/state/perfStore");

function openAt(href: string): void {
  dom.setLocation(href);
  resetStartupPreset();
  resetUiShells();
  registerCoreUiShell();
  registerDesktopUiShell();
}

/** Opens the page at `href` as the entry does; the canvas stand-in and what each commit showed. */
async function open(href: string) {
  openAt(href);
  await loadFirstPicture();
  const el = dom.container();
  const root = createRoot(el as unknown as Element);
  commits = fallbackCommits = 0;
  await act(async () => root.render(React.createElement(UiShellHost)));
  const shown = () => el.querySelector("[data-canvas-stand-in]") !== null;
  for (let i = 0; i < 100 && !shown(); i++) await act(async () => new Promise((r) => setTimeout(r, 5)));
  return { el, shown: shown(), unmount: () => act(async () => root.unmount()) };
}

test("a React.lazy part is seen as a fallback, even with its module loaded", async () => {
  const module = Promise.resolve({ default: () => null });
  await module;
  const root = createRoot(dom.container() as unknown as Element);
  fallbackCommits = 0;
  const Lazy = React.lazy(() => module);
  await act(async () => root.render(React.createElement(React.Suspense, { fallback: null }, React.createElement(Lazy))));
  assert.ok(fallbackCommits > 0);
  await act(async () => root.unmount());
});

for (const [name, href, own] of [
  ["Classic", "http://localhost/", null],
  ["Minimal", "http://localhost/?preset=minimal", "[data-minimal-preset]"],
  ["the Desktop UI", "http://localhost/?ui=desktop", null],
] as const) {
  test(`opening ${name} shows no Suspense fallback`, async () => {
    const page = await open(href);
    try {
      assert.equal(page.shown, true, "the 3D view is mounted");
      assert.equal(page.el.querySelector("[data-minimal-preset]") !== null, own !== null, "in the layout asked for");
      assert.ok(commits > 0);
      assert.equal(fallbackCommits, 0);
    } finally {
      await page.unmount();
    }
  });
}

test("what a shell's chrome registers as it loads early goes with the shell; what its plugin had before stays", async () => {
  openAt("http://localhost/?ui=t-own");
  const had = { id: "t:before", label: "Before", run() {} };
  registerCommand(had, "t");
  let loads = 0;
  registerUiShell(
    {
      id: "t-own",
      label: "Own",
      chrome: {
        header: async () => {
          loads++;
          registerCommand({ id: "t:chrome", label: "Chrome", run() {} }, "t");
          return { default: () => React.createElement("header", { "data-own-header": "" }) };
        },
      },
    },
    "t",
  );
  await loadFirstPicture();
  const ids = () => commandsOwnedBy("t").map((c) => c.id);
  assert.deepEqual(ids(), ["t:before", "t:chrome"]);
  const el = dom.container();
  const root = createRoot(el as unknown as Element);
  fallbackCommits = 0;
  await act(async () => root.render(React.createElement(UiShellHost)));
  assert.equal(el.querySelector("[data-own-header]") !== null, true);
  assert.equal(fallbackCommits, 0);
  assert.equal(loads, 1);
  await act(async () => root.unmount());
  assert.deepEqual(ids(), ["t:before"]);
  unregisterCommand("t:before");
});

const pause = (ms: number) => act(async () => new Promise((r) => setTimeout(r, ms)));
const has = (el: InstanceType<typeof dom.MiniElement>, attr: string) => el.querySelectorAll(`[${attr}]`).length;

/** The page of shell `t-own` as the entry opens it, over `register`; and how long it was kept back. */
async function openOwn(register: () => void) {
  openAt("http://localhost/?ui=t-own");
  register();
  const from = performance.now();
  await loadFirstPicture();
  const waited = performance.now() - from;
  const el = dom.container();
  const root = createRoot(el as unknown as Element);
  await act(async () => root.render(React.createElement(UiShellHost)));
  for (let i = 0; i < 100 && !has(el, "data-canvas-stand-in"); i++) await pause(5);
  return { el, root, waited };
}

test("a shell's header that never loads leaves its strip empty, and the view is drawn", async () => {
  const { el, root, waited } = await openOwn(() =>
    registerUiShell({ id: "t-own", label: "Own", chrome: { header: () => new Promise(() => {}) } }, "t"),
  );
  assert.equal(has(el, "data-canvas-stand-in"), 1);
  assert.ok(waited >= WANTED_WAIT_MS - 20, `kept back ${waited} ms`);
  await act(async () => root.unmount());
});

for (const [what, part, href, backend] of [
  ["status bar", Parts.StatusBarPart, "http://localhost/?ui=desktop", "three"],
  ["three.js-free viewport", Parts.NativeViewportPart, "http://localhost/", "adacpp-native"],
] as const) {
  test(`a ${what} whose file never comes does not keep the page blank`, async () => {
    const { load } = part;
    const { renderBackend } = usePerfStore.getState();
    let timer: ReturnType<typeof setTimeout> | undefined;
    part.load = () => new Promise(() => {});
    usePerfStore.setState({ renderBackend: backend });
    try {
      openAt(href);
      const late = new Promise<boolean>((done) => (timer = setTimeout(done, WANTED_WAIT_MS + 5000, false)));
      assert.equal(await Promise.race([loadFirstPicture().then(() => true), late]), true, "the page is drawn");
    } finally {
      clearTimeout(timer);
      part.load = load;
      usePerfStore.setState({ renderBackend });
    }
  });
}

test("a shell's header that is late appears when it is there: once, loaded once, and what it registers goes with the shell", async () => {
  let loads = 0;
  let mounts = 0;
  let arrive = () => {};
  const Header = () => {
    React.useEffect(() => void mounts++, []);
    return React.createElement("header", { "data-own-header": "" });
  };
  const header = async () => {
    loads++;
    await new Promise<void>((r) => (arrive = r));
    registerCommand({ id: "t:chrome", label: "Chrome", run() {} }, "t");
    return { default: Header };
  };
  registerCommand({ id: "t:before", label: "Before", run() {} }, "t");
  const { el, root } = await openOwn(() => registerUiShell({ id: "t-own", label: "Own", chrome: { header } }, "t"));
  const ids = () => commandsOwnedBy("t").map((c) => c.id);
  assert.equal(has(el, "data-canvas-stand-in"), 1);
  assert.equal(has(el, "data-own-header"), 0);
  arrive();
  // Past React's own wait between two fallbacks.
  for (let i = 0; i < 100 && !has(el, "data-own-header"); i++) await pause(10);
  assert.deepEqual([has(el, "data-own-header"), mounts, loads], [1, 1, 1]);
  assert.deepEqual(ids(), ["t:before", "t:chrome"]);
  // Away and back, in place: the header that has loaded by now is drawn again, not loaded again.
  await act(async () => setActiveUiShell("core"));
  assert.equal(has(el, "data-own-header"), 0);
  assert.deepEqual(ids(), ["t:before"]);
  await act(async () => setActiveUiShell("t-own"));
  assert.deepEqual([has(el, "data-own-header"), loads], [1, 1]);
  assert.deepEqual(ids(), ["t:before", "t:chrome"]);
  await act(async () => root.unmount());
  unregisterCommand("t:before");
});

/** `run` without its expected console errors, which it returns. */
async function errorsOf(run: () => Promise<void>): Promise<string[]> {
  const { error } = console;
  const said: string[] = [];
  console.error = (...a: unknown[]) => void said.push(a.map(String).join(" "));
  try {
    await run();
  } finally {
    console.error = error;
  }
  return said;
}

test("a shell's header that failed to load is loaded again the next time the shell comes up", async () => {
  let loads = 0;
  const header = async () => {
    if (++loads === 1) throw new Error("no such file");
    return { default: () => React.createElement("header", { "data-own-header": "" }) };
  };
  await errorsOf(async () => {
    const { el, root } = await openOwn(() => registerUiShell({ id: "t-own", label: "Own", chrome: { header } }, "t"));
    assert.deepEqual([has(el, "data-canvas-stand-in"), has(el, "data-own-header"), loads], [1, 0, 1]);
    await act(async () => setActiveUiShell("core"));
    await act(async () => setActiveUiShell("t-own"));
    for (let i = 0; i < 100 && !has(el, "data-own-header"); i++) await pause(10);
    assert.deepEqual([has(el, "data-own-header"), loads], [1, 2]);
    await act(async () => root.unmount());
  });
});

test("a shell with a root of its own that failed to load shows core, and is loaded again on the next switch to it", async () => {
  let loads = 0;
  const load = async () => {
    if (++loads === 1) throw new Error("no such file");
    return { default: () => React.createElement("main", { "data-own-root": "" }) };
  };
  const said = await errorsOf(async () => {
    const { el, root } = await openOwn(() => registerUiShell({ id: "t-own", label: "Own", load }, "t"));
    assert.deepEqual([has(el, "data-canvas-stand-in"), has(el, "data-own-root"), loads], [1, 0, 1]);
    // A page switches to and from such a shell by a reload; here the host takes it.
    const inPlace = () => setUiShellSwitchHost(() => true);
    inPlace();
    await act(async () => setActiveUiShell("core"));
    assert.equal(has(el, "data-canvas-stand-in"), 1);
    inPlace();
    await act(async () => setActiveUiShell("t-own"));
    for (let i = 0; i < 100 && !has(el, "data-own-root"); i++) await pause(10);
    assert.deepEqual([has(el, "data-own-root"), loads], [1, 2]);
    await act(async () => root.unmount());
  });
  assert.equal(said.filter((s) => s.includes("failed to load; falling back to core")).length, 1);
});

test("only what the page, the shell, the layout and the viewport in use need is loaded early", () => {
  const P = Parts;
  const page = [P.CoreShellRootPart, P.ComposedLayoutPart];
  const at = (href: string) => {
    openAt(href);
    return firstPictureParts().needed;
  };
  assert.deepEqual(at("http://localhost/"), [...page, P.ClassicLayoutPart, P.ModeSceneScopePart]);
  assert.deepEqual(at("http://localhost/?preset=minimal"), [...page, P.MinimalLayoutPart, P.ModeSceneScopePart]);
  assert.equal(firstPictureParts().wanted.length, 0);
  assert.deepEqual(at("http://localhost/?ui=desktop"), [...page, P.ClassicLayoutPart, P.ModeSceneScopePart]);
  assert.equal(firstPictureParts().wanted[0], P.StatusBarPart);
  assert.equal(firstPictureParts().wanted.length, 2, "and the shell's header");
  assert.deepEqual(at("http://localhost/?popout=core.objectInfo"), []);
  assert.deepEqual(at("http://localhost/?simfollow=a"), []);
  const { renderBackend } = usePerfStore.getState();
  usePerfStore.setState({ renderBackend: "adacpp-native" });
  try {
    at("http://localhost/");
    assert.deepEqual(firstPictureParts().wanted, [P.NativeViewportPart]);
  } finally {
    usePerfStore.setState({ renderBackend });
  }
  window.COMMS_MODE = "rest";
  try {
    assert.equal(at("http://localhost/").includes(P.AuthGatePart), true);
    for (const path of ["convert", "admin", "auth/callback"]) assert.deepEqual(at(`http://localhost/${path}`), []);
  } finally {
    delete window.COMMS_MODE;
  }
});
