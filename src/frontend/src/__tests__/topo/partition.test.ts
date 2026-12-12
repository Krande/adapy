// FEM > Partition: the partition document asset, Abaqus technique colours, the journal (locators
// that fail loudly), seeding rules, the copy reference, loading a cells GLB with its partition@1
// result, and the mode's store -- on synthetic boxes only.
import assert from "node:assert/strict";
import { describe, it } from "node:test";

import {
  canEditPartition,
  parsePartitionFile,
  partitionKeyFor,
  PARTITION_DOC_SCHEMA,
  serialisePartitionDoc,
  stampForSave,
} from "@/assets/partitions";
import { CORE_JOB_FAMILIES, normaliseQualifier } from "@/services/compute/executionPolicyModel";
import { coreModeDef, Mode } from "@/layout/modes";
import { usePartitionStore } from "@/state/partition/partitionStore";
import { useViewerHistoryStore } from "@/state/viewerHistoryStore";
import { indexTopo, locatorOf } from "@/topo/model";
import { describeFeature, replayJournal, type JournalFeature } from "@/utils/partition/journal";
import { loadPartitionTopology } from "@/utils/partition/load";
import { adjacency, assetName, copyReference } from "@/utils/partition/reference";
import { admissibleCount, constrainedCount, makeEven, seedCountFromSize, seedFor } from "@/utils/partition/seeding";
import { displayTechnique, TECHNIQUE_COLORS } from "@/utils/partition/technique";

import { boxSoup, cellsGlb, THREE_CELLS, TWO_CELLS } from "./synthetic";

const result = {
  schema: "ada.hexpipe/partition@1",
  units: "m",
  brep: "(left out by the viewer)",
  sources: { plate_a: { kind: "plate", thickness: 1, brep: "..." }, plate_b: { kind: "plate", thickness: 1 } },
  options: { mesh: { element_size: 0.25, order: 2, fallback: "none" } },
  reports: [{ stage: "build", items: [], stats: { bodies: 2 } }],
  cells: [
    { id: 0, sources: ["plate_a"], technique: "sweep", point: [0.5, 0.5, 0.5], volume: 1, sweep_dir: [0, 0, 1], thickness: 1, n_layers: 2, reason: "", sliver: false, sweep_edge: [0, 0, 0.5] },
    { id: 1, sources: ["plate_b"], technique: "free", point: [1.5, 0.5, 0.5], volume: 1, sweep_dir: null, reason: "no through direction", sliver: false },
  ],
  seeds: [
    { point: [0, 0, 0.5], length: 1, n: 2, role: "sweep" },
    { point: [0.5, 0, 0], length: 1, n: 4, role: "side" },
  ],
};

function open(boxes = TWO_CELLS, json: unknown = result) {
  const glb = cellsGlb(boxes.map((b, i) => ({ name: `joint/${i}/${i === 0 ? "sweep" : "free"}`, positions: boxSoup(b) })));
  usePartitionStore.getState().open({ key: "jobs/demo.partition.json", partitionJson: JSON.stringify(json), glb });
  const s = usePartitionStore.getState();
  assert.equal(s.error, null);
  return s;
}

describe("the partition document", () => {
  it("wraps a bare partition@1 result with its auto partition, B-rep left out", () => {
    const doc = parsePartitionFile(result, "demo");
    assert.equal(doc.schema, PARTITION_DOC_SCHEMA);
    assert.deepEqual(doc.journal.map((f) => f.op), ["auto_partition"]);
    assert.equal(doc.result.partition?.cells.length, 2);
    assert.ok(!JSON.stringify(doc).includes("brep"));
    const again = parsePartitionFile(serialisePartitionDoc(doc));
    assert.deepEqual(again, doc);
    assert.throws(() => parsePartitionFile({ schema: "other@1" }), /unknown partition schema/);
  });

  it("lives beside its source model; users edit their own, admins any", () => {
    assert.equal(partitionKeyFor("models/joint-a.step"), "models/joint-a.partition.json");
    const me = { sub: "u1", email: "u1@example.org" };
    assert.ok(canEditPartition(null, me, false));
    assert.ok(canEditPartition({ created_by: "u1" }, me, false));
    assert.ok(!canEditPartition({ created_by: "u2" }, me, false));
    assert.ok(canEditPartition({ created_by: "u2" }, me, true));
    assert.ok(!canEditPartition(null, { sub: null, email: null }, false));
    const stamped = stampForSave(parsePartitionFile(result), me, new Date("2026-01-01T00:00:00Z"));
    assert.equal(stamped.created_by, "u1");
    assert.equal(stamped.updated_at, "2026-01-01T00:00:00.000Z");
  });

  it("is offered as FEM > Partition, run under its own engine families", () => {
    assert.equal(coreModeDef(Mode.FemPartition)?.group, "fem");
    assert.ok(coreModeDef(Mode.FemPartition)!.order < coreModeDef(Mode.FemModel)!.order);
    for (const f of ["fem_partition", "fem_mesh", "fem_quality"]) {
      assert.ok((CORE_JOB_FAMILIES as readonly string[]).includes(f));
      assert.deepEqual(normaliseQualifier("core_job", f), { value: f });
    }
  });
});

describe("technique colours (Abaqus)", () => {
  it("free is orange without a tet fallback and pink with one", () => {
    assert.equal(displayTechnique("sweep", "none"), "sweep");
    assert.equal(displayTechnique("free", "none"), "unmeshable");
    assert.equal(displayTechnique("free", "tet10"), "free");
    assert.equal(displayTechnique("structured", "none"), "structured");
    assert.equal(displayTechnique(undefined, "none"), "none");
    assert.equal(TECHNIQUE_COLORS.unmeshable, "#f28c28");
  });
});

describe("seeding", () => {
  it("by size, even through the thickness, constraints", () => {
    assert.equal(seedCountFromSize(1, 0.3), 4);
    assert.equal(seedCountFromSize(1, 0.25), 4);
    assert.equal(makeEven(3), 4);
    assert.deepEqual(seedFor(1, { n: 2, role: "sweep", source: "auto", constraint: "free" }, { n: 3, even: true }), { n: 4, role: "sweep", source: "user", constraint: "free" });
    assert.equal(seedFor(1, { n: 2, role: "side", source: "auto", constraint: "free" }, { n: 3, even: true }).n, 3);
    assert.ok(admissibleCount(5, { n: 4, constraint: "min" }) && !admissibleCount(3, { n: 4, constraint: "min" }));
    assert.ok(!admissibleCount(5, { n: 4, constraint: "fixed" }));
    assert.equal(constrainedCount(2, { n: 4, constraint: "min" }), 4);
    assert.equal(constrainedCount(6, { n: 4, constraint: "fixed" }), 4);
  });
});

describe("loading and the journal", () => {
  it("joins the partition's cell attributes and seeds to the derived topology", () => {
    const glb = cellsGlb(TWO_CELLS.map((b, i) => ({ name: `joint/${i}/sweep`, positions: boxSoup(b) })));
    const { model, unresolved } = loadPartitionTopology({ owner: "o", result: parsePartitionFile(result).result.partition!, glb });
    assert.deepEqual(unresolved, []);
    assert.equal(model.cells[1].attrs.reason, "no through direction");
    assert.equal(model.edges.filter((e) => e.seed).length, 2);
    const internal = model.faces.find((f) => f.kind === "internal")!;
    assert.deepEqual([...internal.plates].sort(), ["plate_a", "plate_b"]);
    // Cell 0 sweeps along z: its top face is an end.
    const top0 = model.faces.find((f) => f.cells[0] === 0 && f.normal && f.normal[2] > 0.99)!;
    assert.equal(top0.sweepRole, "end");
  });

  it("replays features by locator; an ambiguous locator fails loudly with its candidates", () => {
    const s = open();
    const idx = s.index!;
    const journal: JournalFeature[] = [
      ...s.doc!.journal,
      { id: "f1", op: "set_technique", enabled: true, targets: [locatorOf(idx, { kind: "solid", id: 1 })!], params: { technique: "sweep" } },
      { id: "f2", op: "seed_edges", enabled: true, targets: [{ kind: "edge", point: [1, 0, 0.5] }], params: { n: 3, constraint: "fixed", even: true } },
      // On the corner line of three faces: ambiguous.
      { id: "f3", op: "set_technique", enabled: true, targets: [{ kind: "solid", point: [9, 9, 9] }], params: { technique: "free" } },
      { id: "f4", op: "seed_edges", enabled: true, targets: [{ kind: "face", point: [1, 0.5, 0.5] }], params: { n: 2 } },
      { id: "f5", op: "cut_cell_by_edge_extrusion", enabled: true, targets: [locatorOf(idx, { kind: "solid", id: 0 })!, { kind: "edge", point: [0.5, 0, 1] }], params: {} },
    ];
    const r = replayJournal(idx, journal);
    const status = Object.fromEntries(r.outcomes.map((o) => [o.id, o.status]));
    assert.deepEqual(status, { f0: "ok", f1: "ok", f2: "ok", f3: "failed", f4: "failed", f5: "pending" });
    assert.equal(r.cells.get(1)?.technique, "sweep");
    const seeded = [...r.seeds.values()].find((x) => x.source === "user")!;
    assert.equal(seeded.constraint, "fixed");
    assert.match(r.outcomes.find((o) => o.id === "f3")!.message!, /matches nothing/);
    assert.equal(r.outcomes.find((o) => o.id === "f4")!.problems![0].status, "wrong-kind");
    const amb = replayJournal(idx, [{ id: "a", op: "seed_edges", enabled: true, targets: [{ kind: "edge", point: [1, 0, 0] }], params: { n: 2 } }]);
    assert.equal(amb.outcomes[0].status, "failed");
    assert.match(amb.outcomes[0].message!, /ambiguous: \d+ candidates/);
    assert.ok(amb.outcomes[0].problems![0].candidates.length > 1);
    assert.match(describeFeature(journal[2]), /^Seed 1 edge: n=3 \(fixed\), even$/);
  });

  it("journal edits undo on their own stack; view changes on the viewer's", () => {
    useViewerHistoryStore.getState().reset();
    const s = open(THREE_CELLS, { ...result, cells: [] });
    const idx = s.index!;
    s.addFeature({ op: "set_technique", targets: [locatorOf(idx, { kind: "solid", id: 2 })!], params: { technique: "structured" } });
    assert.equal(usePartitionStore.getState().replay!.cells.get(2)?.technique, "structured");
    assert.equal(usePartitionStore.getState().lastDomain, "journal");
    assert.ok(usePartitionStore.getState().undoJournal());
    assert.equal(usePartitionStore.getState().replay!.cells.get(2), undefined);
    assert.ok(usePartitionStore.getState().redoJournal());
    assert.equal(usePartitionStore.getState().doc!.journal.length, 2);
    usePartitionStore.getState().setView({ hidden: new Set([0]), ghost: new Set() });
    assert.equal(useViewerHistoryStore.getState().past.length, 1);
    useViewerHistoryStore.getState().undo();
    assert.equal(usePartitionStore.getState().view.hidden.size, 0);
    // Pick a candidate for a failed feature.
    s.addFeature({ op: "set_technique", targets: [{ kind: "solid", point: [9, 9, 9] }], params: { technique: "free" } });
    const failed = usePartitionStore.getState().doc!.journal.at(-1)!;
    assert.equal(usePartitionStore.getState().replay!.outcomes.at(-1)!.status, "failed");
    usePartitionStore.getState().pickCandidate(failed.id, 0, locatorOf(idx, { kind: "solid", id: 1 })!);
    assert.equal(usePartitionStore.getState().replay!.outcomes.at(-1)!.status, "ok");
    assert.ok(usePartitionStore.getState().dirty);
  });
});

describe("copy reference", () => {
  it("names the asset, build, ids, plates and locators -- one line per entity", () => {
    const s = open();
    const idx = indexTopo(s.index!.model);
    const internal = idx.model.faces.find((f) => f.kind === "internal")!;
    const edge = idx.model.edges.find((e) => e.mid && Math.abs(e.mid[0] - 1) < 1e-6 && Math.abs(e.mid[2] - 1) < 1e-6)!;
    const one = copyReference("demo", idx, [{ kind: "solid", id: 1 }]);
    assert.match(one, /^partition demo build \S+: cell C1 \(plate plate_b\) at \(1\.5, 0\.5, 0\.5\) free$/);
    const many = copyReference("demo", idx, [{ kind: "face", id: internal.id }, { kind: "edge", id: edge.id }]).split("\n");
    assert.equal(many.length, 3);
    assert.match(many[1], new RegExp(`^face F${internal.id} \\(cells C0\\|C1, internal, plates plate_a, plate_b\\) at \\(1, [\\d.]+, [\\d.]+\\) n \\(-?1, -?0, -?0\\)$`));
    assert.match(many[2], new RegExp(`^edge E${edge.id} mid \\(1, 0\\.5, 1\\) on faces `));
    assert.equal(assetName("jobs/joint-a.partition.json"), "joint-a");
    const adj = adjacency(idx, { kind: "face", id: internal.id });
    assert.deepEqual(adj.cells, [0, 1]);
    assert.equal(adj.edges.length, 4);
    assert.equal(adj.vertices.length, 4);
    assert.equal(adjacency(idx, { kind: "solid", id: 0 }).cells.join(), "1");

    // Compact mode strips timestamp prefix, build hash, and verbose words
    const compact = copyReference("20261211-120628_demo-run", idx, [{ kind: "solid", id: 1 }, { kind: "face", id: internal.id }], undefined, true).split("\n");
    assert.equal(compact[0], "[demo-run]");
    assert.equal(compact[1], "C1 (plate_b) @(1.5, 0.5, 0.5)");
    assert.match(compact[2], new RegExp(`^F${internal.id} \\(plate_a,plate_b\\) @\\(1, [\\d.]+, [\\d.]+\\) n\\(-?1, -?0, -?0\\)$`));
  });
});
