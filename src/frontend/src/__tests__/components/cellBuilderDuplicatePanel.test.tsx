// The Duplicate panel ("Also copy"): floating non-modal dialog shown when duplicating space(s)
// that carry riders (equipments, openings, or registered plugin duplicate riders).
// Mounted for real with react-dom/client over a minimal DOM (fixtures/miniDom).

import assert from "node:assert/strict";
import { test } from "node:test";

const dom = await import("../fixtures/miniDom");
await import("../fixtures/panelRealm");

const React = (await import("react")).default;
const { act } = await import("react");
const { createRoot } = await import("react-dom/client");
const { useCellBuilderStore } = await import("@/state/cellBuilderStore");
const CellBuilderDuplicatePanel = (await import("@/components/viewer/CellBuilderDuplicatePanel")).default;

const st = () => useCellBuilderStore.getState();

function model() {
  useCellBuilderStore.setState({
    active: { modelId: "m", name: "demo/demo", revision: 1 },
    cells: {
      room: { id: "room", name: "Room", kind: "cell", group: "Hull", origin: [0, 0, 0], size: [4, 4, 3] },
      pump: { id: "pump", name: "Pump", kind: "equipment", origin: [1, 1, 0], size: [1, 1, 1], params: { SPACE_NAME: "Room" } },
    },
    groups: [{ name: "Hull", blueprint: "bp" }],
    loftMembers: [],
    activeGroup: null,
    selection: null,
    selectedCellIds: [],
    selectedRefIds: [],
    placingCopyIds: null,
    duplicateDraft: null,
  } as never);
  st().insertOpeningOnFace("room", 0, "door");
}

const dialogs = () => dom.miniDocument.querySelectorAll('[role="dialog"]').filter((e) => e.getAttribute("aria-label") === "Duplicate");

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
  await act(async () => root.render(React.createElement(CellBuilderDuplicatePanel)));
  return root;
}

test("nothing renders while the Duplicate panel is closed", async () => {
  model();
  const root = await mount();
  try {
    assert.equal(dialogs().length, 0);
  } finally {
    await act(async () => root.unmount());
  }
});

test("open: renders 'Also copy' checkboxes for present riders, ticked by default, and Escape cancels", async () => {
  model();
  st().selectItems(["room"], "only");
  st().openDuplicate();
  const root = await mount();
  try {
    const [dlg] = dialogs();
    assert.ok(dlg, "Duplicate dialog rendered");
    const text = dlg.textContent;
    assert.ok(text.includes("Also copy"), text);
    assert.ok(/Equipments.*\(1\)/.test(text), text);
    assert.ok(/Openings.*\(1\)/.test(text), text);
    const boxes = checkboxesOf(dlg as unknown as MiniCheckbox);
    assert.equal(boxes.length, 2);
    for (const box of boxes) assert.equal(box.checked, true);

    await act(async () => st().setDuplicateRiderEnabled("openings", false));
    const boxesAfter = checkboxesOf(dialogs()[0] as unknown as MiniCheckbox);
    assert.equal(boxesAfter[0].checked, true);
    assert.equal(boxesAfter[1].checked, false);

    await act(async () => dom.pressKey("Escape"));
    assert.equal(st().duplicateDraft, null, "Escape cancels Duplicate panel");
  } finally {
    await act(async () => root.unmount());
  }
});
