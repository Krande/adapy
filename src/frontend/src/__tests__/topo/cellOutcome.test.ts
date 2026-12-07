// One technique per cell for every pane: the mesh's outcome when the run has a mesh, the partition's
// verdict otherwise, the browser's check for cells the draft edits changed; the partition pane and
// the mesh pane paint a cell the same colour.
import assert from "node:assert/strict";
import { describe, it } from "node:test";

import { deriveTopology } from "@/topo/derive";
import { indexTopo } from "@/topo/model";
import type { CellClass } from "@/utils/partition/cellClassify";
import { cellsByColour, type CellColourInput } from "@/utils/partition/cellColours";
import { cellOutcome, draftChangedCells, legendSource, type OutcomeContext } from "@/utils/partition/cellOutcome";
import { TECHNIQUE_COLORS } from "@/utils/partition/technique";
import { boxSoup, THREE_CELLS } from "./synthetic";

const index = (attrs: Record<string, unknown>[]) =>
  indexTopo(deriveTopology(THREE_CELLS.map((b, i) => ({ id: i, name: `cell:${i}`, positions: boxSoup(b), attrs: attrs[i] ?? {} })), { owner: "o" }));

const ctx = (over: Partial<OutcomeContext>): OutcomeContext => ({ meshed: null, techniqueSource: null, draftCells: null, classes: null, ...over });
const none = new Map();

describe("cell outcome", () => {
  it("without a mesh: the partition's verdict", () => {
    const ix = index([{ technique: "sweep" }, { technique: "free" }, {}]);
    const o = [0, 1, 2].map((id) => cellOutcome(ix, none, "none", ctx({}), id));
    assert.deepEqual(o.map((x) => x.display), ["sweep", "unmeshable", "none"]);
    assert.equal(legendSource(o), "partition");
  });

  it("an older run with a mesh: a sweepable cell without elements was rejected", () => {
    const ix = index([{ technique: "sweep" }, { technique: "sweep" }, { technique: "free" }]);
    const c = ctx({ meshed: new Set([0]) });
    const o = [0, 1, 2].map((id) => cellOutcome(ix, none, "none", c, id));
    assert.deepEqual(o.map((x) => x.display), ["sweep", "rejected", "unmeshable"]);
    assert.match(o[1].reason, /rejected/);
    assert.equal(legendSource(o), "mesh");
  });

  it("the publisher's final outcome (technique_source mesh)", () => {
    const ix = index([
      { technique: "sweep", meshed: true },
      { technique: "not_meshed", meshed: false, reason: "sweepable but rejected: min scaled Jacobian 0.02" },
      { technique: "not_meshed", meshed: false, reason: "not sweepable: caps differ" },
    ]);
    const c = ctx({ techniqueSource: "mesh", meshed: new Set([0, 1]) });
    const o = [0, 1, 2].map((id) => cellOutcome(ix, none, "none", c, id));
    assert.deepEqual(o.map((x) => x.display), ["sweep", "rejected", "unmeshable"]);
    assert.equal(o[1].reason, "sweepable but rejected: min scaled Jacobian 0.02");
  });

  it("a cell the draft changed: the browser's check", () => {
    const base = index([{ technique: "sweep" }, { technique: "sweep" }, { technique: "sweep" }]);
    const classes = new Map<number, CellClass>([[1, { technique: "free_hex", permitted: ["free_hex"], reasons: ["caps differ"], sweep_dir: null } as unknown as CellClass]]);
    const c = ctx({ meshed: new Set([0, 1, 2]), draftCells: new Set([1]), classes });
    assert.equal(cellOutcome(base, none, "none", c, 1).source, "draft");
    assert.equal(cellOutcome(base, none, "none", c, 1).display, "unmeshable");
    assert.equal(cellOutcome(base, none, "none", c, 0).source, "mesh");
    assert.equal(draftChangedCells(base, base).size, 0);
  });

  it("the partition pane and the mesh pane paint a cell the same colour", () => {
    const ix = index([{ technique: "sweep" }, { technique: "sweep" }, { technique: "free" }]);
    // applyStyle's one input, for both panes; the mesh pane draws only the meshed cells.
    const input: CellColourInput = { index: ix, choice: "technique", overrides: none, fallback: "none", outcome: ctx({ meshed: new Set([0, 1]) }) };
    const colourOf = (cells: number[]) => {
      const out = new Map<number, string>();
      for (const [colour, ids] of cellsByColour(input, cells)) for (const id of ids) out.set(id, colour);
      return out;
    };
    const partition = colourOf([0, 1, 2]);
    const mesh = colourOf([0, 1]);
    for (const id of [0, 1]) assert.equal(partition.get(id), mesh.get(id));
    assert.equal(partition.get(0), TECHNIQUE_COLORS.sweep);
    // Not meshed although sweepable: rejected, in both.
    const rejected = { ...input, outcome: ctx({ meshed: new Set([0]) }) };
    assert.equal([...cellsByColour(rejected, [1]).keys()][0], TECHNIQUE_COLORS.rejected);
  });
});
