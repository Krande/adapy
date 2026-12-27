// Context menus: Esc closes the menu and goes no further (it
// would otherwise also clear the selection or close the tree the menu came from), and a menu
// closes when the panel it was opened from goes (menuOwner.ts).

import assert from "node:assert/strict";
import { test } from "node:test";

const dom = await import("../fixtures/miniDom");
await import("../fixtures/panelRealm");

const React = (await import("react")).default;
const { act } = await import("react");
const { createRoot } = await import("react-dom/client");
const { PositionedMenu } = await import("@/components/common/PositionedMenu");
const { holdEscape, menuHoldsEscape, returnFocus } = await import("@/components/common/menuEscape");
const { ownerGone, watchMenuOwner } = await import("@/components/common/menuOwner");

type Win = { dispatchEvent: (e: unknown) => void };

function escape(repeat = false) {
  const e = {
    type: "keydown",
    key: "Escape",
    defaultPrevented: false,
    stopped: false,
    preventDefault() {
      e.defaultPrevented = true;
    },
    stopPropagation() {
      e.stopped = true;
    },
    repeat,
  };
  (window as unknown as Win).dispatchEvent(e);
  return e;
}

async function render(onClose: () => void) {
  const root = createRoot(dom.container() as unknown as Element);
  await act(async () =>
    root.render(
      React.createElement(PositionedMenu, {
        items: [{ key: "a", label: "Hide", onClick: () => {} }],
        anchor: { kind: "point", x: 0, y: 0 },
        onClose,
      }),
    ),
  );
  return () => act(async () => root.unmount());
}

test("Esc closes the menu and stops there", async () => {
  let closed = 0;
  const unmount = await render(() => closed++);
  try {
    const e = escape();
    assert.equal(closed, 1);
    assert.equal(e.stopped, true, "Esc must not reach the selection or the tree as well");
    assert.equal(e.defaultPrevented, true);
  } finally {
    await unmount();
  }
});

test("Esc listener is gone once the menu is (no stray stop of a later Esc)", async () => {
  let closed = 0;
  const unmount = await render(() => closed++);
  await unmount();
  const e = escape();
  assert.equal(closed, 0);
  assert.equal(e.stopped, false);
});

test("owner: gone when detached or drawn at no size", () => {
  assert.equal(ownerGone({ isConnected: false }), true);
  assert.equal(ownerGone({ isConnected: true, getClientRects: () => ({ length: 0 }) }), true);
  assert.equal(ownerGone({ isConnected: true, getClientRects: () => ({ length: 1 }) }), false);
});

test("owner: the menu closes once when its panel closes, not while it stays", () => {
  let fire: () => void = () => {};
  let disconnected = 0;
  class FakeObserver {
    constructor(cb: () => void) {
      fire = cb;
    }
    observe() {}
    disconnect() {
      disconnected++;
    }
  }
  let open = true;
  let closed = 0;
  const owner = {} as Element;
  const stop = watchMenuOwner(owner, () => closed++, FakeObserver, () => !open);
  fire(); // a resize while the panel stays
  assert.equal(closed, 0);
  open = false; // the panel closes (unmounted, or hidden)
  fire();
  fire();
  assert.equal(closed, 1);
  assert.ok(disconnected >= 1);
  stop();
});

test("owner: no owner, or no ResizeObserver, watches nothing", () => {
  let closed = 0;
  watchMenuOwner(null, () => closed++)();
  watchMenuOwner({} as Element, () => closed++, undefined)();
  assert.equal(closed, 0);
});

test("Esc closes the topmost menu only, one press at a time", () => {
  const closed: string[] = [];
  const off = [holdEscape(() => (closed.push("dialog's menu"), off[0]())), holdEscape(() => (closed.push("its flyout"), off[1]()))];
  escape();
  assert.deepEqual(closed, ["its flyout"]);
  assert.equal(menuHoldsEscape(), true);
  assert.equal(escape(true).stopped, true, "the held key's repeats stay with the menu it closed");
  assert.deepEqual(closed, ["its flyout"]);
  escape();
  assert.deepEqual(closed, ["its flyout", "dialog's menu"]);
  assert.equal(menuHoldsEscape(), false);
  assert.equal(escape(true).stopped, true, "still held: it must not clear the selection");
  assert.equal(escape().stopped, false, "the next press is the viewer's again");
});

test("the focus returns to the opener, else to the menu's button", () => {
  const focused: string[] = [];
  const el = (name: string, isConnected = true) => ({ isConnected, focus: () => focused.push(name) }) as unknown as Element;
  returnFocus(el("row"), el("button"));
  returnFocus(null, el("button"));
  returnFocus(el("gone", false), el("button"));
  const body = { focus: () => focused.push("body"), ownerDocument: {} } as Record<string, unknown>;
  body.ownerDocument = { body };
  returnFocus(body as unknown as Element, el("button"));
  returnFocus(null, null);
  assert.deepEqual(focused, ["row", "button", "button", "button"]);
});
