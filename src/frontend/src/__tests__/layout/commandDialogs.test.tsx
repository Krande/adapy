// Every core command that opens a dialog gets it drawn, once, in each layout of core's own UI: the
// palette offers the same commands in all of them, and a dialog no host draws is a command that does
// nothing. The commands are found by what they call, and the type checker keeps the list of dialogs
// whole, so a new one of either is covered as it is added.
//
// The real layouts over a minimal DOM; the 3D canvas is stood in for (WebGL).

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
  // A dialog looks for what can take the focus with a selector the mini DOM cannot read: nothing can.
  const proto = dom.MiniElement.prototype as unknown as { querySelectorAll(sel: string): unknown[] };
  const all = proto.querySelectorAll;
  proto.querySelectorAll = function (this: unknown, sel: string) {
    try {
      return all.call(this, sel);
    } catch {
      return [];
    }
  };
}

const React = (await import("react")).default;
const { act } = await import("react");
const { createRoot } = await import("react-dom/client");
const { default: ComposedLayout } = await import("@/layout/ComposedLayout");
const { closeCoreDialog, openCoreDialog } = await import("@/layout/coreDialogs");
const { coreCommandSpecs } = await import("@/layout/coreCommands");
const { CORE_COMMAND_IDS: ID } = await import("@/layout/coreCommandIds");
const { ClassicLayoutPart, MinimalLayoutPart } = await import("@/layout/firstPictureParts");
const { layoutStore, memoryLayoutPersistence } = await import("@/layout/layoutStore");
const { resetStartupPreset } = await import("@/layout/presets/presetFlag");
const { AdaViewerProvider } = await import("@/state/AdaViewerContext");
await Promise.all([ClassicLayoutPart.load(), MinimalLayoutPart.load()]);
await layoutStore.getState().hydrate(memoryLayoutPersistence());

type El = InstanceType<typeof dom.MiniElement>;

const settle = (turns = 3) =>
  act(async () => {
    for (let i = 0; i < turns; i++) await new Promise((r) => setTimeout(r, 0));
  });

async function mount(node: React.ReactNode) {
  const el = dom.container();
  const root = createRoot(el as unknown as Element);
  await act(async () => root.render(React.createElement(AdaViewerProvider, null, node)));
  await settle(20);
  return { el, unmount: () => act(async () => root.unmount()) };
}

const dialogs = (el: El): string[] =>
  el.querySelectorAll('[role="dialog"]').map((d) => d.getAttribute("aria-label") ?? d.getAttribute("data-testid") ?? "a dialog");

/** What `open` brings on screen, once its code has loaded. */
async function drawnBy(open: () => void, el: El): Promise<string[]> {
  await act(async () => open());
  for (let i = 0; i < 100 && !dialogs(el).length; i++) await settle();
  return dialogs(el);
}

async function closeDialogs(): Promise<void> {
  await act(async () => {
    closeCoreDialog();
    dom.pressKey("Escape", {}, dom.miniDocument.body);
  });
  await settle();
}

type Request = import("@/layout/coreDialogs").CoreDialogRequest;
/** One request of every kind there is. */
const REQUESTS: { [K in Request["kind"]]: Extract<Request, { kind: K }> } = {
  about: { kind: "about" },
  "report-issue": { kind: "report-issue" },
  feedback: { kind: "feedback" },
  export: { kind: "export", scope: "model" },
  "object-colour": { kind: "object-colour" },
};

/** The commands that open a dialog, whether or not they are offered now. */
const dialogCommands = () => coreCommandSpecs().filter((c) => /openCoreDialog|openShortcutsDialog/.test(String(c.run)));

test("the commands that open a dialog are found", () => {
  const ids = dialogCommands().map((c) => c.id);
  for (const id of [ID.about, ID.shortcuts, ID.exportModel, ID.exportSelection, ID.reportIssue, ID.feedback, ID.setObjectColour])
    assert.ok(ids.includes(id), `${id} among ${ids.join(", ")}`);
});

for (const [name, href] of [
  ["Classic", "http://localhost/?preset=classic"],
  ["Minimal", "http://localhost/?preset=minimal"],
] as const) {
  test(`${name} draws every dialog, and that of every command that opens one, once`, async () => {
    dom.setLocation(href);
    resetStartupPreset();
    const page = await mount(React.createElement(ComposedLayout, { spec: null }));
    try {
      assert.equal(page.el.querySelector("[data-canvas-stand-in]") !== null, true, "the layout is up");
      assert.equal(page.el.querySelector("[data-minimal-preset]") !== null, name === "Minimal", "the one asked for");
      assert.deepEqual(dialogs(page.el), [], "no dialog to begin with");
      const openers: [string, () => void][] = [
        ...Object.values(REQUESTS).map((r): [string, () => void] => [`the dialog ${r.kind}`, () => openCoreDialog(r)]),
        ...dialogCommands().map((c): [string, () => void] => [c.id, () => void c.run()]),
      ];
      const wrong: string[] = [];
      for (const [what, open] of openers) {
        const drawn = await drawnBy(open, page.el);
        if (drawn.length !== 1) wrong.push(`${what}: drawn ${drawn.length} times`);
        await closeDialogs();
        assert.deepEqual(dialogs(page.el), [], `${what} closes`);
      }
      assert.deepEqual(wrong, []);
    } finally {
      await page.unmount();
    }
  });
}
