// A phone's bottom sheets (layout/phoneSheets): the one in front is the only one drawn, the others stay
// mounted behind it and come back as they were; a panel's button and command act on what is on screen; a
// panel nobody asked for does not take the place of the sheet in use. A wider window knows nothing of it.

import assert from "node:assert/strict";
import { afterEach, test } from "node:test";

const dom = await import("../fixtures/miniDom");
await import("../fixtures/panelRealm");

const React = (await import("react")).default;
const { act } = await import("react");
const { createRoot } = await import("react-dom/client");
const S = await import("@/layout/phoneSheets");
const { bringBackPanel, isPanelToggledOn, reveal, revealUnasked, hide, toggle } = await import("@/layout/reveal");
const { registerPanel } = await import("@/layout/registry");
const { useBottomSheet } = await import("@/utils/useBottomSheet");
const { openSimulationPanel } = await import("@/state/simPanelStore");
const { useAnimationStore } = await import("@/state/animationStore");
const { CORE_PANEL_IDS } = await import("@/layout/corePanelIds");

const order = () => S.phoneSheets().map((s) => s.panelId);
const leaves: (() => void)[] = [];
const enter = (panelId: string) => {
  const leave = S.enterPhoneSheet({ panelId });
  leaves.push(leave);
  return leave;
};
afterEach(() => {
  for (const leave of leaves.splice(0)) leave();
  assert.deepEqual(order(), []);
});

test("the sheet opened last is in front; closing it gives the one before back", () => {
  enter("a");
  const closeB = enter("b");
  assert.deepEqual(order(), ["a", "b"]);
  assert.deepEqual([S.isPanelBehindPhoneSheet("a"), S.isPanelBehindPhoneSheet("b"), S.isPanelBehindPhoneSheet("c")], [true, false, false]);
  closeB();
  assert.equal(S.isPanelBehindPhoneSheet("a"), false);
});

test("a sheet put away is brought forward, once; one in front or closed is left alone", () => {
  enter("a");
  enter("b");
  assert.equal(S.bringPhoneSheetForward("a"), true);
  assert.deepEqual(order(), ["b", "a"]);
  assert.equal(S.bringPhoneSheetForward("a"), false);
  assert.equal(S.bringPhoneSheetForward("c"), false);
  assert.deepEqual(order(), ["b", "a"]);
});

test("a panel nobody asked for goes just behind the front sheet, and in front where there is none", () => {
  S.openBehindPhoneSheet("x"); // no sheet is open: there is none to go behind
  const closeX = enter("x");
  enter("a");
  closeX();
  enter("b");
  S.openBehindPhoneSheet("x");
  const closeAgain = enter("x");
  assert.deepEqual(order(), ["a", "x", "b"]);
  closeAgain();
  enter("x");
  assert.deepEqual(order(), ["a", "b", "x"], "asked for the next time, it is in front");
});

test("asking for a panel that was to open by itself takes that back", () => {
  enter("a");
  S.openBehindPhoneSheet("x");
  S.bringPhoneSheetForward("x");
  enter("x");
  assert.deepEqual(order(), ["a", "x"]);
});

// Two panels, each a sheet on a phone, mounted while open.
const open: Record<string, boolean> = {};
const watchers = new Set<() => void>();
const setOpen = (id: string, on: boolean) => {
  open[id] = on;
  for (const w of [...watchers]) w();
};
const watch = (w: () => void) => {
  watchers.add(w);
  return () => void watchers.delete(w);
};
const PANELS = ["test:one", "test:two"];
for (const id of PANELS) {
  registerPanel({
    id,
    title: id,
    body: async () => ({ default: () => null }),
    binding: { isOpen: () => !!open[id], setOpen: (on) => setOpen(id, on), subscribe: watch },
  }, "test");
}

const mounts: string[] = [];
function Sheet({ id }: { id: string }) {
  const { panelRef, sheetStyle } = useBottomSheet(id, () => {});
  React.useEffect(() => {
    mounts.push(`+${id}`);
    return () => void mounts.push(`-${id}`);
  }, [id]);
  return <div ref={panelRef} style={sheetStyle} data-test-sheet={id} />;
}
function Panels() {
  const key = React.useSyncExternalStore(watch, () => PANELS.filter((id) => open[id]).join());
  return <>{key.split(",").filter(Boolean).map((id) => <Sheet key={id} id={id} />)}</>;
}

async function withPanels(phone: boolean, run: () => Promise<void>) {
  const w = window as unknown as { matchMedia: (q: string) => unknown };
  const before = w.matchMedia;
  w.matchMedia = (q: string) => ({ matches: phone && /max-width/.test(q), addEventListener() {}, removeEventListener() {} });
  mounts.length = 0;
  const root = createRoot(dom.container() as unknown as Element);
  await act(async () => root.render(<Panels />));
  try {
    await run();
  } finally {
    await act(async () => {
      for (const id of PANELS) setOpen(id, false);
    });
    await act(async () => root.unmount());
    w.matchMedia = before;
  }
}
/** The sheets that are mounted and drawn. */
const drawn = () =>
  dom.miniDocument
    .querySelectorAll("[data-test-sheet]")
    .filter((e) => (e as unknown as { style: { visibility?: string } }).style.visibility !== "hidden")
    .map((e) => e.getAttribute("data-test-sheet"));
const [one, two] = PANELS;

test("on a phone one sheet is drawn at a time, and the one behind stays mounted until it is back", async () => {
  await withPanels(true, async () => {
    await act(async () => void reveal(one));
    await act(async () => void reveal(two));
    assert.deepEqual(drawn(), [two]);
    assert.deepEqual([isPanelToggledOn(one), isPanelToggledOn(two)], [false, true]);
    await act(async () => void hide(two));
    assert.deepEqual(drawn(), [one]);
    assert.deepEqual(mounts, [`+${one}`, `+${two}`, `-${two}`]);
  });
});

test("toggling or revealing a panel that is behind brings it forward, and never closes it unseen", async () => {
  await withPanels(true, async () => {
    await act(async () => void reveal(one));
    await act(async () => void reveal(two));
    await act(async () => void toggle(one));
    assert.deepEqual([drawn(), open[one], open[two]], [[one], true, true]);
    await act(async () => void reveal(two));
    assert.deepEqual(drawn(), [two]);
    await act(async () => assert.equal(bringBackPanel(one), true));
    await act(async () => void toggle(one));
    assert.deepEqual([drawn(), open[one]], [[two], false], "on screen, a toggle closes it");
  });
});

test("a panel that opens by itself leaves the sheet in use in front", async () => {
  await withPanels(true, async () => {
    await act(async () => void reveal(one));
    await act(async () => void revealUnasked(two));
    assert.deepEqual([drawn(), open[two], isPanelToggledOn(two)], [[one], true, false]);
    await act(async () => void hide(one));
    assert.deepEqual(drawn(), [two]);
  });
});

test("on a wider window the panels are drawn together and no sheet is counted", async () => {
  await withPanels(false, async () => {
    await act(async () => void reveal(one));
    await act(async () => void revealUnasked(two));
    assert.deepEqual(drawn(), PANELS);
    assert.deepEqual(order(), []);
    assert.deepEqual(PANELS.map(isPanelToggledOn), [true, true]);
    await act(async () => void toggle(one));
    assert.deepEqual(drawn(), [two]);
  });
});

test("the Simulation panel opened on a tab: asked for, in front; by itself, behind the sheet in use", () => {
  const id = CORE_PANEL_IDS.simulation;
  const visible = () => useAnimationStore.getState().isControlsVisible;
  const close = enter("a");
  try {
    openSimulationPanel("model", { unasked: true });
    assert.equal(visible(), true);
    enter(id);
    assert.deepEqual(order(), [id, "a"]);
    openSimulationPanel("model", { unasked: true });
    assert.deepEqual(order(), [id, "a"]);
    openSimulationPanel("model");
    assert.deepEqual(order(), ["a", id]);
  } finally {
    close();
    useAnimationStore.getState().setIsControlsVisible(false);
  }
});
