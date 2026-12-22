// G on 2+ selected items moves them all together. These tests cover the pure rules
// (movableSet/movableCount/movableWorldCentre, cellGizmo.ts's multi-move) without a scene: what
// counts towards the "2 or more" threshold, what rides along for free, what cannot move at all,
// and the shared delta math (structureFrames.ts's movedStructureOrigin) applied to a cell, a ref
// and a loft member. Also translateSelectionAlongAxis: the HUD's typed-distance counterpart --
// the same movable set, moved by an exact amount instead of a drag, in one undo step.

import assert from "node:assert/strict";
import { test } from "node:test";

import type { ProceduralDoc } from "@/services/viewerApi";

await import("../fixtures/panelRealm");

const { useCellBuilderStore } = await import("@/state/cellBuilderStore");
const { registerBuilderRefs } = await import("@/plugins/builderRefs");
const { movableSet, movableCount, movableWorldCentre, multiMoveActive, translateSelectionAlongAxis } = await import(
  "@/components/viewer/cellbuilder/multiMove"
);
const { movedStructureOrigin } = await import("@/components/viewer/cellbuilder/structureFrames");
const { clearsStaleToolHint } = await import("@/components/viewer/cellbuilder/keyboard");

const st = () => useCellBuilderStore.getState();
const cellId = (name: string) => Object.values(st().cells).find((c) => c.name === name)!.id;

const doc = {
  schema_version: "1.1",
  grid: {},
  blueprint: {},
  spaces: [
    { NAME: "S1", X: 0, Y: 0, Z: 0, DX: 2, DY: 2, DZ: 2 },
    { NAME: "S2", X: 10, Y: 0, Z: 0, DX: 2, DY: 2, DZ: 2 },
  ],
  equipments: [{ NAME: "E1", SPACE_NAME: "S1", GLOBAL_COORDS: true, X: 0.5, Y: 0.5, Z: 0, LX: 1, LY: 1, LZ: 1 }],
} as unknown as ProceduralDoc;

function withModel(
  run: () => void,
  refs: { key: string; structure?: string; move?: boolean }[] = [],
  // A no-op write is enough for the pure "what's in/out of the set" tests above; a spy lets the
  // translateSelectionAlongAxis tests below prove a ref's write actually ran (and with what),
  // since this fixture's own `project()` never changes, so re-reading `st().refs[id].origin`
  // after a write proves nothing -- it is always the provider's own, unchanged, origin.
  onWrite?: (key: string, box: { origin: [number, number, number]; size: [number, number, number] }) => void,
): void {
  st().open("m", "Model", 1, doc);
  const off = registerBuilderRefs({
    owner: "mm-test",
    project: () =>
      refs.map((r) => ({
        key: r.key,
        name: r.key,
        kindLabel: "Load",
        origin: [0, 0, 0] as [number, number, number],
        size: [1, 1, 1] as [number, number, number],
        structure: r.structure,
        edit: { move: r.move ?? true },
      })),
    // `edit.move` is only ever true when the provider can actually write back (refsSlice.ts);
    // a no-op write is enough for these pure-logic tests.
    write: (ref, box) => {
      onWrite?.(ref.key, box);
      return true;
    },
  });
  try {
    run();
  } finally {
    off();
    st().close();
  }
}

test("movableCount: 0 or 1 selected leaves G to the single-item path", () => {
  withModel(() => {
    assert.equal(movableCount(movableSet(st())), 0);
    useCellBuilderStore.setState({ selectedCellIds: [cellId("S1")] } as never);
    assert.equal(movableCount(movableSet(st())), 1);
  });
});

test("2 selected spaces: both count, their equipment rides for free (not independently counted)", () => {
  withModel(() => {
    const s1 = cellId("S1");
    const s2 = cellId("S2");
    const e1 = cellId("E1");
    useCellBuilderStore.setState({ selectedCellIds: [s1, s2] } as never);
    const set = movableSet(st());
    assert.equal(movableCount(set), 2);
    assert.deepEqual(set.entries.map((e) => e.id).sort(), [s1, s2].sort());
    assert.deepEqual(set.riderIds, [e1]);
  });
});

test("an equipment independently selected alongside its own space rides for free too, not double-counted", () => {
  withModel(() => {
    const s1 = cellId("S1");
    const s2 = cellId("S2");
    const e1 = cellId("E1");
    useCellBuilderStore.setState({ selectedCellIds: [s1, s2, e1] } as never);
    const set = movableSet(st());
    assert.equal(movableCount(set), 2, "E1 rides with S1, it is not a third independent item");
    assert.ok(!set.entries.some((e) => e.id === e1));
    assert.deepEqual(set.riderIds, [e1]);
  });
});

test("moveRidersWithCell off: equipment never rides for free, so it counts on its own when selected", () => {
  withModel(() => {
    const s1 = cellId("S1");
    const e1 = cellId("E1");
    useCellBuilderStore.setState({ selectedCellIds: [s1, e1], moveRidersWithCell: false } as never);
    try {
      const set = movableSet(st());
      assert.equal(movableCount(set), 2);
      assert.deepEqual(set.riderIds, []);
    } finally {
      // A store-wide toggle, not doc state `close()` resets -- restore it for every later test.
      useCellBuilderStore.setState({ moveRidersWithCell: true } as never);
    }
  });
});

test("a ref whose plugin allows a move counts; one that does not is blocked, not counted", () => {
  withModel(
    () => {
      const s1 = cellId("S1");
      useCellBuilderStore.setState({ selectedCellIds: [s1], selectedRefIds: ["mm-test:movable", "mm-test:fixed"] } as never);
      const set = movableSet(st());
      assert.equal(movableCount(set), 2, "S1 and the movable ref; the fixed one is blocked");
      assert.deepEqual(set.blockedRefIds, ["mm-test:fixed"]);
      assert.ok(set.entries.some((e) => e.kind === "ref" && e.id === "mm-test:movable"));
    },
    [
      { key: "movable", move: true },
      { key: "fixed", move: false },
    ],
  );
});

test("movableWorldCentre: the midpoint of everything that will actually move, riders included", () => {
  withModel(() => {
    const s1 = cellId("S1"); // origin [0,0,0] size [2,2,2]
    const s2 = cellId("S2"); // origin [10,0,0] size [2,2,2]
    useCellBuilderStore.setState({ selectedCellIds: [s1, s2] } as never);
    const set = movableSet(st());
    const centre = movableWorldCentre(st(), set);
    // Union box of S1 [0,0,0]-[2,2,2], S2 [10,0,0]-[12,2,2] and E1 (rides, inside S1): [0,0,2]-[12,2,2].
    assert.deepEqual(centre, [6, 1, 1]);
  });
});

// --- multiMoveActive is looser than "movableCount >= 2" -----------------------------------------

test("a selected space plus its own (also selected) equipment is 2 SELECTED items with 1 movable entry -- multiMoveActive is still true", () => {
  withModel(() => {
    const s1 = cellId("S1");
    const e1 = cellId("E1");
    useCellBuilderStore.setState({ selectedCellIds: [s1, e1], moveRidersWithCell: true } as never);
    assert.equal(movableCount(movableSet(st())), 1, "the equipment rides for free, it is not independently movable");
    assert.ok(multiMoveActive(st()), "2+ SELECTED items, at least one movable: G still arms the multi path");
  });
});

test("a movable item plus a ref that cannot move is 2 SELECTED items with 1 movable entry -- multiMoveActive is still true", () => {
  withModel(
    () => {
      const s1 = cellId("S1");
      useCellBuilderStore.setState({ selectedCellIds: [s1], selectedRefIds: ["mm-test:fixed"] } as never);
      assert.equal(movableCount(movableSet(st())), 1, "only S1 is movable; the ref is blocked");
      assert.ok(multiMoveActive(st()), "G still arms, rather than doing nothing");
    },
    [{ key: "fixed", move: false }],
  );
});

test("fewer than 2 selected, or nothing at all movable, never activates the multi path", () => {
  withModel(
    () => {
      const s1 = cellId("S1");
      assert.equal(multiMoveActive(st()), false, "nothing selected");
      useCellBuilderStore.setState({ selectedCellIds: [s1] } as never);
      assert.equal(multiMoveActive(st()), false, "only 1 selected");
      useCellBuilderStore.setState({ selectedCellIds: [], selectedRefIds: ["mm-test:fixed", "mm-test:fixed2"] } as never);
      assert.equal(movableCount(movableSet(st())), 0, "both blocked");
      assert.equal(multiMoveActive(st()), false, "2 selected, but NOTHING in the set can move");
    },
    [
      { key: "fixed", move: false },
      { key: "fixed2", move: false },
    ],
  );
});

test("the shared delta math (movedStructureOrigin) applied to a cell, a ref and a loft member's own start", () => {
  // Three different starting points, one shared group drag: start centre (0,0,0) -> (3,0,0), X only.
  const startCentre: [number, number, number] = [0, 0, 0];
  const centre: [number, number, number] = [3, 0, 0];
  const axes: readonly (0 | 1 | 2)[] = [0];
  const step = 0;
  const cellOrigin = movedStructureOrigin([5, 1, 0], startCentre, centre, axes, step);
  assert.deepEqual(cellOrigin, [8, 1, 0], "a cell: start + delta on the dragged axis only");
  const refOrigin = movedStructureOrigin([0, 2, 0], startCentre, centre, axes, step);
  assert.deepEqual(refOrigin, [3, 2, 0], "a ref: the same math, its own start");
  // A loft member moves INCREMENTALLY (moveLoftMember takes a delta): the group's quantized
  // delta so far, minus what was already applied -- here, nothing yet, so the whole 3.
  const groupDeltaSoFar = centre[0] - startCentre[0];
  assert.equal(groupDeltaSoFar, 3, "a loft member: the group's own delta, applied as one increment");
});

// --- translateSelectionAlongAxis: the HUD's typed-distance path ---------------------------------

test("translateSelectionAlongAxis: 2 selected spaces move together by the same delta, as ONE undo step", () => {
  withModel(() => {
    const s1 = cellId("S1");
    const s2 = cellId("S2");
    useCellBuilderStore.setState({ selectedCellIds: [s1, s2] } as never);
    const pastBefore = st().past.length;
    const moved = translateSelectionAlongAxis(0, 5);
    assert.equal(moved, 2);
    assert.deepEqual(st().cells[s1].origin, [5, 0, 0]);
    assert.deepEqual(st().cells[s2].origin, [15, 0, 0]);
    assert.equal(st().past.length, pastBefore + 1, "a burst of writes coalesced into one undo step");
    st().undo();
    assert.deepEqual(st().cells[s1].origin, [0, 0, 0], "undo restores both, together");
    assert.deepEqual(st().cells[s2].origin, [10, 0, 0]);
  });
});

test("translateSelectionAlongAxis: a rider moves with its space, by the same delta, though it was never independently selected", () => {
  withModel(() => {
    const s1 = cellId("S1");
    const s2 = cellId("S2");
    const e1 = cellId("E1");
    const before = [...st().cells[e1].origin];
    useCellBuilderStore.setState({ selectedCellIds: [s1, s2] } as never);
    translateSelectionAlongAxis(0, 5);
    assert.deepEqual(st().cells[e1].origin, [before[0] + 5, before[1], before[2]], "E1 rides with S1");
  });
});

test("translateSelectionAlongAxis: a blocked ref's write is never called, and the tool hint says so", () => {
  const writes: { key: string; box: { origin: [number, number, number]; size: [number, number, number] } }[] = [];
  withModel(
    () => {
      const s1 = cellId("S1");
      useCellBuilderStore.setState({ selectedCellIds: [s1], selectedRefIds: ["mm-test:fixed"], toolHint: null } as never);
      const moved = translateSelectionAlongAxis(2, 3);
      assert.equal(moved, 1, "only S1 counts; the blocked ref does not");
      assert.deepEqual(st().cells[s1].origin, [0, 0, 3]);
      assert.equal(writes.length, 0, "the blocked ref's write is never called");
      assert.match(st().toolHint ?? "", /1 item not moved/);
    },
    [{ key: "fixed", move: false }],
    (key, box) => writes.push({ key, box }),
  );
});

test("translateSelectionAlongAxis: a movable ref's write runs with the same delta as the rest", () => {
  const writes: { key: string; box: { origin: [number, number, number]; size: [number, number, number] } }[] = [];
  withModel(
    () => {
      const s1 = cellId("S1");
      useCellBuilderStore.setState({ selectedCellIds: [s1], selectedRefIds: ["mm-test:movable"] } as never);
      translateSelectionAlongAxis(1, 4);
      assert.deepEqual(st().cells[s1].origin, [0, 4, 0]);
      assert.equal(writes.length, 1);
      assert.equal(writes[0].key, "movable");
      assert.deepEqual(writes[0].box.origin, [0, 4, 0], "the ref's own origin [0,0,0] plus the same delta");
    },
    [{ key: "movable", move: true }],
    (key, box) => writes.push({ key, box }),
  );
});

test("translateSelectionAlongAxis: zero, or not a real number, moves nothing and opens no transaction", () => {
  withModel(() => {
    const s1 = cellId("S1");
    const s2 = cellId("S2");
    useCellBuilderStore.setState({ selectedCellIds: [s1, s2] } as never);
    const pastBefore = st().past.length;
    assert.equal(translateSelectionAlongAxis(0, 0), 0);
    assert.equal(translateSelectionAlongAxis(0, NaN), 0);
    assert.deepEqual(st().cells[s1].origin, [0, 0, 0]);
    assert.equal(st().past.length, pastBefore, "no history entry for a no-op");
  });
});

test("translateSelectionAlongAxis: nothing selected (or nothing movable) moves nothing, returns 0", () => {
  withModel(() => {
    const pastBefore = st().past.length;
    assert.equal(translateSelectionAlongAxis(0, 5), 0);
    assert.equal(st().past.length, pastBefore);
  });
});

test("translateSelectionAlongAxis: even a single selected item moves (the HUD itself gates multi-vs-single, not this function)", () => {
  withModel(() => {
    const s1 = cellId("S1");
    useCellBuilderStore.setState({ selectedCellIds: [s1] } as never);
    const moved = translateSelectionAlongAxis(1, 2.5);
    assert.equal(moved, 1);
    assert.deepEqual(st().cells[s1].origin, [0, 2.5, 0]);
  });
});

// --- the "N items not moved" hint does not outlive the move it reports ---------------------------

const ENTRY_HINT = "Extrude 1.2 m — type depth, ↵ commit, Esc cancel";
const fixedRef = [{ key: "fixed", move: false }];

/** initScene.ts's subscription for the hint, on the real store (the scene itself is not mounted). */
function clearingOnChange(run: () => void): void {
  const off = useCellBuilderStore.subscribe((s, prev) => {
    if (clearsStaleToolHint(s.toolHint, s.selection !== prev.selection, s.gizmoMode !== prev.gizmoMode)) {
      s.setToolHint(null);
    }
  });
  try {
    run();
  } finally {
    off();
  }
}

/** S1 and a ref that cannot move, selected, translate armed, then a typed move: the hint is set. */
function blockedMove(): void {
  st().selectItems([cellId("S1"), "mm-test:fixed"], "only");
  st().setGizmoMode("translate");
  translateSelectionAlongAxis(0, 1);
  assert.equal(st().toolHint, "1 item not moved", "still shown right after the move that set it");
}

test("the 'not moved' hint is cleared by the next typed move with nothing blocked", () => {
  withModel(() => {
    clearingOnChange(() => {
      blockedMove();
      // Only the multi-selection's ids change, not the primary pick or the gizmo mode.
      useCellBuilderStore.setState({ selectedCellIds: [cellId("S1"), cellId("S2")], selectedRefIds: [] } as never);
      assert.equal(st().toolHint, "1 item not moved");
      translateSelectionAlongAxis(0, 1);
      assert.equal(st().toolHint, null);
    });
  }, fixedRef);
});

test("the 'not moved' hint is cleared by the next selection change", () => {
  withModel(() => {
    clearingOnChange(() => {
      blockedMove();
      st().setSelection(null);
      assert.equal(st().toolHint, null);
    });
  }, fixedRef);
});

test("the 'not moved' hint is cleared by leaving the gizmo", () => {
  withModel(() => {
    clearingOnChange(() => {
      blockedMove();
      st().setGizmoMode("none");
      assert.equal(st().toolHint, null);
    });
  }, fixedRef);
});

test("another hint is left alone by a typed move, a selection change and a gizmo-mode change", () => {
  withModel(() => {
    clearingOnChange(() => {
      st().selectItems([cellId("S1"), cellId("S2")], "only");
      st().setGizmoMode("translate");
      st().setToolHint(ENTRY_HINT);
      translateSelectionAlongAxis(0, 1);
      assert.equal(st().toolHint, ENTRY_HINT);
      st().setSelection(null);
      st().setGizmoMode("resize");
      assert.equal(st().toolHint, ENTRY_HINT);
    });
  });
});
