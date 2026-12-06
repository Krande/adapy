// The shared topology primitives (src/topo): locators, derived topology with shared internal
// faces, the topology GLB adapter, pick-through, queries, display groups, explode and the clip
// tool -- on synthetic boxes only.
import assert from "node:assert/strict";
import { describe, it } from "node:test";

import { cellMeshesFromGlb, parseCellNodeName } from "@/topo/adapters/cellsGlb";
import { cellSelectionToRef, refToCellSelection } from "@/topo/adapters/cellBuilder";
import { glbFaceRef } from "@/topo/adapters/glbFaces";
import { isTopoGlb, topoModelFromGlb } from "@/topo/adapters/topoGlb";
import { addClipPlane, keptByClips, planeThrough, snapClipToFace, clipEquations } from "@/topo/clipTool";
import { deriveTopology, chainSegments } from "@/topo/derive";
import { applyDisplayOp, decodeTopoElement, encodeTopoElement, ghostOthers, hideCells, isolateCells, topoLocatorsOf, topoMember } from "@/topo/displayGroups";
import { assemblyCentre, explodeTargets, morphPoint } from "@/topo/explode";
import { parseGlb } from "@/topo/glb";
import { indexTopo, locatorOf, type TopoModel } from "@/topo/model";
import { cycleLabel, pickCandidates, screenNearestEdge } from "@/topo/pick";
import { coplanarFaces, diagnostics, facesBetweenCells, faceRing, growByAngle, internalFacesOfCells, neighbourCells } from "@/topo/queries";
import { locate, locateOne, LocatorError, nextKind, refKey } from "@/topo/ref";
import { applySelection, stepIndex, useTopoSelection } from "@/topo/selectionStore";
import { useSectionStore } from "@/state/sectionStore";
import { useViewerHistoryStore } from "@/state/viewerHistoryStore";
import { parseMember } from "@/utils/groups/savedGroups";

import { boxSoup, cellsGlb, glb, THREE_CELLS, TWO_CELLS } from "./synthetic";

const OWNER = "jobs/demo.partition.json";

function derived(boxes = TWO_CELLS): TopoModel {
  return deriveTopology(
    boxes.map((b, i) => ({ id: i, name: `cell:${i}`, positions: boxSoup(b), attrs: { sources: [i === 0 ? "plate_a" : "plate_b"] } })),
    { owner: OWNER },
  );
}

describe("derived topology (per-cell meshes)", () => {
  it("finds one internal face shared by both cells, with one id", () => {
    const m = derived();
    assert.equal(m.cells.length, 2);
    assert.equal(m.faces.length, 11);
    const internal = m.faces.filter((f) => f.kind === "internal");
    assert.equal(internal.length, 1);
    assert.deepEqual([...internal[0].cells].sort(), [0, 1]);
    assert.ok(Math.abs(internal[0].area - 1) < 1e-6);
    // Both cells draw it.
    const idx = indexTopo(m);
    assert.deepEqual(idx.faceRanges(internal[0].id).map((r) => r.cell).sort(), [0, 1]);
  });

  it("finds the edges where faces meet, each once, and the corners", () => {
    const m = derived();
    assert.equal(m.edges.length, 20);
    assert.equal(m.vertices.length, 12);
    for (const e of m.edges) assert.ok(Math.abs(e.length - 1) < 1e-6);
    const internal = m.faces.find((f) => f.kind === "internal")!;
    assert.equal(internal.edges.length, 4);
  });

  it("computes volume, centroid and an inside point per cell", () => {
    const m = derived();
    assert.ok(Math.abs(m.cells[1].volume - 1) < 1e-6);
    assert.deepEqual(m.cells[1].centroid.map((v) => +v.toFixed(6)), [1.5, 0.5, 0.5]);
  });

  it("chains segments into open and closed polylines", () => {
    assert.deepEqual(chainSegments([[1, 2], [0, 1], [2, 3]]), [[0, 1, 2, 3]]);
    assert.deepEqual(chainSegments([[0, 1], [1, 2], [2, 0]]), [[0, 1, 2, 0]]);
  });
});

describe("locators", () => {
  const m = derived();
  const idx = indexTopo(m);

  it("resolve a cell, a face, an edge and a vertex", () => {
    assert.equal(locateOne(idx, { kind: "solid", point: [1.5, 0.5, 0.5] }, idx.tol), 1);
    const f = locate(idx, { kind: "face", point: [1, 0.5, 0.5] }, idx.tol);
    assert.equal(f.status, "ok");
    assert.equal(m.faces.find((x) => x.id === f.id)!.kind, "internal");
    assert.equal(locate(idx, { kind: "edge", point: [1, 0.5, 1] }, idx.tol).status, "ok");
    assert.equal(locate(idx, { kind: "vertex", point: [2, 1, 1] }, idx.tol).status, "ok");
  });

  it("fail loudly when ambiguous, with the candidates, and when nothing matches", () => {
    const amb = locate(idx, { kind: "face", point: [1, 0.5, 1] }, idx.tol);
    assert.equal(amb.status, "ambiguous");
    assert.equal(amb.candidates.length, 3);
    assert.throws(() => locateOne(idx, { kind: "face", point: [1, 0.5, 1] }, idx.tol), (e: unknown) => e instanceof LocatorError && /ambiguous: 3 candidates/.test(e.message));
    assert.equal(locate(idx, { kind: "solid", point: [9, 9, 9] }, idx.tol).status, "none");
    // A normal disambiguates: only the top faces face +z.
    const top = locate(idx, { kind: "face", point: [0.5, 0.5, 1], normal: [0, 0, 1] }, idx.tol);
    assert.equal(top.status, "ok");
  });

  it("round-trip: every entity's own locator finds it again", () => {
    for (const c of m.cells) assert.equal(locateOne(idx, locatorOf(idx, { kind: "solid", id: c.id })!, idx.tol), c.id);
    for (const f of m.faces) assert.equal(locateOne(idx, locatorOf(idx, { kind: "face", id: f.id })!, idx.tol), f.id);
    for (const e of m.edges) assert.equal(locateOne(idx, locatorOf(idx, { kind: "edge", id: e.id })!, idx.tol), e.id);
  });

  it("the pick filter cycles with Tab", () => {
    assert.equal(nextKind("solid"), "face");
    assert.equal(nextKind("vertex"), "solid");
    assert.equal(nextKind("solid", true), "vertex");
  });
});

describe("adapters", () => {
  it("parse the pipeline's cell node names", () => {
    assert.deepEqual(parseCellNodeName("anything/12/sweep"), { id: 12, technique: "sweep" });
    assert.deepEqual(parseCellNodeName("cell:7"), { id: 7, technique: null });
    assert.deepEqual(parseCellNodeName("free-form"), { id: null, technique: null });
  });

  it("read a one-node-per-cell GLB", () => {
    const bytes = cellsGlb(TWO_CELLS.map((b, i) => ({ name: `p/${i + 3}/sweep`, positions: boxSoup(b) })));
    const cells = cellMeshesFromGlb(parseGlb(bytes));
    assert.deepEqual(cells.map((c) => c.id), [3, 4]);
    assert.equal(cells[0].attrs?.technique, "sweep");
    assert.equal(cells[1].positions.length, 12 * 9);
  });

  it("read the ada.topo@1 topology GLB contract", () => {
    const m = derived();
    const bytes = encodeTopoGlb(m);
    const g = parseGlb(bytes);
    assert.ok(isTopoGlb(g));
    const back = topoModelFromGlb(g, OWNER);
    assert.equal(back.origin, "topo-glb");
    assert.equal(back.build, "b1");
    assert.equal(back.cells.length, 2);
    const internal = back.faces.find((f) => f.kind === "internal")!;
    const idx = indexTopo(back);
    assert.deepEqual(idx.faceRanges(internal.id).map((r) => r.cell).sort(), [0, 1]);
    // Face ranges resolve triangles to the same face from either side.
    const r0 = idx.faceRanges(internal.id).find((r) => r.cell === 0)!.range;
    assert.equal(idx.faceAtTriangle(0, r0.start), internal.id);
    const e = back.edges[0];
    assert.equal(e.polyline.length, m.edges[0].polyline.length);
  });

  it("map STEP face ranges and builder picks to refs", () => {
    assert.deepEqual(glbFaceRef("model.stp", [[0, 6, 101, 0], [6, 12, 102, 1]], 3), { owner: "model.stp", kind: "face", id: 102, seq: 1 });
    const sel = { kind: "edge" as const, cellId: "c1", faceIndex: 2, edge: { axis: 0 as const, boundaryAxis: 2 as const, boundaryPositive: true } };
    assert.deepEqual(refToCellSelection(cellSelectionToRef(sel)), sel);
    assert.deepEqual(refToCellSelection(cellSelectionToRef({ kind: "face", cellId: "c1", faceIndex: 4 })), { kind: "face", cellId: "c1", faceIndex: 4 });
  });
});

describe("selection and pick-through", () => {
  const a = { owner: OWNER, kind: "solid" as const, id: 0 };
  const b = { owner: OWNER, kind: "solid" as const, id: 1 };

  it("replace, add, toggle and remove keep order and never duplicate", () => {
    assert.deepEqual(applySelection([a], [b], "replace"), [b]);
    assert.deepEqual(applySelection([a], [a, b], "add"), [a, b]);
    assert.deepEqual(applySelection([a, b], [a], "toggle"), [b]);
    assert.deepEqual(applySelection([a], [b, b], "toggle"), [a, b]);
    assert.deepEqual(applySelection([a, b], [b], "remove"), [a]);
  });

  it("each selection is one viewer undo step", () => {
    useViewerHistoryStore.getState().reset();
    useTopoSelection.setState({ items: [], primary: null });
    useTopoSelection.getState().select([a]);
    useTopoSelection.getState().select([b], "add");
    assert.equal(useTopoSelection.getState().items.length, 2);
    assert.equal(useViewerHistoryStore.getState().past.length, 2);
    useViewerHistoryStore.getState().undo();
    assert.deepEqual(useTopoSelection.getState().items.map(refKey), [refKey(a)]);
    useViewerHistoryStore.getState().redo();
    assert.equal(useTopoSelection.getState().items.length, 2);
    useTopoSelection.getState().clear(OWNER);
    assert.equal(useTopoSelection.getState().items.length, 0);
  });

  it("both sides of an internal face are one candidate; the cycle wraps", () => {
    const m = derived(THREE_CELLS);
    const idx = indexTopo(m);
    const internal = m.faces.filter((f) => f.kind === "internal").sort((x, y) => x.centroid[0] - y.centroid[0]);
    const sideOf = (cell: number, face: number) => idx.faceRanges(face).find((r) => r.cell === cell)!.range.start;
    // A ray along +x through all three cells: cell0's -x face, the interface from both sides, ...
    const hits = [
      { cell: 0, tri: sideOf(0, internal[0].id), distance: 1 },
      { cell: 1, tri: sideOf(1, internal[0].id), distance: 1.0000001 },
      { cell: 1, tri: sideOf(1, internal[1].id), distance: 2 },
      { cell: 2, tri: sideOf(2, internal[1].id), distance: 2.0000001 },
    ];
    const faces = pickCandidates(idx, hits, "face");
    assert.deepEqual(faces.map((r) => r.id), [internal[0].id, internal[1].id]);
    assert.match(cycleLabel(idx, faces, 1), /^2 of 2: face \d+ \(cells 1 \| 2\)$/);
    const cells = pickCandidates(idx, hits, "solid");
    assert.deepEqual(cells.map((r) => r.id), [0, 1, 2]);
    assert.equal(stepIndex({ x: 0, y: 0, candidates: cells, index: 0 }, -1), 2);
    assert.equal(pickCandidates(idx, hits, "edge").length, 0);
  });

  it("picks the edge nearest the cursor on screen", () => {
    const m = derived();
    const idx = indexTopo(m);
    // Orthographic top view: x, y straight to the screen, 100 px per unit.
    const project = (p: readonly [number, number, number]) => ({ x: p[0] * 100, y: p[1] * 100, visible: true });
    const id = screenNearestEdge(idx, project, 100, 50, 6);
    assert.notEqual(id, null);
    const e = idx.edge(id!)!;
    assert.ok(Math.abs(e.mid![0] - 1) < 1e-6 && Math.abs(e.mid![1] - 0.5) < 1e-6);
  });
});

describe("queries", () => {
  const m = derived(THREE_CELLS);

  it("faces between cells, internal faces, neighbours", () => {
    assert.equal(facesBetweenCells(m, [0, 1]).length, 1);
    assert.equal(facesBetweenCells(m, [0, 2]).length, 0);
    assert.equal(internalFacesOfCells(m, [1]).length, 2);
    assert.deepEqual(neighbourCells(m, [1]), [0, 2]);
  });

  it("grow by angle, coplanar, one ring", () => {
    const top0 = m.faces.find((f) => f.cells[0] === 0 && f.normal && f.normal[2] > 0.99)!;
    // Coplanar tops of the three cells.
    assert.equal(coplanarFaces(m, top0.id, 1e-6).length, 3);
    // From one top, growing under 10 degrees reaches the other boundary tops only.
    assert.equal(growByAngle(m, top0.id, 10).length, 3);
    assert.equal(growByAngle(m, top0.id, 10, true).length, 1);
    assert.ok(faceRing(m, [top0.id]).length >= 4);
    assert.deepEqual(diagnostics(m).slivers, []);
  });
});

describe("display groups", () => {
  const all = [0, 1, 2];
  it("replace, add, remove and intersect over what is displayed", () => {
    let v = isolateCells(all, [0]);
    assert.deepEqual([...v.hidden].sort(), [1, 2]);
    v = applyDisplayOp(all, v, [2], "add");
    assert.deepEqual([...v.hidden], [1]);
    v = applyDisplayOp(all, v, [0], "remove");
    assert.deepEqual([...v.hidden].sort(), [0, 1]);
    v = applyDisplayOp(all, { hidden: new Set(), ghost: new Set() }, [1, 2], "intersect");
    assert.deepEqual([...v.hidden], [0]);
    v = ghostOthers(all, hideCells(v, [2]), [2]);
    assert.deepEqual([...v.ghost].sort(), [0, 1]);
    assert.deepEqual([...v.hidden], [0]);
  });

  it("save as ordinary saved-group members, by locator", () => {
    const loc = { kind: "face" as const, point: [1, 0.5, 0.5] as const, normal: [1, 0, 0] as const };
    const el = encodeTopoElement(loc);
    assert.equal(el, "topo:face@1,0.5,0.5;n=1,0,0");
    assert.deepEqual(decodeTopoElement(el), loc);
    assert.equal(decodeTopoElement("Plate 1"), null);
    const member = topoMember({ kind: "file", source_key: "models/joint.stp" }, loc);
    // Unchanged through the saved-groups parser: no new schema needed.
    const parsed = parseMember(JSON.parse(JSON.stringify(member)));
    assert.deepEqual(parsed, member);
    assert.deepEqual(topoLocatorsOf([parsed!]), [loc]);
  });
});

describe("explode / shrink", () => {
  it("morph targets move vertices as the CPU mirror says", () => {
    const pos = new Float32Array([0, 0, 0, 1, 1, 1]);
    const t = explodeTargets(pos, [0.5, 0.5, 0.5], [0, 0, 0]);
    assert.deepEqual([...t.shrink.slice(0, 3)], [0.5, 0.5, 0.5]);
    assert.deepEqual([...t.explode.slice(3)], [0.5, 0.5, 0.5]);
    assert.deepEqual(morphPoint([1, 1, 1], [0.5, 0.5, 0.5], [0, 0, 0], 0.5, 1), [1.25, 1.25, 1.25]);
    assert.deepEqual(assemblyCentre([{ centroid: [0, 0, 0], volume: 1 }, { centroid: [2, 0, 0], volume: 3 }]), [1.5, 0, 0]);
  });
});

describe("clip tool", () => {
  it("planes through a point, snapped to a face, undoable", () => {
    const eq = planeThrough([1, 0, 0], [2, 0, 0]);
    assert.deepEqual(eq, { normal: [1, 0, 0], constant: -1 });
    assert.ok(keptByClips([1.5, 0, 0], [eq]) && !keptByClips([0.5, 0, 0], [eq]));
    useViewerHistoryStore.getState().reset();
    useSectionStore.setState({ planes: [], activeId: null });
    addClipPlane([0, 0, 0], [0, 0, 1]);
    snapClipToFace([0, 0, 0.5], [0, 0, 1]);
    const p = clipEquations(useSectionStore.getState().planes)[0];
    assert.deepEqual(p.normal, [-0, -0, -1]);
    assert.equal(p.constant, 0.5);
    useViewerHistoryStore.getState().undo();
    assert.equal(clipEquations(useSectionStore.getState().planes)[0].constant, -0);
    useViewerHistoryStore.getState().undo();
    assert.equal(useSectionStore.getState().planes.length, 0);
  });
});

/** The `ada.topo@1` GLB layout (as `ada.cadit.topo_glb` writes it) from a model. */
function encodeTopoGlb(m: TopoModel): Uint8Array {
  const pos: number[] = [];
  const draw: Record<string, [number, number]> = {};
  const faces: Record<string, [number, number, number, number][]> = {};
  const hierarchy: Record<string, [string, number | null]> = { "0": ["partition", null] };
  let seq = 0;
  m.cells.forEach((c, i) => {
    const nid = String(i + 1);
    hierarchy[nid] = [`cell:${c.id}`, 0];
    const start = pos.length / 3;
    pos.push(...c.positions);
    draw[nid] = [start, c.positions.length / 3];
    faces[nid] = c.faceRanges.map((r) => [r.start * 3, r.count * 3, r.faceId, seq++]);
  });
  const lp: number[] = [];
  const li: number[] = [];
  const edgeRanges: Record<string, [number, number, number][]> = {};
  for (const e of m.edges) {
    const base = lp.length / 3;
    lp.push(...e.polyline);
    const start = li.length;
    for (let k = 0; k + 1 < e.polyline.length / 3; k++) li.push(base + k, base + k + 1);
    (edgeRanges["1"] ??= []).push([start, li.length - start, e.id]);
  }
  const f32 = (a: number[]) => new Uint8Array(new Float32Array(a).buffer);
  const u32 = (a: number[]) => new Uint8Array(new Uint32Array(a).buffer);
  const triIdx = u32(pos.map((_, i) => i).slice(0, pos.length / 3));
  const parts = [triIdx, f32(pos), u32(li), f32(lp)];
  let off = 0;
  const views = parts.map((p) => {
    const v = { buffer: 0, byteOffset: off, byteLength: p.length };
    off += p.length;
    return v;
  });
  const table = {
    schema: "ada.topo@1",
    build: "b1",
    units: "m",
    cells: m.cells.map((c) => ({ id: c.id, point: c.point, centroid: c.centroid, volume: c.volume, ...c.attrs })),
    faces: m.faces.map((f) => ({ id: f.id, cells: f.cells, kind: f.kind, surface: f.surface, area: f.area, centroid: f.centroid, point: f.point, normal: f.normal, sweep_role: f.sweepRole, plates: f.plates, edges: f.edges })),
    edges: m.edges.map((e) => ({ id: e.id, faces: e.faces, length: e.length, mid: e.mid, curve: e.curve, verts: e.verts })),
    vertices: m.vertices.map((v) => ({ id: v.id, p: v.p })),
  };
  return glb(
    {
      asset: { version: "2.0" },
      scene: 0,
      scenes: [{ nodes: [0], extras: { id_hierarchy: hierarchy, draw_ranges_node0: draw, face_ranges_node0: faces, edge_ranges: edgeRanges, ADA_topology: table } }],
      nodes: [{ name: "partition", children: [1, 2] }, { name: "node0", mesh: 0 }, { name: "edges", mesh: 1 }],
      meshes: [
        { name: "node0", primitives: [{ attributes: { POSITION: 1 }, indices: 0, mode: 4 }] },
        { name: "edges", primitives: [{ attributes: { POSITION: 3 }, indices: 2, mode: 1 }] },
      ],
      accessors: [
        { bufferView: 0, componentType: 5125, count: pos.length / 3, type: "SCALAR" },
        { bufferView: 1, componentType: 5126, count: pos.length / 3, type: "VEC3" },
        { bufferView: 2, componentType: 5125, count: li.length, type: "SCALAR" },
        { bufferView: 3, componentType: 5126, count: lp.length / 3, type: "VEC3" },
      ],
      bufferViews: views,
      buffers: [{ byteLength: off }],
    },
    parts,
  );
}
