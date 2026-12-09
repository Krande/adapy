// Changes grouped by algorithm (utils/partition/algorithmTrace.ts) and the trace modes' rows,
// colouring and drawing (utils/partition/traceView.ts). Synthetic data.
import assert from "node:assert/strict";
import { describe, it } from "node:test";

import { algorithmOfKind, changeCells, paramsText, traceChanges, traceGroups, USER_GROUP } from "@/utils/partition/algorithmTrace";
import type { JournalFeature } from "@/utils/partition/journal";
import { cellColour } from "@/utils/partition/cellColours";
import { reportJoints, traceHighlight, traceModeOf, traceOverlay, traceRows } from "@/utils/partition/traceView";

const report = {
  adjustments: [
    { kind: "virtual_vertex_merge", bodies: ["a", "b"], locator: [0, 0, 0], max_move: 0, status: "applied (mesh only)" },
    { kind: "short_edge_collapse", bodies: ["a"], cell: 7, locator: [1, 0, 0], max_move: 0.0016 },
    { kind: "gap_closure", bodies: ["a", "b"], locator: [2, 0, 0], max_move: 1e-5, source: "reconstruction", why: "gap 0.01 mm" },
    { kind: "make_coplanar", bodies: ["a", "c"], feature: "mc1", locator: [3, 0, 0], max_move: 0.002 },
    { kind: "edge_snap", bodies: ["c"], algorithm: "snapping", origin: "algorithm", change_id: "adjustments:4", locator: [4, 0, 0] },
    { kind: "fresh_kind", bodies: ["c"] },
  ],
  vcrevices: { records: [{ kind: "v_crevice", bodies: "a c", locator: "1 2 3", status: "filled", width: 0.005 }] },
  crevices: [{ bodies: ["a", "b"], locator: [5, 5, 5], status: "skipped" }],
  journal_applied: { entries: [{ feature: "mc1", op: "make_coplanar" }] },
};

const journal: JournalFeature[] = [
  { id: "f1", op: "set_technique" as JournalFeature["op"], enabled: true, targets: [], params: { technique: "sweep" } },
  { id: "f2", op: "set_technique" as JournalFeature["op"], enabled: false, targets: [], params: {} },
];

describe("algorithmTrace", () => {
  it("names each change's algorithm, origin and id", () => {
    const ch = traceChanges(report, journal);
    assert.deepEqual(
      ch.map((c) => [c.id, c.algorithm, c.origin]),
      [
        ["adjustments:0", "virtual_topology", "algorithm"],
        ["adjustments:1", "virtual_topology", "algorithm"],
        ["adjustments:2", "gap_overlap", "algorithm"],
        ["adjustments:3", "face_ops", "user"],
        ["adjustments:4", "snapping", "algorithm"],
        ["adjustments:5", "fresh_kind", "algorithm"],
        ["vcrevices:0", "vcrevice_fill", "algorithm"],
        ["crevices:0", "crevice_fill", "algorithm"],
        ["f1", "set_technique", "user"],
      ],
    );
    assert.deepEqual(ch[6].bodies, ["a", "c"]);
    assert.deepEqual(ch[6].locator, [1, 2, 3]);
    assert.deepEqual(ch[1].cells, [7]);
    assert.equal(algorithmOfKind("side_stack"), "virtual_topology");
  });

  it("groups the partition's own ids by rule family", () => {
    const ch = traceChanges({
      cuts: [
        { kind: "plane3", plate: "a", algorithm: "partition.refine.mesh_quality" },
        { kind: "plane3", plate: "a", algorithm: "partition.sweep_loop.cusp" },
      ],
      conform: [{ kind: "imprint", bodies: ["a", "b"], algorithm: "conform_imprint" }],
    });
    assert.deepEqual(
      ch.map((c) => [c.id, c.algorithm]),
      [
        ["cuts:0", "partition_refine"],
        ["cuts:1", "partition_sweep_loop"],
        ["conform:0", "conform_imprint"],
      ],
    );
    assert.equal(ch[0].params.algorithm_id, "partition.refine.mesh_quality");
    assert.deepEqual(
      traceGroups(ch).map((x) => x.id),
      ["conform_imprint", "partition_sweep_loop", "partition_refine"],
    );
  });

  it("groups them: one entry per algorithm in table order, unknown ones, then the user's", () => {
    const g = traceGroups(traceChanges(report, journal));
    assert.deepEqual(
      g.map((x) => [x.id, x.count]),
      [
        ["virtual_topology", 2],
        ["snapping", 1],
        ["gap_overlap", 1],
        ["vcrevice_fill", 1],
        ["crevice_fill", 1],
        ["fresh_kind", 1],
        [USER_GROUP, 2],
      ],
    );
    assert.equal(g[g.length - 1].label, "User edits");
  });

  it("finds the cells a change touched: named ones, else its bodies' cells round the locator", () => {
    const [, named, located] = traceChanges(report);
    const boxes: Record<number, [number, number, number, number, number, number]> = { 1: [-1, -1, -1, 0.5, 1, 1], 2: [1.5, -1, -1, 3, 1, 1], 7: [0.5, -1, -1, 1.5, 1, 1] };
    const cellsOfBody = (b: string) => (b === "a" ? [1, 2, 7] : b === "b" ? [2] : []);
    const boxOf = (id: number) => boxes[id] ?? null;
    assert.deepEqual(changeCells(named, (id) => id, cellsOfBody, boxOf, 1e-3), [7]);
    // A named cell the topology does not have: found round the locator instead.
    assert.deepEqual(changeCells(named, () => null, cellsOfBody, boxOf, 1e-3), [7]);
    assert.deepEqual(changeCells(located, (id) => id, cellsOfBody, boxOf, 1e-3), [2]);
    assert.match(paramsText(located), /max_move 0\.01 mm; source reconstruction; why gap 0\.01 mm/);
  });
});

describe("traceView", () => {
  it("reads the display mode", () => {
    assert.deepEqual(traceModeOf("contacts"), { kind: "contacts" });
    assert.deepEqual(traceModeOf("algo:snapping"), { kind: "algo", group: "snapping" });
    assert.equal(traceModeOf("algo:"), null);
    assert.equal(traceModeOf("technique"), null);
  });

  it("lists an algorithm's changes with their cells, and colours them", () => {
    const changes = traceChanges(report, journal);
    const rows = traceRows({ kind: "algo", group: "virtual_topology" }, { contacts: [], crevices: [], changes }, (x) => (x.cells.length ? [...x.cells] : [1]), 1000);
    assert.deepEqual(rows.map((r) => r.id), ["adjustments:0", "adjustments:1"]);
    assert.match(rows[1].detail, /cells 7/);
    assert.match(rows[1].params, /algorithm virtual_topology; origin algorithm; max_move 1\.6 mm/);
    const hl = traceHighlight(rows, "adjustments:1");
    assert.deepEqual([...hl.cells], [1]);
    assert.deepEqual([...hl.picked], [7]);
    const index = { cell: (id: number) => (id < 10 ? { id, attrs: {} } : undefined) } as never;
    const input = { index, choice: "algo:virtual_topology" as const, overrides: new Map(), fallback: undefined, highlight: hl };
    assert.notEqual(cellColour(input, 7), cellColour(input, 1));
    assert.notEqual(cellColour(input, 1), cellColour(input, 3));
  });

  it("lists crevices and contacts and draws them", () => {
    const crevices = [
      { id: "crevice-1", kind: "gap" as const, bodies: ["a", "b"] as const, gap: 0.002, angleDeg: 0, area: 0.5, length: null, location: [0, 0, 0] as [number, number, number], triangles: [0, 0, 0, 1, 0, 0, 0, 1, 0], segment: [] },
      { id: "crevice-2", kind: "acute" as const, bodies: ["a", "c"] as const, gap: 0, angleDeg: 20, area: null, length: 1, location: [1, 0, 0] as [number, number, number], triangles: [], segment: [1, 0, 0, 1, 1, 0] },
    ];
    const data = { contacts: [], crevices, changes: [] };
    const rows = traceRows({ kind: "crevices" }, data, () => [3], 1000);
    assert.equal(rows[0].detail, "gap 2 mm, area 0.5 m²");
    assert.equal(rows[1].detail, "opening 20°, length 1000 mm");
    const o = traceOverlay({ kind: "crevices" }, data, rows, "crevice-2");
    assert.equal(o.triangles.length, 9);
    assert.deepEqual(o.pickedSegments, [1, 0, 0, 1, 1, 0]);
    assert.deepEqual(o.pickedPoints, [1, 0, 0]);
    const contacts = [{ id: "contact-1", kind: "overlap" as const, bodies: ["a", "b"] as const, distance: -0.001, area: 0.25, location: [0, 0, 0] as [number, number, number], segment: [] }];
    assert.equal(traceRows({ kind: "contacts" }, { contacts, crevices: [], changes: [] }, () => [], 1000)[0].detail, "depth 1 mm, area 0.25 m²");
  });

  it("takes the run's filled crevices as joints", () => {
    assert.deepEqual(reportJoints(report), [{ bodies: ["a", "c"], locator: [1, 2, 3] }]);
  });
});
