// Construction's phases and a plugin asking for a mode (1.34.0):
//
// - the chain in work order;
// - core's default behaviour for the simulation cells, a UI's declared fields over it;
// - `ctx.modes`: a no-op without modes (core's own UI), a switch where the mode is offered;
// - the Simulations panel's filter in a cell's mode, and the mode a run's result opens in;
// - a simulation provider UI's declared mode, as the registry resolves it.

import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { test } from "node:test";

await import("../fixtures/panelRealm");

const Modes = await import("@/layout/modes");
const { Mode, ModeGroup } = Modes;
const M = await import("@/layout/shellModes");
const P = await import("@/plugins/pluginModes");
const S = await import("@/services/simulations/modeScope");
const { shellModes } = await import("@/layout/ComposedLayout");
const R = await import("@/plugins/registry");

const mode = (id: string, extra: Record<string, unknown> = {}) => ({ id, label: id, order: 0, ...extra });

test("Construction is a chain of phases in work order, with no Stock mode: the robot cell shows the stock", () => {
  const construction = Modes.CORE_MODES.filter((m) => m.group === ModeGroup.Construction).map((m) => m.id);
  assert.deepEqual(construction, [Mode.ConstructionFabrication, Mode.ConstructionRobotSim, Mode.ConstructionInstallationSim]);
  assert.ok(!Object.values(Mode).some((id) => /stock|cutting|assembly/.test(id)), "no mode of their own");
  assert.match(Modes.coreModeDef(Mode.ConstructionRobotSim)!.hint, /stock material, cutting and welding/);
});
test("the simulation cells' default behaviour, and a UI's declared fields over it", () => {
  for (const id of [Mode.ConstructionRobotSim, Mode.ConstructionInstallationSim]) {
    const b = Modes.coreModeDef(id)!.behaviour!;
    assert.equal(b.builder, "away", id);
    assert.equal(b.sceneColor, "own", id);
    assert.equal(b.deformation, false, id);
    assert.equal(b.simulations?.domain, Modes.ROBOTICS_SIMULATION_DOMAIN, id);
    assert.ok((b.simulations?.empty ?? "").length > 10, `${id}: an empty state`);
  }
  assert.match(Modes.coreModeDef(Mode.ConstructionInstallationSim)!.behaviour!.simulations!.empty!, /no installation simulation provider yet/i);
  const merged = Modes.withCoreBehaviour(Mode.ConstructionRobotSim, { builder: "compare" })!;
  assert.equal(merged.builder, "compare", "the UI's field wins");
  assert.equal(merged.sceneColor, "own", "core's default for the rest");
  assert.equal(Modes.withCoreBehaviour(Mode.FemResults, undefined), undefined, "a mode without a default keeps none");
  // Topology Output/Input show no FEA mesh at all -- core's own default for them now too.
  assert.equal(Modes.withCoreBehaviour(Mode.TopologyOutput, undefined)?.feaMesh, false);
  assert.equal(Modes.withCoreBehaviour(Mode.TopologyInput, undefined)?.feaMesh, false);

  const [robot] = shellModes({ id: "t", label: "T", layout: { modes: [{ id: Mode.ConstructionRobotSim }] } } as never);
  M.setShellModes([robot], robot.id);
  try {
    assert.equal(M.builderPresence(), "away");
    assert.equal(M.modeOwnsSceneColor(M.activeModeDef()), true);
    assert.equal(M.modeShowsDeformation(M.activeModeDef()), false);
  } finally {
    M.setShellModes([]);
  }
});

test("ctx.modes: nothing to do in core's own UI, which has no modes", () => {
  M.setShellModes([]);
  const modes = P.makePluginModes();
  assert.equal(modes.active, null);
  assert.equal(modes.offered(Mode.ConstructionRobotSim), false);
  assert.equal(modes.activate(Mode.ConstructionRobotSim, { reason: "replay" }), false);
});

test("ctx.modes: activate switches to an offered mode, and subscribers hear the switch once", () => {
  M.setShellModes([mode(Mode.TopologyOutput), mode(Mode.ConstructionRobotSim)], Mode.TopologyOutput);
  const lines: string[] = [];
  const modes = P.makePluginModes((l) => lines.push(l));
  const seen: (string | null)[] = [];
  const off = modes.subscribe((id) => seen.push(id));
  try {
    assert.equal(modes.offered(Mode.ConstructionRobotSim), true);
    assert.equal(modes.offered(Mode.ConstructionInstallationSim), false, "not offered by this UI");
    assert.equal(modes.activate(Mode.ConstructionInstallationSim), false);
    assert.equal(modes.active, Mode.TopologyOutput, "nothing changed");
    assert.equal(modes.activate(Mode.ConstructionRobotSim, { reason: "replay of run 1" }), true);
    assert.equal(modes.active, Mode.ConstructionRobotSim);
    assert.equal(modes.activate(Mode.ConstructionRobotSim), true, "already there");
    M.setShellModeBadge(Mode.TopologyOutput, 2); // a store change that is no switch
    assert.deepEqual(seen, [Mode.ConstructionRobotSim]);
    assert.match(lines[0], /construction-robot-sim.*replay of run 1/);
  } finally {
    off();
    M.setShellModeBadge(Mode.TopologyOutput, null);
    M.setShellModes([]);
  }
});

test("the Simulations panel in a cell's mode lists every provider of its domain, the cell's own first", () => {
  const robotMode = { id: Mode.ConstructionRobotSim, behaviour: Modes.coreModeDef(Mode.ConstructionRobotSim)!.behaviour };
  const installMode = { id: Mode.ConstructionInstallationSim, behaviour: Modes.coreModeDef(Mode.ConstructionInstallationSim)!.behaviour };
  const other = { id: "arm", domain: "robotics" };
  const robot = { id: "robot", domain: "robotics" };
  const fea = { id: "fea", domain: "fea" };
  const declared = (p: { id: string }) => (p.id === "robot" ? Mode.ConstructionRobotSim : null);
  assert.ok(S.providerShownInMode(robot, robotMode));
  assert.ok(S.providerShownInMode(other, robotMode), "a provider that declares no mode is listed");
  assert.ok(S.providerShownInMode(robot, installMode), "another cell's provider is listed too");
  assert.ok(!S.providerShownInMode(fea, robotMode), "another domain is not");
  assert.ok(S.providerShownInMode(fea, null), "no mode: everything");
  assert.ok(S.providerShownInMode(fea, { id: Mode.FemResults }), "a mode without a filter: everything");
  assert.deepEqual(S.modeProvidersFirst([other, robot], robotMode, declared).map((p) => p.id), ["robot", "arm"], "the cell's own first");
  assert.deepEqual(S.modeProvidersFirst([other, robot], installMode, declared).map((p) => p.id), ["arm", "robot"], "otherwise as listed");
  assert.deepEqual(S.modeProvidersFirst([other, robot], null, declared).map((p) => p.id), ["arm", "robot"]);
  assert.ok(S.modeHasOwnProvider([other, robot], robotMode, declared));
  assert.ok(!S.modeHasOwnProvider([other, robot], installMode, declared), "Installation-sim says it has none yet");
  assert.match(S.simulationsFilterFor(installMode)!.empty!, /no installation simulation provider yet/i);
  assert.equal("ownProviders" in Modes.coreModeDef(Mode.ConstructionRobotSim)!.behaviour!.simulations!, false);
});
test("a run's result opens in its provider's mode, where the UI offers it", () => {
  const offered = (id: string) => id === Mode.ConstructionRobotSim;
  assert.equal(S.modeToOpenIn(Mode.ConstructionRobotSim, Mode.TopologyOutput, offered), Mode.ConstructionRobotSim);
  assert.equal(S.modeToOpenIn(Mode.ConstructionRobotSim, Mode.ConstructionRobotSim, offered), null, "already there");
  assert.equal(S.modeToOpenIn(Mode.ConstructionInstallationSim, Mode.TopologyOutput, offered), null, "not offered: stay");
  assert.equal(S.modeToOpenIn(null, Mode.TopologyOutput, offered), null, "none declared: stay");
});

test("with no worker to start a run, the panel says starting is what is missing and the runs still open", () => {
  assert.equal(S.startUnavailableNote(0), null, "no runs: nothing to say of them");
  const note = S.startUnavailableNote(3)!;
  assert.match(note, /new runs cannot be started until a worker is online/i);
  assert.match(note, /can still be opened and replayed/i);
  const panel = readFileSync(new URL("../../components/simulations/SimulationsPanel.tsx", import.meta.url), "utf8");
  assert.match(panel, /data-simulations-start-unavailable/);
  assert.match(panel, /existing runs can still be replayed/, "an offline provider's start form says it too");
});

test("a simulation provider UI declares the mode its runs belong to", () => {
  R.registerPlugin({
    id: "cell-sim-test",
    version: "1.0.0",
    coreApiRange: ">=1.34 <2.0",
    simulationProviders: [
      { id: "form", providerId: "cell", renderParameters: () => null },
      { id: "replay", domain: "robotics", mode: Mode.ConstructionInstallationSim, openResult: () => undefined },
    ],
  });
  const ctx = { pluginId: "" } as never;
  assert.equal(R.resolveSimulationProviderUi(ctx, { id: "cell", domain: "robotics" }).mode, Mode.ConstructionInstallationSim);
  assert.equal(R.resolveSimulationProviderUi(ctx, { id: "cell", domain: "fea" }).mode, null);
});

test("the API versions name the addition", () => {
  const reg = readFileSync(new URL("../../plugins/registry.ts", import.meta.url), "utf8");
  const [maj, min] = /PLUGIN_API_VERSION = "([\d.]+)"/.exec(reg)![1].split(".").map(Number);
  assert.ok(maj > 1 || min >= 34);
  assert.match(reg, /1\.34\.0 — Construction's phases/);
});
