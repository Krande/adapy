// `@/utils/feaSetup/partitionSelection` -- whether a selection can be opened in FEA Studio, the
// body the from-selection route is sent (one element, or a group across models), the request/poll
// flow and the files a finished run is opened from. Pure, so it runs against hand-built trees and
// fake APIs: no stores, no network, no timers. Then the palette command is checked to be there.

import assert from "node:assert/strict";
import { test } from "node:test";

import type { TreeNodeData } from "@/components/tree_view/CustomNode";
import { planSelectionExport, type LoadedAssetFacts } from "@/utils/export/selectionExport";
import {
  PartitionSelectionError,
  confirmGeometryCoverage,
  partitionRunOpenInput,
  planPartitionSelection,
  runPartitionSelection,
  type PartitionSelectionDeps,
} from "@/utils/feaSetup/partitionSelection";
import type { GroupMember } from "@/utils/groups/savedGroups";
import { buildTreeIndices } from "@/utils/tree_view/treeGraph";

await import("../fixtures/panelRealm");

function n(id: string, name: string, children: TreeNodeData[] = [], extra: Partial<TreeNodeData> = {}): TreeNodeData {
  return { id, name, children, ...extra };
}

const ASSET = "assets:fixture-boxes/boxes-a/unit-1@20261201T000000Z";
const REF = { provider: "fixture-boxes", collection: "boxes-a", subject: "unit-1", revision: "20261201T000000Z" };

function scene(fileSource = "models/deck.step") {
  const box = n("3", "box_a", [], { model_key: "m1", rangeId: "1", node_name: "node0" });
  const assetRoot = n("2", "Unit 1", [box], { model_key: "m1", rangeId: "0", source_name: ASSET, top_name: "unit-1" });
  const plate = n("5", "pl1", [], { model_key: "m2", rangeId: "1", node_name: "node0" });
  const fileRoot = n("4", "deck", [plate], { model_key: "m2", rangeId: "0", source_name: fileSource, top_name: "deck" });
  const idx = buildTreeIndices(n("__roots__", "", [assetRoot, fileRoot]));
  return { idx, box, plate };
}

const nodeMember = (element: string): GroupMember => ({
  target: { kind: "node", ...REF, node: null },
  element,
  path: [element],
});
const fileMember = (key: string, element: string): GroupMember => ({
  target: { kind: "file", source_key: key },
  element,
  path: [element],
});

const built: LoadedAssetFacts[] = [{ sourceName: ASSET, ref: REF, glbKey: "_derived/x.glb" }];
const meshed: LoadedAssetFacts[] = [{ sourceName: ASSET, ref: REF }];

// --- the plan --------------------------------------------------------------------------

test("one element of a provider's node is sent as the export route names it, without a format", () => {
  const { idx, box } = scene();
  const single = planSelectionExport({ restMode: true, row: box, indices: idx, loadedAssets: built });
  const plan = planPartitionSelection({ restMode: true, single, members: [nodeMember("box_a")], loadedAssets: built });
  assert.ok(plan.ok);
  assert.equal(plan.count, 1);
  assert.equal(plan.label, "box_a");
  assert.deepEqual(plan.body, {
    provider: "fixture-boxes",
    collection: "boxes-a",
    subject: "unit-1",
    revision: "20261201T000000Z",
    node: "unit-1",
    element: "box_a",
    path: ["box_a"],
    label: "unit-1",
  });
  assert.equal("format" in plan.body, false);
});

test("several elements across a provider and an imported file go as one group", () => {
  const members = [nodeMember("box_a"), fileMember("models/deck.step", "pl1")];
  const plan = planPartitionSelection({ restMode: true, single: null, members, loadedAssets: built, label: "picked" });
  assert.ok(plan.ok);
  assert.equal(plan.count, 2);
  assert.deepEqual(plan.body, { group: { name: "picked", members }, label: "picked" });
});

test("STEP, IFC and Genie XML files are partitioned; a GLB is refused with the reason", () => {
  for (const key of ["m/a.step", "m/a.stp", "m/a.ifc", "m/a.xml"]) {
    const plan = planPartitionSelection({ restMode: true, single: null, members: [fileMember(key, "x")], loadedAssets: [] });
    assert.ok(plan.ok, key);
  }
  const glb = planPartitionSelection({ restMode: true, single: null, members: [fileMember("m/a.glb", "x")], loadedAssets: [] });
  assert.ok(!glb.ok);
  assert.match(glb.reason, /GLB/);
});

test("a node delivered as a mesh disables the action with the reason, alone or in a group", () => {
  const { idx, box } = scene();
  const single = planSelectionExport({ restMode: true, row: box, indices: idx, loadedAssets: meshed });
  const alone = planPartitionSelection({ restMode: true, single, members: [nodeMember("box_a")], loadedAssets: meshed });
  assert.ok(!alone.ok);
  assert.match(alone.reason, /as a mesh/);
  const mixed = planPartitionSelection({
    restMode: true,
    single: null,
    members: [nodeMember("box_a"), fileMember("models/deck.step", "pl1")],
    loadedAssets: meshed,
  });
  assert.ok(!mixed.ok);
  assert.match(mixed.reason, /fixture-boxes delivered this model as a mesh/);
});

test("without a server, or with nothing loaded from storage, there is nothing to send", () => {
  const off = planPartitionSelection({ restMode: false, single: null, members: [nodeMember("box_a")], loadedAssets: built });
  assert.ok(!off.ok);
  assert.match(off.reason, /not connected/);
  const none = planPartitionSelection({ restMode: true, single: null, members: [], captureReason: "nothing here", loadedAssets: [] });
  assert.deepEqual(none, { ok: false, reason: "nothing here" });
});

// --- read from another provider ------------------------------------------------------------

const solids = { id: "fixture-solids", label: "Solids", readable: true };

test("a model the server cannot read is read from a provider it can, whether built or a mesh", () => {
  const { idx, box } = scene();
  const members = [nodeMember("box_a"), nodeMember("box_b")];
  for (const loadedAssets of [built, meshed]) {
    const plan = planPartitionSelection({ restMode: true, single: null, members, loadedAssets, providers: [solids], label: "picked" });
    assert.ok(plan.ok);
    assert.equal(plan.geometryProvider, "fixture-solids");
    assert.deepEqual(plan.body, { group: { name: "picked", members }, label: "picked", geometry_provider: "fixture-solids" });
    // One element goes as a group too: only that form takes a geometry provider.
    const single = planSelectionExport({ restMode: true, row: box, indices: idx, loadedAssets });
    const one = planPartitionSelection({ restMode: true, single, members: members.slice(0, 1), loadedAssets, providers: [solids] });
    assert.ok(one.ok);
    assert.equal(one.body.geometry_provider, "fixture-solids");
    assert.deepEqual((one.body.group as { members: unknown }).members, members.slice(0, 1));
  }
});

test("a provider the server can read is read as itself, and files ask for no provider", () => {
  const own = { id: "fixture-boxes", readable: true };
  const members = [nodeMember("box_a"), fileMember("models/deck.step", "pl1")];
  const plan = planPartitionSelection({ restMode: true, single: null, members, loadedAssets: built, providers: [solids, own] });
  assert.ok(plan.ok);
  assert.equal(plan.geometryProvider, null);
  assert.equal("geometry_provider" in plan.body, false);
  const files = planPartitionSelection({ restMode: true, single: null, members: members.slice(1), loadedAssets: [], providers: [] });
  assert.ok(files.ok);
});

test("with no provider the server can read, the action is disabled with the reason", () => {
  for (const providers of [[], [{ ...solids, readable: false }]]) {
    const plan = planPartitionSelection({ restMode: true, single: null, members: [nodeMember("box_a")], loadedAssets: built, providers });
    assert.ok(!plan.ok);
    assert.match(plan.reason, /cannot read fixture-boxes into objects/);
  }
});

test("what the other provider lacks is asked about before the run; having none of it is an error", async () => {
  const [a, b] = [nodeMember("box_a"), nodeMember("box_b")];
  const answer = (matched: GroupMember[], unmatched: GroupMember[]) => ({
    geometry_provider: "fixture-solids",
    matched: matched.map((m) => ({ from: m, to: m })),
    unmatched: unmatched.map((m) => ({ member: m, reason: "no node", label: m.element })),
    unchanged: [],
  });
  const asked: { title: string; body: string }[] = [];
  const check = (plan: () => ReturnType<typeof answer>, reply = true) =>
    confirmGeometryCoverage(
      {
        geometryPlan: async () => plan(),
        confirm: async (q) => (asked.push(q), reply),
      },
      [a, b],
      "fixture-solids",
    );

  assert.equal(await check(() => answer([a, b], [])), true);
  assert.equal(asked.length, 0);
  assert.equal(await check(() => answer([a], [b])), true);
  assert.equal(await check(() => answer([a], [b]), false), false);
  assert.match(asked[0].title, /1 of 2/);
  assert.match(asked[0].body, /box_b/);
  await assert.rejects(check(() => answer([], [a, b])), PartitionSelectionError);
  // A server that cannot plan does not stop the run.
  assert.equal(
    await check(() => {
      throw new Error("404");
    }),
    true,
  );
});

// --- the flow ----------------------------------------------------------------------------

function fakeDeps(statuses: string[], cached = false): PartitionSelectionDeps & { calls: unknown[]; tracked: string[] } {
  const calls: unknown[] = [];
  const tracked: string[] = [];
  return {
    calls,
    tracked,
    api: {
      async partitionFromSelection(scope, body) {
        calls.push({ scope, body });
        return {
          job_id: cached ? null : "job-1",
          derived_key: "_derived/fem_partition/selection-abc/report.json",
          run_prefix: "_derived/fem_partition/selection-abc",
          specs_key: "_derived/fem_partition_specs/selection-abc.specs.json",
          cached,
        };
      },
      async jobStatus() {
        const status = statuses.shift() ?? "done";
        return { status, error: status === "error" ? "nothing in the selection has a solid body to partition" : null };
      },
    },
    trackJob: (o) => void tracked.push(o.label),
    wait: async () => undefined,
  };
}

test("a run is asked for, tracked, and waited on until done", async () => {
  const deps = fakeDeps(["queued", "running", "done"]);
  const out = await runPartitionSelection(deps, "user:me", { group: {} }, "picked");
  assert.deepEqual(out, {
    runPrefix: "_derived/fem_partition/selection-abc",
    derivedKey: "_derived/fem_partition/selection-abc/report.json",
    cached: false,
  });
  assert.deepEqual(deps.tracked, ["Partition: picked"]);
});

test("a finished run is opened without a job", async () => {
  const deps = fakeDeps([], true);
  const out = await runPartitionSelection(deps, "user:me", {}, "x");
  assert.equal(out.cached, true);
  assert.deepEqual(deps.tracked, []);
});

test("a failed job says why", async () => {
  await assert.rejects(
    runPartitionSelection(fakeDeps(["running", "error"]), "user:me", {}, "x"),
    (e: unknown) => e instanceof PartitionSelectionError && /solid body/.test(e.message),
  );
});

// --- opening the run -----------------------------------------------------------------------

test("a run is opened from its published files; the surface mesh only without a volume mesh", async () => {
  const prefix = "_derived/fem_partition/selection-abc";
  const files: Record<string, Uint8Array> = {
    [`${prefix}/topo.glb`]: new Uint8Array([1]),
    [`${prefix}/partition.json`]: new TextEncoder().encode('{"cells": []}'),
    [`${prefix}/input.glb`]: new Uint8Array([2]),
    [`${prefix}/mesh.glb`]: new Uint8Array([3]),
  };
  const asked: string[] = [];
  const input = await partitionRunOpenInput(prefix, async (key) => {
    asked.push(key);
    if (!(key in files)) throw new Error("404");
    return files[key];
  });
  assert.equal(input.key, `${prefix}/partition.json`);
  assert.equal(input.partitionJson, '{"cells": []}');
  assert.deepEqual(input.glb, new Uint8Array([1]));
  assert.deepEqual(input.inputGlb, new Uint8Array([2]));
  assert.equal(input.meshVol, null);
  assert.deepEqual(input.meshGlb, new Uint8Array([3]));
  assert.ok(asked.every((k) => k.startsWith(`${prefix}/`)));

  await assert.rejects(partitionRunOpenInput(prefix, async () => null), PartitionSelectionError);
});

// --- the command -------------------------------------------------------------------------

test("the palette has Open in FEA Studio, disabled with a reason while nothing is selected", async () => {
  const { coreCommandSpecs } = await import("@/layout/coreCommands");
  const { CORE_COMMAND_IDS } = await import("@/layout/coreCommandIds");
  const spec = coreCommandSpecs().find((c) => c.id === CORE_COMMAND_IDS.openInFeaStudio);
  assert.ok(spec, "no Open in FEA Studio command");
  assert.equal(spec.label, "Open in FEA Studio");
  assert.equal(typeof spec.disabledReason?.(), "string");
});
