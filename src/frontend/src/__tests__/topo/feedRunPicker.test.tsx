// The run feed's picker: each run as a two-line row (name; time · coverage · cells, a failed-stages
// badge), the listbox's keys, and picking a run (mounted over fixtures/miniDom).
import assert from "node:assert/strict";
import { afterEach, describe, it } from "node:test";

const dom = await import("../fixtures/miniDom");
await import("../fixtures/panelRealm");

const React = (await import("react")).default;
const { act } = await import("react");
const { createRoot } = await import("react-dom/client");
const { runOption, runRow } = await import("@/components/partition/FeedBar");
const { listboxMove, ListboxSelect } = await import("@/components/common/ListboxSelect");
type MiniNode = import("../fixtures/miniDom").MiniNode;

const run = (over: Record<string, unknown> = {}) =>
  ({ run_id: "20260101-000000_demo-run", finished_at: "not a date", coverage: 0.345, files: [], cells: 3865, unmeshed: 83, failed_stages: 1, ...over }) as never;

describe("a run's row", () => {
  it("is the name, then time · coverage · cells (unmeshed), and a failed badge", () => {
    const r = runRow(run());
    assert.equal(r.name, "20260101-000000_demo-run");
    assert.match(r.meta, /^not a date · coverage .+ · 3865 cells \(83 unmeshed\)$/);
    assert.equal(r.failed, "1 stage failed");
    assert.equal(runRow(run({ failed_stages: 2 })).failed, "2 stages failed");
    assert.equal(runRow(run({ failed_stages: 0, unmeshed: 0 })).failed, null);
    assert.match(runRow(run({ unmeshed: 0 })).meta, /3865 cells$/);
    assert.equal(runRow(run({ cells: undefined })).meta.includes("cells"), false);
    // The option: the picked label is the name; the tooltip the whole line.
    const o = runOption(run());
    assert.equal(o.label, "20260101-000000_demo-run");
    assert.match(o.title, /1 stage failed/);
  });
});

describe("the listbox", () => {
  it("moves with the arrows, Home and End, clamped", () => {
    assert.equal(listboxMove("ArrowDown", 0, 3), 1);
    assert.equal(listboxMove("ArrowDown", 2, 3), 2);
    assert.equal(listboxMove("ArrowUp", 0, 3), 0);
    assert.equal(listboxMove("End", 0, 3), 2);
    assert.equal(listboxMove("Home", 2, 3), 0);
    assert.equal(listboxMove("x", 0, 3), null);
    assert.equal(listboxMove("ArrowDown", 0, 0), null);
  });

  let root: ReturnType<typeof createRoot> | null = null;
  afterEach(async () => {
    await act(async () => root?.unmount());
    root = null;
  });
  const attr = (n: MiniNode, k: string) => (n as unknown as { getAttribute?: (k: string) => string | null }).getAttribute?.(k) ?? null;
  const find = (pred: (n: MiniNode) => boolean, n: MiniNode): MiniNode | null => {
    for (const c of n.childNodes) {
      if (pred(c)) return c;
      const f = find(pred, c);
      if (f) return f;
    }
    return null;
  };
  const props = (n: MiniNode) => {
    const el = n as unknown as Record<string, unknown>;
    return el[Object.keys(el).find((k) => k.startsWith("__reactProps$"))!] as Record<string, (e?: unknown) => void>;
  };

  it("opens on the button, shows the picked name, and picking a row calls onChange", async () => {
    const picked: string[] = [];
    const options = [runOption(run({ run_id: "run_a" })), runOption(run({ run_id: "run_b" }))];
    const host = dom.container();
    root = createRoot(host as unknown as Element);
    const el = () => React.createElement(ListboxSelect, { options, value: "run_a", placeholder: "pick", onChange: (v: string) => picked.push(v), testId: "feed-runs" });
    await act(async () => root!.render(el()));
    const button = find((n) => attr(n, "data-testid") === "feed-runs", host)!;
    assert.equal(attr(button, "title"), options[0].title);
    act(() => props(button).onClick());
    const doc = dom.miniDocument as unknown as MiniNode;
    const list = find((n) => attr(n, "data-testid") === "feed-runs-list", doc);
    assert.ok(list, "the list opens");
    const rowB = find((n) => attr(n, "data-value") === "run_b", list!)!;
    assert.equal(attr(rowB, "role"), "option");
    act(() => props(rowB).onClick());
    assert.deepEqual(picked, ["run_b"]);
    assert.equal(find((n) => attr(n, "data-testid") === "feed-runs-list", doc), null, "the list closes");
  });
});
