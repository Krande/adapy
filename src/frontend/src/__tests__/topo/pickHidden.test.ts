// Hidden geometry is never picked in the partition mode: cells hidden by the partition view, by the
// pane's viewport (the input pane's Shift+H hides a body there, not in the store), ghosted cells,
// and ignored bodies unless "Select ignored" is on. Every pick (click, Alt pick-through, hover,
// box; faces, cells, edges, vertices) runs on `pickableCells`. Synthetic boxes only.
import assert from "node:assert/strict";
import { describe, it } from "node:test";

import { deriveTopology } from "@/topo/derive";
import { indexTopo } from "@/topo/model";
import { pickCandidates, rayHits, screenNearestEdge, screenNearestVertex, verticesOfEdges, type Project } from "@/topo/pick";
import { boxSelectTopo, pxRect, type ProjectPoints } from "@/utils/partition/paneBoxSelect";
import { pickableCells, pickableEdges } from "@/utils/partition/pickable";
import type { ObjectRef, ObjectVisibilityReader } from "@/viewport/api/viewportApi";

import { boxSoup, THREE_CELLS } from "./synthetic";

// Cells 0, 1, 2 side by side along x (0..1, 1..2, 2..3); cells 0 and 1 are body_a's, 2 body_b's.
const index = indexTopo(deriveTopology(THREE_CELLS.map((b, i) => ({ id: i, name: `cell:${i}`, positions: boxSoup(b), attrs: {} })), { owner: "o" }));
const ids = index.model.cells.map((c) => c.id);
const bodyOf = (c: number) => (c < 2 ? "body_a" : "body_b");
const refOfBody = (b: string): ObjectRef => ({ model: "input", id: b === "body_a" ? "1" : "2" });
/** A viewport that hides the objects in `hidden` (by id). */
const viewportHiding = (...hidden: string[]): ObjectVisibilityReader => (_m, id) => (hidden.includes(id) ? "hidden" : "shown");

/** The faces a click along +x at (y, z) = (0.3, 0.6) offers, nearest first. */
const facesAlongX = (cells: ReadonlySet<number>) => pickCandidates(index, rayHits(index, [-1, 0.3, 0.6], [1, 0, 0], cells), "face").map((r) => Number(r.id));
/** The face lying in the plane x = `x`. */
const faceAtX = (x: number) => index.model.faces.find((f) => facePlaneX(f.id) === x)!.id;
function facePlaneX(fid: number): number {
  const { cell, range } = index.faceRanges(fid)[0];
  const s = index.cell(cell)!.positions;
  const i = range.start * 9;
  const xs = [s[i], s[i + 3], s[i + 6]];
  return xs.every((v) => Math.abs(v - xs[0]) < 1e-9) ? xs[0] : NaN;
}

// Flat projection: (x, y) * 100 px, all in front.
const flat: ProjectPoints = (p) => {
  const out = new Float32Array(p.length);
  for (let i = 0; i < p.length; i += 3) out.set([p[i] * 100, p[i + 1] * 100, 1], i);
  return out;
};
const project: Project = (p) => ({ x: p[0] * 100, y: p[1] * 100, visible: true });

describe("pickable cells", () => {
  it("leave out cells hidden or ghosted by the partition view", () => {
    assert.deepEqual([...pickableCells(ids, { hidden: new Set([0]), ghost: new Set([2]) })], [1]);
  });

  it("leave out cells the pane's viewport hides (partition cell refs)", () => {
    const refOf = (c: number): ObjectRef => ({ model: "part", id: String(c + 1) });
    assert.deepEqual([...pickableCells(ids, { refOf, visibility: viewportHiding("1") })], [1, 2]);
    // Nothing hidden in the viewport: no reader, every cell.
    assert.deepEqual([...pickableCells(ids, { refOf, visibility: null })], [0, 1, 2]);
  });

  it("leave out every cell of an input body the input pane hides, and ignored bodies unless selectable", () => {
    const refOf = (c: number) => refOfBody(bodyOf(c));
    assert.deepEqual([...pickableCells(ids, { refOf, visibility: viewportHiding("1") })], [2]);
    const ignored = (selectIgnored: boolean) => (c: number) => !selectIgnored && bodyOf(c) === "body_b";
    assert.deepEqual([...pickableCells(ids, { refOf, ignored: ignored(false) })], [0, 1]);
    assert.deepEqual([...pickableCells(ids, { refOf, ignored: ignored(true) })], [0, 1, 2]);
  });
});

describe("a pick never takes hidden geometry", () => {
  const all = pickableCells(ids);
  // Cell 0 hidden by the input pane's viewport (its body_a hidden there would take cell 1 too).
  const cell0Hidden = pickableCells(ids, { refOf: (c) => ({ model: "part", id: String(c) }), visibility: viewportHiding("0") });

  it("face click: the hidden cell's outer face is skipped; the next shown face is hit", () => {
    assert.equal(facesAlongX(all)[0], faceAtX(0));
    const faces = facesAlongX(cell0Hidden);
    assert.equal(faces[0], faceAtX(1));
    assert.ok(!faces.includes(faceAtX(0)));
  });

  it("Alt pick-through lists no face or cell of a hidden cell", () => {
    const hits = rayHits(index, [-1, 0.3, 0.6], [1, 0, 0], cell0Hidden);
    assert.deepEqual(pickCandidates(index, hits, "solid").map((r) => r.id), [1, 2]);
    for (const f of facesAlongX(cell0Hidden)) assert.ok(index.face(f)!.cells.some((c) => c !== 0));
  });

  it("everything hidden: the click hits nothing", () => {
    assert.deepEqual(facesAlongX(pickableCells(ids, { hidden: new Set(ids) })), []);
  });

  it("edges and vertices only of shown cells (hover takes the same candidates)", () => {
    // The pointer on x = 0 (cell 0's far side): its edges and vertices are there only while it is shown.
    assert.notEqual(screenNearestEdge(index, project, 2, 50, 8, pickableEdges(index, all)), null);
    assert.equal(screenNearestEdge(index, project, 2, 50, 8, pickableEdges(index, cell0Hidden)), null);
    assert.notEqual(screenNearestVertex(index, project, 2, 2, 8, verticesOfEdges(index, pickableEdges(index, all))), null);
    assert.equal(screenNearestVertex(index, project, 2, 2, 8, verticesOfEdges(index, pickableEdges(index, cell0Hidden))), null);
    // The edges cell 0 shares with cell 1 (at x = 1) stay: they are still drawn.
    assert.notEqual(screenNearestEdge(index, project, 101, 50, 8, pickableEdges(index, cell0Hidden)), null);
  });

  it("box selection takes nothing of a hidden cell", () => {
    const r = pxRect({ x: -10, y: -10 }, { x: 20, y: 110 });
    assert.ok(boxSelectTopo(index, "face", flat, r, "crossing", all).length > 0);
    assert.deepEqual(boxSelectTopo(index, "face", flat, r, "crossing", cell0Hidden), []);
    assert.deepEqual(boxSelectTopo(index, "solid", flat, r, "crossing", cell0Hidden), []);
  });
});
