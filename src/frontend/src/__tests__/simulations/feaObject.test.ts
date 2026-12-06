import assert from "node:assert/strict";
import test from "node:test";

import {
  feaObjectBatch,
  feaObjectKeyFor,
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
