// The opt-in Minimal preset: the flag that picks it (and leaves the classic UI alone without it),
// its element list, and the preset mounted for real over a minimal DOM -- the rail, the empty
// state, the selection bar, the chips, one sheet at a time, and a phone's tab bar.
//
// The 3D canvas is stood in for (it needs WebGL): everything around it is the real UI.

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

const dom = await import("../fixtures/miniDom");
await import("../fixtures/panelRealm");

// What the mini DOM leaves out and the real UI reaches for: a selector list (the zone keys ask
// whether a menu is open), and a ResizeObserver (the panels measure themselves).
{
  const doc = dom.miniDocument as unknown as { querySelector(sel: string): unknown };
  const one = doc.querySelector.bind(doc);
  doc.querySelector = (sel: string) => {
    for (const part of sel.split(",")) {
      // Attributes only: a class selector finds nothing here.
      if (part.trim().startsWith(".")) continue;
      const hit = one(part.trim());
      if (hit) return hit;
    }
    return null;
  };
  // A dialog's focus trap looks for what can take the focus with a selector the mini DOM cannot
  // read: it finds nothing, as on a page with nothing focusable.
  const proto = dom.MiniElement.prototype as unknown as { querySelectorAll(sel: string): unknown[] };
  // The tree drawer measures its header's children.
  Object.defineProperty(dom.MiniElement.prototype, "children", {
    configurable: true,
    get(this: InstanceType<typeof dom.MiniElement>) {
      return this.childNodes.filter((n) => n instanceof dom.MiniElement);
    },
  });
  const all = proto.querySelectorAll;
  proto.querySelectorAll = function (this: unknown, sel: string) {
    try {
      return all.call(this, sel);
    } catch {
      return [];
    }
  };
  const g = globalThis as Record<string, unknown>;
  g.ResizeObserver ??= class { observe() {} unobserve() {} disconnect() {} };
  g.getComputedStyle ??= (dom.miniDocument as unknown as {defaultView: {getComputedStyle: unknown}}).defaultView.getComputedStyle;
  g.MutationObserver ??= class { observe() {} disconnect() {} takeRecords() { return []; } };
}

const { menuHoldsEscape } = await import("@/components/common/menuEscape");
const React = (await import("react")).default;
const { act } = await import("react");
const { createRoot } = await import("react-dom/client");
const F = await import("@/layout/presets/presetFlag");
const E = await import("@/layout/presets/minimal/elements");
const { CORE_COMMAND_IDS } = await import("@/layout/coreCommandIds");
const { CORE_PANEL_IDS } = await import("@/layout/corePanelIds");
const { default: LayoutRoot } = await import("@/layout/LayoutRoot");
const { default: ClassicLayout } = await import("@/layout/presets/classic");
const { ClassicLayoutPart, MinimalLayoutPart } = await import("@/layout/firstPictureParts");
// The page loads the layout before it renders (`@/firstPicture`), so no test here waits for one to load.
await Promise.all([ClassicLayoutPart.load(), MinimalLayoutPart.load()]);
const { layoutStore, memoryLayoutPersistence } = await import("@/layout/layoutStore");
const { AdaViewerProvider } = await import("@/state/AdaViewerContext");
const { registerCoreCommands } = await import("@/layout/coreCommands");
const { isPanelOpen, hide, reveal } = await import("@/layout/reveal");
const { setActiveViewport } = await import("@/viewport/api/viewportApi");
const { useSectionStore } = await import("@/state/sectionStore");
const { useSceneFrameStore } = await import("@/state/sceneFrameStore");
const { useObjectInfoStore } = await import("@/state/objectInfoStore");
const { useTreeViewStore } = await import("@/state/treeViewStore");
const { useMeasureStore } = await import("@/state/measureStore");
const { useEmptyCardStore } = await import("@/layout/presets/minimal/emptyCardStore");

await layoutStore.getState().hydrate(memoryLayoutPersistence());
registerCoreCommands();

type El = InstanceType<typeof dom.MiniElement>;

// A test asserts that an element is gone with a boolean (`=== null, true`), never with the element
// itself: a failing assertion prints both sides, and an element links to the whole page.

/** The element as markup, attributes in the order React set them. */
function markup(n: InstanceType<typeof dom.MiniNode>): string {
  if (n.nodeType === 3) return n.nodeValue ?? "";
  if (!(n instanceof dom.MiniElement)) return n.childNodes.map(markup).join("");
  const tag = n.tagName.toLowerCase();
  const attrs = [...n.attributes].map(([k, v]) => ` ${k}="${v}"`).join("");
  return `<${tag}${attrs}>${n.childNodes.map(markup).join("")}</${tag}>`;
}

const text = (n: InstanceType<typeof dom.MiniNode>): string => (n.nodeType === 3 ? (n.nodeValue ?? "") : n.childNodes.map(text).join(""));

const settle = () =>
  act(async () => {
    for (let i = 0; i < 30; i++) await new Promise((r) => setTimeout(r, 5));
  });

/** Settle until `ready()`: for what rests on a module loaded when it is first needed, which takes as long as it takes. */
async function until(ready: () => boolean, what: string): Promise<void> {
  for (let i = 0; i < 100 && !ready(); i++) await settle();
  assert.ok(ready(), what);
}

/** The projects of the active scope are read, or could not be. */
async function projectsRead(): Promise<void> {
  const { useAssetBrowserStore } = await import("@/state/assetBrowserStore");
  const { useScopeStore, scopeUrlPart } = await import("@/state/scopeStore");
  await until(() => {
    const s = useAssetBrowserStore.getState();
    return s.scope === scopeUrlPart(useScopeStore.getState().current) && !s.indexLoading && (s.collections !== null || s.indexError !== null);
  }, "the projects are read");
}

/** Escape, pressed on the page (or in `target`). */
async function escape(target?: unknown): Promise<void> {
  await act(async () => void dom.pressKey("Escape", {}, target ?? dom.miniDocument.body));
  await settle();
}

/** Mount the layout root at `href`, as a fresh page would read its flag. */
async function mountAt(href: string, node: React.ReactNode = React.createElement(LayoutRoot)) {
  dom.setLocation(href);
  F.resetStartupPreset();
  const el = dom.container();
  const root = createRoot(el as unknown as Element);
  await act(async () => root.render(React.createElement(AdaViewerProvider, null, node)));
  await settle();
  return {
    el,
    find: (testid: string) => el.querySelector(`[data-testid="${testid}"]`),
    unmount: async () => {
      await act(async () => root.unmount());
      el.remove();
    },
  };
}

/** Press a button as a click would: its React `onClick`. One call is one click of a walkthrough. */
let clicks = 0;
async function press(el: El | null, what = "button"): Promise<void> {
  assert.ok(el, `${what} is on screen`);
  const key = Object.keys(el!).find((k) => k.startsWith("__reactProps"));
  const props = (el as unknown as Record<string, {onClick?: (e: unknown) => void; disabled?: boolean}>)[key!];
  assert.ok(props?.onClick, `${what} can be pressed`);
  assert.notEqual(props.disabled, true, `${what} is enabled`);
  clicks++;
  await act(async () => props.onClick!({ preventDefault() {}, stopPropagation() {} }));
  await settle();
}

/** Anything, every call of which does nothing and answers the same. */
const noop: unknown = new Proxy(function () {}, { get: (_t, k) => (k === "then" ? undefined : noop), apply: () => noop });

/** A viewport with one object to select: what the selection bar, the chips and the commands read. */
function standInViewport() {
  let selected: { model: string; id: string }[] = [];
  let token = 0;
  let hidden = new Set<string>();
  const listeners = new Set<() => void>();
  const calls: string[] = [];
  const changed = () => {
    token++;
    for (const l of [...listeners]) l();
  };
  const own: Record<string, unknown> = {
    kind: "three",
    unavailable: () => null,
    selectionCount: () => selected.length,
    selection: () => selected,
    selectionToken: () => token,
    onSelectionChange: (l: () => void) => {
      listeners.add(l);
      return () => listeners.delete(l);
    },
    clearSelection: () => {
      selected = [];
      changed();
    },
    hasHidden: () => hidden.size > 0,
    objectVisibility: () => (_m: string, id: string) => (hidden.has(id) ? "hidden" : "shown"),
    modelBounds: () => [0, 0, 0, 10, 4, 2],
    fitAll: () => void calls.push("fit-all"),
    fitSelection: () => void calls.push("fit-selection"),
    resetCamera: () => void calls.push("reset-camera"),
    // Pointing at the model: a click at x lands on the surface at x / 10 m (what Measure snaps to).
    surfaceAt: async (x: number, y: number) => ({ ref: null, world: [x / 10, y / 10, 0] }),
    projectToScreen: (_w: Float32Array, _n: number, out: Float32Array) => {
      out.fill(NaN);
      return { width: 100, height: 100 };
    },
    cameraPose: () => null,
    // Layers drawn over the model: taken, drawn nowhere.
    overlays: () => noop,
    billboards: () => noop,
    images: () => noop,
  };
  // No hidden count of its own: the chip counts over the Scene tree's rows for it.
  const vp = new Proxy(own, { get: (t, k) => (k in t ? t[k as string] : k === "then" || k === "hiddenCount" ? undefined : () => undefined), has: (t, k) => k in t });
  return {
    vp,
    calls,
    select(ids: string[]) {
      selected = ids.map((id) => ({ model: "m", id }));
      changed();
    },
    hide(ids: string[]) {
      hidden = new Set(ids);
      selected = [];
      changed();
    },
  };
}

function resetScene() {
  useSectionStore.setState({ planes: [], activeId: null });
  useSceneFrameStore.setState({ hasContent: false, offset: null });
  useObjectInfoStore.setState({ name: null });
  useMeasureStore.setState({ tool: null, measurements: [] });
  for (const id of [CORE_PANEL_IDS.objectInfo, CORE_PANEL_IDS.scene, CORE_PANEL_IDS.tree, CORE_PANEL_IDS.storage]) hide(id);
  useEmptyCardStore.getState().setClosed(false);
}

// ---------------------------------------------------------------------------
// The flag.
// ---------------------------------------------------------------------------

test("the flag: classic unless the URL or the stored key asks for minimal; the URL wins", () => {
  const store = (v: string | null) => ({ getItem: (k: string) => (k === F.PRESET_STORAGE_KEY ? v : null) });
  assert.equal(F.readPresetFlag("", null), "classic");
  assert.equal(F.readPresetFlag("?x=1", store(null)), "classic");
  assert.equal(F.readPresetFlag("?preset=minimal", null), "minimal");
  assert.equal(F.readPresetFlag("?preset=Minimal", null), "minimal");
  assert.equal(F.readPresetFlag("", store("minimal")), "minimal");
  assert.equal(F.readPresetFlag("?preset=classic", store("minimal")), "classic", "the URL overrides the stored choice");
  assert.equal(F.readPresetFlag("?preset=fancy", store(null)), "classic", "an unknown preset is the classic UI");
  assert.equal(F.readPresetFlag("", store("fancy")), "classic");
  const throwing = { getItem: () => { throw new Error("denied"); } };
  assert.equal(F.readPresetFlag("", throwing), "classic", "storage that cannot be read is the classic UI");
});

test("the flag is read once a page", () => {
  dom.setLocation("http://localhost/?preset=minimal");
  F.resetStartupPreset();
  assert.equal(F.startupPreset(), "minimal");
  dom.setLocation("http://localhost/");
  assert.equal(F.startupPreset(), "minimal", "a later change of the address does not switch the UI");
  F.resetStartupPreset();
  assert.equal(F.startupPreset(), "classic");
});

// ---------------------------------------------------------------------------
// The element list.
// ---------------------------------------------------------------------------

test("each element runs one core command, one core panel or one of the preset's sheets; ids are unique", () => {
  const commands = new Set<string>(Object.values(CORE_COMMAND_IDS));
  const panels = new Set<string>(Object.values(CORE_PANEL_IDS));
  const ids = E.MINIMAL_ELEMENTS.map((e) => e.id);
  assert.equal(new Set(ids).size, ids.length);
  for (const e of E.MINIMAL_ELEMENTS) {
    const targets = [e.commandId, e.panelId, e.sheet].filter(Boolean);
    assert.equal(targets.length, 1, `${e.id}: exactly one target`);
    if (e.commandId) assert.ok(commands.has(e.commandId), `${e.id}: ${e.commandId} is a core command`);
    if (e.panelId) assert.ok(panels.has(e.panelId), `${e.id}: ${e.panelId} is a core panel`);
  }
  const { tabs, more } = E.phoneTabs();
  assert.ok(tabs.length + 1 <= 5, "a phone's tab bar holds at most five, More included");
  assert.deepEqual(tabs.map((e) => e.id), ["open", "tree", "properties", "section"]);
  assert.ok(more.some((e) => e.id === "settings") && more.some((e) => e.id === "help"));
});

test("the chips' and the bar's words", () => {
  assert.equal(E.sectionChipText("X", 1.2, true), "Section: X @ 1.20 m");
  assert.equal(E.sectionChipText("Z", -3, false), "Section: Z @ -3.00 m (off)");
  assert.equal(E.selectionLabel(1, "Beam 12"), "Beam 12");
  assert.equal(E.selectionLabel(1, null), "1 selected");
  assert.equal(E.selectionLabel(4, "Beam 12"), "4 selected");
  assert.equal(E.elementTitle({ label: "Fit" }, "Shift+A"), "Fit (Shift+A)");
  assert.equal(E.elementTitle({ label: "Fit" }, null), "Fit");
});

// ---------------------------------------------------------------------------
// Without the flag: the classic UI, exactly.
// ---------------------------------------------------------------------------

test("without the flag the layout root draws the classic UI, the same DOM as the classic preset itself", async () => {
  resetScene();
  const direct = await mountAt("http://localhost/", React.createElement(ClassicLayout));
  const classic = markup(direct.el);
  await direct.unmount();
  for (const href of ["http://localhost/", "http://localhost/?preset=classic", "http://localhost/?preset=unknown"]) {
    const page = await mountAt(href);
    assert.equal(markup(page.el), classic, `${href}: the classic UI`);
    await page.unmount();
  }
  assert.match(classic, /data-toolbar-button="core:tree"/, "the classic top bar of panel toggles");
  // The classic info box keeps its Properties folded.
  useObjectInfoStore.setState({ name: "Beam 12" });
  reveal(CORE_PANEL_IDS.objectInfo);
  const opened = await mountAt("http://localhost/");
  try {
    assert.match(markup(opened.el), /aria-expanded="false" aria-controls="object-properties"/);
    assert.doesNotMatch(markup(opened.el), /id="object-properties"/);
  } finally {
    await opened.unmount();
    hide(CORE_PANEL_IDS.objectInfo);
    useObjectInfoStore.setState({ name: null });
  }
  assert.doesNotMatch(classic, /minimal-|data-minimal-preset/, "nothing of the Minimal preset");
});

// ---------------------------------------------------------------------------
// With the flag.
// ---------------------------------------------------------------------------

test("minimal: a rail of tools in place of the top bar, the empty state, nothing beside the view cube", async () => {
  resetScene();
  const page = await mountAt("http://localhost/?preset=minimal");
  try {
    const html = markup(page.el);
    assert.doesNotMatch(html, /data-toolbar-button=/, "no top bar of panel toggles");
    const rail = page.find("minimal-rail")!;
    assert.ok(rail);
    // A dark rail of its own: never the theme's panel background, which can be a pale grey.
    assert.match(rail.getAttribute("class")!, /bg-\[#111827\]/);
    assert.doesNotMatch(markup(rail), /--ada-panel-bg|--ada-panel-text/);
    for (const id of ["open", "tree", "properties", "section", "measure", "show-all", "settings", "help"]) {
      const b = page.find(`minimal-tool-${id}`);
      assert.ok(b, `rail: ${id}`);
      assert.ok(b!.getAttribute("aria-label"), `rail: ${id} has an accessible name`);
      assert.ok(b!.getAttribute("title"), `rail: ${id} has a tooltip`);
    }
    // The classic UI offers Storage and Simulations only with a server: not here.
    assert.equal(page.find("minimal-tool-storage") === null, true);
    assert.equal(page.find("minimal-tool-simulations") === null, true);
    assert.ok(page.find("minimal-open"), "the empty state's open button");
    assert.match(text(page.find("minimal-empty")!), /Ada Studio.*Open a model.*drop a file anywhere.*Keyboard shortcuts \(\?\)/);
    assert.equal(page.find("minimal-fit") === null, true, "no Fit by the view cube (Shift+A and the palette have it)");
    assert.equal(page.find("minimal-home") === null, true, "no Home by the view cube");
    assert.equal(page.find("minimal-chips") === null, true, "no chips while nothing is on");
    assert.equal(page.find("minimal-selection-bar") === null, true);
    // A model comes in: the empty state goes.
    await act(async () => useSceneFrameStore.setState({ hasContent: true }));
    await settle();
    assert.equal(page.find("minimal-empty") === null, true);
  } finally {
    await page.unmount();
  }
});

test("minimal: select, read the properties, fit the selection, and the chips -- each a click or two, one sheet at a time", async () => {
  resetScene();
  const v = standInViewport();
  const off = setActiveViewport(v.vp as never);
  const page = await mountAt("http://localhost/?preset=minimal");
  try {
    await act(async () => useSceneFrameStore.setState({ hasContent: true }));
    // A click on a part selects it (the viewport's own): the bar comes, with its name.
    await act(async () => {
      useObjectInfoStore.setState({ name: "Beam 12" });
      v.select(["7"]);
    });
    await settle();
    const bar = page.find("minimal-selection-bar");
    assert.ok(bar, "the selection bar");
    assert.match(text(bar!), /Beam 12/);
    for (const id of ["fit-selection", "hide", "isolate", "clear"]) assert.ok(page.find(`minimal-tool-${id}`), `bar: ${id}`);
    assert.match(text(page.find("minimal-chip-selected")!), /1 selected/);

    clicks = 0;
    await press(page.find("minimal-properties"), "Object info");
    assert.equal(isPanelOpen(CORE_PANEL_IDS.objectInfo), true, "one click on the bar: the properties are open");
    assert.equal(clicks, 1);
    // ...and their list is unfolded: a click on the part and one more, and the properties are there.
    assert.match(markup(page.el), /aria-expanded="true" aria-controls="object-properties"/);
    assert.match(markup(page.el), /id="object-properties"/);

    // Fit selection is the bar's.
    assert.equal(page.find("minimal-tool-fit-selection")!.getAttribute("title"), "Fit selection (Shift+F)");
    await press(page.find("minimal-tool-fit-selection"), "Fit selection");
    assert.deepEqual(v.calls, ["fit-selection"]);

    // Section from the rail: one click cuts the model and shows its controls; the properties sheet makes way.
    await press(page.find("minimal-tool-section"), "Section");
    assert.ok(page.find("minimal-sheet-section"));
    assert.equal(isPanelOpen(CORE_PANEL_IDS.objectInfo), false, "one sheet at a time");
    assert.equal(useSectionStore.getState().planes.length, 1);
    assert.match(text(page.find("minimal-chip-section")!), /^Section: Z @ 1\.00 m/);
    // The chip's x removes it.
    const sectionX = page.find("minimal-chip-section")!.childNodes[1] as El;
    await press(sectionX, "the section chip's x");
    assert.equal(useSectionStore.getState().planes.length, 0);
    assert.equal(page.find("minimal-chip-section") === null, true);

    // Back to the properties from the rail: the section sheet (still open, to cut again) makes way in turn.
    assert.ok(page.find("minimal-sheet-section"));
    assert.equal(page.find("minimal-tool-section")!.getAttribute("aria-pressed"), "true");
    await press(page.find("minimal-tool-properties"), "Properties on the rail");
    assert.equal(isPanelOpen(CORE_PANEL_IDS.objectInfo), true);
    assert.equal(page.find("minimal-sheet-section") === null, true);
    assert.equal(page.find("minimal-tool-properties")!.getAttribute("aria-pressed"), "true");
    assert.match(page.find("minimal-tool-properties")!.getAttribute("class")!, /bg-\[#2563eb\]\/30.*before:w-0\.5/, "the open tool: an accent wash and a bar on the rail's edge");
    await act(async () => useSectionStore.getState().clearAll());

    // Measuring shows on the canvas.
    await act(async () => useMeasureStore.setState({ tool: "distance" }));
    await settle();
    assert.match(text(page.find("minimal-chip-measure")!), /Measuring: distance/);
    await act(async () => useMeasureStore.setState({ tool: null }));

    // Hidden objects: a chip whose x shows them all.
    await act(async () =>
      useTreeViewStore.setState({
        treeData: { id: "__roots__", name: "", children: [1, 2, 3].map((i) => ({ id: `n${i}`, name: `n${i}`, model_key: "m", rangeId: i, node_name: "node" })) } as never,
      }),
    );
    await act(async () => v.hide(["1", "2"]));
    await settle();
    await settle();
    assert.match(text(page.find("minimal-chip-hidden")!), /2 hidden/);
    assert.equal(page.find("minimal-selection-bar") === null, true, "hiding cleared the selection: the bar goes");
  } finally {
    await page.unmount();
    off();
    useTreeViewStore.setState({ treeData: null });
  }
});

test("minimal: Help from the rail, and ? for the shortcuts", async () => {
  resetScene();
  const page = await mountAt("http://localhost/?preset=minimal");
  try {
    await press(page.find("minimal-tool-help"), "Help");
    const menu = page.find("minimal-help-menu");
    assert.ok(menu);
    assert.match(text(menu!), /Keyboard shortcuts \(\?\).*All commands \(Ctrl\+K\).*About/);
    assert.equal(dom.pressKey("?", { shift: true }), false, "? is taken: it opens the shortcuts");
    await settle();
    await escape(); // the shortcuts dialog's state outlives the page
  } finally {
    await page.unmount();
  }
});

test("minimal on a phone: a tab bar with More, no rail; open, properties and help by tap", async () => {
  resetScene();
  const w = window as unknown as { matchMedia: (q: string) => unknown };
  const before = w.matchMedia;
  w.matchMedia = (q: string) => ({ matches: /max-width/.test(q), addEventListener() {}, removeEventListener() {} });
  const v = standInViewport();
  const off = setActiveViewport(v.vp as never);
  const page = await mountAt("http://localhost/?preset=minimal");
  try {
    assert.equal(page.find("minimal-rail") === null, true);
    assert.ok(page.find("minimal-tabbar"));
    for (const id of ["open", "tree", "properties", "section", "more"]) assert.ok(page.find(`minimal-tool-${id}`), `tab: ${id}`);
    assert.ok(page.find("minimal-open"), "the empty state's open button");
    assert.equal(page.find("minimal-fit") === null, true);
    assert.equal(page.find("minimal-home") === null, true);

    await act(async () => {
      useSceneFrameStore.setState({ hasContent: true });
      v.select(["7"]);
    });
    await settle();
    await press(page.find("minimal-properties"), "Object info");
    assert.equal(isPanelOpen(CORE_PANEL_IDS.objectInfo), true);

    await press(page.find("minimal-tool-more"), "More");
    const more = page.find("minimal-more");
    assert.ok(more);
    assert.equal(isPanelOpen(CORE_PANEL_IDS.objectInfo), false, "More is a sheet too");
    assert.match(text(more!), /Measure.*Settings.*Keyboard shortcuts/);
    await press(page.find("minimal-help-shortcuts"), "Keyboard shortcuts");
    assert.equal(page.find("minimal-more") === null, true);
    await escape(); // the shortcuts dialog's state outlives the page
  } finally {
    await page.unmount();
    off();
    w.matchMedia = before;
  }
});

// ---------------------------------------------------------------------------
// The scope picker.
// ---------------------------------------------------------------------------

const { useScopeStore } = await import("@/state/scopeStore");
const { fileListRequestedFor, fileListScopeKey } = await import("@/utils/server_info/handlers/request_list_of_files_from_server");

const PERSONAL = { kind: "user", id: "me", name: "My files" } as const;
const PROJECT = { kind: "project", id: "p1", name: "Alpha platform" } as const;

/** A key on an element, as its React `onKeyDown` gets it. False when it was prevented. */
async function keyOn(el: El | null, key: string): Promise<boolean> {
  assert.ok(el, `something to press ${key} on`);
  const props = (el as unknown as Record<string, { onKeyDown?: (e: unknown) => void }>)[Object.keys(el!).find((k) => k.startsWith("__reactProps"))!];
  let prevented = false;
  await act(async () => props.onKeyDown!({ key, preventDefault: () => void (prevented = true), stopPropagation() {} }));
  await settle();
  return !prevented;
}

// The real switch asks the server for the new scope's files: the request is noted, and goes nowhere.
const { comms } = await import("@/utils/comms");
const sent: unknown[] = [];
(comms as unknown as { sendCommand: (b: unknown) => Promise<void> }).sendCommand = async (b) => void sent.push(b);

/** Mount Minimal in a viewer with a server (REST) whose user has `scopes`, or without one. */
async function withScopes(rest: boolean, scopes: readonly { kind: string; id: string | null; name: string }[], run: (page: Awaited<ReturnType<typeof mountAt>>) => Promise<void>) {
  resetScene();
  const w = window as unknown as Record<string, unknown>;
  const before = w.COMMS_MODE;
  w.COMMS_MODE = rest ? "rest" : "ws";
  useScopeStore.setState({ available: scopes as never, current: (scopes[0] ?? null) as never });
  const page = await mountAt("http://localhost/?preset=minimal");
  try {
    if (rest && scopes.length) await projectsRead();
    await run(page);
  } finally {
    await page.unmount();
    w.COMMS_MODE = before;
    useScopeStore.setState({ available: [], current: null });
  }
}

test("scope: with a server and two scopes, a pill at the top-left that lists them and switches by applyScopeChange", async () => {
  await withScopes(true, [PERSONAL, PROJECT], async (page) => {
    const pill = page.find("minimal-scope")!;
    assert.ok(pill, "the pill");
    assert.equal(pill.tagName, "BUTTON", "focusable: a button (Enter and Space open it)");
    assert.equal(text(pill), "Scope:My files▾");
    assert.equal(pill.getAttribute("aria-haspopup"), "listbox");
    assert.equal(pill.getAttribute("aria-expanded"), "false");
    // At the top of the sheets' box, before any sheet: a sheet opening never moves it.
    const sheets = markup(page.find("minimal-sheets")!);
    assert.ok(sheets.includes('data-testid="minimal-scope"'), "in the sheets' box, right of the rail");
    await press(page.find("minimal-tool-section"), "Section");
    const withSheet = markup(page.find("minimal-sheets")!);
    assert.ok(withSheet.indexOf('data-testid="minimal-scope"') < withSheet.indexOf('data-testid="minimal-sheet-section"'), "above the sheet");
    await press(page.find("minimal-tool-section"), "Section");

    await press(pill, "the scope pill");
    assert.equal(pill.getAttribute("aria-expanded"), "true");
    const mine = page.find("minimal-scope-option-user:me")!;
    const alpha = page.find("minimal-scope-option-project:p1")!;
    assert.equal(mine.getAttribute("aria-selected"), "true", "the current one is checked");
    assert.match(text(mine), /✓Personal\s*My files/);
    assert.match(text(alpha), /Project\s*Alpha platform/, "the kind as a prefix");
    assert.equal(mine.getAttribute("tabindex"), "0", "the current one has the focus first");

    // Arrows move; Escape closes.
    const list = page.find("minimal-scope-list") as El;
    assert.equal(menuHoldsEscape(), true, "the builder and a measurement leave the key to the list");
    assert.equal(await keyOn(list, "ArrowDown"), false);
    assert.equal(page.find("minimal-scope-option-project:p1")!.getAttribute("tabindex"), "0");
    await keyOn(list, "ArrowDown");
    assert.equal(page.find("minimal-scope-option-user:me")!.getAttribute("tabindex"), "0", "wraps around");
    await escape();
    assert.equal(page.find("minimal-scope-list") === null, true);
    // ArrowDown on the pill opens it too.
    await keyOn(page.find("minimal-scope"), "ArrowDown");
    assert.ok(page.find("minimal-scope-list"));

    // Picking switches: the scope's current one, and the file list asked for again (what applyScopeChange does).
    await press(page.find("minimal-scope-option-project:p1"), "Alpha platform");
    assert.deepEqual(useScopeStore.getState().current, PROJECT);
    assert.equal(fileListRequestedFor(), fileListScopeKey(PROJECT as never), "the file list follows the new scope");
    assert.ok(sent.length > 0, "and is asked of the server");
    assert.equal(page.find("minimal-scope-list") === null, true, "the list closes");
    assert.equal(text(page.find("minimal-scope")!), "Scope:Alpha platform▾");
  });
});

test("scope: one scope is a label; without a server there is none", async () => {
  await withScopes(true, [PERSONAL], async (page) => {
    const pill = page.find("minimal-scope")!;
    assert.ok(pill);
    assert.equal(pill.tagName, "SPAN", "not a button");
    assert.equal(text(pill), "Scope:My files", "no ▾");
  });
  await withScopes(false, [PERSONAL, PROJECT], async (page) => {
    assert.equal(page.find("minimal-scope") === null, true, "WebSocket mode: no scope");
    assert.ok(page.find("minimal-rail"));
  });
  await withScopes(true, [], async (page) => {
    assert.equal(page.find("minimal-scope") === null, true, "no scopes listed (yet): nothing");
  });
});

test("scope on a phone: the pill at the top-left, and a Scope row at the top of More", async () => {
  const w = window as unknown as { matchMedia: (q: string) => unknown };
  const before = w.matchMedia;
  w.matchMedia = (q: string) => ({ matches: /max-width/.test(q), addEventListener() {}, removeEventListener() {} });
  try {
    await withScopes(true, [PERSONAL, PROJECT], async (page) => {
      assert.ok(page.find("minimal-scope"), "the pill");
      await press(page.find("minimal-tool-more"), "More");
      const more = page.find("minimal-more")!;
      assert.ok(markup(more).indexOf("minimal-more-scope") < markup(more).indexOf("minimal-tool-measure"), "first in More");
      await press(page.find("minimal-more-scope"), "the Scope row");
      await press(page.find("minimal-scope-option-project:p1"), "Alpha platform");
      assert.deepEqual(useScopeStore.getState().current, PROJECT);
      assert.equal(page.find("minimal-more") === null, true, "picking closes More");
    });
  } finally {
    w.matchMedia = before;
  }
});

test("minimal: Measure is one click to the Distance tool, in a sheet of its own; two clicks on the model measure", async () => {
  resetScene();
  const v = standInViewport();
  const off = setActiveViewport(v.vp as never);
  const { measureClick } = await import("@/utils/measure/measureController");
  const page = await mountAt("http://localhost/?preset=minimal");
  try {
    await act(async () => useSceneFrameStore.setState({ hasContent: true }));
    await settle();
    clicks = 0;
    await press(page.find("minimal-tool-measure"), "Measure");
    assert.equal(clicks, 1);
    assert.ok(page.find("minimal-sheet-measure"), "the measuring options, as a small sheet");
    assert.equal(isPanelOpen(CORE_PANEL_IDS.scene), false, "not the Scene panel");
    assert.equal(useMeasureStore.getState().tool, "distance", "the Distance tool is in hand");
    assert.equal(page.find("minimal-tool-measure")!.getAttribute("aria-pressed"), "true");
    assert.match(text(page.find("minimal-chip-measure")!), /Measuring: distance/);

    // Two clicks on the model (the scene's clicks are the tool's now).
    await act(async () => {
      measureClick(v.vp as never, 10, 0);
      await new Promise((r) => setTimeout(r, 5));
      measureClick(v.vp as never, 40, 0);
      await new Promise((r) => setTimeout(r, 5));
    });
    await settle();
    const made = useMeasureStore.getState().measurements;
    assert.equal(made.length, 1, "one distance");
    assert.equal(made[0].tool, "distance");
    assert.deepEqual(made[0].points.map((p) => p.world[0]), [1, 4]);

    // Closing the sheet puts the tool down; the measurement stays (and its chip).
    await press(page.find("minimal-tool-measure"), "Measure again");
    assert.equal(page.find("minimal-sheet-measure") === null, true);
    assert.equal(useMeasureStore.getState().tool, null);
    assert.match(text(page.find("minimal-chip-measure")!), /1 measurement/);
  } finally {
    await page.unmount();
    off();
    useMeasureStore.setState({ measurements: [], pending: [] });
  }
});

// ---------------------------------------------------------------------------
// Hidden objects of a model opened from disk (a .glb, no server): no Scene tree to count over.
// ---------------------------------------------------------------------------

test("minimal: select > Hide shows '1 hidden' for a .glb opened without a server, and its x shows all", async () => {
  resetScene();
  const THREE = await import("three");
  const { CustomBatchedMesh } = await import("@/utils/mesh_select/CustomBatchedMesh");
  const { createThreeViewport } = await import("@/viewport/api/threeViewport");
  const { getViewerRuntime } = await import("@/state/viewerRuntime");
  const { useSelectedObjectStore } = await import("@/state/useSelectedObjectStore");
  // Two boxes in one .glb: their solids, and their outlines in a second mesh drawing the same objects.
  const quads = (n: number) => {
    const g = new THREE.BufferGeometry();
    const pos: number[] = [];
    for (let i = 0; i < n; i++) pos.push(i, 0, 0, i + 1, 0, 0, i + 1, 1, 0, i, 1, 0);
    g.setAttribute("position", new THREE.Float32BufferAttribute(pos, 3));
    g.setIndex(Array.from({ length: n }, (_, i) => [0, 1, 2, 0, 2, 3].map((k) => k + i * 4)).flat());
    return g;
  };
  const ranges = () => new Map<string, [number, number]>([["0", [0, 6]], ["1", [6, 6]]]);
  const solids = new CustomBatchedMesh(quads(2), new THREE.MeshBasicMaterial(), ranges(), "part.glb", true, null);
  const outlines = new CustomBatchedMesh(quads(2), new THREE.MeshBasicMaterial(), ranges(), "part.glb", true, null);
  const scene = new THREE.Scene();
  scene.add(solids, outlines);
  const vp = createThreeViewport({ scene, camera: new THREE.PerspectiveCamera(), controls: {} as never });
  const off = setActiveViewport(vp);
  useTreeViewStore.setState({ treeData: null });
  const page = await mountAt("http://localhost/?preset=minimal");
  // The viewer's runtime (the provider's, once mounted) holds the scene the viewport counts in.
  const runtime = getViewerRuntime() as unknown as { scene: { current: unknown } };
  const before = runtime.scene.current;
  runtime.scene.current = scene;
  try {
    assert.equal(vp.hiddenCount!(), 0);
    await act(async () => useSceneFrameStore.setState({ hasContent: true }));
    // A click on the part selects it.
    await act(async () => useSelectedObjectStore.getState().addSelectedObject(solids, "0"));
    await settle();
    assert.ok(page.find("minimal-selection-bar"));
    await press(page.find("minimal-tool-hide"), "Hide");
    await settle();
    await settle();
    assert.equal(vp.hiddenCount!(), 1);
    assert.match(text(page.find("minimal-chip-hidden")!), /^1 hidden/);
    // Its outline hidden too: the same object, counted once.
    outlines.hideBatchDrawRange(new Set(["0"]));
    assert.equal(vp.hiddenCount!(), 1, "each object once, however many meshes draw it");
    // The chip's x shows all.
    await press(page.find("minimal-chip-hidden")!.childNodes[1] as El, "the hidden chip's x");
    await settle();
    await settle();
    assert.equal(vp.hiddenCount!(), 0);
    assert.equal(page.find("minimal-chip-hidden") === null, true);
  } finally {
    await page.unmount();
    off();
    runtime.scene.current = before;
    useSelectedObjectStore.getState().clearSelectedObjects();
  }
});

// ---------------------------------------------------------------------------
// A touch screen: help for fingers in place of keyboard hints.
// ---------------------------------------------------------------------------

test("minimal on a coarse pointer: the empty card offers Help, a short touch help with All commands and About", async () => {
  resetScene();
  const { currentCoreDialog, closeCoreDialog } = await import("@/layout/coreDialogs");
  const w = window as unknown as { matchMedia: (q: string) => unknown };
  const before = w.matchMedia;
  w.matchMedia = (q: string) => ({ matches: /max-width|pointer: coarse/.test(q), addEventListener() {}, removeEventListener() {} });
  const page = await mountAt("http://localhost/?preset=minimal");
  try {
    const card = text(page.find("minimal-empty")!);
    assert.doesNotMatch(card, /Keyboard shortcuts|for all commands/, "no keyboard hints for a finger");
    await press(page.find("minimal-empty-help"), "Help");
    const help = text(page.find("minimal-touch-help")!);
    assert.match(help, /Tap\s*select a part/);
    assert.match(help, /One finger\s*orbit/);
    assert.match(help, /Pinch\s*zoom/);
    assert.match(help, /Two fingers\s*pan/);
    assert.ok(page.find("minimal-touch-help-commands"), "All commands");
    await press(page.find("minimal-touch-help-about"), "About");
    assert.equal(currentCoreDialog()?.kind, "about");
    assert.equal(page.find("minimal-touch-help") === null, true, "the help makes way");
    closeCoreDialog();
    await settle();
    await press(page.find("minimal-empty-help"), "Help again");
    await press(page.find("minimal-touch-help-commands"), "All commands");
    assert.equal(page.find("minimal-touch-help") === null, true);
  } finally {
    await page.unmount();
    w.matchMedia = before;
  }
  // With a mouse, the keyboard hints stay.
  const mouse = await mountAt("http://localhost/?preset=minimal");
  try {
    assert.match(text(mouse.find("minimal-empty")!), /Keyboard shortcuts \(\?\)/);
    assert.equal(mouse.find("minimal-empty-help") === null, true);
  } finally {
    await mouse.unmount();
  }
});

// ---------------------------------------------------------------------------
// Closing the card in the middle of an empty view.
// ---------------------------------------------------------------------------

/** Run with a focus that can be read and set, which the mini DOM leaves out. */
async function withFocus(run: (focus: { on: (el: El | null) => void; at: () => string | null }) => Promise<void>) {
  const doc = dom.miniDocument as unknown as { activeElement: El | null };
  const proto = dom.MiniElement.prototype as unknown as { focus: unknown };
  const before = proto.focus;
  proto.focus = function (this: El) {
    doc.activeElement = this;
  };
  try {
    await run({ on: (el) => void (doc.activeElement = el), at: () => doc.activeElement?.getAttribute("data-testid") ?? null });
  } finally {
    proto.focus = before;
    doc.activeElement = null;
  }
}

const cardShown = (page: Awaited<ReturnType<typeof mountAt>>) => page.find("minimal-empty") !== null;

test("the empty view's card closes with its x: named, the card's last stop, outside the part that scrolls", async () => {
  resetScene();
  const page = await mountAt("http://localhost/?preset=minimal");
  try {
    const x = page.find("minimal-empty-close")!;
    assert.equal(x !== null, true);
    assert.equal(x.tagName, "BUTTON");
    assert.equal(x.getAttribute("aria-label"), "Close the opening panel");
    assert.equal(x.getAttribute("title"), "Close the opening panel");
    assert.equal(x.getAttribute("tabindex"), null, "in the Tab order");
    assert.match(classOf(x), /\bh-8 w-8\b.*focus-visible:outline-2.*pointer-coarse:h-11 pointer-coarse:w-11/);
    const labels = buttonsUnder(page.find("minimal-empty")!).map((b) => b.label);
    assert.equal(labels[0], "Open a model", "the main action comes first");
    assert.equal(labels[labels.length - 1], "Close the opening panel");
    assert.equal(page.find("minimal-empty-body")!.contains(x), false);
    await press(x, "the x");
    assert.equal(cardShown(page), false);
    assert.equal(page.find("minimal-tool-open") !== null, true, "the way to open a file stays");
  } finally {
    await page.unmount();
  }
});

test("Escape closes the empty view's card, unless something above it or a field has the key", async () => {
  resetScene();
  registerCoreCommands();
  const page = await mountAt("http://localhost/?preset=minimal");
  try {
    await escape(dom.miniDocument.createElement("input"));
    assert.equal(cardShown(page), true, "typing in a field");

    const dialog = dom.miniDocument.createElement("div");
    dialog.setAttribute("role", "dialog");
    dom.miniDocument.body.appendChild(dialog);
    await escape();
    dialog.remove();
    assert.equal(cardShown(page), true, "an open dialog");

    await press(page.find("minimal-tool-help"), "Help");
    await escape();
    assert.equal(page.find("minimal-help-menu") === null, true);
    assert.equal(cardShown(page), true, "the help menu took it");

    await act(async () => void reveal(CORE_PANEL_IDS.objectInfo));
    await settle();
    await escape();
    assert.equal(isPanelOpen(CORE_PANEL_IDS.objectInfo), false);
    assert.equal(cardShown(page), true, "the object info panel took it");

    await escape();
    assert.equal(cardShown(page), false);
  } finally {
    await page.unmount();
  }
});

test("Escape leaves the empty view's card open while it is not drawn: content in the scene, the choices in the rail's sheet", async () => {
  resetScene();
  const page = await mountAt("http://localhost/?preset=minimal");
  try {
    await act(async () => useSceneFrameStore.setState({ hasContent: true }));
    assert.equal(cardShown(page), false);
    await escape();
    await act(async () => useSceneFrameStore.setState({ hasContent: false }));
    assert.equal(cardShown(page), true);
    await escape();
    assert.equal(cardShown(page), false, "drawn again, it takes the key");
  } finally {
    await page.unmount();
    useEmptyCardStore.getState().setClosed(false);
  }
  await withScopes(true, [PERSONAL], async (server) => {
    await press(server.find("minimal-tool-open"), "Open");
    assert.equal(server.find("minimal-sheet-open") !== null, true);
    assert.equal(cardShown(server), false);
    await escape();
    assert.equal(server.find("minimal-sheet-open") === null, true);
    assert.equal(cardShown(server), true, "the sheet took it");
  });
});

test("the empty view's card stays closed after a model came and went and after a remount at another width, and nothing is stored", async () => {
  resetScene();
  const stored = () => JSON.stringify(Object.entries(localStorage));
  let page = await mountAt("http://localhost/?preset=minimal");
  try {
    const before = stored();
    await press(page.find("minimal-empty-close"), "the x");
    assert.equal(stored(), before);
    await act(async () => useSceneFrameStore.setState({ hasContent: true }));
    await act(async () => useSceneFrameStore.setState({ hasContent: false }));
    assert.equal(cardShown(page), false);
    await page.unmount();
    await onPhone(async () => {
      const phone = await mountAt("http://localhost/?preset=minimal");
      assert.equal(cardShown(phone), false);
      await phone.unmount();
    });
    page = await mountAt("http://localhost/?preset=minimal");
    assert.equal(cardShown(page), false);
  } finally {
    await page.unmount();
    useEmptyCardStore.getState().setClosed(false);
  }
});

test("closing the empty view's card hands the focus to the way to open a file, and leaves a focus elsewhere alone", async () => {
  await withFocus(async (focus) => {
    const closed = async (from: (page: Awaited<ReturnType<typeof mountAt>>) => El | null, how: "x" | "escape") => {
      resetScene();
      const page = await mountAt("http://localhost/?preset=minimal");
      try {
        focus.on(from(page));
        await (how === "x" ? press(page.find("minimal-empty-close"), "the x") : escape());
        assert.equal(cardShown(page), false);
        return focus.at();
      } finally {
        await page.unmount();
      }
    };
    const body = () => dom.miniDocument.body as unknown as El;
    assert.equal(await closed((p) => p.find("minimal-empty-close"), "x"), "minimal-tool-open");
    assert.equal(await closed((p) => p.find("minimal-open"), "escape"), "minimal-tool-open");
    assert.equal(await closed(body, "escape"), "minimal-tool-open", "from the page itself");
    assert.equal(await closed((p) => p.find("minimal-tool-settings"), "escape"), "minimal-tool-settings", "it was on the rail");
    useRailStore.getState().setRailHidden(true);
    try {
      assert.equal(await closed(body, "x"), "minimal-rail-show", "the rail is hidden");
      await onPhone(async () => assert.equal(await closed(body, "x"), "minimal-tool-open", "a phone has the tab bar"));
    } finally {
      useRailStore.getState().setRailHidden(false);
    }
  });
});

// ---------------------------------------------------------------------------
// Feedback in Help, where the server offers it.
// ---------------------------------------------------------------------------

test("minimal: Help lists Feedback (after All commands, before About) only while feedback is offered; it opens the feedback dialog", async () => {
  resetScene();
  const { useFeedbackConfig } = await import("@/utils/feedback/draftStore");
  const { currentCoreDialog, closeCoreDialog } = await import("@/layout/coreDialogs");
  const helpIds = (menu: El) => menu.querySelectorAll("[data-testid]").map((b) => b.getAttribute("data-testid"));
  // Off: no entry.
  useFeedbackConfig.setState({ config: { enabled: false } as never });
  let page = await mountAt("http://localhost/?preset=minimal");
  try {
    await press(page.find("minimal-tool-help"), "Help");
    assert.equal(page.find("minimal-help-feedback") === null, true);
  } finally {
    await page.unmount();
  }
  // Not loaded yet, then on: it appears once the config is in.
  useFeedbackConfig.setState({ config: null });
  page = await mountAt("http://localhost/?preset=minimal");
  try {
    await act(async () => useFeedbackConfig.setState({ config: { enabled: true } as never }));
    await press(page.find("minimal-tool-help"), "Help");
    assert.deepEqual(helpIds(page.find("minimal-help-menu")!), ["minimal-help-shortcuts", "minimal-help-commands", "minimal-help-feedback", "minimal-help-about"]);
    await press(page.find("minimal-help-feedback"), "Feedback");
    assert.equal(currentCoreDialog()?.kind, "feedback");
    assert.equal(page.find("minimal-help-menu") === null, true, "the menu closes");
  } finally {
    await act(async () => closeCoreDialog());
    await page.unmount();
  }
});

test("minimal touch help: Feedback only while offered, between All commands and About", async () => {
  resetScene();
  const { useFeedbackConfig } = await import("@/utils/feedback/draftStore");
  const { currentCoreDialog, closeCoreDialog } = await import("@/layout/coreDialogs");
  const w = window as unknown as { matchMedia: (q: string) => unknown };
  const before = w.matchMedia;
  w.matchMedia = (q: string) => ({ matches: /max-width|pointer: coarse/.test(q), addEventListener() {}, removeEventListener() {} });
  try {
    for (const enabled of [false, true]) {
      useFeedbackConfig.setState({ config: { enabled } as never });
      const page = await mountAt("http://localhost/?preset=minimal");
      try {
        await press(page.find("minimal-empty-help"), "Help");
        const ids = page.find("minimal-touch-help")!.querySelectorAll("[data-testid]").map((b) => b.getAttribute("data-testid"));
        if (!enabled) {
          assert.equal(page.find("minimal-touch-help-feedback") === null, true);
          continue;
        }
        assert.deepEqual(ids, ["minimal-touch-help-commands", "minimal-touch-help-feedback", "minimal-touch-help-about"]);
        await press(page.find("minimal-touch-help-feedback"), "Feedback");
        assert.equal(currentCoreDialog()?.kind, "feedback");
        assert.equal(page.find("minimal-touch-help") === null, true);
      } finally {
        await act(async () => closeCoreDialog());
        await page.unmount();
      }
    }
  } finally {
    w.matchMedia = before;
    useFeedbackConfig.setState({ config: null });
  }
});

// ---------------------------------------------------------------------------
// Opening: a project, online storage, this computer.
// ---------------------------------------------------------------------------

const { useAssetBrowserStore } = await import("@/state/assetBrowserStore");
const { assetsApi } = await import("@/services/api/assets");
const { registerCommand } = await import("@/layout/commands");
const { setDialogHost } = await import("@/plugins/dialogs");

// The asset routes answer from here: the names unsorted (the chooser sorts them as the Sources
// tab's picker does), and nothing published in any of them. What is asked for is noted.
const listedNames: Record<string, string[]> = {};
const asked: string[] = [];
Object.assign(assetsApi as unknown as Record<string, unknown>, {
  listSources: async (scope: string) => ({ collections: listedNames[scope] ?? [], sources: {} }),
  getAssetIndex: async () => ({ collections: {}, malformed: [] }),
  getGeometryRollup: async (scope: string, collection: string) => {
    asked.push(`rollup ${scope} ${collection}`);
    return { schema: "", collection, index_token: "", providers: {}, any: { here: [], below: [] } };
  },
});

const openIds = (el: El) => el.querySelectorAll("[data-testid]").map((b) => b.getAttribute("data-testid")!).filter((id) => /^minimal-open-(projects|storage|computer)$/.test(id));

function resetAssets() {
  useAssetBrowserStore.getState().resetForScope("");
  useAssetBrowserStore.getState().setTab("files");
  localStorage.removeItem("ada.minimal.lastProject.user:me");
}

test("open without a server: only the open from this computer, as before; with a server but no scopes, the same", async () => {
  resetScene();
  const page = await mountAt("http://localhost/?preset=minimal");
  try {
    assert.ok(page.find("minimal-open"), "the one Open a model button");
    assert.equal(page.find("minimal-open-choices") === null, true, "no project or storage section");
    const railOpen = page.find("minimal-tool-open")!;
    assert.equal(railOpen.getAttribute("aria-pressed"), null, "the rail's Open runs the open itself: no sheet to toggle");
    assert.match(railOpen.getAttribute("title")!, /^Open a model \(Ctrl\+O\)/);
  } finally {
    await page.unmount();
  }
  await withScopes(true, [], async (p) => {
    assert.ok(p.find("minimal-open"));
    assert.equal(p.find("minimal-open-choices") === null, true);
  });
});

test("open with a server: a project, online storage, this computer, in that order; projects of the active scope, sorted", async () => {
  resetAssets();
  listedNames["user:me"] = ["zeta", "alpha", "Beta-2"];
  await withScopes(true, [PERSONAL, PROJECT], async (page) => {
    await settle();
    assert.equal(page.find("minimal-open") === null, true);
    const choices = page.find("minimal-open-choices")!;
    assert.deepEqual(openIds(choices), ["minimal-open-projects", "minimal-open-storage", "minimal-open-computer"]);
    assert.match(text(choices), /Open a project.*Online storage.*This computer/);
    assert.equal(text(page.find("minimal-open-scope")!), "in Personal: My files", "which scope the list is for");
    const projects = choices.querySelectorAll("[data-testid]").map((b) => b.getAttribute("data-testid")!).filter((id) => id.startsWith("minimal-open-project-"));
    assert.deepEqual(projects, ["minimal-open-project-alpha", "minimal-open-project-Beta-2", "minimal-open-project-zeta"], "sorted as the Sources tab's picker sorts them");
    assert.equal(text(page.find("minimal-open-project-alpha")!), "ALPHA", "named as the picker shows them");
    assert.equal(page.find("minimal-open-continue") === null, true, "nothing opened before: nothing to continue with");

    // Online storage: the Storage panel.
    await press(page.find("minimal-open-storage"), "Online storage");
    assert.equal(isPanelOpen(CORE_PANEL_IDS.storage), true);
    hide(CORE_PANEL_IDS.storage);
  });
});

test("choosing a project runs core's project load: the Sources tab opens on it, its roll-up is read, and a refusal is said", async () => {
  resetAssets();
  listedNames["user:me"] = ["alpha", "beta"];
  const alerts: { title: string; body?: unknown }[] = [];
  const offDialogs = setDialogHost({ alert: async (o) => void alerts.push(o) });
  const { useOpenProjectStore } = await import("@/state/openProjectStore");
  asked.length = 0;
  try {
    await withScopes(true, [PERSONAL, PROJECT], async (page) => {
      await settle();
      await press(page.find("minimal-open-project-beta"), "BETA");
      await until(() => alerts.length > 0, "the load ended, refused");
      const s = useAssetBrowserStore.getState();
      assert.deepEqual([s.scope, s.collection, s.tab], ["user:me", "beta", "assets"]);
      assert.equal(isPanelOpen(CORE_PANEL_IDS.tree), true, "the Sources tab is on screen");
      assert.ok(asked.includes("rollup user:me beta"), "the load reads which models the project has");
      assert.equal(useOpenProjectStore.getState().running, false, "the load is over");
      assert.equal(alerts.length, 1, "nothing published to load: said in a dialog");
      assert.equal(alerts[0].title, "Load project models");
      assert.match(String(alerts[0].body), /BETA/);
    });
    // Next time: Continue with the last project, first.
    useAssetBrowserStore.getState().resetForScope("");
    await withScopes(true, [PERSONAL, PROJECT], async (page) => {
      await settle();
      const choices = page.find("minimal-open-choices")!;
      const ids = choices.querySelectorAll("[data-testid]").map((b) => b.getAttribute("data-testid")!);
      assert.equal(ids.indexOf("minimal-open-continue") < ids.indexOf("minimal-open-project-alpha"), true, "Continue comes first");
      assert.equal(text(page.find("minimal-open-continue")!), "Continue with BETA");
    });
  } finally {
    offDialogs();
    hide(CORE_PANEL_IDS.tree);
    resetAssets();
  }
});

test("open from the rail with a server: the same choices in a sheet; on a phone, big rows and the projects unfolded by tap", async () => {
  resetAssets();
  listedNames["user:me"] = ["alpha"];
  await withScopes(true, [PERSONAL, PROJECT], async (page) => {
    await press(page.find("minimal-tool-open"), "Open on the rail");
    assert.ok(page.find("minimal-sheet-open"));
    assert.equal(page.find("minimal-empty") === null, true, "one set of choices at a time");
    assert.equal(page.find("minimal-tool-open")!.getAttribute("aria-pressed"), "true");
    await press(page.find("minimal-tool-open"), "Open again");
    assert.equal(page.find("minimal-sheet-open") === null, true);
    assert.ok(page.find("minimal-open-choices"), "the empty card's choices are back");
  });
  const w = window as unknown as { matchMedia: (q: string) => unknown };
  const before = w.matchMedia;
  w.matchMedia = (q: string) => ({ matches: /max-width/.test(q), addEventListener() {}, removeEventListener() {} });
  try {
    await withScopes(true, [PERSONAL, PROJECT], async (page) => {
      await settle();
      for (const id of ["minimal-open-storage", "minimal-open-computer", "minimal-open-project-list"]) {
        assert.match(page.find(id)!.getAttribute("class")!, /min-h-14/, `${id}: a big row`);
      }
      assert.equal(page.find("minimal-open-project-alpha") === null, true, "folded until tapped");
      await press(page.find("minimal-open-project-list"), "Choose a project");
      assert.ok(page.find("minimal-open-project-alpha"));
    });
  } finally {
    w.matchMedia = before;
    resetAssets();
  }
});

// ---------------------------------------------------------------------------
// Open: what the button says, what "This computer" does, and a list that cannot be read.
// ---------------------------------------------------------------------------

const { computerOpen, PROJECT_FILTER_FROM } = await import("@/layout/presets/minimal/OpenChoices");
const { ApiError } = await import("@/services/api/client");

test("the rail's and the phone tab's Open say they offer choices where they do; Ctrl+O stays the direct pick of a file", async () => {
  resetAssets();
  listedNames["user:me"] = ["alpha"];
  await withScopes(true, [PERSONAL, PROJECT], async (page) => {
    const open = page.find("minimal-tool-open")!;
    assert.equal(open.getAttribute("aria-label"), "Projects and files");
    assert.equal(open.getAttribute("title"), "Projects and files: a project, online storage or a file from this computer (Ctrl+O picks a file)");
    assert.match(markup(open), /<path d="M3 7\.5V18/, "the folder icon stays");
    assert.doesNotMatch(markup(page.el), /Open a model/, "nothing that opens choices calls itself Open a model");
    // A server that does not convert: "This computer" uploads, so it does not claim Ctrl+O.
    assert.equal(page.find("minimal-open-computer")!.getAttribute("title"), "Pick a file on this computer");
  });
  const win = window as unknown as Record<string, unknown>;
  const conv = win.CONVERT_ENABLED;
  win.CONVERT_ENABLED = true;
  try {
    await withScopes(true, [PERSONAL, PROJECT], async (page) => {
      assert.equal(page.find("minimal-open-computer")!.getAttribute("title"), "Pick a file on this computer (Ctrl+O)", "one that converts: the same open as Ctrl+O");
    });
  } finally {
    win.CONVERT_ENABLED = conv;
  }
  const w = window as unknown as { matchMedia: (q: string) => unknown };
  const before = w.matchMedia;
  w.matchMedia = (q: string) => ({ matches: /max-width/.test(q), addEventListener() {}, removeEventListener() {} });
  try {
    await withScopes(true, [PERSONAL, PROJECT], async (page) => {
      const tab = page.find("minimal-tool-open")!;
      assert.equal(tab.getAttribute("aria-label"), "Projects and files");
      assert.equal(text(tab), "Files");
    });
  } finally {
    w.matchMedia = before;
  }
  // Without a server it still opens a file at once, and says so.
  resetScene();
  const plain = await mountAt("http://localhost/?preset=minimal");
  try {
    assert.equal(plain.find("minimal-tool-open")!.getAttribute("aria-label"), "Open a model");
    assert.match(plain.find("minimal-tool-open")!.getAttribute("title")!, /^Open a model \(Ctrl\+O\)/);
  } finally {
    await plain.unmount();
  }
});

test("This computer: the server's formats are uploaded and converted, as the open button did there; GLB / glTF alone without a server", async () => {
  const exts = [".glb", ".gltf", ".ifc", ".stp", ".gnx", ".fem"];
  const converting = computerOpen({ rest: true, convertEnabled: true, uploadExts: exts });
  assert.equal(converting.commandId, CORE_COMMAND_IDS.openFile, "the open (Ctrl+O): GLB in the browser, the rest uploaded and converted");
  assert.match(converting.hint, /GLB \/ glTF, or IFC, STP, GNX and more \(uploaded and converted\)/);
  const storing = computerOpen({ rest: true, convertEnabled: false, uploadExts: exts });
  assert.equal(storing.commandId, CORE_COMMAND_IDS.uploadFile, "a server that does not convert: the upload, as before");
  assert.match(storing.hint, /^Uploaded to online storage/);
  const local = computerOpen({ rest: false, convertEnabled: false, uploadExts: exts });
  assert.equal(local.commandId, CORE_COMMAND_IDS.openFile);
  assert.equal(local.hint, "A GLB / glTF file, or drop a file anywhere");

  // Pressed in a viewer with a server: the command that matches it runs.
  const ran: string[] = [];
  for (const id of [CORE_COMMAND_IDS.openFile, CORE_COMMAND_IDS.uploadFile]) registerCommand({ id, label: id, run: () => void ran.push(id) }, "core");
  const w = window as unknown as Record<string, unknown>;
  const conv = w.CONVERT_ENABLED;
  resetAssets();
  listedNames["user:me"] = [];
  try {
    for (const convert of [true, false]) {
      w.CONVERT_ENABLED = convert;
      await withScopes(true, [PERSONAL], async (page) => {
        assert.doesNotMatch(text(page.find("minimal-open-computer")!), /^This computerA GLB \/ glTF file/, "not GLB / glTF only");
        await press(page.find("minimal-open-computer"), "This computer");
      });
    }
    assert.deepEqual(ran, [CORE_COMMAND_IDS.openFile, CORE_COMMAND_IDS.uploadFile]);
  } finally {
    w.CONVERT_ENABLED = conv;
    registerCoreCommands();
  }
});

test("projects that cannot be read: a plain line with Retry, the detail in its tooltip; a server without asset routes has none", async () => {
  resetAssets();
  // The names route, and the older one asked when it fails.
  const api = assetsApi as unknown as Record<"listSources" | "listCollections", (scope: string) => Promise<unknown>>;
  const { listSources, listCollections } = api;
  let calls = 0;
  try {
    api.listSources = async () => {
      throw new ApiError("listSources(user:me) failed: 500 Internal Server Error", 500, undefined);
    };
    api.listCollections = async () => {
      calls++;
      if (calls === 1) throw new ApiError("listCollections(user:me) failed: 500 Internal Server Error", 500, undefined);
      return ["beta", "alpha"];
    };
    await withScopes(true, [PERSONAL], async (page) => {
      await settle();
      const line = page.find("minimal-open-projects-error")!;
      assert.match(text(line), /^Projects could not be read for My files\.Retry$/);
      assert.doesNotMatch(text(line), /listCollections|500/, "no raw API message on the page");
      assert.match(line.getAttribute("title")!, /listCollections\(user:me\) failed: 500/, "the detail, in the tooltip");
      await press(page.find("minimal-open-projects-retry"), "Retry");
      await projectsRead();
      assert.equal(calls, 2);
      assert.equal(page.find("minimal-open-projects-error") === null, true);
      assert.ok(page.find("minimal-open-project-alpha"));
    });
    resetAssets();
    api.listCollections = async () => {
      throw new ApiError("listCollections(user:me) failed: 404 Not Found", 404, undefined);
    };
    await withScopes(true, [PERSONAL], async (page) => {
      await settle();
      assert.equal(page.find("minimal-open-projects-error") === null, true);
      assert.match(text(page.find("minimal-open-projects")!), /No projects in this scope\./);
    });
  } finally {
    Object.assign(api, { listSources, listCollections });
    resetAssets();
  }
});

test("many projects: a filter box past the threshold, the list filtered as one types", async () => {
  resetAssets();
  listedNames["user:me"] = Array.from({ length: PROJECT_FILTER_FROM + 4 }, (_, i) => `p${String(i).padStart(2, "0")}`);
  await withScopes(true, [PERSONAL], async (page) => {
    await settle();
    const box = page.find("minimal-open-projects-filter")!;
    assert.ok(box);
    const props = (box as unknown as Record<string, { onChange: (e: unknown) => void }>)[Object.keys(box).find((k) => k.startsWith("__reactProps"))!];
    await act(async () => props.onChange({ target: { value: "P1" } }));
    await settle();
    const shownIds = page.find("minimal-open-projects")!.querySelectorAll("[data-testid]").map((b) => b.getAttribute("data-testid")!).filter((id) => /^minimal-open-project-p/.test(id));
    assert.deepEqual(shownIds, ["minimal-open-project-p10", "minimal-open-project-p11"]);
  });
  resetAssets();
  listedNames["user:me"] = ["a", "b"];
  await withScopes(true, [PERSONAL], async (page) => {
    await settle();
    assert.equal(page.find("minimal-open-projects-filter") === null, true, "a short list has no filter");
  });
  resetAssets();
});

/** Every button under `el`, with what it says: its accessible name and its text. */
function buttonsUnder(el: InstanceType<typeof dom.MiniNode>): { label: string | null; text: string; el: El }[] {
  const out: { label: string | null; text: string; el: El }[] = [];
  const walk = (n: InstanceType<typeof dom.MiniNode>) => {
    for (const c of n.childNodes) {
      if (!(c instanceof dom.MiniElement)) continue;
      if (c.tagName === "BUTTON") out.push({ label: c.getAttribute("aria-label"), text: text(c).trim(), el: c });
      walk(c);
    }
  };
  walk(el);
  return out;
}

test("with the choices on offer, no button is named Open unless it opens a file window; 'Open a project' is a heading", async () => {
  resetAssets();
  listedNames["user:me"] = ["alpha"];
  const check = (page: Awaited<ReturnType<typeof mountAt>>, where: string) => {
    for (const b of buttonsUnder(page.el)) {
      assert.doesNotMatch(b.label ?? "", /^Open/, `${where}: aria-label "${b.label}"`);
      assert.doesNotMatch(b.text, /^Open/, `${where}: button text "${b.text}"`);
    }
    const heading = buttonsUnder(page.el).find((b) => /Open a project/.test(b.text));
    assert.equal(heading === undefined, true, `${where}: "Open a project" is no button`);
    assert.match(text(page.find("minimal-open-projects")!), /^Open a project/, `${where}: the heading is there`);
  };
  await withScopes(true, [PERSONAL, PROJECT], async (page) => {
    await settle();
    check(page, "the empty card");
    await press(page.find("minimal-tool-open"), "Projects and files");
    assert.ok(page.find("minimal-sheet-open"));
    assert.match(text(page.find("minimal-sheet-open")!), /^Open/, "the sheet's title may stay Open");
    check(page, "the sheet");
  });
  const w = window as unknown as { matchMedia: (q: string) => unknown };
  const before = w.matchMedia;
  w.matchMedia = (q: string) => ({ matches: /max-width/.test(q), addEventListener() {}, removeEventListener() {} });
  try {
    await withScopes(true, [PERSONAL, PROJECT], async (page) => {
      await settle();
      check(page, "phone, the empty card");
      await press(page.find("minimal-tool-open"), "Files");
      check(page, "phone, the sheet");
    });
  } finally {
    w.matchMedia = before;
    resetAssets();
  }
});

// ---------------------------------------------------------------------------
// The "Layout" option, the hidden rail, and the selected-object panel's own frame.
// ---------------------------------------------------------------------------

const { default: LayoutPresetOptions } = await import("@/components/options/LayoutPresetOptions");
const { useRailStore, RAIL_COMMAND_ID } = await import("@/layout/presets/minimal/railStore");
const { getCommand, runCommand } = await import("@/layout/commands");
const U = await import("@/plugins/uiShells");
const { setCustomisablePanels } = await import("@/layout/customisable");
const { ZONE_PANEL_ATTR } = await import("@/layout/zoneKeys");
const { floatOut, backHome } = await import("@/layout/presets/classicPlace");

const reactProps = (el: El | null) => (el as unknown as Record<string, Record<string, (e: unknown) => void>>)[Object.keys(el!).find((k) => k.startsWith("__reactProps"))!];
const classOf = (el: El | null) => el!.getAttribute("class") ?? "";
async function onPhone(run: () => Promise<void>) {
  const w = window as unknown as { matchMedia: (q: string) => unknown };
  const before = w.matchMedia;
  w.matchMedia = (q: string) => ({ matches: /max-width/.test(q), addEventListener() {}, removeEventListener() {} });
  try {
    await run();
  } finally {
    w.matchMedia = before;
  }
}

test("minimal on a phone: its own sheet waits behind a panel's, with its tool in hand, and its button brings it back", async () => {
  resetScene();
  const v = standInViewport();
  const off = setActiveViewport(v.vp as never);
  await onPhone(async () => {
    const page = await mountAt("http://localhost/?preset=minimal");
    const away = (id: string) => (page.find(id) as unknown as { style: { visibility?: string } }).style.visibility === "hidden";
    try {
      await act(async () => useSceneFrameStore.setState({ hasContent: true }));
      await press(page.find("minimal-tool-more"), "More");
      await press(page.find("minimal-tool-measure"), "Measure");
      assert.equal(useMeasureStore.getState().tool, "distance");
      await act(async () => void reveal(CORE_PANEL_IDS.scene));
      await settle();
      assert.equal(away("minimal-sheet-measure"), true);
      assert.equal(useMeasureStore.getState().tool, "distance", "put away, the tool stays up");
      await escape();
      assert.equal(page.find("minimal-sheet-measure") !== null, true, "Escape does not close it unseen");
      await act(async () => void hide(CORE_PANEL_IDS.scene));
      await settle();
      assert.equal(away("minimal-sheet-measure"), false);

      await press(page.find("minimal-tool-section"), "Section");
      assert.equal(useMeasureStore.getState().tool, null, "another of the layout's own sheets closes it, as ever");
      await act(async () => void reveal(CORE_PANEL_IDS.scene));
      await settle();
      assert.equal(away("minimal-sheet-section"), true);
      assert.equal(page.find("minimal-tool-section")!.getAttribute("aria-pressed"), "false");
      await press(page.find("minimal-tool-section"), "Section");
      assert.equal(away("minimal-sheet-section"), false);
      assert.equal(page.find("minimal-tool-section")!.getAttribute("aria-pressed"), "true");
    } finally {
      hide(CORE_PANEL_IDS.scene);
      await page.unmount();
      off();
    }
  });
});

test("the Layout option: Classic by default; a choice is kept in the flag's own key and offers the reload it needs", async () => {
  localStorage.removeItem(F.PRESET_STORAGE_KEY);
  const page = await mountAt("http://localhost/", React.createElement(LayoutPresetOptions));
  const loc = window.location as unknown as { reload?: () => void };
  const reload = loc.reload;
  let reloads = 0;
  try {
    loc.reload = () => void reloads++;
    const select = page.find("layout-preset");
    assert.deepEqual(select!.querySelectorAll("[value]").map((o) => text(o)).filter(Boolean), ["Classic", "Minimal: tools in a rail at the left"]);
    assert.equal(String(reactProps(select).value), "classic");
    assert.equal(page.find("layout-preset-pending") === null, true, "nothing to reload for");
    assert.equal(page.find("layout-preset-rail") === null, true, "the classic UI has no rail");

    await act(async () => reactProps(select).onChange({ target: { value: "minimal" } }));
    assert.equal(localStorage.getItem(F.PRESET_STORAGE_KEY), "minimal");
    assert.match(text(page.find("layout-preset-pending")!), /^Applies after a reload/);
    assert.equal(F.startupPreset(), "classic", "the page on screen keeps its layout");
    await press(page.find("layout-preset-reload"), "Reload now");
    assert.equal(reloads, 1);
    // Back to what the page shows: nothing pending.
    await act(async () => reactProps(page.find("layout-preset")).onChange({ target: { value: "classic" } }));
    assert.equal(page.find("layout-preset-pending") === null, true);
  } finally {
    loc.reload = reload;
    await page.unmount();
    localStorage.removeItem(F.PRESET_STORAGE_KEY);
  }
});

test("the stored choice picks the layout; ?preset= in the address overrides it and leaves it as it was", async () => {
  resetScene();
  try {
    localStorage.setItem(F.PRESET_STORAGE_KEY, "minimal");
    let page = await mountAt("http://localhost/");
    assert.equal(page.find("minimal-rail") !== null, true, "Minimal, from the stored choice");
    await page.unmount();
    page = await mountAt("http://localhost/?preset=classic");
    assert.equal(page.find("minimal-rail") === null, true, "the address wins");
    assert.equal(localStorage.getItem(F.PRESET_STORAGE_KEY), "minimal", "and is not stored");
    await page.unmount();
    // Options, on such a page: the choice as stored, and why it does not show.
    page = await mountAt("http://localhost/?preset=classic", React.createElement(LayoutPresetOptions));
    assert.equal(String(reactProps(page.find("layout-preset")).value), "minimal");
    assert.match(text(page.find("layout-preset-address")!), /\?preset=classic/);
    assert.equal(page.find("layout-preset-reload") === null, true, "a reload would not change it");
    await page.unmount();
  } finally {
    localStorage.removeItem(F.PRESET_STORAGE_KEY);
  }
});

test("a composed UI shell keeps its own layout: no Minimal chrome, no Layout option", async () => {
  resetScene();
  registerCoreCommands();
  U.registerUiShell({ id: U.CORE_UI_SHELL_ID, label: "Classic" }, "core");
  U.registerUiShell({ id: "desk", label: "Desk" }, "core");
  const off = U.setUiShellSwitchHost(() => true);
  try {
    U.setActiveUiShell("desk");
    assert.equal(U.activeUiShellId(), "desk");
    const page = await mountAt("http://localhost/?preset=minimal");
    assert.doesNotMatch(markup(page.el), /minimal-|data-minimal-preset/);
    await page.unmount();
    const options = await mountAt("http://localhost/", React.createElement(LayoutPresetOptions));
    assert.equal(options.find("layout-preset") === null, true);
    await options.unmount();
    assert.equal(getCommand(RAIL_COMMAND_ID)!.when!(), false);
  } finally {
    U.setActiveUiShell(U.CORE_UI_SHELL_ID);
    off();
    assert.equal(U.activeUiShellId(), U.CORE_UI_SHELL_ID);
    localStorage.removeItem(U.UI_SHELL_STORAGE_KEY);
  }
});

test("the rail hides and comes back: its own button, the handle, the command and Options; remembered, never by hover", async () => {
  resetScene();
  registerCoreCommands();
  const railShown = (page: Awaited<ReturnType<typeof mountAt>>) => page.find("minimal-rail") !== null;
  let page = await mountAt("http://localhost/?preset=minimal");
  try {
    assert.equal(railShown(page), true, "shown unless hidden");
    assert.equal(page.find("minimal-rail-show") === null, true);
    const buttons = buttonsUnder(page.find("minimal-rail")!);
    assert.equal(buttons[buttons.length - 1].label, "Hide the tool rail", "the rail's last entry");
    await press(page.find("minimal-rail-hide"), "Hide the tool rail");
    assert.equal(railShown(page), false);
    const handle = page.find("minimal-rail-show")!;
    assert.equal(handle.tagName, "BUTTON");
    assert.equal(handle.getAttribute("aria-label"), "Show the tool rail");
    assert.equal(handle.getAttribute("tabindex"), null, "in the Tab order");
    const props = reactProps(handle);
    assert.deepEqual(Object.keys(props).filter((k) => /^on(Mouse|Pointer|Focus)/.test(k)), [], "a press shows it, nothing else");
    // Remembered.
    assert.match(localStorage.getItem("ada.minimal.rail") ?? "", /"hidden":true/);
    await page.unmount();
    page = await mountAt("http://localhost/?preset=minimal");
    assert.equal(railShown(page), false);
    await press(page.find("minimal-rail-show"), "Show the tool rail");
    assert.equal(railShown(page), true);

    const cmd = getCommand(RAIL_COMMAND_ID)!;
    assert.equal(cmd.label, "Hide / show the tool rail");
    assert.equal(cmd.when!(), true);
    await act(async () => void runCommand(RAIL_COMMAND_ID));
    assert.equal(railShown(page), false);
    const options = await mountAt("http://localhost/?preset=minimal", React.createElement(LayoutPresetOptions));
    await act(async () => reactProps(options.find("layout-preset-rail")).onChange({}));
    await options.unmount();
    assert.equal(railShown(page), true, "Options shows it again");
  } finally {
    await page.unmount();
    await act(async () => useRailStore.getState().setRailHidden(false));
  }
  // A phone has the tab bar, hidden rail or not.
  await act(async () => useRailStore.getState().setRailHidden(true));
  await onPhone(async () => {
    const phone = await mountAt("http://localhost/?preset=minimal");
    try {
      assert.equal(phone.find("minimal-tabbar") !== null, true);
      assert.equal(phone.find("minimal-rail-show") === null, true);
      assert.equal(getCommand(RAIL_COMMAND_ID)!.when!(), false);
    } finally {
      await phone.unmount();
    }
  });
  // The classic UI is untouched by it.
  const classic = await mountAt("http://localhost/");
  assert.doesNotMatch(markup(classic.el), /minimal-/);
  assert.equal(getCommand(RAIL_COMMAND_ID)!.when!(), false);
  await classic.unmount();
  useRailStore.getState().setRailHidden(false);
});

test("the selected-object panel closes with its button and with Escape, unless something on top has the key", async () => {
  resetScene();
  const page = await mountAt("http://localhost/?preset=minimal");
  const open = () => isPanelOpen(CORE_PANEL_IDS.objectInfo);
  const show = async () => {
    await act(async () => void reveal(CORE_PANEL_IDS.objectInfo));
    await settle();
  };
  const { useCellBuilderStore } = await import("@/state/cellBuilderStore");
  try {
    await show();
    assert.equal(page.el.querySelectorAll('[data-testid="minimal-properties-panel"]').length, 1);
    assert.equal((markup(page.el).match(/>Object info<\/h2>/g) ?? []).length, 1, "the classic box is not drawn beside it");
    await press(page.find("minimal-properties-close"), "Close");
    assert.equal(open(), false);

    await show();
    await escape();
    assert.equal(open(), false, "Escape closes it");

    // A field keeps its Escape.
    await show();
    const field = dom.miniDocument.createElement("input");
    await escape(field);
    assert.equal(open(), true, "typing in a field");

    // A menu or a dialog that closes on Escape without marking the key as used.
    for (const [attr, value] of [["role", "menu"], ["role", "dialog"], ["aria-modal", "true"]]) {
      const top = dom.miniDocument.createElement("div");
      top.setAttribute(attr, value);
      dom.miniDocument.body.appendChild(top);
      const closeTop = (e: unknown) => void ((e as { key: string }).key === "Escape" && top.remove());
      (window as unknown as { addEventListener: (t: string, f: (e: unknown) => void) => void }).addEventListener("keydown", closeTop);
      await escape();
      (window as unknown as { removeEventListener: (t: string, f: (e: unknown) => void) => void }).removeEventListener("keydown", closeTop);
      assert.equal(open(), true, `${attr}=${value} took the first Escape`);
    }

    // The builder stepping back a layer, before this hears the key.
    const w = window as unknown as { dispatchEvent: (e: unknown) => boolean };
    const dispatch = w.dispatchEvent;
    w.dispatchEvent = (e) => {
      useCellBuilderStore.setState({});
      return dispatch(e);
    };
    await escape();
    w.dispatchEvent = dispatch;
    assert.equal(open(), true, "the builder took it");

    // A sheet of the layout's own goes first.
    await press(page.find("minimal-tool-help"), "Help");
    assert.equal(open(), true);
    assert.equal(menuHoldsEscape(), true, "the builder and a measurement leave the key to the menu");
    await escape();
    assert.equal(menuHoldsEscape(), false);
    assert.equal(page.find("minimal-help-menu") === null, true);
    assert.equal(open(), true, "one press, one thing closed");
    await escape();
    assert.equal(open(), false);
  } finally {
    await page.unmount();
    hide(CORE_PANEL_IDS.objectInfo);
  }
});

test("on a phone the selected-object panel is a sheet: at most half the height, opaque, a 44 px close, no window buttons", async () => {
  resetScene();
  const floatable = /Float in a window|Move panel|own window/i;
  await act(async () => setCustomisablePanels(true));
  try {
    // With the panels customisable the wide layout keeps those buttons.
    await act(async () => void reveal(CORE_PANEL_IDS.objectInfo));
    const wide = await mountAt("http://localhost/?preset=minimal");
    assert.match(markup(wide.find("minimal-properties-panel")!), floatable);
    assert.equal(wide.find("minimal-properties-close") !== null, true);
    await wide.unmount();
    // Even a panel left in a window of its own is the sheet on a phone.
    for (const floated of [false, true]) {
      if (floated) await act(async () => void floatOut(CORE_PANEL_IDS.objectInfo));
      await onPhone(async () => {
        const page = await mountAt("http://localhost/?preset=minimal");
        try {
          const panel = page.find("minimal-properties-panel");
          assert.equal(panel !== null, true, `floated: ${floated}`);
          assert.equal((markup(page.el).match(/minimal-properties-panel/g) ?? []).length, 1);
          assert.equal(dom.miniDocument.body.querySelectorAll(`[${ZONE_PANEL_ATTR}="core:object-info"]`).length, 0, "no window of it");
          assert.match(classOf(panel), /\bbottom-0\b.*\bz-30\b.*max-h-\[50%\]/);
          assert.match(classOf(panel), /background:linear-gradient\(.*--ada-window-base,#111827/, "an opaque colour under the theme's");
          assert.match(classOf(page.find("minimal-properties-body")), /min-h-0 overflow-y-auto/);
          assert.match(classOf(page.find("minimal-properties-close")), /h-11 w-11/);
          assert.doesNotMatch(markup(panel!), floatable);
          await press(page.find("minimal-properties-close"), "Close");
          assert.equal(isPanelOpen(CORE_PANEL_IDS.objectInfo), false);
        } finally {
          await page.unmount();
          await act(async () => void reveal(CORE_PANEL_IDS.objectInfo));
        }
      });
    }
  } finally {
    await act(async () => {
      backHome(CORE_PANEL_IDS.objectInfo);
      setCustomisablePanels(false);
      hide(CORE_PANEL_IDS.objectInfo);
    });
  }
});

test("a minimised panel comes back at the first press of its button or command: in front, with the focus, never closed unseen", async () => {
  resetScene();
  registerCoreCommands();
  const { minimisePanel } = await import("@/layout/reducers");
  const { classicDoc, updateClassic } = await import("@/layout/presets/classicPlace");
  const { listCommands } = await import("@/layout/commands");
  const { bringBackPanel, isPanelToggledOn, toggle } = await import("@/layout/reveal");
  const { toggleTreeFocus } = await import("@/utils/tree_view/treeKeyboard");
  const info = CORE_PANEL_IDS.objectInfo;
  const tree = CORE_PANEL_IDS.tree;
  // Focus, as far as a window asks for it: its first button, which the mini DOM neither finds nor focuses.
  const proto = dom.MiniElement.prototype as unknown as Record<string, unknown>;
  const before = { all: proto.querySelectorAll as (sel: string) => El[], focus: proto.focus, rects: proto.getClientRects };
  let focused: El | null = null;
  proto.querySelectorAll = function (this: El, sel: string) {
    return /^(a|button)\b.*,/.test(sel) ? buttonsUnder(this).map((b) => b.el) : before.all.call(this, sel);
  };
  proto.focus = function (this: El) {
    focused = this;
  };
  proto.getClientRects = () => [{}];
  const v = standInViewport();
  const off = setActiveViewport(v.vp as never);
  const windowOf = (id: string) => dom.miniDocument.body.querySelector(`[${ZONE_PANEL_ATTR}="${id}"]`);
  const minimise = async (id: string) => {
    await act(async () => updateClassic((d) => minimisePanel(d, id)));
    await settle();
    focused = null;
  };
  const isBack = (id: string, how: string) => {
    const w = windowOf(id);
    assert.equal(w !== null, true, `${how}: the window is up`);
    assert.equal(isPanelOpen(id), true, `${how}: open`);
    const z = classicDoc().floats;
    assert.equal(Math.max(...Object.values(z).map((f) => f!.z)), z[id]!.z, `${how}: in front`);
    let at: InstanceType<typeof dom.MiniNode> | null = focused;
    while (at && at !== w) at = at.parentNode as typeof at;
    assert.equal(at === w, true, `${how}: the focus is in it`);
  };
  /** The command as the palette lists it. */
  const command = (id: string) => listCommands({ toggle: (p) => void toggle(p), isOpen: isPanelToggledOn }).find((c) => c.id === `panel:${id}`)!;
  await act(async () => setCustomisablePanels(true));
  const page = await mountAt("http://localhost/?preset=minimal");
  try {
    await act(async () => {
      useSceneFrameStore.setState({ hasContent: true });
      v.select(["7"]);
      for (const id of [tree, info]) {
        reveal(id);
        floatOut(id);
      }
    });
    await settle();
    const presses: [string, string, () => Promise<void>][] = [
      [tree, "the rail's tree button", () => press(page.find("minimal-tool-tree"), "tree")],
      [tree, "the tree command", () => act(async () => void command(tree).run())],
      [tree, "the command of a tab of it", () => act(async () => void command(`${tree}:tab:files`).run())],
      [tree, "the tree shortcut", () => act(async () => toggleTreeFocus())],
      [info, "the rail's Object info button", () => press(page.find("minimal-tool-properties"), "Object info")],
      [info, "the bar's Object info button", () => press(page.find("minimal-properties"), "Object info")],
      [info, "the Object info command", () => act(async () => void command(info).run())],
    ];
    for (const [id, how, run] of presses) {
      const button = () => page.find(id === tree ? "minimal-tool-tree" : "minimal-tool-properties")!.getAttribute("aria-pressed");
      // The tree button does not close the info window; the info buttons do not close the tree's.
      assert.equal(button(), "true", `${how}: on while the window is up`);
      assert.equal(windowOf(id) !== null, true);
      await minimise(id);
      assert.equal(windowOf(id) === null, true);
      assert.equal(button(), "false", `${how}: not drawn as on while minimised`);
      if (id === info) assert.equal(page.find("minimal-properties")!.getAttribute("aria-pressed"), "false");
      assert.equal(command(id).checked!(), false, `${how}: no tick in the palette`);
      await run();
      await settle();
      isBack(id, how);
      assert.equal(button(), "true", how);
    }
    // On screen, a press closes it as before.
    await press(page.find("minimal-tool-properties"), "Object info");
    assert.equal(isPanelOpen(info), false);
    // A phone shows it as its sheet, minimised window or not: a toggle closes that.
    await act(async () => void reveal(info));
    await minimise(info);
    await onPhone(async () => assert.equal(bringBackPanel(info), false));
  } finally {
    await page.unmount();
    off();
    Object.assign(proto, { querySelectorAll: before.all, focus: before.focus, getClientRects: before.rects });
  }
  try {
    // The classic layout has its tray: a toggle there closes a minimised panel, as ever.
    assert.equal(classicDoc().minimised.includes(info), true);
    const classic = await mountAt("http://localhost/");
    assert.equal(isPanelToggledOn(info), true);
    await act(async () => void toggle(info));
    assert.equal(isPanelOpen(info), false);
    await classic.unmount();
  } finally {
    await act(async () => {
      for (const id of [tree, info]) {
        backHome(id);
        hide(id);
      }
      setCustomisablePanels(false);
    });
  }
});

// ---------------------------------------------------------------------------
// The Storage panel's button: Open where it offers its choices, else one of its own.
// ---------------------------------------------------------------------------

const { PANEL_TOGGLE_ATTR } = await import("@/layout/zoneKeys");
const { restoreFocus } = await import("@/layout/zoneFocus");
const storagePanel = CORE_PANEL_IDS.storage;
const storageButtons = (page: { el: El }) => page.el.querySelectorAll(`[${PANEL_TOGGLE_ATTR}="${storagePanel}"]`).map((b) => b.getAttribute("data-testid"));

/** Open is the Storage panel's button: on while the panel is on screen, and one press closes it. */
async function openTogglesStorage(page: Awaited<ReturnType<typeof mountAt>>): Promise<void> {
  const open = () => page.find("minimal-tool-open")!;
  const pressed = () => open().getAttribute("aria-pressed");
  assert.deepEqual(storageButtons(page), ["minimal-tool-open"], "marked as the panel's button, and the only one");
  assert.equal(pressed(), "false");
  const off = classOf(open());
  await press(open(), "Open");
  assert.equal(page.find("minimal-sheet-open") !== null, true, "the choices");
  await press(page.find("minimal-open-storage"), "Online storage");
  assert.equal(isPanelOpen(storagePanel), true);
  assert.equal(page.find("minimal-sheet-open") === null, true, "the choices make way");
  assert.equal(pressed(), "true", "on while the panel is on screen");
  assert.notEqual(classOf(open()), off, "and drawn so");
  await press(open(), "Open, with the panel on screen");
  assert.equal(isPanelOpen(storagePanel), false, "one press closes it");
  assert.equal(page.find("minimal-sheet-open") === null, true, "and opens nothing");
  assert.equal(pressed(), "false");
  assert.equal(classOf(open()), off);
}

test("storage where Open offers its choices: no button of its own; Open is on while the panel is, and closes it", async () => {
  resetAssets();
  await withScopes(true, [PERSONAL, PROJECT], async (page) => {
    assert.equal(page.find("minimal-tool-storage") === null, true, "the rail has no second button");
    await openTogglesStorage(page);
    // Opened in another way (its command) while the choices are up: on, and one press puts both away.
    const { listCommands } = await import("@/layout/commands");
    const { toggle } = await import("@/layout/reveal");
    const command = listCommands({ toggle: (p) => void toggle(p), isOpen: isPanelOpen }).find((c) => c.id === `panel:${storagePanel}`);
    assert.ok(command, "the palette's entry stays");
    await press(page.find("minimal-tool-open"), "Open");
    await act(async () => void command!.run());
    await settle();
    assert.equal(page.find("minimal-tool-open")!.getAttribute("aria-pressed"), "true");
    await press(page.find("minimal-tool-open"), "Open, with both up");
    assert.equal(isPanelOpen(storagePanel), false);
    assert.equal(page.find("minimal-sheet-open") === null, true);
  });
});

test("storage where Open opens a file at once (a server without scopes): its own button opens and closes the panel", async () => {
  await withScopes(true, [], async (page) => {
    assert.deepEqual(storageButtons(page), ["minimal-tool-storage"]);
    const own = () => page.find("minimal-tool-storage")!;
    assert.equal(own().getAttribute("aria-pressed"), "false");
    await press(own(), "Storage");
    assert.equal(isPanelOpen(storagePanel), true);
    assert.equal(own().getAttribute("aria-pressed"), "true");
    assert.equal(page.find("minimal-tool-open")!.getAttribute("aria-pressed"), null, "Open is no toggle there");
    await press(own(), "Storage again");
    assert.equal(isPanelOpen(storagePanel), false);
  });
});

test("storage on a phone: in More only without scopes; else the Files tab is its button", async () => {
  resetAssets();
  await onPhone(async () => {
    await withScopes(true, [PERSONAL, PROJECT], async (page) => {
      await press(page.find("minimal-tool-more"), "More");
      assert.equal(page.find("minimal-tool-measure") !== null, true, "More is up");
      assert.equal(page.find("minimal-tool-storage") === null, true, "More has no Storage");
      await press(page.find("minimal-tool-more"), "More again");
      await openTogglesStorage(page);
    });
    await withScopes(true, [], async (page) => {
      await press(page.find("minimal-tool-more"), "More");
      await press(page.find("minimal-tool-storage"), "Storage in More");
      assert.equal(isPanelOpen(storagePanel), true);
    });
  });
});

test("storage in a window: Open is off while it is minimised, and Online storage brings it back with the focus; closed, the focus goes to Open", async () => {
  resetAssets();
  const { minimisePanel } = await import("@/layout/reducers");
  const { classicDoc, updateClassic } = await import("@/layout/presets/classicPlace");
  // Focus, as far as a window asks for it: its first button, which the mini DOM neither finds nor focuses.
  const proto = dom.MiniElement.prototype as unknown as Record<string, unknown>;
  const before = { all: proto.querySelectorAll as (sel: string) => El[], focus: proto.focus, rects: proto.getClientRects };
  let focused: El | null = null;
  proto.querySelectorAll = function (this: El, sel: string) {
    return /^(a|button)\b.*,/.test(sel) ? buttonsUnder(this).map((b) => b.el) : before.all.call(this, sel);
  };
  proto.focus = function (this: El) {
    focused = this;
  };
  proto.getClientRects = () => [{}];
  const windowOf = () => dom.miniDocument.body.querySelector(`[${ZONE_PANEL_ATTR}="${storagePanel}"]`);
  const focusInWindow = () => {
    let at: InstanceType<typeof dom.MiniNode> | null = focused;
    while (at && at !== windowOf()) at = at.parentNode as typeof at;
    return at !== null;
  };
  await act(async () => setCustomisablePanels(true));
  try {
    await withScopes(true, [PERSONAL, PROJECT], async (page) => {
      const pressed = () => page.find("minimal-tool-open")!.getAttribute("aria-pressed");
      await act(async () => {
        reveal(storagePanel);
        floatOut(storagePanel);
      });
      await settle();
      assert.equal(windowOf() !== null, true);
      assert.equal(pressed(), "true", "on while the window is up");
      await act(async () => updateClassic((d) => minimisePanel(d, storagePanel)));
      await settle();
      assert.equal(windowOf() === null, true);
      assert.equal(pressed(), "false", "off while it is minimised");
      // Twice: brought back from minimised, then opened again after it was closed.
      for (const how of ["minimised", "closed"]) {
        focused = null;
        await press(page.find("minimal-tool-open"), "Open");
        assert.equal(page.find("minimal-sheet-open") !== null, true, `${how}: the choices`);
        await press(page.find("minimal-open-storage"), "Online storage");
        assert.equal(windowOf() !== null, true, `${how}: the window is back`);
        assert.equal(classicDoc().minimised.includes(storagePanel), false);
        assert.equal(focusInWindow(), true, `${how}: with the focus in it`);
        assert.equal(pressed(), "true");
        await press(page.find("minimal-tool-open"), "Open, with the window up");
        assert.equal(isPanelOpen(storagePanel), false, `${how}: one press closes it`);
      }
      focused = null;
      restoreFocus(storagePanel, null);
      assert.equal((focused as El | null)?.getAttribute("data-testid"), "minimal-tool-open", "the focus of a closed window goes to its button");
    });
  } finally {
    Object.assign(proto, { querySelectorAll: before.all, focus: before.focus, getClientRects: before.rects });
    await act(async () => {
      backHome(storagePanel);
      hide(storagePanel);
      setCustomisablePanels(false);
    });
  }
});

test("storage on a phone takes turns with a tool's sheet, and Escape and its button act on the one on screen", async () => {
  resetScene();
  resetAssets();
  await onPhone(async () => {
    await withScopes(true, [PERSONAL, PROJECT], async (page) => {
      const isAway = (el: El | null) => (el as unknown as { style: { visibility?: string } }).style.visibility === "hidden";
      const storage = () => isAway(page.el.querySelector(`[data-column-slot="${storagePanel}"]`));
      const section = () => isAway(page.find("minimal-sheet-section"));
      const pressed = () => page.find("minimal-tool-open")!.getAttribute("aria-pressed");
      await press(page.find("minimal-tool-section"), "Section");
      await act(async () => void reveal(storagePanel));
      await settle();
      assert.deepEqual([storage(), section(), pressed()], [false, true, "true"]);
      await escape();
      assert.equal(page.find("minimal-sheet-section") !== null, true, "Escape does not close Section unseen");
      await press(page.find("minimal-tool-open"), "Files");
      assert.equal(isPanelOpen(storagePanel), false);
      assert.equal(section(), false, "Section is back");

      await act(async () => void reveal(storagePanel));
      await act(async () => void reveal(CORE_PANEL_IDS.scene));
      await settle();
      assert.deepEqual([storage(), pressed()], [true, "false"]);
      await act(async () => void hide(CORE_PANEL_IDS.scene));
      await settle();
      assert.equal(storage(), false);
      await act(async () => void hide(storagePanel));
    });
  });
});
