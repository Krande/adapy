// The dialog frame: one scrolling body between rows that stay in view, no markup for a row that is
// not used, dark native parts, and a Tab key that stays inside, text areas included.

import assert from "node:assert/strict";
import { test } from "node:test";

const dom = await import("../../fixtures/miniDom");

const React = (await import("react")).default;
const { act } = await import("react");
const { createRoot } = await import("react-dom/client");
const { renderToStaticMarkup } = await import("react-dom/server");
const { ModalFrame } = await import("@/components/ui/ModalFrame");

type El = InstanceType<typeof dom.MiniElement>;

// miniDom knows neither focus nor selector lists: the frame needs both, for tags with `[attr]` and
// `:not([attr])` / `:not([attr='value'])` parts.
const proto = dom.MiniElement.prototype;
const matches = (el: El, sel: string): boolean => {
  const tag = /^[a-z]+/.exec(sel)?.[0];
  if (tag && el.tagName !== tag.toUpperCase()) return false;
  return [...sel.matchAll(/(:not\()?\[([a-z-]+)(?:='([^']*)')?\]/g)].every(([, not, attr, value]) => {
    const has = el.hasAttribute(attr) && (value === undefined || el.getAttribute(attr) === value);
    return not ? !has : has;
  });
};
proto.querySelectorAll = function (this: El, list: string): El[] {
  const out: El[] = [];
  const walk = (n: { childNodes: unknown[] }) => {
    for (const c of n.childNodes) {
      if (!(c instanceof dom.MiniElement)) continue;
      if (list.split(", ").some((s) => matches(c, s))) out.push(c);
      walk(c);
    }
  };
  walk(this);
  return out;
};
proto.focus = function (this: El) {
  dom.miniDocument.activeElement = this;
};

/** Press Tab in the dialog; true when the frame moved the focus itself. */
function tab(card: El, shiftKey = false): boolean {
  const key = Object.keys(card).find((k) => k.startsWith("__reactProps$"))!;
  const props = (card as unknown as Record<string, { onKeyDown: (e: unknown) => void }>)[key];
  let prevented = false;
  props.onKeyDown({ key: "Tab", shiftKey, preventDefault: () => (prevented = true), stopPropagation() {} });
  return prevented;
}

async function mounted(ui: React.ReactElement, run: (card: El) => void): Promise<void> {
  const root = createRoot(dom.container() as unknown as Element);
  try {
    await act(async () => root.render(ui));
    run(dom.miniDocument.body.querySelectorAll("[role='dialog']")[0]);
  } finally {
    await act(async () => root.unmount());
  }
}

const focused = () => dom.miniDocument.activeElement?.id;

test("Tab wraps in a dialog whose last control is a text area", async () => {
  await mounted(
    <ModalFrame title="T" onClose={() => {}} footer={<button id="off" disabled>Send</button>}>
      <input id="first" />
      <textarea id="last" />
    </ModalFrame>,
    (card) => {
      assert.equal(focused(), "first");
      assert.equal(tab(card, true), true);
      assert.equal(focused(), "last");
      assert.equal(tab(card), true);
      assert.equal(focused(), "first");
      assert.equal(tab(card), false, "between the ends the browser moves the focus");
    },
  );
});

test("a dialog that starts with a text area starts there, and Shift+Tab goes to its last button", async () => {
  await mounted(
    <ModalFrame title="T" onClose={() => {}} footer={<button id="ok">OK</button>}>
      <textarea id="off" disabled />
      <textarea id="notes" />
    </ModalFrame>,
    (card) => {
      assert.equal(focused(), "notes");
      assert.equal(tab(card, true), true);
      assert.equal(focused(), "ok");
    },
  );
});

test("a frame without the optional rows renders none; with them they sit around the one scrolling body", () => {
  const plain = renderToStaticMarkup(<ModalFrame title="T" onClose={() => {}}>content</ModalFrame>);
  assert.ok(!plain.includes("data-modal-header") && !plain.includes("data-modal-notice"));
  const full = renderToStaticMarkup(
    <ModalFrame title="T" onClose={() => {}} header="tabs" notice="note">content</ModalFrame>,
  );
  const order = ["data-modal-header", "tabs", "data-modal-body", "content", "data-modal-notice", "note", ">Close<"].map((s) => full.indexOf(s));
  assert.ok(order.every((at) => at > 0));
  assert.deepEqual(order, [...order].sort((a, b) => a - b));
  for (const html of [plain, full]) assert.equal(html.match(/overflow(-y)?-(auto|scroll)/g)?.length, 1);
});

test("the card fits the window and only its body gives way; native parts are dark", () => {
  const html = renderToStaticMarkup(<ModalFrame title="T" onClose={() => {}} header="tabs" notice="note">content</ModalFrame>);
  const classes = (re: RegExp) => re.exec(html)![1].split(" ");
  const card = classes(/role="dialog"[^>]*class="([^"]*)"/);
  for (const c of ["flex", "flex-col", "max-h-[calc(100dvh-2rem)]", "[color-scheme:dark]"]) assert.ok(card.includes(c), c);
  const body = classes(/class="([^"]*)" data-modal-body/);
  for (const c of ["min-h-0", "overflow-y-auto", "scrollbar"]) assert.ok(body.includes(c), c);
  assert.ok(!body.includes("shrink-0"));
  assert.equal(html.match(/shrink-0/g)?.length, 4);
});
