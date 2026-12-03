// The FEA run setup (core's `fea` domain form), as data: what it sends, and what it refuses before
// the worker would.

import assert from "node:assert/strict";
import { test } from "node:test";

import {
  defaultSetup,
  isFeaSetupSchema,
  modelCandidates,
  nextName,
  parametersFromSetup,
  resultArtefactKey,
  setupFromParameters,
  setupProblems,
} from "@/services/simulations/feaRunSetup";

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
