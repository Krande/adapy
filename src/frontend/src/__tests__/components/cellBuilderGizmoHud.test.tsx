// The gizmo HUD's typed-distance field (the Blender-style G/X/2/Enter flow) now arms for a
// MULTI-selection too, through the same "2+ movable items" rule the drag gizmo itself already
// uses (multiMove.ts's multiMoveActive) -- not just a single primary cell. The bug this guards:
// the HUD used to gate on `!!cell` alone (derived from `selection.cellId`), so a multi-selection
// whose PRIMARY pick is a ref (or nothing) showed no HUD at all, even though 2+ items were
// already armed for the drag gizmo elsewhere.

import assert from "node:assert/strict";
import { test } from "node:test";

const { setServerState } = await import("../fixtures/panelRealm");

const React = (await import("react")).default;
const { renderToStaticMarkup } = await import("react-dom/server");
const { default: CellBuilderGizmoHud } = await import("@/components/viewer/CellBuilderGizmoHud");
const { useCellBuilderStore } = await import("@/state/cellBuilderStore");

function render(): string {
  return renderToStaticMarkup(React.createElement(CellBuilderGizmoHud));
}

const BASE = {
  cells: {
    s1: { id: "s1", name: "S1", kind: "cell" as const, origin: [0, 0, 0] as [number, number, number], size: [2, 2, 2] as [number, number, number] },
    s2: { id: "s2", name: "S2", kind: "cell" as const, origin: [10, 0, 0] as [number, number, number], size: [2, 2, 2] as [number, number, number] },
  },
  refs: {},
  groups: [],
  loftMembers: [],
  moveRidersWithCell: true,
  placingCopyIds: null,
  gizmoAxisLock: null as 0 | 1 | 2 | null,
};

function set(patch: Partial<typeof BASE> & Record<string, unknown>): void {
  setServerState(useCellBuilderStore, { ...BASE, ...patch } as never);
}

test("2 selected spaces, translate mode, NO single primary cell (the primary pick is a ref): the HUD still shows, as '2 items'", () => {
  set({
    gizmoMode: "translate",
    selection: { kind: "ref", refId: "someplugin:thing" },
    selectedCellIds: ["s1", "s2"],
    selectedRefIds: [],
  });
  const html = render();
  assert.ok(html.length > 0, "the HUD renders rather than returning null");
  assert.match(html, />Move</);
  assert.match(html, />2 items</);
});

test("2 selected spaces, translate mode, nothing at all primary-selected: the HUD still shows", () => {
  set({
    gizmoMode: "translate",
    selection: null,
    selectedCellIds: ["s1", "s2"],
    selectedRefIds: [],
  });
  const html = render();
  assert.match(html, />2 items</);
});

test("only 1 selected: the single-item path, unaffected -- shows the cell's own name, not '1 item(s)'", () => {
  set({
    gizmoMode: "translate",
    selection: { kind: "cell", cellId: "s1" },
    selectedCellIds: ["s1"],
    selectedRefIds: [],
  });
  const html = render();
  assert.match(html, />S1</);
  assert.doesNotMatch(html, /\d+ items?</, "not the multi-selection's own '<count> item(s)' label");
});

test("nothing selected at all: no HUD", () => {
  set({
    gizmoMode: "translate",
    selection: null,
    selectedCellIds: [],
    selectedRefIds: [],
  });
  assert.equal(render(), "");
});

test("rotate mode never arms the multi path, even with 2+ selected: no HUD without a single primary cell", () => {
  set({
    gizmoMode: "rotate",
    selection: null,
    selectedCellIds: ["s1", "s2"],
    selectedRefIds: [],
  });
  assert.equal(render(), "", "rotate stays single-item only -- multiMoveActive is gated on isTranslate");
});
