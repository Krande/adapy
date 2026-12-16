// The core event bus (`@/viewer-core/state`): each event fires for its action, in the classic UI and
// in the Desktop UI, driven the way each shell's own controls drive it -- the Desktop UI through its
// menu bar and tool rail (commands), the classic UI through the palette, its keys and its panels'
// actions. The events come from the state, so the shell must not matter; this holds it to that.

import assert from "node:assert/strict";
import { afterEach, test } from "node:test";

await import("../fixtures/panelRealm");

const S = await import("@/viewer-core/state");
const { resetCoreEvents, emitCoreEvent } = await import("@/coreState/events");
const C = await import("@/layout/commands");
const { CORE_COMMAND_IDS: ID } = await import("@/layout/coreCommandIds");
const { registerCoreCommands } = await import("@/layout/coreCommands");
const { registerCorePanels } = await import("@/layout/corePanels");
const { installShell } = await import("@/layout/ComposedLayout");
const { desktopUiShellSpec, DESKTOP_RAIL_TOOLS } = await import("@/layout/desktop/desktopShell");
const { desktopMenus, menuCommandIds } = await import("@/layout/desktop/desktopMenus");
const { setActiveViewport } = await import("@/viewport/api/viewportApi");
const { useVisibilityStore } = await import("@/state/visibilityStore");
const { useModelState } = await import("@/state/modelState");
const { useMeasureStore, setMeasureTool, addMeasurePoint } = await import("@/state/measureStore");
const { useSectionStore } = await import("@/state/sectionStore");
const { useFeaAnimationStore } = await import("@/state/feaAnimationStore");

registerCorePanels();
registerCoreCommands();

type Ref = { model: string; id: string };

/** Enough of a viewport for the selection and visibility commands: a selection with listeners,
 *  hide / show that bump the visibility store the way the real meshes do. */
function fakeViewport() {
  let selected: Ref[] = [];
  const hidden = new Set<string>();
  let token = 0;
  const listeners = new Set<() => void>();
  const changed = () => {
    token++;
    listeners.forEach((l) => l());
  };
  const all: Ref[] = [{ model: "m", id: "1" }, { model: "m", id: "2" }, { model: "m", id: "3" }];
  const viewport = {
    kind: "three",
    unavailable: () => null,
    selectionCount: () => selected.length,
    selection: () => [...selected],
    selectionToken: () => token,
    onSelectionChange: (l: () => void) => (listeners.add(l), () => void listeners.delete(l)),
    setSelection: (refs: Iterable<Ref>) => {
      selected = [...refs];
      changed();
      return selected.length;
    },
    clearSelection: () => {
      selected = [];
      changed();
    },
    hideSelected: () => {
      for (const r of selected) hidden.add(r.id);
      selected = [];
      changed();
      // One bump per mesh touched: the event must still come once.
      useVisibilityStore.getState().bump();
      useVisibilityStore.getState().bump();
    },
    hideOthers: () => {
      for (const r of all) if (!selected.some((s) => s.id === r.id)) hidden.add(r.id);
      useVisibilityStore.getState().bump();
    },
    showAll: () => {
      hidden.clear();
      useVisibilityStore.getState().bump();
    },
    hasHidden: () => hidden.size > 0,
    // The undo history's capture, around a recorded action (a section plane is one): nothing to undo here.
    captureState: () => null,
    stateChange: () => null,
    // The measure drawing's layers: draw nothing here.
    overlays: () => new Proxy({}, { get: () => () => undefined }),
    billboards: () => new Proxy({}, { get: () => () => undefined }),
    modelBounds: () => [0, 0, 0, 2, 2, 2] as [number, number, number, number, number, number],
  };
  return { viewport, all };
}

/** Wait out the dynamic imports and microtasks a command's action may take. */
const settle = async () => {
  for (let i = 0; i < 20; i++) await new Promise((r) => setTimeout(r, 0));
};

/** Every event of `name` while `fn` runs (and settles). */
async function record<K extends Parameters<typeof S.events.on>[0]>(name: K, fn: () => unknown) {
  const got: unknown[] = [];
  const off = S.events.on(name, (p) => void got.push(p));
  try {
    await fn();
    await settle();
  } finally {
    off();
  }
  return got as Parameters<Parameters<typeof S.events.on<K>>[1]>[0][];
}

const desktopIds = () =>
  new Set([...menuCommandIds(desktopMenus({ modes: [], workspaces: [], shells: [], themes: [] })), ...DESKTOP_RAIL_TOOLS]);

/** How each shell's own controls run an action: Desktop through its menu bar / rail, classic through the palette or its keys. */
const SHELLS = [
  {
    name: "classic",
    install: () => installShell(null),
    run: (id: string) => assert.ok(C.runCommand(id, { source: "palette" }), `${id} runs`),
    source: "palette" as const,
  },
  {
    name: "Desktop",
    install: () => installShell(desktopUiShellSpec()),
    run: (id: string) => {
      assert.ok(desktopIds().has(id), `${id} is on the Desktop UI's menus or rail`);
      assert.ok(C.runCommand(id, { source: "menu" }), `${id} runs`);
    },
    source: "menu" as const,
  },
];

let cleanups: Array<() => void> = [];
afterEach(() => {
  for (const c of cleanups.splice(0)) c();
  installShell(null);
});

for (const shell of SHELLS) {
  test(`${shell.name}: selection.changed fires for a selection change, with the count`, async () => {
    cleanups.push(shell.install());
    const { viewport, all } = fakeViewport();
    cleanups.push(setActiveViewport(viewport as never));
    const picked = await record("selection.changed", () => viewport.setSelection(all.slice(0, 2)));
    assert.deepEqual(picked, [{ count: 2, primary: all[0] }]);
    assert.equal(S.getSelection().count, 2, "and the snapshot agrees");
    const cleared = await record("selection.changed", () => shell.run(ID.clearSelection));
    assert.deepEqual(cleared, [{ count: 0, primary: null }]);
    assert.equal(S.getSelection().count, 0);
  });

  test(`${shell.name}: visibility.changed fires once per hide / hide others / show all`, async () => {
    cleanups.push(shell.install());
    const { viewport, all } = fakeViewport();
    cleanups.push(setActiveViewport(viewport as never));
    viewport.setSelection([all[0]]);
    const hid = await record("visibility.changed", () => shell.run(ID.hideSelected));
    assert.equal(hid.length, 1, "two mesh bumps, one event");
    assert.equal(hid[0].anyHidden, true);
    assert.equal(hid[0].version, useVisibilityStore.getState().version);
    viewport.setSelection([all[1]]);
    const isolated = await record("visibility.changed", () => shell.run(ID.hideOthers));
    assert.equal(isolated.length, 1);
    const shown = await record("visibility.changed", () => shell.run(ID.showAll));
    assert.deepEqual(shown.map((e) => e.anyHidden), [false]);
    assert.equal(S.getVisibility().anyHidden, false);
  });

  test(`${shell.name}: model.loaded fires once per model added`, async () => {
    cleanups.push(shell.install());
    useModelState.getState().clearLoadedSources();
    // Every load path (a file opened, a storage row, a websocket replace) ends here.
    const loaded = await record("model.loaded", () => {
      useModelState.getState().setLoadedSourceName(`${shell.name}-a.glb`);
      useModelState.getState().registerLoadedSourceName(`${shell.name}-b.glb`);
      useModelState.getState().registerLoadedSourceName(`${shell.name}-b.glb`); // already there
    });
    assert.deepEqual(loaded, [
      { sourceName: `${shell.name}-a.glb`, count: 1 },
      { sourceName: `${shell.name}-b.glb`, count: 2 },
    ]);
    assert.deepEqual(S.getModels().sourceNames, [`${shell.name}-a.glb`, `${shell.name}-b.glb`]);
    useModelState.getState().clearLoadedSources();
  });

  test(`${shell.name}: section.changed fires for adding, flipping and clearing a plane`, async () => {
    cleanups.push(shell.install());
    const { viewport } = fakeViewport();
    cleanups.push(setActiveViewport(viewport as never));
    useSectionStore.setState({ planes: [], activeId: null });
    const added = await record("section.changed", () => shell.run(ID.sectionX));
    assert.equal(added.length, 1);
    assert.equal(added[0].count, 1);
    assert.equal(added[0].enabled, 1);
    assert.equal(added[0].activeId, useSectionStore.getState().activeId);
    const flipped = await record("section.changed", () => shell.run(ID.sectionFlip));
    assert.equal(flipped.length, 1);
    const cleared = await record("section.changed", () => shell.run(ID.sectionClear));
    assert.deepEqual(cleared, [{ count: 0, enabled: 0, activeId: null }]);
    assert.equal(S.getSection().planes.length, 0);
  });

  test(`${shell.name}: result.step fires for a step forward and back`, async () => {
    cleanups.push(shell.install());
    useFeaAnimationStore.setState({ sessionActive: true, sourceName: "r.rmed", fieldName: "U", stepIndex: 0, nSteps: 3 });
    try {
      // The store is where every step route ends (slider, play, keys, a pop-out, the commands).
      const forward = await record("result.step", () => useFeaAnimationStore.getState().setStepIndex(1));
      assert.deepEqual(forward, [{ sourceName: "r.rmed", fieldName: "U", stepIndex: 1, stepCount: 3 }]);
      assert.equal(S.getResult().stepIndex, 1);
      // And the shell's own control (Desktop's Results menu, the classic palette) gets there too.
      if (shell.name === "Desktop") assert.ok(desktopIds().has(ID.stepBack));
      const back = await record("result.step", () => C.runCommand(ID.stepBack, { source: shell.source }));
      assert.deepEqual(back.map((e) => e.stepIndex), [0]);
    } finally {
      useFeaAnimationStore.setState({ sessionActive: false, stepIndex: 0, nSteps: 0, sourceName: null, fieldName: null });
    }
  });

  test(`${shell.name}: tool.changed and measure.completed fire for measuring a distance`, async () => {
    cleanups.push(shell.install());
    const { viewport } = fakeViewport();
    cleanups.push(setActiveViewport(viewport as never));
    setMeasureTool(null);
    // "Measure distance": a command in either shell (the palette; the Measure tab's tool buttons
    // arm the same tool), which takes the tool up through the measure controller.
    const tool = await record("tool.changed", () => assert.ok(C.runCommand(ID.measureDistance, { source: "palette" })));
    assert.deepEqual(tool, [{ id: "measure.distance", previous: "select" }]);
    assert.equal(S.getActiveTool().id, "measure.distance");
    const point = (x: number) => ({ world: [x, 0, 0] as const, model: [x + 10, 0, 0] as const, kind: "vertex" as never });
    const done = await record("measure.completed", () => {
      assert.equal(addMeasurePoint(point(0)), "added");
      assert.equal(addMeasurePoint(point(1)), "done");
    });
    assert.equal(done.length, 1);
    assert.equal(done[0].tool, "distance");
    assert.deepEqual(done[0].points, [[10, 0, 0], [11, 0, 0]]);
    const back = await record("tool.changed", () => setMeasureTool(null));
    assert.deepEqual(back, [{ id: "select", previous: "measure.distance" }]);
    useMeasureStore.setState({ measurements: [] });
  });

  test(`${shell.name}: command.ran reports the command and where it was run from`, async () => {
    cleanups.push(shell.install());
    const { viewport, all } = fakeViewport();
    cleanups.push(setActiveViewport(viewport as never));
    viewport.setSelection([all[0]]);
    const ran = await record("command.ran", () => shell.run(ID.clearSelection));
    assert.deepEqual(ran, [{ id: ID.clearSelection, source: shell.source }]);
    // Not runnable (nothing selected now): no event.
    assert.deepEqual(await record("command.ran", () => C.runCommand(ID.clearSelection, { source: shell.source })), []);
    // A command a list offers that is not registered (a panel's show / hide) is reported as well.
    const listed = await record("command.ran", () => C.runListedCommand({ id: "panel:x", run: () => {} }, "rail"));
    assert.deepEqual(listed, [{ id: "panel:x", source: "rail" }]);
    // An element runs commands as an element.
    viewport.setSelection([all[0]]);
    const element = await record("command.ran", () => S.core.run(ID.clearSelection));
    assert.deepEqual(element, [{ id: ID.clearSelection, source: "element" }]);
  });
}

test("on / off / once, and a throwing listener does not stop the others", () => {
  const got: string[] = [];
  const a = (p: { id: string }) => void got.push(`a:${p.id}`);
  S.events.on("command.ran", a);
  S.events.once("command.ran", (p) => void got.push(`once:${p.id}`));
  const offBad = S.events.on("command.ran", () => {
    throw new Error("boom");
  });
  const err = console.error;
  console.error = () => {};
  try {
    emitCoreEvent("command.ran", { id: "x", source: "api" });
    S.events.off("command.ran", a);
    emitCoreEvent("command.ran", { id: "y", source: "api" });
  } finally {
    console.error = err;
    offBad();
  }
  assert.deepEqual(got, ["a:x", "once:x"]);
});

test("element.placed is declared (for the element contract) and every event is named", () => {
  assert.deepEqual([...S.CORE_EVENT_NAMES].sort(), [
    "command.ran",
    "element.placed",
    "measure.completed",
    "model.loaded",
    "result.step",
    "section.changed",
    "selection.changed",
    "tool.changed",
    "visibility.changed",
  ]);
  const off = S.events.on("element.placed", () => {});
  off();
});

test("snapshots are stable until their state changes, and frozen", () => {
  const a = S.getSection();
  assert.equal(S.getSection(), a, "same object while nothing changed");
  assert.ok(Object.isFrozen(a));
  useSectionStore.setState({ gizmoVisible: !a.gizmoVisible });
  const b = S.getSection();
  assert.notEqual(b, a);
  assert.equal(b.gizmoVisible, !a.gizmoVisible);
  useSectionStore.setState({ gizmoVisible: a.gizmoVisible });
  // A field the snapshot does not hold (the deformation sweep) does not make a new one.
  const r = S.getResult();
  useFeaAnimationStore.setState({ factor: 0.5 });
  assert.equal(S.getResult(), r);
  resetCoreEvents();
});

test("selection.changed attaches to the viewport only while someone listens", () => {
  const { viewport } = fakeViewport();
  let attached = 0;
  const on = viewport.onSelectionChange;
  viewport.onSelectionChange = (l: () => void) => {
    attached++;
    const off = on(l);
    return () => {
      attached--;
      off();
    };
  };
  const release = setActiveViewport(viewport as never);
  try {
    assert.equal(attached, 0, "nobody listens: nothing attached");
    const off = S.events.on("selection.changed", () => {});
    assert.equal(attached, 1);
    off();
    assert.equal(attached, 0, "the last listener gone: detached");
  } finally {
    release();
  }
});
