// The Mirror panel: a non-modal floating window, draggable by its header, with per-rider-kind
// checkboxes (Equipments, Openings, plus any registered plugin kinds).
// Mounted for real with react-dom/client over a minimal DOM (fixtures/miniDom).

import assert from "node:assert/strict";
import { test } from "node:test";

const dom = await import("../fixtures/miniDom");
await import("../fixtures/panelRealm");

const React = (await import("react")).default;
const { act } = await import("react");
const { createRoot } = await import("react-dom/client");
const { useCellBuilderStore } = await import("@/state/cellBuilderStore");
const CellBuilderMirrorPanel = (await import("@/components/viewer/CellBuilderMirrorPanel")).default;

const st = () => useCellBuilderStore.getState();

function model() {
  useCellBuilderStore.setState({
    active: { modelId: "m", name: "demo/demo", revision: 1 },
    cells: {
      room: { id: "room", name: "Room", kind: "cell", group: "Hull", origin: [0, 0, 0], size: [4, 4, 3] },
      pump: { id: "pump", name: "Pump", kind: "equipment", origin: [1, 1, 0], size: [1, 1, 1], params: {} },
    },
    groups: [{ name: "Hull", blueprint: "bp" }],
    loftMembers: [],
    activeGroup: null,
    selection: null,
    selectedCellIds: [],
    selectedRefIds: [],
    placingCopyIds: null,
    mirrorDraft: null,
  } as never);
  st().insertOpeningOnFace("room", 0, "door");
}

const dialogs = () => dom.miniDocument.querySelectorAll('[role="dialog"]').filter((e) => e.getAttribute("aria-label") === "Mirror");

/** `<input type="checkbox">` elements under `el`: react-dom sets an input's "type"/"checked" as
 *  direct DOM properties (not attributes), so miniDom's attribute-only selectors cannot find
 *  them -- walk the (real) child nodes instead. */
type MiniCheckbox = { tagName: string; type?: string; checked?: boolean; childNodes: unknown[] };
function checkboxesOf(el: MiniCheckbox): MiniCheckbox[] {
  const out: MiniCheckbox[] = [];
  const walk = (n: MiniCheckbox) => {
    for (const c of n.childNodes as MiniCheckbox[]) {
      if (c.tagName === "INPUT" && c.type === "checkbox") out.push(c);
      walk(c);
    }
  };
  walk(el);
  return out;
}

async function mount() {
  const el = dom.container();
  const root = createRoot(el as unknown as Element);
  await act(async () => root.render(React.createElement(CellBuilderMirrorPanel)));
  return root;
}

test("nothing renders while the panel is closed", async () => {
  model();
  const root = await mount();
  try {
    assert.equal(dialogs().length, 0);
  } finally {
    await act(async () => root.unmount());
  }
});

test("open: a dialog with a Close button and the present rider kinds, ticked, with counts", async () => {
  model();
  st().selectItems(["room"], "only");
  st().openMirror();
  const root = await mount();
  try {
    const [dlg] = dialogs();
    assert.ok(dlg, "the Mirror dialog is rendered");
    const close = dlg.querySelectorAll('[aria-label="Close"]');
    assert.equal(close.length, 1, "a close (X) button is rendered");
    const text = dlg.textContent;
    assert.ok(text.includes("Equipments"), text);
    assert.ok(text.includes("Openings"), text);
    assert.ok(/Equipments.*\(1\)/.test(text), "one equipment (pump)");
    assert.ok(/Openings.*\(1\)/.test(text), "one door (insertOpeningOnFace once)");
    const checkboxes = checkboxesOf(dlg as unknown as MiniCheckbox);
    assert.equal(checkboxes.length, 2, "one checkbox per present rider kind");
    for (const box of checkboxes) assert.equal(box.checked, true, "ticked by default");
  } finally {
    await act(async () => root.unmount());
  }
});

test("mousedown/click outside is never wired to cancel the panel (the viewer stays interactive)", async () => {
  model();
  st().selectItems(["room"], "only");
  st().openMirror();
  const calls: string[] = [];
  const orig = dom.miniDocument.addEventListener.bind(dom.miniDocument);
  dom.miniDocument.addEventListener = ((type: string, ...rest: unknown[]) => {
    calls.push(type);
    return (orig as (...a: unknown[]) => void)(type, ...rest);
  }) as typeof dom.miniDocument.addEventListener;
  const root = await mount();
  try {
    assert.ok(!calls.includes("mousedown"), `document got a mousedown listener: ${calls.join(", ")}`);
    assert.ok(!calls.includes("click"), `document got a click listener: ${calls.join(", ")}`);
  } finally {
    await act(async () => root.unmount());
    dom.miniDocument.addEventListener = orig;
  }
});

test("Escape still cancels the panel", async () => {
  model();
  st().selectItems(["room"], "only");
  st().openMirror();
  const root = await mount();
  try {
    assert.ok(st().mirrorDraft, "open before Escape");
    await act(async () => dom.pressKey("Escape"));
    assert.equal(st().mirrorDraft, null, "Escape still cancels");
  } finally {
    await act(async () => root.unmount());
  }
});

test("unticking a rider kind in the store is reflected on the next render", async () => {
  model();
  st().selectItems(["room"], "only");
  st().openMirror();
  const root = await mount();
  try {
    await act(async () => st().setMirrorRiderEnabled("equipments", false));
    const [dlg] = dialogs();
    const checkboxes = checkboxesOf(dlg as unknown as MiniCheckbox);
    // Equipments is listed first (equipments, then openings, then plugin kinds).
    assert.equal(checkboxes[0].checked, false);
    assert.equal(checkboxes[1].checked, true);
  } finally {
    await act(async () => root.unmount());
  }
});
