// A point-anchored PositionedMenu (a row's right-click menu) closes when the list behind it
// scrolls, but NOT when its own max-h scrollport scrolls: a long cell/space row menu (30+ items)
// runs past 80vh, and scrolling it to reach "Rename…", "Mirror…" or "Delete" used to close it
// before the item could be clicked -- for a user's mouse wheel and for Playwright's own
// scroll-into-view alike (a downstream e2e test: `row-menu-dismisses-reaching-deep-item`).
//
// Mounted with react-dom/client over fixtures/miniDom, whose window records its listeners, so a
// capture-phase "scroll" is dispatched straight to them with the target a real one would carry.

import assert from "node:assert/strict";
import { test } from "node:test";

const dom = await import("../fixtures/miniDom");

const React = (await import("react")).default;
const { act } = await import("react");
const { createRoot } = await import("react-dom/client");
const { PositionedMenu } = await import("@/components/common/PositionedMenu");

const items = Array.from({ length: 33 }, (_, i) => ({ key: `k${i}`, label: `Item ${i}`, onClick: () => {} }));

async function mounted(anchor: { kind: "point"; x: number; y: number }, run: (menu: unknown) => void): Promise<number> {
  let closed = 0;
  const root = createRoot(dom.container() as unknown as Element);
  try {
    await act(async () =>
      root.render(React.createElement(PositionedMenu, { items, anchor, onClose: () => void (closed += 1) })),
    );
    const menu = dom.miniDocument.querySelectorAll('[role="menu"]')[0];
    assert.ok(menu, "the menu is portaled into the body");
    run(menu);
  } finally {
    await act(async () => root.unmount());
  }
  return closed;
}

const scroll = (target: unknown) => (window as unknown as { dispatchEvent: (e: unknown) => boolean }).dispatchEvent({ type: "scroll", target });

test("a point menu stays open while its own list scrolls to a deep item", async () => {
  const closed = await mounted({ kind: "point", x: 10, y: 10 }, (menu) => {
    scroll(menu);
    const deep = (menu as { querySelectorAll: (s: string) => unknown[] }).querySelectorAll('[role="menuitem"]')[30];
    scroll(deep);
  });
  assert.equal(closed, 0);
});

test("a point menu still closes when the list behind it scrolls", async () => {
  const closed = await mounted({ kind: "point", x: 10, y: 10 }, () => scroll(dom.miniDocument.body));
  assert.equal(closed, 1);
});
