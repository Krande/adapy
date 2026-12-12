// The port of the partition engine's `classify_cell` against its golden cases
// (`ada.hexpipe/cell-classify-cases@3`, spec v3: the mesher's repair rounds when the cell carries
// its sizes): the same technique, permitted list and reasons. The synthetic cases are checked in;
// ADA_CELL_CLASSIFY_CASES points at a fuller cases file (@2 or @3).

import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { describe, it } from "node:test";

import { cellTopology, checkColour, classifyCell, classifyCells, withClassifyHints, type CellTopology } from "@/utils/partition/cellClassify";
import { deriveTopology } from "@/topo/derive";
import type { TopoModel } from "@/topo/model";
import { mergeCells } from "@/utils/partition/partitionEdits";
import { planeFromPointNormal, splitCellsByPlane, type CutPlane } from "@/utils/partition/planeSplit";

import { boxSoup } from "./synthetic";

interface Case {
  readonly name: string;
  readonly cell: CellTopology;
  readonly expected: { technique: string; permitted: string[]; reasons: string[] };
}

function load(path: string | URL): Case[] {
  const doc = JSON.parse(readFileSync(path, "utf8"));
  assert.match(doc.schema, /^ada\.hexpipe\/cell-classify-cases@[23]$/);
  return doc.cases;
}

const files: (string | URL)[] = [new URL("./fixtures/cell_classify_cases.json", import.meta.url)];
if (process.env.ADA_CELL_CLASSIFY_CASES) files.push(process.env.ADA_CELL_CLASSIFY_CASES);

describe("classifyCell: golden cases", () => {
  for (const file of files) {
    for (const c of load(file)) {
      it(c.name, () => {
        const got = classifyCell(c.cell);
        assert.equal(got.technique, c.expected.technique);
        assert.deepEqual([...got.permitted], c.expected.permitted);
        assert.deepEqual([...got.reasons].sort(), [...c.expected.reasons].sort());
      });
    }
  }
});

describe("classifyCells on a topology model", () => {
  it("a derived box is structured", () => {
    const model = deriveTopology([{ id: 0, name: "cell:0", positions: boxSoup([0, 0, 0, 2, 1, 0.5]) }], { owner: "o" });
    const cls = classifyCells(model).get(0)!;
    assert.equal(cls.technique, "structured");
    assert.equal(checkColour(cls), "structured");
  });
});

describe("classifyCell: the repair rounds", () => {
  const cases = load(new URL("./fixtures/cell_classify_cases.json", import.meta.url));
  it("run only with the mesher's sizes (without them: the v2 rule)", () => {
    const c = cases.find((x) => x.name === "two short chains within the move limit")!;
    assert.equal(classifyCell(c.cell).technique, "sweep");
    const { element_size: _h, layer_size: _l, min_layers: _m, ...bare } = c.cell;
    assert.notEqual(classifyCell(bare).technique, "sweep");
  });
});

describe("classifier hints from a published run", () => {
  const base = (): TopoModel => ({ ...deriveTopology([{ id: 0, name: "cell:0", positions: boxSoup([0, 0, 0, 2, 1, 0.5]) }], { owner: "o" }), origin: "topo-glb" });
  const partition = (m: TopoModel) => ({
    options: { mesh: { element_size: 0.05, min_layers: 2, layer_size: null } },
    topology: { faces: [{ id: m.faces[0].id, normal_at_point: [0, 0, 1] }] },
  });
  const report = { mesh_virtual_topology: { tol: 0.001 } };

  it("reads the mesh sizes, the merge distance and the normals at the faces' points", () => {
    const m = base();
    const h = withClassifyHints(m, partition(m), report);
    assert.deepEqual(h.classifyHints, { element_size: 0.05, min_layers: 2, merge_tol: 0.001 });
    assert.deepEqual(h.faces[0].normalAtPoint, [0, 0, 1]);
    const t = cellTopology(h, 0)!;
    assert.equal(t.element_size, 0.05);
    assert.equal(t.min_layers, 2);
    assert.equal(t.merge_tol, 0.001);
    assert.deepEqual(t.faces.find((f) => f.id === m.faces[0].id)!.normal_at_point, [0, 0, 1]);
  });

  it("a run without them keeps the model (the v2 rule)", () => {
    const m = base();
    assert.equal(withClassifyHints(m, { options: {} }, null), m);
    assert.equal(cellTopology(m, 0)!.element_size, undefined);
  });

  it("draft edits (cut by plane, merge cells) are checked with the run's sizes", () => {
    const boxes = [
      [0, 0, 0, 1, 1, 0.5],
      [1, 0, 0, 2, 1, 0.5],
    ] as const;
    const m0: TopoModel = {
      ...deriveTopology(boxes.map((b, i) => ({ id: i, name: `cell:${i}`, positions: boxSoup([...b]) })), { owner: "o" }),
      origin: "topo-glb",
    };
    const m = withClassifyHints(m0, { options: { mesh: { element_size: 0.05 } } }, null);
    const cut = splitCellsByPlane(m, [0], planeFromPointNormal([0.5, 0, 0], [1, 0, 0]) as CutPlane);
    assert.ok(!("error" in cut));
    assert.deepEqual(cut.model.classifyHints, { element_size: 0.05 });
    for (const c of cut.model.cells) assert.equal(cellTopology(cut.model, c.id)!.element_size, 0.05);
    const merged = mergeCells(m, [0, 1]);
    assert.ok(!("error" in merged));
    assert.equal(cellTopology(merged.model, merged.keep)!.element_size, 0.05);
    assert.ok(["structured", "sweep"].includes(classifyCells(merged.model).get(merged.keep)!.technique));
  });
});