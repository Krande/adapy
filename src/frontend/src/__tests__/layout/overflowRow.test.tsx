// The one-line toolbar row that folds by priority: which items move into "More" (fitRow), no "More"
// while everything fits, and the panel opening with the moved items (mounted for real over
// fixtures/miniDom, with widths given to its elements).
import assert from "node:assert/strict";
import { afterEach, describe, it } from "node:test";

const dom = await import("../fixtures/miniDom");

const React = (await import("react")).default;
const { act } = await import("react");
const { createRoot } = await import("react-dom/client");
const { fitRow, OverflowRow } = await import("@/layout/OverflowRow");
type MiniNode = import("../fixtures/miniDom").MiniNode;

describe("fitRow", () => {
  const items = [
    { id: "a", priority: 100, width: 100 },
    { id: "b", priority: 10, width: 100 },
    { id: "c", priority: 50, width: 100 },
    { id: "d", priority: 10, width: 100 },
  ];
  it("moves nothing when everything fits (gaps included)", () => {
    assert.deepEqual([...fitRow(items, 430, 10, 50)], []);
  });
  it("moves the lowest priority first, the trailing one first among equals, keeping room for More", () => {
    // 4 items = 430; without d: 320 + 10 + 50 = 380 > 379 -> b goes too.
    assert.deepEqual([...fitRow(items, 400, 10, 50)].sort(), ["d"]);
    assert.deepEqual([...fitRow(items, 379, 10, 50)].sort(), ["b", "d"]);
    assert.deepEqual([...fitRow(items, 200, 10, 50)].sort(), ["b", "c", "d"]);
  });
  it("moves everything when nothing fits", () => {
    assert.equal(fitRow(items, 10, 10, 50).size, 4);
  });
});

// Layout for miniDom: every item 100 px, the row 270 px.
const proto = dom.MiniElement.prototype as unknown as Record<string, unknown>;
Object.defineProperty(proto, "offsetWidth", {
  configurable: true,
  get(this: { getAttribute(k: string): string | null }) {
    return this.getAttribute("data-overflow-id") ? 100 : this.getAttribute("data-testid") === "overflow-more" ? 40 : 0;
  },
});
Object.defineProperty(proto, "clientWidth", {
  configurable: true,
  get(this: { getAttribute(k: string): string | null }) {
    return this.getAttribute("data-overflow-row") !== null ? 270 : 0;
  },
});

let root: ReturnType<typeof createRoot> | null = null;
let host: MiniNode | null = null;
const find = (pred: (n: MiniNode) => boolean, n: MiniNode | null = host): MiniNode | null => {
  for (const c of n?.childNodes ?? []) {
    if (pred(c)) return c;
    const f = find(pred, c);
    if (f) return f;
  }
  return null;
};
const attr = (n: MiniNode, k: string) => (n as unknown as { getAttribute?: (k: string) => string | null }).getAttribute?.(k) ?? null;
const byTestId = (id: string, n: MiniNode | null = host) => find((x) => attr(x, "data-testid") === id, n);
const ids = (n: MiniNode | null) => {
  const out: string[] = [];
  const walk = (x: MiniNode) => {
    for (const c of x.childNodes) {
      const id = attr(c, "data-overflow-id");
      if (id) out.push(id);
      else walk(c);
    }
  };
  if (n) walk(n);
  return out;
};
function click(n: MiniNode, target: MiniNode = n) {
  const el = n as unknown as Record<string, unknown>;
  const key = Object.keys(el).find((k) => k.startsWith("__reactProps$"))!;
  act(() => (el[key] as { onClick: (e: unknown) => void }).onClick({ target, currentTarget: n }));
}

afterEach(async () => {
  await act(async () => root?.unmount());
  root = null;
  host = null;
});

describe("OverflowRow", () => {
  let clicks = 0;
  const item = (id: string, priority: number) => ({
    id,
    priority,
    render: (place: "row" | "panel") => React.createElement("button", { "data-testid": `btn-${id}`, "data-place": place, onClick: () => clicks++ }, id),
  });

  it("folds the lowest priority items into More, and the panel holds them, working", async () => {
    host = dom.container();
    root = createRoot(host as unknown as Element);
    await act(async () => root!.render(React.createElement(OverflowRow, { items: [item("pick", 100), item("tools", 10), item("check", 90), item("ids", 20)] })));
    const row = find((n) => attr(n, "data-overflow-row") !== null)!;
    // 270 px: two items and More fit (100 + 8 + 100 + 8 + 52 = 268).
    assert.deepEqual(ids(row), ["pick", "check"]);
    const more = byTestId("overflow-more");
    assert.ok(more, "More shows while items are moved");
    assert.equal(byTestId("overflow-panel"), null);
    click(more!);
    const panel = byTestId("overflow-panel");
    assert.ok(panel, "More opens the panel");
    assert.deepEqual(ids(panel), ["tools", "ids"]);
    assert.equal(attr(byTestId("btn-tools", panel)!, "data-place"), "panel");
    // The moved button is the real one (same handler); a button's action closes the panel.
    const before = clicks;
    const btn = byTestId("btn-tools", panel)!;
    click(btn);
    assert.equal(clicks, before + 1);
    click(panel!, btn); // (the click bubbling to the panel)
    assert.equal(byTestId("overflow-panel"), null);
  });

  it("shows no More when everything fits", async () => {
    host = dom.container();
    root = createRoot(host as unknown as Element);
    await act(async () => root!.render(React.createElement(OverflowRow, { items: [item("pick", 100), item("check", 90)] })));
    assert.equal(byTestId("overflow-more"), null);
  });
});
