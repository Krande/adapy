// A group model: a saved group's members in the scene as ONE model, each still the published node it
// is. The same questions are asked of it as of the members loaded one by one -- which node is this
// row in, what does a selection capture, where are a group's members, which elements did a clash run
// measure -- and must get the same answers.

import assert from "node:assert/strict";
import { test } from "node:test";

import { assetSourceName, LoadCancelled, loadGroupModel, type LoadNodeDeps, type NodeRef } from "../../assets/delivery";
import type { TreeNodeData } from "../../components/tree_view/CustomNode";
import { elementPath, modelRootOf, parseAssetSourceName, planSelectionExport, sceneModelOf } from "../../utils/export/selectionExport";
import {
  groupSourceName,
  groupSubjectRef,
  holderOf,
  markGroupParts,
  modelRoots,
  nameGroupParts,
  readGroupParts,
  sceneTargets,
  sourcesInScene,
} from "../../utils/groups/groupModel";
import { runGroupLoad, type GroupLoadEnv } from "../../utils/groups/groupLoadRun";
import { candidatesFromIndex, planTogether, rowsFromIndex, type MemberLoad } from "../../utils/groups/groupSources";
import { collapseSelectedRows, groupScenePartsOf, memberKey, membersForPickedRows, membersForRows, resolveMembers, type GroupMember } from "../../utils/groups/savedGroups";
import { parseRecordedModel, recordedGroup, recordedSourceName } from "../../utils/scene/sceneRecord";
import { buildTreeIndices } from "../../utils/tree_view/treeGraph";

const REF: NodeRef = { provider: "p", collection: "c", subject: "S", revision: "r1" };
const NODES = ["n1", "n2", "n9"];
const NAME = groupSourceName(REF, NODES);

/** The merged GLB's extras: Site > Frame > {A, B, Panel > {P1, P2}}; A, B and Panel are the parts. */
const EXTRAS = {
  ada_parts: {
    ...REF,
    parts: [
      { node: "n1", row: "3", ids: { "3": "8" } },
      { node: "n2", row: "4", ids: { "4": "8" } },
      { node: "n9", row: "5", ids: { "6": "10", "7": "11" } },
    ],
  },
};

let next = 0;
const row = (name: string, rangeId: string, children: TreeNodeData[] = [], drawn = !children.length): TreeNodeData => ({
  id: `t${next++}`,
  name,
  children,
  model_key: "k",
  node_name: drawn ? `node${rangeId}` : null,
  rangeId,
});

function scene() {
  const panel = row("Panel", "5", [row("P1", "6"), row("P2", "7")]);
  const [a, b] = [row("A", "3"), row("B", "4")];
  const frame = row("Frame", "2", [a, b, panel]);
  const root = row("group", "0", [row("Site", "1", [frame])]);
  root.source_name = NAME;
  const parts = readGroupParts(EXTRAS, NAME);
  assert.ok(parts);
  markGroupParts(root, NAME, parts);
  const other: TreeNodeData = { ...row("a.ifc", "0", [row("Wall", "1")]), source_name: "proj/a.ifc" };
  const container: TreeNodeData = { id: "__roots__", name: "", children: [root, other] };
  return { container, idx: buildTreeIndices(container), root, frame, a, b, panel, p1: panel.children[0], other };
}

const part = (node: string) => assetSourceName({ ...REF, node });
const target = (node: string) => ({ kind: "node", ...REF, node }) as const;

test("a group model's name is its set of nodes, and is no node's name", () => {
  assert.equal(groupSourceName(REF, ["n9", "n1", "n2", "n1"]), NAME);
  assert.notEqual(groupSourceName(REF, ["n1", "n2"]), NAME);
  assert.equal(parseAssetSourceName(NAME), null);
  assert.deepEqual(groupSubjectRef(NAME), REF);
  assert.equal(groupSubjectRef(part("n1")), null);
});

test("a row belongs to the part it is in, and to the group model for the scene", () => {
  const s = scene();
  assert.equal(modelRootOf(s.a, s.idx)?.source_name, part("n1"));
  assert.equal(modelRootOf(s.p1, s.idx)?.id, s.panel.id);
  assert.equal(modelRootOf(s.frame, s.idx)?.id, s.root.id, "a level above the parts is the group's");
  assert.equal(sceneModelOf(s.p1, s.idx)?.id, s.root.id);
  assert.equal(modelRootOf(s.other.children[0], s.idx)?.id, s.other.id);
  assert.deepEqual(modelRoots(s.container).map((r) => r.source_name), [part("n1"), part("n2"), part("n9"), "proj/a.ifc"]);
});

test("a selection captures the same members as with each part loaded alone", () => {
  const s = scene();
  const capture = (ids: string[]) => membersForRows(collapseSelectedRows(new Set(ids), s.idx), s.idx, []).members;
  assert.deepEqual(capture([s.a.id, s.b.id]), [
    { target: target("n1"), element: null, path: [] },
    { target: target("n2"), element: null, path: [] },
  ]);
  assert.deepEqual(capture([s.p1.id]), [{ target: target("n9"), element: "P1", path: ["Frame", "Panel", "P1"] }]);
  // Loaded alone, the panel's model is Site > Frame > Panel > P1 under a root called "Panel".
  assert.deepEqual(elementPath(s.p1, s.panel, s.idx), ["Frame", "Panel", "P1"]);
  // The level above them, or the whole model, is its parts.
  for (const picked of [s.frame, s.root]) {
    assert.deepEqual(membersForPickedRows([picked], s.idx, []).members.map((m) => m.target), ["n1", "n2", "n9"].map(target));
  }
});

test("a group's members are found again, stored against the subject or against their own node", () => {
  const s = scene();
  const whole = { kind: "node", ...REF, node: null } as const;
  const stored: GroupMember[] = [
    { target: whole, element: "A", path: ["Frame", "A"] },
    { target: target("n2"), element: null, path: [] },
    { target: whole, element: "P2", path: ["Frame", "Panel", "P2"] },
    { target: whole, element: "Gone", path: ["Frame", "Gone"] },
  ];
  const r = resolveMembers(stored, s.idx, []);
  assert.deepEqual(r.rows.map((x) => x.name), ["A", "B", "P2"]);
  assert.deepEqual(r.notLoaded.map((m) => m.element), ["Gone"]);
  // A member is found by the name it was stored under, whatever the GLB calls its row.
  nameGroupParts(NAME, new Map([["n1", "/A"]]));
  const named = scene();
  assert.equal(resolveMembers([{ target: whole, element: "/A", path: ["/A"] }], named.idx, []).rows[0].id, named.a.id);
  nameGroupParts(NAME, new Map());
});

test("a clash run gets each part's own element ids, and its answer finds them in the scene", () => {
  const s = scene();
  const { parts } = groupScenePartsOf(NODES.map((n) => ({ target: target(n), element: null, path: [] })), s.idx, []);
  assert.deepEqual(parts.map((p) => [p.root.source_name, [...p.elements].sort()]), [
    [part("n1"), ["8"]],
    [part("n2"), ["8"]],
    [part("n9"), ["10", "11"]],
  ]);
  const live = [NAME, "proj/a.ifc"];
  assert.deepEqual(sourcesInScene(live), [part("n1"), part("n2"), part("n9"), "proj/a.ifc"]);
  const keep = (sourceName: string, ...ids: string[]) => ({ sourceName, keep: new Set(ids) });
  assert.deepEqual(
    sceneTargets([keep(part("n1")), keep(part("n2"), "8"), keep(part("n9"), "11"), keep("proj/a.ifc")], live),
    [keep(NAME, "4", "7"), keep("proj/a.ifc")],
  );
  assert.equal(holderOf(part("n2"), live), NAME);
  assert.equal(holderOf(part("n2"), [NAME, part("n2")]), part("n2"), "its own model, when that is loaded too");
  assert.equal(holderOf(part("n2"), []), part("n2"));
});

test("a part downloads as its node; a level over several says to pick them", () => {
  const s = scene();
  const plan = (r: TreeNodeData) => planSelectionExport({ restMode: true, row: r, indices: s.idx, loadedAssets: [] });
  const one = plan(s.a);
  assert.ok(one.ok);
  assert.deepEqual([one.request.element, one.request.label], [null, "A"]);
  assert.deepEqual(one.request.target, { ...target("n1") });
  assert.equal(plan(s.frame).ok, false);
});

test("any other GLB is left alone", () => {
  assert.equal(readGroupParts({ id_hierarchy: {} }, NAME), null);
  assert.equal(readGroupParts(EXTRAS, "proj/a.glb"), null);
});

// --- loading -------------------------------------------------------------------------------------

function deps(over: Partial<LoadNodeDeps> = {}, answer: Record<string, unknown> = {}) {
  const asked: unknown[] = [];
  const loads: { url?: string; stored?: string; name?: string; as?: string }[] = [];
  const summary = {
    schema: "ada.assets/build@1",
    ok: true,
    glb_key: "d/g/model.glb",
    provenance: { ...REF, node: "group-1", fingerprint: "f" },
    parts: [
      { node: "n1", glb_key: "d/n1/model.glb", row: "3", ids: { "3": "8" } },
      { node: "n2", empty: true, error: "no solids" },
    ],
  };
  const d: LoadNodeDeps = {
    api: {
      buildAssetNode: async (_scope, body) => {
        asked.push(body);
        return { ...REF, derived_key: "d/g/summary.json", capability: "cap", node: "group-1", nodes: ["n1", "n2"], fingerprint: "f", job_id: null, cached: true, summary, ...answer } as never;
      },
      getBuildSummary: async () => summary,
      jobStatus: async () => ({ status: "done", error: null }),
    },
    loadModelFromUrl: async (_owner, url, opts) => void loads.push({ url, name: opts?.sourceName, as: opts?.displayName }),
    loadStoredModel: async (scope, key, opts) => void loads.push({ stored: `${scope}:${key}`, name: opts.sourceName, as: opts.displayName }),
    isLoaded: () => false,
    blobUrl: (_scope, key) => `/blob/${key}`,
    ...over,
  };
  return { d, asked, loads };
}
const TWO = [{ node: "n1", label: "A" }, { node: "n2", label: "B" }];

test("several nodes are one request and one model, each reported as the node it is", async () => {
  const { d, asked, loads } = deps();
  const done = await loadGroupModel(d, "s", REF, "cap", TWO, "my group");
  assert.deepEqual(asked, [{ ...REF, nodes: ["n1", "n2"] }]);
  const name = groupSourceName(REF, ["n1", "n2"]);
  assert.deepEqual(loads, [{ stored: "s:d/g/model.glb", name, as: "my group" }]);
  assert.deepEqual(done.assets.map((a) => [a.sourceName, a.glbKey, a.label, a.within?.sourceName]), [[part("n1"), "d/n1/model.glb", "A", name]]);
  assert.deepEqual(done.empty, [{ node: "n2", reason: "no solids" }]);
  // What a reload needs is the whole set, the empty node included.
  const m = recordedGroup(done.assets[0].ref, done.assets[0].within!);
  assert.equal(recordedSourceName(m), name);
  assert.deepEqual(parseRecordedModel(JSON.parse(JSON.stringify(m))), m);
});

test("an older server, and a build the browser runs, load nothing and say so", async () => {
  const old = deps({}, { nodes: undefined });
  await assert.rejects(loadGroupModel(old.d, "s", REF, "cap", TWO, "g"), /does not build several/);
  const browser = deps({ browserBuild: { route: async () => ({ engines: ["pyodide", "worker"], browserPath: true }), run: async () => undefined } });
  await assert.rejects(loadGroupModel(browser.d, "s", REF, "cap", TWO, "g"), /in the browser/);
  assert.deepEqual([old.loads, browser.loads, browser.asked], [[], [], []]);
});

const load = (node: string, revision = "r1"): MemberLoad => ({
  key: `node:p/c/${node}`,
  target: { ...target(node), revision },
  label: node,
  members: [{ target: { kind: "node", ...REF, node: null }, element: node, path: [node] }],
});

test("only nodes of one subject at one revision come together", () => {
  const plan = planTogether([load("n1"), load("x", "r2"), load("n2")]);
  assert.deepEqual(plan.together.map((t) => [t.target.node, t.loads.map((l) => l.label)]), [[null, ["n1", "n2"]]]);
  assert.deepEqual(plan.single.map((l) => l.label), ["x"]);
});

function env(together: GroupLoadEnv["loadTogether"], over: Partial<GroupLoadEnv> = {}) {
  const calls: string[] = [];
  const members = ["n1", "n2"].flatMap((n) => load(n).members);
  const e: GroupLoadEnv = {
    select: () => ({ ranges: 0, notLoaded: members, notFound: [] }),
    deliversPerNode: async () => true,
    resolveRows: async () => new Map(members.map((m) => [memberKey(m), m.element as string])),
    startMember: (l) => ({ ready: Promise.resolve(), finish: async () => (calls.push(l.label), l.label) }),
    loadTogether: together && ((l, label) => (calls.push(`${label}:${l.loads.length}`), together(l, label))),
    loadWhole: async () => null,
    showOnly: async () => 0,
    settle: async (names) => void calls.push(`settle:${names.join()}`),
    sceneEmpty: () => false,
    holdCamera: async () => () => undefined,
    frameSelection: () => undefined,
    ...over,
  };
  return { calls, run: () => runGroupLoad({ id: "g", name: "con", created_at: "", members }, e) };
}

test("a group's members come as one model, or one by one when that fails", async () => {
  const one = env(async () => "G");
  assert.equal((await one.run()).loaded, 1);
  assert.deepEqual(one.calls, ["con:2", "settle:G"]);

  const failing = env(async () => { throw new Error("no"); });
  const out = await failing.run();
  assert.deepEqual([out.loaded, out.failed.length], [2, 0]);
  assert.deepEqual(failing.calls, ["con:2", "n1", "n2", "settle:n1,n2"]);

  const cancelled = env(async () => { throw new LoadCancelled(); });
  assert.equal((await cancelled.run()).loaded, 0);
  assert.deepEqual(cancelled.calls, ["con:2"]);
});

// --- which rows the members are ------------------------------------------------------------------

test("another provider's index gives candidates only, and never overrides the member's own", () => {
  const members = ["n1", "n2", "n3"].flatMap((n) => load(n).members);
  const nodes = [
    { node_id: "1", full_name: "n1", provider: "other", providers: ["other"] },
    { node_id: "2", full_name: "n2", provider: "p", providers: ["p"] },
    { node_id: "2x", full_name: "n2", provider: "other", providers: ["other"] },
    { node_id: "3", full_name: "n3", provider: "other", providers: ["other"] },
    { node_id: "3x", full_name: "n3", provider: "third", providers: ["third"] },
  ];
  assert.deepEqual([...rowsFromIndex(members, nodes).values()], ["2"]);
  assert.deepEqual([...candidatesFromIndex(members, nodes).values()], ["1", "2"]);
});

test("a candidate is loaded only when its model is called what the member is", async () => {
  const parts = (name: string) => ({ summary: { schema: "ada.assets/build@1", ok: true, glb_key: "d/g/model.glb", provenance: { ...REF, node: "group-1", fingerprint: "f" }, parts: [{ node: "n1", name, glb_key: "d", row: "1", ids: {} }] } });
  const one = [{ node: "n1", label: "A", called: "A" }];
  const right = deps({}, parts("A"));
  const done = await loadGroupModel(right.d, "s", REF, "cap", one, "g");
  assert.deepEqual(done.assets[0].within?.nodes, [{ node: "n1", label: "A" }], "what was only a check is not kept");
  const wrong = deps({}, parts("B"));
  await assert.rejects(loadGroupModel(wrong.d, "s", REF, "cap", one, "g"), /does not publish A as n1/);
  assert.deepEqual(wrong.loads, []);
});

test("the index's candidates come first; refused, the published tree places the members", async () => {
  const members = ["n1", "n2"].flatMap((n) => load(n).members);
  const candidateRows = async () => new Map(members.map((m) => [memberKey(m), m.element as string]));
  const good = env(async () => "G", { candidateRows, resolveRows: async () => assert.fail("nothing left to place") });
  assert.equal((await good.run()).loaded, 1);
  assert.deepEqual(good.calls, ["con:2", "settle:G"]);

  const checks: unknown[] = [];
  const refused = env(async (l) => { checks.push(l.check); if (l.check) throw new Error("other names"); return "G"; }, { candidateRows });
  assert.equal((await refused.run()).loaded, 1);
  assert.deepEqual(checks, [true, undefined]);

  // One member the index does not place: its source is not split over two ways of loading.
  const some = env(async (l) => (checks.push(l.check), "G"), { candidateRows: async () => new Map([[memberKey(members[0]), "n1"]]) });
  await some.run();
  assert.deepEqual(checks, [true, undefined, undefined]);
});
