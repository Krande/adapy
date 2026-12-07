// Partition cell by plane: the three methods' planes, the draft split of planar cells (both halves,
// the neighbour's shared face, a conforming model), curved cells left to the engine, and the journal
// feature replayed by locator. Synthetic boxes only.

import assert from "node:assert/strict";
import { describe, it } from "node:test";

import { deriveTopology } from "@/topo/derive";
import { indexTopo, type TopoModel } from "@/topo/model";
import { applyTopologyEdits, topologyKey } from "@/utils/partition/partitionEdits";
import { describeFeature, replayJournal, type JournalFeature } from "@/utils/partition/journal";
import { nextSlot, promptFor, slotKind, usePlaneCutStore } from "@/state/partition/planeCutStore";
import { checkNote } from "@/state/partition/partitionStore";
import { useTopoSelection } from "@/topo/selectionStore";
import {
  nearestOnScreen,
  resolvePlane,
  planeCutFeature,
  planeCutPreview,
  planeFromPointNormal,
  planeFromThreePoints,
  planeNormalToEdge,
  pointOnPolyline,
  splitCellsByPlane,
  type CutPlane,
} from "@/utils/partition/planeSplit";

import { boxSoup, TWO_CELLS, type Box } from "./synthetic";

const model = (boxes: readonly Box[]): TopoModel =>
  deriveTopology(
    boxes.map((b, i) => ({ id: i, name: `cell:${i}`, positions: boxSoup(b), attrs: { sources: [`plate_${i}`], technique: "sweep", partition_id: 100 + i } })),
    { owner: "o" },
  );
const plane = (point: [number, number, number], normal: [number, number, number]) => planeFromPointNormal(point, normal) as CutPlane;
const near = (a: number, b: number, tol = 1e-5) => assert.ok(Math.abs(a - b) <= tol, `${a} != ${b}`);

/** Every internal face has two cells, every face's cells draw it, every edge names faces that use it. */
function assertConforming(m: TopoModel) {
  const faces = new Map(m.faces.map((f) => [f.id, f]));
  for (const f of m.faces) {
    assert.equal(f.cells.length, f.kind === "internal" ? 2 : 1, `F${f.id} cells`);
    for (const c of f.cells) assert.ok(m.cells.find((x) => x.id === c)!.faceRanges.some((r) => r.faceId === f.id), `C${c} draws F${f.id}`);
    for (const e of f.edges) assert.ok(m.edges.find((x) => x.id === e)!.faces.includes(f.id), `E${e} names F${f.id}`);
  }
  for (const c of m.cells) for (const r of c.faceRanges) assert.ok(faces.get(r.faceId)?.cells.includes(c.id), `F${r.faceId} names C${c.id}`);
  const verts = new Set(m.vertices.map((v) => v.id));
  for (const e of m.edges) for (const v of e.verts) assert.ok(verts.has(v), `E${e.id} vertex V${v}`);
}

describe("the cutting plane", () => {
  it("point and normal: a unit normal; a zero normal is refused", () => {
    const p = plane([1, 2, 3], [0, 0, 5]);
    assert.deepEqual(p.normal, [0, 0, 1]);
    assert.match(planeFromPointNormal([0, 0, 0], [0, 0, 0]) as string, /zero/);
  });

  it("3 points: right-handed normal; points on one line are refused", () => {
    const p = planeFromThreePoints([0, 0, 0], [1, 0, 0], [0, 1, 0]) as CutPlane;
    assert.deepEqual(p.normal, [0, 0, 1]);
    assert.match(planeFromThreePoints([0, 0, 0], [1, 1, 1], [2, 2, 2]) as string, /one line/);
  });

  it("normal to edge: at a point on the edge or an arc-length fraction", () => {
    const poly = new Float32Array([0, 0, 0, 2, 0, 0, 2, 2, 0]);
    const a = planeNormalToEdge(poly, [1, 0.1, 0]) as CutPlane;
    assert.deepEqual(a.point, [1, 0, 0]);
    assert.deepEqual(a.normal, [1, 0, 0]);
    const b = planeNormalToEdge(poly, 0.75) as CutPlane;
    assert.deepEqual(b.point, [2, 1, 0]);
    assert.deepEqual(b.normal, [0, 1, 0]);
    near(pointOnPolyline(poly, [2, 1, 0])!.param, 0.75);
    assert.match(planeNormalToEdge(new Float32Array([1, 1, 1]), 0.5) as string, /no length/);
  });
});

describe("the panel's steps", () => {
  it("asks for cells, then each input of the method in order; a method change asks for its first", () => {
    const s = usePlaneCutStore.getState();
    s.start([]);
    assert.equal(usePlaneCutStore.getState().picking, "cells");
    s.put({ cells: [0] });
    // Still picking cells until another input is asked for.
    assert.equal(usePlaneCutStore.getState().picking, "cells");
    s.setPicking("point");
    s.put({ point: [0.5, 0, 0] });
    assert.equal(usePlaneCutStore.getState().picking, "normal");
    s.put({ normal: [1, 0, 0] });
    assert.equal(usePlaneCutStore.getState().picking, null);
    s.put({ method: "three_points" });
    assert.equal(usePlaneCutStore.getState().picking, "p1");
    assert.equal(nextSlot({ ...usePlaneCutStore.getState(), points: [[0, 0, 0], null, null] }), "p2");
    s.close();
  });

  it("each step switches the pick mode (vertex for a point, edge or face for the normal) and the user's comes back", () => {
    const sel = useTopoSelection.getState();
    sel.setFilter("solid");
    const mine = [{ owner: "o", kind: "solid" as const, id: 7 }];
    sel.select(mine, "replace");
    const s = usePlaneCutStore.getState();
    s.start([0]);
    s.put({ method: "point_normal" });
    assert.equal(usePlaneCutStore.getState().picking, "point");
    assert.equal(useTopoSelection.getState().filter, "vertex");
    assert.match(promptFor("point"), /\(vertex mode\)/);
    s.put({ point: [0, 0, 0] });
    assert.equal(useTopoSelection.getState().filter, "edge");
    s.setNormalFrom("face");
    assert.equal(useTopoSelection.getState().filter, "face");
    assert.match(promptFor("normal", "face"), /\(face mode\)/);
    s.setNormalFrom("edge");
    // Esc ends the step: the user's mode and selection are back.
    s.setPicking(null);
    assert.equal(useTopoSelection.getState().filter, "solid");
    assert.deepEqual(useTopoSelection.getState().items.map((r) => r.id), [7]);
    s.setPicking("p1");
    assert.equal(useTopoSelection.getState().filter, "vertex");
    s.close();
    assert.equal(useTopoSelection.getState().filter, "solid");
    assert.equal(slotKind("edge"), "edge");
    assert.equal(slotKind("cells"), "solid");
  });

  it("Check cells says what changed from the run and which cuts are pending", () => {
    const now = new Map([
      [0, { technique: "sweep" }],
      [1, { technique: "structured" }],
    ]) as never;
    const before = new Map([[0, { technique: "sweep" }]]) as never;
    const journal = [{ id: "f1", op: "partition_cells_by_plane", enabled: true, targets: [], params: { cells: [{ cell: "C143" }] } }] as JournalFeature[];
    const note = checkNote(now, 0, before, journal, { outcomes: [{ id: "f1", status: "pending" }], cells: new Map(), seeds: new Map() });
    assert.equal(note, "Checked 2 cells: 1 changed from the run, all structured or sweep; 1 cut pending (C143)");
  });

  it("resolves each method's inputs to a plane, or says what is missing", () => {
    const ix = indexTopo(model([[0, 0, 0, 2, 1, 1]]));
    const base = { method: "point_normal" as const, point: null, normal: null, points: [null, null, null], edge: null };
    assert.equal(resolvePlane(ix, base), "needs a point");
    assert.deepEqual((resolvePlane(ix, { ...base, point: [1, 0, 0], normal: [2, 0, 0] }) as CutPlane).normal, [1, 0, 0]);
    assert.match(resolvePlane(ix, { ...base, method: "three_points", points: [[0, 0, 0], null, null] }) as string, /2 more/);
    const edge = ix.model.edges.find((e) => e.length > 1.5)!;
    assert.equal(Math.abs((resolvePlane(ix, { ...base, method: "normal_to_edge", edge: { id: edge.id, param: 0.5 } }) as CutPlane).normal[0]), 1);
  });

  it("finds the point of an edge nearest the cursor on screen", () => {
    const project = (p: readonly number[]) => ({ x: p[0] * 100, y: p[1] * 100, visible: true });
    assert.deepEqual(nearestOnScreen(new Float32Array([0, 0, 0, 2, 0, 0]), project, 50, 7), [0.5, 0, 0]);
  });
});

describe("splitCellsByPlane", () => {
  it("splits one box in two: 11 faces, 20 edges, 12 vertices, both halves structured boxes", () => {
    const m = model([[0, 0, 0, 2, 1, 1]]);
    const out = splitCellsByPlane(m, [0], plane([0.5, 0, 0], [1, 0, 0]));
    assert.ok(!("error" in out));
    const r = out.model;
    assert.deepEqual(out.split, [{ cell: 0, minus: 1, cap: out.split[0].cap }]);
    assert.equal(r.cells.length, 2);
    assert.equal(r.faces.length, 11);
    assert.equal(r.edges.length, 20);
    assert.equal(r.vertices.length, 12);
    near(r.cells.find((c) => c.id === 0)!.volume, 1.5);
    near(r.cells.find((c) => c.id === 1)!.volume, 0.5);
    for (const c of r.cells) {
      assert.equal(new Set(c.faceRanges.map((x) => x.faceId)).size, 6);
      assert.equal(c.attrs.technique, "structured");
      assert.equal(c.attrs.split_from, 0);
    }
    // The new cell is not the mesh's partition any more.
    assert.equal(r.cells.find((c) => c.id === 1)!.attrs.partition_id, undefined);
    const cap = r.faces.find((f) => f.id === out.split[0].cap)!;
    assert.equal(cap.kind, "internal");
    assert.deepEqual([...cap.cells], [0, 1]);
    near(cap.area, 1);
    assert.deepEqual(cap.normal, [-1, 0, 0]);
    assert.equal(cap.edges.length, 4);
    // Each half's locator is inside it.
    assert.ok(r.cells.find((c) => c.id === 1)!.point[0] < 0.5);
    assertConforming(r);
  });

  it("an edge's vertices listed against its polyline's direction still split right (both halves boxes)", () => {
    const m = model([[0, 0, 0, 2, 1, 1]]);
    const reversed: TopoModel = { ...m, edges: m.edges.map((e) => ({ ...e, verts: [...e.verts].reverse() })) };
    const out = splitCellsByPlane(reversed, [0], plane([0.5, 0, 0], [1, 0, 0]));
    assert.ok(!("error" in out));
    for (const c of out.model.cells) assert.equal(c.attrs.technique, "structured", String(c.attrs.reason));
  });

  it("splits a neighbour's shared face too (one cell cut), keeping the model conforming", () => {
    const m = model(TWO_CELLS);
    const out = splitCellsByPlane(m, [0], plane([0, 0.5, 0], [0, 1, 0]));
    assert.ok(!("error" in out));
    const r = out.model;
    assert.equal(r.cells.length, 3);
    const neighbour = r.cells.find((c) => c.id === 1)!;
    assert.equal(new Set(neighbour.faceRanges.map((x) => x.faceId)).size, 7);
    near(neighbour.volume, 1);
    assertConforming(r);
  });

  it("splits two adjacent cells with one plane: 4 cells, the caps share the cut line on the shared face", () => {
    const m = model(TWO_CELLS);
    const out = splitCellsByPlane(m, [0, 1], plane([0, 0, 0.25], [0, 0, 1]));
    assert.ok(!("error" in out));
    const r = out.model;
    assert.equal(r.cells.length, 4);
    const caps = out.split.map((s) => r.faces.find((f) => f.id === s.cap)!);
    const shared = caps[0].edges.filter((e) => caps[1].edges.includes(e));
    assert.equal(shared.length, 1);
    const total = r.cells.reduce((s, c) => s + c.volume, 0);
    near(total, 2);
    assertConforming(r);
  });

  it("an oblique plane (3 points) keeps the volume and closes both halves", () => {
    const m = model([[0, 0, 0, 1, 1, 1]]);
    const p = planeFromThreePoints([0.9, 0, 0], [0, 0.9, 0], [0, 0, 0.9]) as CutPlane;
    const out = splitCellsByPlane(m, [0], p);
    assert.ok(!("error" in out));
    const vols = out.model.cells.map((c) => c.volume);
    near(vols[0] + vols[1], 1, 1e-4);
    near(Math.min(...vols), 0.9 ** 3 / 6, 1e-4);
    assertConforming(out.model);
  });

  it("a plane that misses is refused; the preview's section and cut lines", () => {
    const m = model([[0, 0, 0, 1, 1, 1]]);
    const miss = splitCellsByPlane(m, [0], plane([5, 0, 0], [1, 0, 0]));
    assert.ok("error" in miss && miss.skipped[0].status === "miss");
    const pv = planeCutPreview(indexTopo(m), [0], plane([0.5, 0, 0], [1, 0, 0]));
    assert.equal(pv.cells[0].status, "split");
    // The cut lines: the unit square's outline (4 long), the section's area 1.
    let len = 0;
    for (let i = 0; i < pv.lines.length; i += 6) len += Math.hypot(pv.lines[i + 3] - pv.lines[i], pv.lines[i + 4] - pv.lines[i + 1], pv.lines[i + 5] - pv.lines[i + 2]);
    near(len, 4);
    let area = 0;
    for (let i = 0; i < pv.cap.length; i += 9) {
      const c = pv.cap;
      const u = [c[i + 3] - c[i], c[i + 4] - c[i + 1], c[i + 5] - c[i + 2]];
      const v = [c[i + 6] - c[i], c[i + 7] - c[i + 1], c[i + 8] - c[i + 2]];
      area += Math.hypot(u[1] * v[2] - u[2] * v[1], u[2] * v[0] - u[0] * v[2], u[0] * v[1] - u[1] * v[0]) / 2;
    }
    near(area, 1);
  });

  it("splits a cylinder-sided cell along its axis: the circles are crossed twice, both halves closed", () => {
    const m = cylinder();
    assert.ok(m.faces.some((f) => !f.normal), "a curved face");
    const out = splitCellsByPlane(m, [0], plane([0.3, 0, 0], [1, 0, 0]));
    assert.ok(!("error" in out), JSON.stringify("error" in out ? out : null));
    assert.equal(out.model.cells.length, 2);
    const vols = out.model.cells.map((c) => c.volume);
    near(vols[0] + vols[1], m.cells[0].volume, 1e-3);
    assert.ok(Math.min(...vols) > 0.1);
    assertConforming(out.model);
    // And across the axis.
    const across = splitCellsByPlane(m, [0], plane([0, 0, 0.5], [0, 0, 1]));
    assert.ok(!("error" in across));
    near(across.model.cells.find((c) => c.id === 1)!.volume, m.cells[0].volume / 4, 1e-3);
  });
});

/** A closed cylinder (radius 1, height 2, 32 segments): one cell, a curved side. */
function cylinder(): TopoModel {
  const n = 32;
  const p = (i: number, z: number): number[] => [Math.cos((2 * Math.PI * i) / n), Math.sin((2 * Math.PI * i) / n), z];
  const t: number[] = [];
  for (let i = 0; i < n; i++) {
    const j = (i + 1) % n;
    t.push(...p(i, 0), ...p(j, 0), ...p(j, 2), ...p(i, 0), ...p(j, 2), ...p(i, 2));
    t.push(0, 0, 0, ...p(j, 0), ...p(i, 0));
    t.push(0, 0, 2, ...p(i, 2), ...p(j, 2));
  }
  return deriveTopology([{ id: 0, name: "cell:0", positions: new Float32Array(t), attrs: {} }], { owner: "o" });
}

describe("the journal op partition_cells_by_plane", () => {
  it("records method, resolved plane and cells with locators; replays as a draft; undo by dropping it", () => {
    const base = indexTopo(model(TWO_CELLS));
    const f = planeCutFeature("run-1", base, [0, 1], { method: "three_points", plane: planeFromThreePoints([0, 0, 0.5], [1, 0, 0.5], [0, 1, 0.5]) as CutPlane, points: [[0, 0, 0.5], [1, 0, 0.5], [0, 1, 0.5]] });
    assert.equal(f.op, "partition_cells_by_plane");
    assert.equal(f.params.method, "three_points");
    assert.deepEqual(f.params.normal, [0, 0, 1]);
    assert.equal((f.params.points as unknown[]).length, 3);
    assert.deepEqual((f.params.cells as { cell: string }[]).map((c) => c.cell), ["C0", "C1"]);
    const feature: JournalFeature = { ...f, id: "f1", enabled: true };
    assert.match(describeFeature(feature), /Partition 2 cells by plane \(3 points\)/);
    const draft = applyTopologyEdits(base, [feature]);
    assert.equal(draft.applied, 1);
    assert.equal(draft.index.model.cells.length, 4);
    assert.equal(draft.outcomes.get("f1")!.status, "ok");
    assert.equal(replayJournal(draft.index, [feature]).outcomes[0].status, "ok");
    assert.notEqual(topologyKey([feature]), topologyKey([]));
    assert.equal(applyTopologyEdits(base, [{ ...feature, enabled: false }]).index.model.cells.length, 2);
  });

  it("normal to edge records the edge, its locator and where on it", () => {
    const base = indexTopo(model([[0, 0, 0, 2, 1, 1]]));
    const edge = base.model.edges.find((e) => e.length > 1.5)!;
    const p = planeNormalToEdge(edge.polyline, 0.25) as CutPlane;
    const f = planeCutFeature("run-1", base, [0], { method: "normal_to_edge", plane: p, edge: { id: edge.id, param: 0.25 } });
    const e = f.params.edge as { edge: string; locator: number[]; param: number };
    assert.equal(e.edge, `E${edge.id}`);
    assert.equal(e.param, 0.25);
    const draft = applyTopologyEdits(base, [{ ...f, id: "f1", enabled: true }]);
    assert.equal(draft.index.model.cells.length, 2);
  });

  it("a curved cell splits at once as a draft too; a plane that misses fails, saying so", () => {
    const base = indexTopo(cylinder());
    const f = planeCutFeature("run-1", base, [0], { method: "point_normal", plane: plane([0, 0, 1], [0, 0, 1]) });
    const draft = applyTopologyEdits(base, [{ ...f, id: "f1", enabled: true }]);
    assert.equal(draft.outcomes.get("f1")!.status, "ok");
    assert.equal(draft.index.model.cells.length, 2);
    const miss = planeCutFeature("run-1", base, [0], { method: "point_normal", plane: plane([0, 0, 5], [0, 0, 1]) });
    const out = applyTopologyEdits(base, [{ ...miss, id: "f2", enabled: true }]).outcomes.get("f2")!;
    assert.equal(out.status, "failed");
    assert.match(out.message!, /miss/);
  });
});
