// Input-pane ids (`input_topo.glb`, stable `<body>:F<k>` ids), the face ops built from a face
// selection (make_coplanar, extend_face) and the pick rule shared by every mode. Synthetic boxes only.

import assert from "node:assert/strict";
import { describe, it } from "node:test";

import { deriveTopology } from "@/topo/derive";
import { indexTopo, type TopoModel } from "@/topo/model";
import type { TopoRef } from "@/topo/ref";
import { coplanarPreview, extendPreview, facePlane, faceOpTargets, planeInBox } from "@/utils/partition/faceOps";
import { extendFaceFeature, feedbackBody, makeCoplanarFeature } from "@/utils/partition/feedback";
import { bodyOf, inputEntityId, inputInfoRows, inputOwner, inputRefIds, loadInputTopo, parseInputIds, parseQueryIds } from "@/utils/partition/inputTopo";
import { describeFeature, replayJournal, type JournalFeature } from "@/utils/partition/journal";
import { clickGoesToTopology } from "@/utils/partition/pickGesture";

import { boxSoup, encodeTopoGlb, type Box } from "./synthetic";

const KEY = "feed/demo-0001";
const BODIES = ["base_plate", "stiffener"];
const BOXES: Box[] = [
  [0, 0, 0, 1, 0.5, 0.02],
  [0.2, 0.1, 0.022, 0.22, 0.4, 0.3],
];

function inputModel(): TopoModel {
  return deriveTopology(
    BOXES.map((b, i) => ({ id: i, name: `cell:${i}`, positions: boxSoup(b), attrs: { sources: [BODIES[i]], body: BODIES[i] } })),
    { owner: "x" },
  );
}

/** The input GLB with ids numbered per body in table order (the writer sorts by geometry). */
function inputGlb(): Uint8Array {
  const m = inputModel();
  const ix = indexTopo(m);
  const body = (kind: "face" | "edge" | "vertex", id: number) => {
    const f = kind === "face" ? id : kind === "edge" ? ix.edge(id)!.faces[0] : m.edges.find((e) => e.verts.includes(id))!.faces[0];
    return BODIES[ix.face(f)!.cells[0]];
  };
  const counters = new Map<string, number>();
  const tag = { face: "F", edge: "E", vertex: "V" } as const;
  return encodeTopoGlb(m, (kind, id) => {
    const k = `${body(kind, id)}|${kind}`;
    const n = counters.get(k) ?? 0;
    counters.set(k, n + 1);
    return { sid: `${body(kind, id)}:${tag[kind]}${n}`, key: [] };
  });
}

describe("input topology ids", () => {
  const it0 = loadInputTopo(inputGlb(), KEY)!;

  it("reads the stable ids and the bodies", () => {
    assert.equal(it0.owner, inputOwner(KEY));
    assert.equal(it0.sid.face.size, 12);
    assert.equal(it0.bodyOfCell.get(1), "stiffener");
    const f = it0.byId.get("stiffener:F0")!;
    assert.equal(f.kind, "face");
    assert.equal(bodyOf(it0, f), "stiffener");
    assert.equal(inputEntityId(it0, f), "stiffener:F0");
    assert.equal(inputEntityId(it0, { kind: "solid", id: 0 }), "base_plate");
  });

  it("parses ids typed in the query panel, partition and input alike", () => {
    assert.deepEqual(parseInputIds(it0, "base_plate:F1, stiffener:V2 nope").map((r) => `${r.kind}${r.id}`).length, 2);
    const part = indexTopo(inputModel());
    const refs = parseQueryIds("F3 C1 base_plate:E0 X9 F999", part, it0);
    assert.deepEqual(refs.map((r) => [r.owner === it0.owner ? "input" : "part", r.kind]), [["part", "face"], ["part", "solid"], ["input", "edge"]]);
  });

  it("describes a face (area, normal, plane), an edge (length) and a vertex (xyz)", () => {
    const top = it0.index.model.faces.find((f) => f.cells[0] === 0 && f.normal && f.normal[2] > 0.9)!;
    const rows = new Map(inputInfoRows(it0, { kind: "face", id: top.id }));
    assert.equal(rows.get("body"), "base_plate");
    assert.equal(rows.get("area"), "0.5");
    assert.equal(rows.get("normal"), "(0, 0, 1)");
    assert.equal(rows.get("plane"), "n·x = 0.02");
    const e = it0.index.model.edges[0];
    assert.ok(new Map(inputInfoRows(it0, { kind: "edge", id: e.id })).has("length"));
    assert.ok(new Map(inputInfoRows(it0, { kind: "vertex", id: 0 })).get("xyz")?.startsWith("("));
  });
});

describe("face ops", () => {
  const part = indexTopo(deriveTopology(BOXES.map((b, i) => ({ id: i, name: `cell:${i}`, positions: boxSoup(b), attrs: {} })), { owner: KEY }));
  const input = loadInputTopo(inputGlb(), KEY)!;
  const topOf = (ix: typeof part, cell: number) => ix.model.faces.find((f) => f.cells[0] === cell && f.normal && f.normal[2] > 0.9)!.id;
  const bottomOf = (ix: typeof part, cell: number) => ix.model.faces.find((f) => f.cells[0] === cell && f.normal && f.normal[2] < -0.9)!.id;

  it("previews each target's deviation (mm) and angle from the control plane", () => {
    const control = facePlane(part, topOf(part, 0))!;
    const pv = coplanarPreview(control, input.index, bottomOf(input.index, 1))!;
    assert.ok(Math.abs(pv.maxDeviationMm - 2) < 1e-3, String(pv.maxDeviationMm));
    assert.ok(pv.angleDeg < 1e-6);
    const side = input.index.model.faces.find((f) => f.cells[0] === 1 && f.normal && Math.abs(f.normal[0]) > 0.9)!.id;
    assert.ok(Math.abs(coplanarPreview(control, input.index, side)!.angleDeg - 90) < 1e-6);
  });

  it("make_coplanar names the control and targets by run, id and locator, input ids in input_refs", () => {
    const f = makeCoplanarFeature(
      "demo-0001",
      { ref: { owner: KEY, kind: "face", id: topOf(part, 0) }, index: part },
      [{ ref: { owner: input.owner, kind: "face", id: bottomOf(input.index, 1) }, index: input.index, input }],
    );
    const p = f.params as Record<string, any>;
    assert.equal(f.op, "make_coplanar");
    assert.equal(p.mode, "fill_and_cut");
    assert.equal(p.control.face, `F${topOf(part, 0)}`);
    assert.deepEqual(p.control.normal, [0, 0, 1]);
    assert.match(p.targets[0].face, /^stiffener:F\d+$/);
    assert.equal(p.targets[0].run, "demo-0001");
    assert.deepEqual(p.input_refs, [p.targets[0].face]);
    const journal: JournalFeature[] = [{ ...f, id: "f1", enabled: true }];
    assert.equal(replayJournal(part, journal).outcomes[0].status, "pending");
    assert.match(describeFeature(journal[0]), /^Make 1 face coplanar with F\d+/);
    // Sent as is, with the input ids in the reference text.
    const sel: TopoRef[] = [{ owner: input.owner, kind: "face", id: bottomOf(input.index, 1) }];
    const body = feedbackBody("demo", part, journal, [], sel, input);
    assert.deepEqual((body.journal[0] as JournalFeature).params, f.params);
    assert.match(body.reference, /^input face stiffener:F\d+ area /);
    assert.deepEqual(inputRefIds(input, sel), [p.targets[0].face]);
  });

  it("extend_face: the face into cells, fill gaps and mirror as asked, previewed in each cell's box", () => {
    const face = { ref: { owner: KEY, kind: "face" as const, id: topOf(part, 0) }, index: part };
    const f = extendFaceFeature("demo-0001", face, [1], part, { fillGaps: true, mirrorAuto: true });
    const p = f.params as Record<string, any>;
    assert.equal(p.mode, "fill_and_partition");
    assert.equal(p.mirror, "auto");
    assert.deepEqual(p.into.map((c: any) => c.cell), ["C1"]);
    assert.equal(extendFaceFeature("r", face, [1], part, { fillGaps: false, mirrorAuto: false }).params.mode as string, "partition");
    assert.equal(replayJournal(part, [{ ...f, id: "f2", enabled: true }]).outcomes[0].status, "pending");
    // The plane z = 0.02 misses the stiffener's box (z >= 0.022); z = 0.1 cuts it in a rectangle.
    assert.equal(extendPreview(facePlane(part, topOf(part, 0))!, part, [1]).length, 0);
    assert.equal(planeInBox({ n: [0, 0, 1], d: 0.1 }, BOXES[1]).length, 4);
  });

  it("the menu offers coplanar for 2+ faces and extend for a face with cells, the right-clicked face as control", () => {
    const a: TopoRef = { owner: KEY, kind: "face", id: 1 };
    const b: TopoRef = { owner: input.owner, kind: "face", id: 2 };
    const c: TopoRef = { owner: KEY, kind: "solid", id: 1 };
    const t = faceOpTargets([a, b, c], a, KEY, input.owner);
    assert.equal(t.coplanar!.control, a);
    assert.equal(t.extend!.face, a);
    assert.deepEqual(t.extend!.cells, [1]);
    assert.equal(faceOpTargets([a], null, KEY, input.owner).coplanar, null);
    assert.equal(faceOpTargets([a, b], null, KEY, input.owner).extend, null);
  });
});

describe("the pick rule", () => {
  it("every mode leaves drags to the camera; clicks go to the topology except plain cell clicks", () => {
    assert.equal(clickGoesToTopology("solid", false), false);
    for (const k of ["face", "edge", "vertex"] as const) assert.equal(clickGoesToTopology(k, false), true);
    assert.equal(clickGoesToTopology("solid", true), true);
  });
});
