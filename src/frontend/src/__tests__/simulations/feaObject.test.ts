import assert from "node:assert/strict";
import test from "node:test";

import {
  feaObjectBatch,
  feaObjectKeyFor,
  feaObjectManagedAssetKeys,
  feaObjectMeshBoundConditions,
  isFeaObjectKey,
  resultArtefacts,
  runRevision,
  runsBySolver,
} from "@/services/simulations/feaObject";
import { isFemModelKey, setupProblems, defaultSetup } from "@/services/simulations/feaRunSetup";

type Run = Parameters<typeof runsBySolver>[0][number];

function run(id: string, provider: string, revision: number | null, created: string, artefacts: { role: string; key: string; name: string }[] = []): Run {
  return {
    run_id: id,
    provider: { id: provider, domain: "fea", engine: provider, version: "" },
    kind: null,
    status: "done",
    created_at: created,
    summary: revision === null ? {} : { fea_object: { id: "o1", revision } },
    artefacts: artefacts.map((a) => ({ ...a, media_type: "application/octet-stream", partial: false, revision: 1, size: 1 })),
  } as unknown as Run;
}

test("an FEA object is a fem-model and a model the form takes", () => {
  assert.ok(isFeaObjectKey("fea-dev/cantilever.adafea"));
  assert.ok(!isFeaObjectKey("_simulations/r/artefacts/x.adafea"));
  assert.ok(isFemModelKey("a/b.adafea") && isFemModelKey("a/bT1.FEM"));
  assert.deepEqual(setupProblems(defaultSetup(), ["a/b.adafea"]), []);
});

test("the object's key sits beside its mesh; its runs are filed in its batch", () => {
  assert.equal(feaObjectKeyFor("fea-dev/cantileverT1.FEM", "cantilever static+modes"), "fea-dev/cantilever_static_modes.adafea");
  assert.equal(feaObjectKeyFor("m.inp", ""), "analysis.adafea");
  assert.deepEqual(feaObjectBatch({ id: "abc", name: "Cantilever" }, "k.adafea"), {
    id: "fea-abc",
    label: "Cantilever",
    source: { kind: "fea-object", key: "k.adafea" },
  });
});

test("runs are grouped by solver, newest first, a run of an older revision marked stale", () => {
  const runs = [
    run("a1", "fea-abaqus", 1, "2026-12-04T09:00:00Z"),
    run("s2", "fea-sestra", 2, "2026-12-04T10:00:00Z", [
      { role: "result", key: "k/grav/feaR1.SIN", name: "grav/feaR1.SIN" },
      { role: "result", key: "k/modes/feaR1.SIN", name: "modes/feaR1.SIN" },
      { role: "log", key: "k/log.txt", name: "log.txt" },
    ]),
    run("a2", "fea-abaqus", 2, "2026-12-04T11:00:00Z"),
    run("c0", "fea-code-aster", null, "2026-12-04T08:00:00Z"),
  ];
  const groups = runsBySolver(runs, 2);
  assert.deepEqual(groups.map((g) => g.provider), ["fea-abaqus", "fea-code-aster", "fea-sestra"]);
  const abaqus = groups[0].runs;
  assert.deepEqual(abaqus.map((r) => [r.run.run_id, r.stale]), [["a2", false], ["a1", true]]);
  assert.equal(groups[1].runs[0].stale, false); // a run that does not say its revision is not called stale
  assert.equal(runRevision(runs[3]), null);
  // a run split by analysis has a result per analysis, each opened on its own
  assert.deepEqual(resultArtefacts(runs[1]).map((a) => a.name), ["grav/feaR1.SIN", "modes/feaR1.SIN"]);
});

test("detects enabled FEA conditions applied directly to mesh nodes, elements, faces, or sets", () => {
  const bound = feaObjectMeshBoundConditions({
    setup: {
      boundary_conditions: [{ name: "Set Support", target: { set: "N_BASE" } }],
      loads: [{ name: "Plane Force", target: { axis: "z", at: "max" } }],
    },
    fea_setup: {
      bcs: [
        { id: "b1", name: "Fixed Nodes", enabled: true, target: { kind: "mesh-node", nodeIds: [1, 2] } },
        { id: "b2", name: "Geo Pin", enabled: true, target: { kind: "geo-face", source: "partition", ids: [1], locators: [] } },
        { id: "b3", name: "Off BC", enabled: false, target: { kind: "mesh-node", nodeIds: [3] } },
      ],
      loads: [
        { id: "l1", name: "Elem Load", enabled: true, target: { kind: "mesh-element", elementIds: [10, 11, 12] } },
      ],
      couplings: [
        {
          id: "c1",
          name: "Master Node Link",
          enabled: true,
          master: { kind: "mesh-node", nodeId: 99 },
          slave: { kind: "geo-face", source: "adjusted", ids: [4], locators: [] },
        },
      ],
    },
  });
  assert.deepEqual(
    bound.map((b) => [b.category, b.name, b.target_kind]),
    [
      ["BC", "Fixed Nodes", "mesh-node"],
      ["Load", "Elem Load", "mesh-element"],
      ["Coupling", "Master Node Link", "mesh-node"],
      ["BC", "Set Support", "mesh-set"],
    ],
  );
  const assets = feaObjectManagedAssetKeys({
    schema: "ada.fea/analysis@1",
    id: "id123456",
    name: "n",
    revision: 1,
    created_at: "",
    updated_at: "",
    mesh: { key: "_fea_objects/n/mesh.vol.bin", npz_key: "_fea_objects/n/mesh.npz" },
    setup: {},
    partition: {
      partition_doc_key: "_fea_objects/n/partition.json",
      partition_step_key: "_fea_objects/n/partition.step",
      excludes_key: "_fea_objects/n/excludes.json",
    },
  });
  assert.ok(assets.includes("_fea_objects/n/partition.step"));
  assert.ok(assets.includes("_fea_objects/n/excludes.json"));
  assert.ok(assets.includes("_fea_objects/n/mesh.npz"));
});
