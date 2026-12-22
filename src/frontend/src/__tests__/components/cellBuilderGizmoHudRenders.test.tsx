// The gizmo HUD derives its multi-selection state from the cells, refs, groups and loft members,
// but must only render again when that state changes. Mounted for real with react-dom/client over a
// minimal DOM (fixtures/miniDom), counting commits with a Profiler.

import assert from "node:assert/strict";
import { test } from "node:test";

const dom = await import("../fixtures/miniDom");
await import("../fixtures/panelRealm");

const React = (await import("react")).default;
const { act } = await import("react");
const { createRoot } = await import("react-dom/client");
const { default: CellBuilderGizmoHud } = await import("@/components/viewer/CellBuilderGizmoHud");
const { useCellBuilderStore } = await import("@/state/cellBuilderStore");

const box = (id: string) => ({
  id,
  name: id,
  kind: "cell" as const,
  origin: [0, 0, 0] as [number, number, number],
  size: [1, 1, 1] as [number, number, number],
});

/** Mounts the HUD over two cells and hands `run` a counter of the commits since the mount. */
async function mounted(
  patch: Record<string, unknown>,
  run: (commits: () => number) => Promise<void>,
): Promise<void> {
  useCellBuilderStore.setState({
    cells: { s1: box("s1"), s2: box("s2") },
    refs: {},
    groups: [],
    loftMembers: [],
    selection: null,
    selectedCellIds: [],
    selectedRefIds: [],
    ...patch,
  } as never);
  let count = 0;
  const root = createRoot(dom.container() as unknown as Element);
  try {
    await act(async () =>
      root.render(
        <React.Profiler id="hud" onRender={() => count++}>
          <CellBuilderGizmoHud />
        </React.Profiler>,
      ),
    );
    const atMount = count;
    await run(() => count - atMount);
  } finally {
    await act(async () => root.unmount());
  }
}

/** A change to every slice the movable set is read from. */
const changeModel = () =>
  act(async () =>
    useCellBuilderStore.setState((s) => ({
      cells: { ...s.cells, s2: { ...s.cells.s2, origin: [5, 0, 0] as [number, number, number] } },
      refs: { ...s.refs },
      groups: [...s.groups],
      loftMembers: [...s.loftMembers],
    })),
  );

test("no translate gizmo: a model change does not render the HUD again", async () => {
  await mounted({ gizmoMode: "none", selectedCellIds: ["s1", "s2"] }, async (commits) => {
    await changeModel();
    assert.equal(commits(), 0);
  });
});

test("multi-selection move: only a change of the count renders the HUD again", async () => {
  await mounted({ gizmoMode: "translate", selectedCellIds: ["s1", "s2"] }, async (commits) => {
    await changeModel();
    assert.equal(commits(), 0, "same two movable items");
    await act(async () => useCellBuilderStore.setState({ cells: { s1: box("s1") } } as never));
    assert.ok(commits() > 0, "one item left");
  });
});
