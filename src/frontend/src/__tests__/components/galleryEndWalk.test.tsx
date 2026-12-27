// The gallery bar's close button: on both bars, it turns the gallery off, and a keyboard press
// leaves the focus on something that is still there.

import assert from "node:assert/strict";
import { beforeEach, test } from "node:test";

const dom = await import("../fixtures/miniDom");
await import("../fixtures/panelRealm");
const { fire, settle } = await import("../fixtures/miniFocus");

const React = (await import("react")).default;
const { act } = await import("react");
const { createRoot } = await import("react-dom/client");
const { useGalleryStore } = await import("@/state/galleryStore");
const { setShortcutOverrides } = await import("@/layout/shortcuts");
const { CORE_PANEL_IDS } = await import("@/layout/corePanelIds");
const GalleryControls = (await import("@/components/viewer/GalleryControls")).default;

type El = InstanceType<typeof dom.MiniElement> & { isConnected?: boolean };
const doc = dom.miniDocument;
Object.defineProperty(dom.MiniElement.prototype, "isConnected", { get(this: El) { return doc.contains(this); } });
let hidden = new Set<El>();
Object.assign(dom.MiniElement.prototype, { getClientRects(this: El) { return hidden.has(this) ? [] : [{}]; } });

const add = (attrs: Record<string, string>): El => {
  const el = doc.createElement("button");
  for (const [k, v] of Object.entries(attrs)) el.setAttribute(k, v);
  doc.body.appendChild(el);
  return el;
};
const closers = () => doc.querySelectorAll('[aria-label="End the walk"]');

beforeEach(() => {
  hidden = new Set();
  setShortcutOverrides(undefined);
  for (const c of [...doc.body.childNodes]) doc.body.removeChild(c);
});

/** The bar over a page, its walk started from `opener`. */
async function walking(opener: El | null, run: () => Promise<void>) {
  const root = createRoot(dom.container() as unknown as Element);
  useGalleryStore.setState({ enabled: false });
  await act(async () => root.render(React.createElement(GalleryControls)));
  doc.activeElement = opener ?? doc.body;
  await act(async () => useGalleryStore.getState().setEnabled(true));
  try {
    await run();
  } finally {
    await act(async () => root.unmount());
    await settle();
  }
}

test("both bars end with the button, in their first row, and it turns the gallery off", async () => {
  for (const at of [0, 1]) {
    await walking(null, async () => {
      assert.equal(closers().length, 2);
      const b = closers()[at];
      assert.ok(b.parentNode!.lastChild === b, "last in its row");
      const row = b.parentNode as El;
      assert.ok(row.querySelector('[aria-label="Previous"]') && row.querySelector('[aria-label="Next"]'), "the row of Previous and Next");
      await fire(b, "onClick", { detail: 1 });
      assert.equal(useGalleryStore.getState().enabled, false);
      assert.equal(closers().length, 0);
    });
  }
});

test("the tooltip has the shortcut as it is bound now, or none", async () => {
  await walking(null, async () => {
    const title = () => closers()[0].getAttribute("title");
    assert.equal(title(), "End the walk (Shift+W)");
    await act(async () => setShortcutOverrides({ "core:toggle-gallery": "Alt+G" }));
    assert.equal(title(), "End the walk (Alt+G)");
    await act(async () => setShortcutOverrides({ "core:toggle-gallery": null }));
    assert.equal(title(), "End the walk");
  });
});

test("pressed by keyboard, the focus goes back to what started the walk", async () => {
  const walk = add({ id: "walk" });
  await walking(walk, async () => {
    closers()[0].focus();
    await fire(closers()[0], "onClick", { detail: 0 });
    assert.equal(doc.activeElement?.id, "walk");
  });
});

test("with that gone, to the Storage button; with that hidden too, to the 3D view", async () => {
  for (const storageHidden of [false, true]) {
    const walk = add({ id: "walk" });
    const storage = add({ id: "storage", "data-toolbar-button": CORE_PANEL_IDS.storage });
    const view = add({ id: "canvasParent" });
    if (storageHidden) hidden.add(storage);
    await walking(walk, async () => {
      walk.remove();
      closers()[1].focus();
      await fire(closers()[1], "onClick", { detail: 0 });
      assert.equal(doc.activeElement?.id, storageHidden ? "canvasParent" : "storage");
      assert.equal(view.getAttribute("tabindex"), storageHidden ? "-1" : null);
    });
    storage.remove();
    view.remove();
  }
});

test("pressed by pointer, the focus is not moved onto a button that Space would press", async () => {
  const walk = add({ id: "walk" });
  await walking(walk, async () => {
    const b = closers()[1];
    b.focus();
    await fire(b, "onClick", { detail: 1 });
    assert.ok(doc.activeElement !== walk);
  });
});
