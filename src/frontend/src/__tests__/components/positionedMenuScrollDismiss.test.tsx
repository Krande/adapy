// A point-anchored `PositionedMenu` (a row's right-click menu, as opposed to a kebab
// button's rect anchor) closes on a background scroll — there's no element left to
// re-anchor to, so a scroll of the row list behind it reads as "look away, close". But
// that used the exact same capturing `window` "scroll" listener for a scroll of the
// menu's OWN `overflow-y-auto` scrollport, which fires through the same capture phase:
// a menu taller than its `max-h-[80vh]` cap closed itself the instant anyone scrolled
// inside it to reach an item below the fold. Mounted for real with react-dom/client over
// a minimal DOM (fixtures/miniDom), the same harness as positionedMenuFlyout.test.tsx —
// which notes it cannot dispatch real pointer/click events, but `window.addEventListener`/
// `dispatchEvent` are real (miniDom's `win` tracks listeners itself), which is all a
// "scroll" dismiss needs.

import assert from "node:assert/strict";
import { test } from "node:test";

const dom = await import("../fixtures/miniDom");
await import("../fixtures/panelRealm");

const React = (await import("react")).default;
const { act } = await import("react");
const { createRoot } = await import("react-dom/client");
const { PositionedMenu } = await import("@/components/common/PositionedMenu");

type Win = { dispatchEvent: (e: { type: string; target: unknown }) => void };

function scrollFrom(target: unknown) {
  (window as unknown as Win).dispatchEvent({ type: "scroll", target });
}

async function render(items: Parameters<typeof PositionedMenu>[0]["items"], onClose: () => void) {
  const root = createRoot(dom.container() as unknown as Element);
  await act(async () =>
    root.render(
      React.createElement(PositionedMenu, {
        items,
        anchor: { kind: "point", x: 0, y: 0 },
        onClose,
      }),
    ),
  );
  return {
    menu: () => dom.miniDocument.querySelector('[role="menu"]')!,
    menuitem: () => dom.miniDocument.querySelector('[role="menuitem"]')!,
    unmount: () => act(async () => root.unmount()),
  };
}

test("scrolling inside the menu's own scrollport leaves it open", async () => {
  let closed = 0;
  const { menuitem, unmount } = await render(
    [{ key: "a", label: "Rename…", onClick: () => {} }],
    () => closed++,
  );
  try {
    // The scroll event's target IS the element whose overflow actually scrolled — here,
    // a row inside the menu's own `overflow-y-auto` box, exactly what reaching a deep
    // item (Rename…/Mirror…/Delete, below the 80vh fold) scrolls.
    scrollFrom(menuitem());
    assert.equal(closed, 0);
  } finally {
    await unmount();
  }
});

test("scrolling inside an open flyout leaves it open too", async () => {
  let closed = 0;
  const { menu, unmount } = await render(
    [
      {
        key: "extrude",
        label: "Extrude",
        onClick: () => {},
        items: [{ key: "extrude-X", label: "Extrude (+X side)", onClick: () => {} }],
      },
    ],
    () => closed++,
  );
  try {
    // A flyout renders as a plain nested child of this same node (`MenuRows` recursing
    // into itself), never a separate portal — so its own scrollport is already inside
    // `menuRef`'s subtree whenever it's open. This harness can't drive the hover/click
    // that opens one (no native pointer events, see positionedMenuFlyout.test.tsx), so
    // this stands a scrollport in for it in the same place a real one would sit, then
    // fires the scroll from there — the exact DOM relationship (descendant of the
    // top-level menu div) the fix's `menuRef.current?.contains(e.target)` check runs on.
    const flyoutScrollport = dom.miniDocument.createElement("div");
    menu().appendChild(flyoutScrollport);
    scrollFrom(flyoutScrollport);
    assert.equal(closed, 0);
  } finally {
    await unmount();
  }
});

test("a scroll outside the menu still closes it", async () => {
  let closed = 0;
  const { unmount } = await render([{ key: "a", label: "Rename…", onClick: () => {} }], () => closed++);
  try {
    // The background list behind a point anchor scrolling away — the one case this
    // listener exists to catch in the first place.
    scrollFrom(dom.miniDocument.body);
    assert.equal(closed, 1);
  } finally {
    await unmount();
  }
});
