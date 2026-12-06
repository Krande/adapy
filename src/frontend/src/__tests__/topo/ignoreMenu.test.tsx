// Ignoring bodies from a selection: one body or several (Ctrl/Shift-click adds), from the input pane
// or from picked cells (each names its body), offered as "Ignore 3 bodies" in the right-click menu
// and on the toolbar -- greyed with the reason when no feed's excludes.json is open, never missing.
// The menu and the toolbar button are mounted for real (react-dom/client over fixtures/miniDom).
// Synthetic boxes and names only.
import assert from "node:assert/strict";
import { afterEach, describe, it } from "node:test";

const dom = await import("../fixtures/miniDom");
await import("../fixtures/panelRealm");

const React = (await import("react")).default;
const { act } = await import("react");
const { createRoot } = await import("react-dom/client");
const { IgnoreMenu } = await import("@/components/partition/PaneStage");
const { IgnoreButton } = await import("@/components/partition/PartitionToolbar");
const { ignoreTargets } = await import("@/components/partition/ignoreActions");
const { usePartitionStore } = await import("@/state/partition/partitionStore");
const { useTopoSelection } = await import("@/topo/selectionStore");
const { bodiesToIgnore, ignoreAction } = await import("@/utils/partition/excludes");
const { boxSoup, cellsGlb, THREE_CELLS } = await import("./synthetic");
type MiniNode = import("../fixtures/miniDom").MiniNode;

const entry = (value: string) => ({ match: "name" as const, value, reason: "", added_by: "", added_at: "" });

/** Three cells: cells 0 and 1 cut from body_a, cell 2 is body_b. */
function openRun(excludes: ReturnType<typeof entry>[] | null) {
  const names = ["j/body_a/sweep", "j/body_a/sweep", "j/body_b/sweep"];
  usePartitionStore.getState().open({ key: "feed:r1", glb: cellsGlb(THREE_CELLS.map((b, i) => ({ name: names[i], positions: boxSoup(b) }))), feed: { runId: "r1", report: null } });
  // The bodies each cell was cut from (a run's table carries them as `sources`).
  usePartitionStore.getState().index!.model.cells.forEach((c, i) => ((c.attrs as Record<string, unknown>).sources = [names[i].split("/")[1]]));
  usePartitionStore.getState().set({ excludes, inputSelection: [] });
  useTopoSelection.getState().select([]);
}

let root: ReturnType<typeof createRoot> | null = null;
let host: MiniNode | null = null;
async function mount(el: React.ReactElement) {
  const c = dom.container();
  host = c;
  root = createRoot(c as unknown as Element);
  await act(async () => root!.render(el));
}
const find = (pred: (n: MiniNode) => boolean, n: MiniNode | null = host): MiniNode | null => {
  for (const c of n?.childNodes ?? []) {
    if (pred(c)) return c;
    const f = find(pred, c);
    if (f) return f;
  }
  return null;
};
const byTestId = (id: string) => find((n) => (n as unknown as { getAttribute?: (k: string) => string | null }).getAttribute?.("data-testid") === id);
const isDisabled = (n: MiniNode | null) => !!(n as unknown as { disabled?: boolean })?.disabled || (n as unknown as { getAttribute: (k: string) => string | null })?.getAttribute("disabled") !== null;

afterEach(async () => {
  await act(async () => root?.unmount());
  root = null;
  host = null;
});

describe("what a selection names", () => {
  it("the picked input bodies, else the bodies of the picked cells, each once", () => {
    // A picked body selects its cells too, and a cell may be cut from several bodies: not named.
    assert.deepEqual(bodiesToIgnore(["body_c"], [0, 1, 2], () => ["body_a", "body_b", "body_c"]), ["body_c"]);
    assert.deepEqual(bodiesToIgnore([], [0, 1, 2], () => ["body_a", "body_b", "body_a"]), ["body_a", "body_b"]);
    assert.deepEqual(bodiesToIgnore([], [], () => ["x"]), []);
  });

  it("offers Ignore N bodies, Un-ignore when all are, and says why when it cannot", () => {
    assert.deepEqual(ignoreAction(["a", "b", "c"], []), { label: "Ignore 3 bodies", action: "ignore", disabled: null });
    assert.equal(ignoreAction(["a"], [entry("a")]).label, "Un-ignore a");
    assert.equal(ignoreAction(["a", "b"], [entry("a")]).action, "ignore");
    assert.match(ignoreAction(["a"], null).disabled!, /No run feed/);
    assert.match(ignoreAction([], []).disabled!, /Select a body first/);
  });

  it("maps picked cells (Ctrl/Shift-click adds) to their bodies", () => {
    openRun([]);
    const owner = usePartitionStore.getState().index!.model.owner;
    useTopoSelection.getState().select([{ owner, kind: "solid", id: 0 }]);
    useTopoSelection.getState().select([{ owner, kind: "solid", id: 2 }], "toggle");
    assert.deepEqual(ignoreTargets(), ["body_a", "body_b"]);
    usePartitionStore.getState().set({ inputSelection: ["body_c"] });
    assert.deepEqual(ignoreTargets(), ["body_c"]);
  });
});

describe("the right-click menu and the toolbar button", () => {
  it("name the count of the selection and act on all of it", async () => {
    openRun([]);
    usePartitionStore.getState().set({ inputSelection: ["body_a", "body_b", "body_c"] });
    await mount(React.createElement(React.Fragment, null, React.createElement(IgnoreMenu, { x: 0, y: 0, onClose: () => {} }), React.createElement(IgnoreButton)));
    const item = byTestId("menu-ignore");
    assert.match(item?.textContent ?? "", /^Ignore 3 bodies/);
    assert.ok(!isDisabled(item));
    assert.equal(byTestId("toolbar-ignore")?.textContent, "Ignore 3 bodies");
  });

  it("are there, greyed with the reason, when no excludes.json is loaded", async () => {
    openRun(null);
    usePartitionStore.getState().set({ inputSelection: ["body_a"] });
    await mount(React.createElement(React.Fragment, null, React.createElement(IgnoreMenu, { x: 0, y: 0, onClose: () => {} }), React.createElement(IgnoreButton)));
    assert.ok(isDisabled(byTestId("menu-ignore")));
    assert.match(byTestId("menu-ignore-why")?.textContent ?? "", /No run feed with an excludes\.json/);
    assert.ok(isDisabled(byTestId("toolbar-ignore")));
  });

  it("the toolbar shows no button with nothing selected; the menu still opens, greyed", async () => {
    openRun([]);
    await mount(React.createElement(React.Fragment, null, React.createElement(IgnoreMenu, { x: 0, y: 0, onClose: () => {} }), React.createElement(IgnoreButton)));
    assert.equal(byTestId("toolbar-ignore"), null);
    assert.match(byTestId("menu-ignore-why")?.textContent ?? "", /Select a body first/);
  });
});
