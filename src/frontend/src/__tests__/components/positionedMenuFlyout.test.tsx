// `PositionedMenu`'s `KebabMenuItem.items` -- a row with its own flyout of
// further items, opening to the right, the same mechanism `layout/CommandPalette.tsx`'s
// `MenuList` uses for the View menu's "All panels" section. Mounted for real with
// react-dom/client over a minimal DOM (fixtures/miniDom), the same harness as
// cellMenuAdd.test.tsx. That harness cannot dispatch real DOM click/pointer events (no-op
// listeners), so this pins the closed-by-default structure and the hint that tells a user
// a row has more behind it; the open/close interaction itself is standard React `useState`
// with no logic of its own left to unit-test once the structure is right.

import assert from "node:assert/strict";
import { test } from "node:test";

const dom = await import("../fixtures/miniDom");
await import("../fixtures/panelRealm");

const React = (await import("react")).default;
const { act } = await import("react");
const { createRoot } = await import("react-dom/client");
const { PositionedMenu } = await import("@/components/common/PositionedMenu");

test("the component itself carries the duck-typed capability flag an out-of-tree reach-through checks for", () => {
  assert.equal((PositionedMenu as unknown as { hasFlyouts?: boolean }).hasFlyouts, true);
});

async function render(items: Parameters<typeof PositionedMenu>[0]["items"]) {
  const root = createRoot(dom.container() as unknown as Element);
  await act(async () =>
    root.render(
      React.createElement(PositionedMenu, {
        items,
        anchor: { kind: "point", x: 0, y: 0 },
        onClose: () => {},
      }),
    ),
  );
  return {
    menuitems: () => dom.miniDocument.querySelectorAll('[role="menuitem"]'),
    unmount: () => act(async () => root.unmount()),
  };
}

test("a plain leaf item has no popup hint and no flyout of its own", async () => {
  const { menuitems, unmount } = await render([
    { key: "a", label: "Rename…", onClick: () => {} },
  ]);
  try {
    const rows = menuitems();
    assert.equal(rows.length, 1, rows.map((r) => r.textContent).join(" | "));
    assert.equal(rows[0].textContent, "Rename…");
    assert.equal(rows[0].getAttribute("aria-haspopup"), null);
  } finally {
    await unmount();
  }
});

test("a row with items is closed by default: its own label and chevron show, its children do not", async () => {
  const { menuitems, unmount } = await render([
    {
      key: "extrude",
      label: "Extrude",
      onClick: () => {},
      items: [
        { key: "extrude--X", label: "Extrude (-X side)", onClick: () => {} },
        { key: "extrude-X", label: "Extrude (+X side)", onClick: () => {} },
      ],
    },
    { key: "rename", label: "Rename…", onClick: () => {} },
  ]);
  try {
    const rows = menuitems();
    const labels = rows.map((r) => r.textContent);
    // Only the two top-level rows -- the flyout's own two children are not in the tree
    // at all while closed, not merely hidden (nothing to leak to a screen reader either).
    assert.deepEqual(labels, ["Extrude›", "Rename…"]);
    assert.equal(rows[0].getAttribute("aria-haspopup"), "menu");
    assert.equal(rows[0].getAttribute("aria-expanded"), "false");
  } finally {
    await unmount();
  }
});

test("an item with an empty items array is treated as a plain leaf, not a flyout", async () => {
  const { menuitems, unmount } = await render([
    { key: "a", label: "Add support", onClick: () => {}, items: [] },
  ]);
  try {
    const rows = menuitems();
    assert.equal(rows.length, 1);
    assert.equal(rows[0].textContent, "Add support");
    assert.equal(rows[0].getAttribute("aria-haspopup"), null);
  } finally {
    await unmount();
  }
});
