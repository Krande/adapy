// The dialog frame: one scrolling body between rows that stay in view, no markup for a row that is
// not used, dark native parts, and a Tab key that stays inside, text areas included.

import assert from "node:assert/strict";
import { test } from "node:test";

const dom = await import("../../fixtures/miniDom");
const { handlers } = await import("../../fixtures/miniFocus");

const React = (await import("react")).default;
const { act } = await import("react");
const { createRoot } = await import("react-dom/client");
const { renderToStaticMarkup } = await import("react-dom/server");
const { ModalFrame, ModalButton } = await import("@/components/ui/ModalFrame");

type El = InstanceType<typeof dom.MiniElement>;

/** Press Tab in the dialog; true when the frame moved the focus itself. */
function tab(card: El, shiftKey = false): boolean {
  let prevented = false;
  handlers(card).onKeyDown!({ key: "Tab", shiftKey, preventDefault: () => (prevented = true), stopPropagation() {} });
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

const Radios = ({ name, checked }: { name: string; checked: number | null }) => (
  <>
    {[0, 1, 2].map((i) => (
      <input key={i} id={`${name}${i}`} type="radio" name={name} checked={checked === i} onChange={() => {}} />
    ))}
  </>
);

test("a group of radio buttons at either end is one stop: its checked button", async () => {
  await mounted(
    <ModalFrame title="T" onClose={() => {}} footer={<Radios name="b" checked={0} />}>
      <Radios name="a" checked={1} />
      <input id="mid" />
    </ModalFrame>,
    (card) => {
      const at = (id: string) => card.querySelector(`[id="${id}"]`)!.focus();
      at("a1");
      assert.equal(tab(card, true), true, "from the first group's checked button back to the end");
      assert.equal(focused(), "b0");
      assert.equal(tab(card), true, "from the last group's checked button on to the start");
      assert.equal(focused(), "a1");
      at("mid");
      assert.equal(tab(card), false);
    },
  );
});

test("a group without a checked button is left from any of its buttons", async () => {
  await mounted(
    <ModalFrame title="T" onClose={() => {}} footer={<Radios name="c" checked={null} />}>
      <input id="first" />
    </ModalFrame>,
    (card) => {
      card.querySelector('[id="c0"]')!.focus();
      assert.equal(tab(card), true);
      assert.equal(focused(), "first");
    },
  );
});

test("a busy button keeps the focus and does nothing", () => {
  const html = renderToStaticMarkup(<ModalButton onClick={() => {}} busy>Sending</ModalButton>);
  assert.ok(html.includes('aria-disabled="true"') && !html.includes(' disabled=""'));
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
