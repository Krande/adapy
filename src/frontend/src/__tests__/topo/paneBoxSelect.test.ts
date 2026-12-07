// Box selection in the partition panes: window (rightwards) takes what is wholly inside, crossing
// (leftwards) what the box touches; by pick mode; hidden cells and clipped points left out.
// Synthetic boxes, a flat projection (x, y) * 100 px.

import assert from "node:assert/strict";
import { describe, it } from "node:test";

import { deriveTopology } from "@/topo/derive";
import { indexTopo } from "@/topo/model";
import { boxModeOf, boxSelectTopo, pxRect, type ProjectPoints } from "@/utils/partition/paneBoxSelect";

import { boxSoup, THREE_CELLS } from "./synthetic";

const index = indexTopo(deriveTopology(THREE_CELLS.map((b, i) => ({ id: i, name: `cell:${i}`, positions: boxSoup(b), attrs: {} })), { owner: "o" }));
const flat: ProjectPoints = (p) => {
  const out = new Float32Array(p.length);
  for (let i = 0; i < p.length; i += 3) out.set([p[i] * 100, p[i + 1] * 100, 1], i);
  return out;
};
const all = new Set([0, 1, 2]);

describe("boxSelectTopo", () => {
  it("rightwards is a window, leftwards a crossing", () => {
    assert.equal(boxModeOf(10, 50), "window");
    assert.equal(boxModeOf(50, 10), "crossing");
  });

  it("window takes the cells wholly inside; crossing every cell it touches", () => {
    // x from -10 to 210 px: cells 0 and 1 wholly, cell 2 (200..300) touched at its edge.
    const r = pxRect({ x: -10, y: -10 }, { x: 210, y: 110 });
    assert.deepEqual(boxSelectTopo(index, "solid", flat, r, "window", all), [0, 1]);
    assert.deepEqual(boxSelectTopo(index, "solid", flat, r, "crossing", all), [0, 1, 2]);
  });

  it("a crossing box inside one cell's face, no vertex in it, still takes the cell", () => {
    const r = pxRect({ x: 40, y: 40 }, { x: 60, y: 60 });
    assert.deepEqual(boxSelectTopo(index, "solid", flat, r, "crossing", all), [0]);
    assert.deepEqual(boxSelectTopo(index, "solid", flat, r, "window", all), []);
  });

  it("hidden cells and clipped points are left out; vertices and edges by their points", () => {
    const r = pxRect({ x: -10, y: -10 }, { x: 310, y: 110 });
    assert.deepEqual(boxSelectTopo(index, "solid", flat, r, "window", new Set([0, 2])), [0, 2]);
    // A section plane keeping x < 1.5: only cell 0 is whole.
    assert.deepEqual(boxSelectTopo(index, "solid", flat, r, "window", all, (p) => p[0] < 1.5), [0, 1]);
    assert.equal(boxSelectTopo(index, "vertex", flat, r, "window", all).length, index.model.vertices.length);
    const left = pxRect({ x: -10, y: -10 }, { x: 110, y: 110 });
    const edges = boxSelectTopo(index, "edge", flat, left, "window", all);
    assert.ok(edges.length > 0 && edges.every((e) => index.edge(e)!.polyline.every((v, i) => i % 3 !== 0 || v <= 1.0001)));
  });
});
