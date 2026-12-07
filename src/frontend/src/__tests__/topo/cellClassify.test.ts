// The port of the partition engine's `classify_cell` against its golden cases
// (`ada.hexpipe/cell-classify-cases@2`, spec v2): the same technique, permitted list and reasons. The
// synthetic cases are checked in; ADA_CELL_CLASSIFY_CASES points at a fuller cases file.

import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { describe, it } from "node:test";

import { checkColour, classifyCell, classifyCells, type CellTopology } from "@/utils/partition/cellClassify";
import { deriveTopology } from "@/topo/derive";

import { boxSoup } from "./synthetic";

interface Case {
  readonly name: string;
  readonly cell: CellTopology;
  readonly expected: { technique: string; permitted: string[]; reasons: string[] };
}

function load(path: string | URL): Case[] {
  const doc = JSON.parse(readFileSync(path, "utf8"));
  assert.equal(doc.schema, "ada.hexpipe/cell-classify-cases@2");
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
