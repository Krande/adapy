// The Duplicate panel: a non-modal floating window with one checkbox per kind of what belongs to the
// selected spaces. Mounted for real with react-dom/client over a minimal DOM (fixtures/miniDom), whose
// elements take no events: a control is worked through the handler React gave it.

import assert from "node:assert/strict";
import { test } from "node:test";

const dom = await import("../fixtures/miniDom");
await import("../fixtures/panelRealm");

const React = (await import("react")).default;
const { act } = await import("react");
const { createRoot } = await import("react-dom/client");
const { useCellBuilderStore } = await import("@/state/cellBuilderStore");
const { registerBuilderDuplicateRiders } = await import("@/plugins/builderDuplicateRiders");
const CellBuilderDuplicatePanel = (await import("@/components/viewer/CellBuilderDuplicatePanel")).default;
const CellBuilderContextMenu = (await import("@/components/viewer/CellBuilderContextMenu")).default;

const st = () => useCellBuilderStore.getState();

type Node = { tagName: string; textContent: string; childNodes: Node[]; checked?: boolean };
type Props = { onClick?: (e?: unknown) => void; onChange?: (e: unknown) => void; type?: string; "aria-label"?: string };
const propsOf = (n: Node): Props => {
  const key = Object.keys(n).find((k) => k.startsWith("__reactProps$"));
  return key ? (n as unknown as Record<string, Props>)[key] : {};
};
const all = (n: Node): Node[] => [n, ...(n.childNodes ?? []).flatMap(all)];
const dialog = () =>
  dom.miniDocument.querySelectorAll('[role="dialog"]').find((e) => e.getAttribute("aria-label") === "Duplicate") as unknown as Node | undefined;
const checkbox = (label: string) => {
  const row = all(dialog()!).find((n) => n.tagName === "LABEL" && n.textContent.startsWith(label))!;
  return all(row).find((n) => n.tagName === "INPUT")!;
};
const button = (name: string) =>
  all(dialog()!).find((n) => n.tagName === "BUTTON" && (n.textContent === name || propsOf(n)["aria-label"] === name))!;
const names = () => Object.values(st().cells).map((c) => c.name).sort();

async function open(run: () => Promise<void>, panel: React.FC = CellBuilderDuplicatePanel) {
  useCellBuilderStore.setState({
    active: { modelId: "m", name: "demo/demo", revision: 1 },
    cells: {
      room: { id: "room", name: "Room", kind: "cell", group: "S1", origin: [0, 0, 0], size: [4, 4, 3] },
      pump: { id: "pump", name: "Pump", kind: "equipment", origin: [1, 1, 0], size: [1, 1, 1], params: { SPACE_NAME: "Room" } },
      door: { id: "door", name: "Door", kind: "opening", origin: [-0.1, 1, 0], size: [0.2, 1, 2], params: { SPACE_NAME: "Room", SPACE_SIDE: "-X" } },
    },
    groups: [{ name: "S1", blueprint: "bp" }],
    loftMembers: [], docExtras: {}, past: [], future: [], placingCopyIds: null, duplicateDraft: null, mirrorDraft: null,
  } as never);
  st().selectItems(["room"], "only");
  const root = createRoot(dom.container() as unknown as Element);
  await act(async () => root.render(React.createElement(panel)));
  try {
    assert.equal(dialog(), undefined, "closed: nothing is drawn");
    await act(async () => void st().startDuplicate());
    await run();
  } finally {
    await act(async () => root.unmount());
  }
}

test("one ticked checkbox per kind with its count, a plugin's after the builder's own", async () => {
  const off = registerBuilderDuplicateRiders({ id: "rows", label: "Rows", count: () => 3, apply: (c) => c.docExtras });
  const none = registerBuilderDuplicateRiders({ id: "none", label: "None", count: () => 0, apply: (c) => c.docExtras });
  try {
    await open(async () => {
      const labels = all(dialog()!).filter((n) => n.tagName === "LABEL");
      assert.deepEqual(labels.map((n) => n.textContent), ["Equipments (1)", "Openings (1)", "Rows (3)"]);
      for (const l of ["Equipments", "Openings", "Rows"]) assert.equal(checkbox(l).checked, true, l);
    });
  } finally {
    off();
    none();
  }
});

test("a kind unticked in the panel is left out by its Duplicate button", async () => {
  await open(async () => {
    await act(async () => propsOf(checkbox("Openings")).onChange!({ target: { checked: false } }));
    assert.equal(checkbox("Openings").checked, false);
    assert.equal(checkbox("Equipments").checked, true);
    await act(async () => propsOf(button("Duplicate")).onClick!());
    assert.deepEqual(names(), ["Door", "Pump", "Pump_01", "Room", "Room_01"]);
    assert.equal(dialog(), undefined);
  });
});

test("Enter duplicates, from the page body and from a checkbox of the panel", async () => {
  for (const target of [() => undefined, () => checkbox("Openings")]) {
    await open(async () => {
      let free = true;
      await act(async () => void (free = dom.pressKey("Enter", {}, target())));
      assert.equal(free, false, "the key is taken");
      assert.deepEqual(names(), ["Door", "Door_01", "Pump", "Pump_01", "Room", "Room_01"]);
      assert.equal(dialog(), undefined);
    });
  }
});

test("Enter on the panel's Cancel, on a button or in a field elsewhere, or with a modifier, does not duplicate", async () => {
  await open(async () => {
    const elsewhere = ["input", "textarea", "select", "button"].map((t) => dom.miniDocument.createElement(t));
    for (const target of [button("Cancel"), button("Close"), ...elsewhere]) {
      let free = false;
      await act(async () => void (free = dom.pressKey("Enter", {}, target)));
      assert.equal(free, true, "left to the control");
    }
    await act(async () => void dom.pressKey("Enter", { ctrl: true }));
    assert.ok(dialog());
    assert.equal(names().length, 3);
  });
});

test("Escape, Cancel and Close change nothing", async () => {
  const ways: (() => void)[] = [
    () => void dom.pressKey("Escape"),
    () => propsOf(button("Cancel")).onClick!(),
    () => propsOf(button("Close")).onClick!(),
  ];
  for (const close of ways) {
    await open(async () => {
      const { cells, past, selectedCellIds } = st();
      await act(async () => close());
      assert.equal(dialog(), undefined);
      assert.deepEqual([st().cells, st().past, st().selectedCellIds], [cells, past, selectedCellIds]);
    });
  }
});

test("Escape typed in a field elsewhere leaves the panel open", async () => {
  await open(async () => {
    await act(async () => void dom.pressKey("Escape", {}, dom.miniDocument.createElement("input")));
    assert.ok(dialog());
  });
});

test("the context menu's Duplicate opens the panel", async () => {
  const Both: React.FC = () => React.createElement(React.Fragment, null, React.createElement(CellBuilderDuplicatePanel), React.createElement(CellBuilderContextMenu));
  await open(async () => {
    await act(async () => st().cancelDuplicate());
    await act(async () => st().openContextMenu(10, 10, "room"));
    const item = dom.miniDocument.querySelectorAll('[role="menuitem"]').find((n) => n.textContent.startsWith("Duplicate")) as unknown as Node;
    await act(async () => propsOf(item).onClick!({ stopPropagation() {} }));
    assert.ok(dialog());
    assert.equal(names().length, 3);
    await act(async () => st().closeContextMenu());
  }, Both);
});
