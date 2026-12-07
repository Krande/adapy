// The partition toolbar's Show group: sweep arrows off by default, the choices remembered (and a
// storage that throws survived), which cells get an arrow, and the store keeping labels and the
// check colouring in step.
import assert from "node:assert/strict";
import { describe, it } from "node:test";

import { usePartitionStore } from "@/state/partition/partitionStore";
import { arrowCells, loadShow, saveShow, SHOW_DEFAULTS } from "@/utils/partition/showLayers";

function withStorage<T>(storage: unknown, fn: () => T): T {
  const g = globalThis as { localStorage?: unknown };
  const had = Object.getOwnPropertyDescriptor(g, "localStorage");
  Object.defineProperty(g, "localStorage", { configurable: true, value: storage });
  try {
    return fn();
  } finally {
    if (had) Object.defineProperty(g, "localStorage", had);
    else delete g.localStorage;
  }
}

describe("Show layers", () => {
  it("draws no sweep arrows by default, the rest on", () => {
    assert.equal(SHOW_DEFAULTS.arrows, false);
    assert.ok(SHOW_DEFAULTS.seeds && SHOW_DEFAULTS.edges && SHOW_DEFAULTS.labels);
  });

  it("remembers the choices, and a storage that throws falls back to the defaults", () => {
    const mem = new Map<string, string>();
    const store = { getItem: (k: string) => mem.get(k) ?? null, setItem: (k: string, v: string) => void mem.set(k, v) };
    withStorage(store, () => {
      saveShow({ ...SHOW_DEFAULTS, arrows: true, seeds: false });
      assert.deepEqual(loadShow(), { ...SHOW_DEFAULTS, arrows: true, seeds: false });
    });
    const broken = {
      getItem: () => {
        throw new Error("blocked");
      },
      setItem: () => {
        throw new Error("blocked");
      },
    };
    withStorage(broken, () => {
      assert.doesNotThrow(() => saveShow(SHOW_DEFAULTS));
      assert.deepEqual(loadShow(), SHOW_DEFAULTS);
    });
  });

  it("puts arrows on every swept cell when on; with them off, on the selected cells while checking", () => {
    const cells = [
      { id: 1, swept: true },
      { id: 2, swept: true },
      { id: 3, swept: false },
    ];
    assert.deepEqual(arrowCells(cells, { arrows: true, checking: false, selected: new Set() }), [1, 2]);
    assert.deepEqual(arrowCells(cells, { arrows: false, checking: false, selected: new Set([1]) }), []);
    assert.deepEqual(arrowCells(cells, { arrows: false, checking: true, selected: new Set([2, 3]) }), [2]);
  });

  it("the store keeps labels and the check colouring in step with the Show group", () => {
    const st = usePartitionStore.getState();
    st.setShow({ labels: false });
    assert.equal(usePartitionStore.getState().labels, false);
    st.setShow({ checkColours: true });
    assert.equal(usePartitionStore.getState().colourBy, "check");
    usePartitionStore.getState().setShow({ checkColours: false });
    assert.equal(usePartitionStore.getState().colourBy, "technique");
    usePartitionStore.getState().setShow({ labels: true });
  });
});
