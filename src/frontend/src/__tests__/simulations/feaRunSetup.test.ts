// The FEA run setup (core's `fea` domain form), as data: what it sends, and what it refuses before
// the worker would.

import assert from "node:assert/strict";
import { test } from "node:test";

import { buildFileMenuItems } from "@/components/storage/storageMenuItems";
import {
  defaultSetup,
  isFemModelKey,
  isFeaSetupSchema,
  modelCandidates,
  nextName,
  parametersFromSetup,
  resultArtefactKey,
  runModelKey,
  setupFromParameters,
  setupProblems,
  splitObjectProperties,
} from "@/services/simulations/feaRunSetup";
import { domainsInView } from "@/state/simulationStore";

test("a mesh offered as a fem-model subject is the run's model", () => {
  assert.equal(isFemModelKey("m/a_T1.FEM"), true);
  assert.equal(isFemModelKey("a.glb"), false);
  assert.equal(isFemModelKey("_simulations/01a/artefacts/model/fea.med"), false);
  assert.equal(runModelKey(["picked.inp"], { kind: "fem-model", key: "offered.FEM" }), "offered.FEM");
  assert.equal(runModelKey(["picked.inp"], { kind: "weld-assembly", key: "w.json" }), "picked.inp");
  assert.equal(runModelKey([], null), undefined);
});

test("a nested object of the solver schema gets a form of its own", () => {
  const schema = {
    type: "object",
    properties: { cpus: { type: "integer" }, code_aster: { type: "object", title: "Code_Aster", properties: { linear_solver: { type: "string" } } } },
  } as never;
  const { flat, nested } = splitObjectProperties(schema);
  assert.deepEqual(Object.keys((flat as { properties: object }).properties), ["cpus"]);
  assert.deepEqual(nested.map(([n]) => n), ["code_aster"]);
});

test("the Kind filter offers the domains of runs whose provider is offline", () => {
  const domains = [
    { id: "fea", title: "FEA", description: "", artefact_roles: [] },
    { id: "robotics", title: "Robotics", description: "", artefact_roles: [] },
  ];
  // One FEA provider online, robot runs listed: both kinds are offered (the bug: only FEA was, so no filter).
  assert.deepEqual(domainsInView(domains, ["fea"], ["robotics", "fea"]).map((d) => d.id), ["fea", "robotics"]);
  assert.deepEqual(domainsInView(domains, [], ["cfd"]), [{ id: "cfd", title: "cfd" }]);
});

test("a mesh's storage menu says 'Run FEA on this…'", () => {
  const base = { isLoaded: false, busy: false, canMutate: false, onToggle: () => {} };
  const file = { name: "m/a_T1.FEM" } as never;
  const withFea = buildFileMenuItems(file, { ...base, onRunFea: () => {} } as never);
  assert.ok(withFea.some((i) => i.key === "run-fea" && i.label === "Run FEA on this…"));
  assert.ok(!buildFileMenuItems(file, base as never).some((i) => i.key === "run-fea"));
});

const SCHEMA = { type: "object", properties: { steps: {}, boundary_conditions: {}, loads: {}, solver: {} } } as never;

test("recognises the setup schema and nothing else", () => {
  assert.equal(isFeaSetupSchema(SCHEMA), true);
  assert.equal(isFeaSetupSchema({ type: "object", properties: { mesh_size: {} } } as never), false);
  assert.equal(isFeaSetupSchema(undefined), false);
});

test("the default setup can be started once a model is chosen", () => {
  assert.deepEqual(setupProblems(defaultSetup(), []), ["Choose the model (a mesh) to analyse"]);
  assert.deepEqual(setupProblems(defaultSetup(), ["meshes/a_T1.FEM"]), []);
});

test("refuses what the worker would refuse", () => {
  const s = defaultSetup();
  s.steps.push({ name: "static1", type: "eigen", num_modes: 0 });
  s.boundary_conditions[0].dofs = [];
  s.loads.push({ name: "f", type: "point", step: "nope", target: { axis: "x" } });
  const p = setupProblems(s, ["m.inp"]);
  for (const want of [
    "Step names must be unique",
    "Step static1: at least one mode",
    "Support fix: hold at least one DOF",
    "Load f: no step nope",
    "Load f: give min, max or a coordinate",
    "Load f: choose a DOF",
  ])
    assert.ok(p.includes(want), `${want} in ${JSON.stringify(p)}`);
});

test("an unsupported model is refused before it becomes a solver error", () => {
  const s = { ...defaultSetup(), boundary_conditions: [] };
  assert.ok(setupProblems(s, ["m.FEM"]).includes("Add a support: an unsupported model is a mechanism"));
});

test("a deck run unchanged needs a deck and nothing else", () => {
  const s = { ...defaultSetup(), run_deck_as_is: true };
  assert.deepEqual(setupProblems(s, ["deck.zip"]), []);
  assert.match(setupProblems(s, ["m.FEM"])[0], /deck/);
  const params = parametersFromSetup(s);
  assert.equal(params.run_deck_as_is, true);
  assert.equal("steps" in params, false);
});

test("round-trips through the parameters the schema takes", () => {
  const s = defaultSetup();
  s.steps.push({ name: "modes", type: "eigen", num_modes: 6 });
  s.loads.push({ name: "tip", type: "point", step: "static1", target: { axis: "x", at: "max", tol: 1e-4 }, dof: 3, magnitude: -1000 });
  const params = parametersFromSetup(s, { solver: { cpus: 2 } });
  assert.deepEqual(params.steps, [
    { name: "static1", type: "static" },
    { name: "modes", type: "eigen", num_modes: 6 },
  ]);
  assert.deepEqual((params.loads as unknown[])[1], {
    name: "tip",
    type: "point",
    step: "static1",
    target: { axis: "x", at: "max", tol: 1e-4 },
    dof: 3,
    magnitude: -1000,
  });
  assert.deepEqual(params.solver, { cpus: 2 });
  assert.equal(setupFromParameters(params).steps.length, 2);
});

test("offers meshes first, then decks, and nothing else", () => {
  assert.deepEqual(modelCandidates(["b.zip", "a.glb", "_derived/param_models-mesh/x-gmsh.FEM", "c.inp", "c.inp", "d.med", "_simulations/01a/artefacts/model/fea.med"]), [
    "_derived/param_models-mesh/x-gmsh.FEM",
    "c.inp",
    "d.med",
    "b.zip",
  ]);
});

test("names and result keys", () => {
  assert.equal(nextName("bc", ["bc1", "bc2"]), "bc3");
  assert.equal(resultArtefactKey({ artefacts: [{ role: "log", key: "l" }, { role: "result", key: "r.rmed" }] }), "r.rmed");
  assert.equal(resultArtefactKey({ artefacts: [{ role: "result", key: "r", partial: true }] }), null);
});
