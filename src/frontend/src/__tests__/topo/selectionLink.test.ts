// The partition mode's selection sync on one shared view (the WebGL fallback): a click replaces the
// viewport's selection in two steps -- clear, then add -- and the viewport reports each. Picking an
// input body must leave that body selected (its cells go to the topology selection), not have the
// cells written back over it, nor the empty step in between clear the click. Wired as
// components/partition/studioBinding.ts wires `createSelectionLink`. Synthetic names only.
import assert from "node:assert/strict";
import { describe, it } from "node:test";

import { createSelectionLink } from "@/utils/partition/selectionLink";

type Ref = string; // "input/<body>" or "cells/<id>"

/** A viewport that reports every step of a change, as the three.js viewport does. */
function sharedView() {
  let sel: Ref[] = [];
  const listeners: (() => void)[] = [];
  const emit = () => listeners.forEach((f) => f());
  return {
    selection: () => [...sel],
    onSelectionChange: (f: () => void) => void listeners.push(f),
    setSelection(refs: Ref[]) {
      sel = [];
      emit();
      sel = [...refs];
      emit();
    },
    clearSelection() {
      sel = [];
      emit();
    },
    /** A click on `ref`: clear, then add (two reports). */
    click(ref: Ref) {
      sel = [];
      emit();
      sel = [ref];
      emit();
    },
  };
}

/** The binding over a fake topology store: a body maps to its cells; topology -> view writes cells. */
function bind(useLink: boolean) {
  const vp = sharedView();
  const cellsOf: Record<string, number[]> = { base_plate: [0, 1, 2], stiffener: [3, 4] };
  let topo: number[] = [];
  let writes = 0;
  const link = createSelectionLink();
  const onTopo = () => {
    if (useLink && link.fromViewportNow) return;
    writes++;
    const refs = topo.map((id) => `cells/${id}`);
    link.write(() => (refs.length ? vp.setSelection(refs) : vp.clearSelection()));
  };
  const setTopo = (ids: number[]) => {
    topo = ids;
    onTopo();
  };
  const onView = () => {
    const ids: number[] = [];
    for (const r of vp.selection()) {
      const [src, name] = r.split("/");
      if (src === "cells") ids.push(Number(name));
      else ids.push(...(cellsOf[name] ?? []));
    }
    if (useLink) link.fromViewport(() => setTopo(ids));
    else setTopo(ids);
  };
  vp.onSelectionChange(() => (useLink ? link.changed(vp, onView) : link.writing ? undefined : onView()));
  return { vp, topo: () => topo, writes: () => writes, setTopo };
}

const settle = () => new Promise<void>((r) => setTimeout(r, 0));

describe("the selection link on one shared view", () => {
  it("keeps a picked input body selected, with its cells as the topology selection", async () => {
    const b = bind(true);
    b.vp.click("input/base_plate");
    await settle();
    assert.deepEqual(b.vp.selection(), ["input/base_plate"], "the body stays picked");
    assert.deepEqual(b.topo(), [0, 1, 2]);
    assert.equal(b.writes(), 0, "nothing written back to the view");

    // A pick in the view replaces it; one read per change, after the change is whole.
    b.vp.click("cells/4");
    await settle();
    assert.deepEqual(b.vp.selection(), ["cells/4"]);
    assert.deepEqual(b.topo(), [4]);
  });

  it("still writes a selection made on the topology (a list, a chip) to the view, without echo", async () => {
    const b = bind(true);
    b.setTopo([3, 4]);
    await settle();
    assert.deepEqual(b.vp.selection(), ["cells/3", "cells/4"]);
    assert.deepEqual(b.topo(), [3, 4], "its own write is not read back");
    assert.equal(b.writes(), 1);
  });

  it("is what the unlinked wiring got wrong: the click lost to the cells (the regression)", async () => {
    const b = bind(false);
    b.vp.click("input/base_plate");
    await settle();
    assert.notDeepEqual(b.vp.selection(), ["input/base_plate"]);
  });
});
