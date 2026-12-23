// "Load source model": the whole document in the scene, only the group's members shown, and the
// extract gone -- but never before the source has really taken its place.

import assert from "node:assert/strict";
import { test } from "node:test";

import { LoadCancelled } from "../../assets/delivery";
import { memberInDocument, runSourceLoad, sourceDocuments, type SourceLoadEnv } from "../../utils/groups/groupSourceLoad";
import type { GroupMember } from "../../utils/groups/savedGroups";

const S = { kind: "node", provider: "p", collection: "c", subject: "S", revision: "r1" } as const;
const element = (name: string): GroupMember => ({ target: { ...S, node: null }, element: name, path: ["Frame", name] });
const node = (id: string): GroupMember => ({ target: { ...S, node: id }, element: null, path: [] });
const file: GroupMember = { target: { kind: "file", source_key: "a/b.ifc" }, element: "Wall", path: ["Wall"] };

test("members come from their subject's document, whichever node they were stored at", () => {
  const docs = sourceDocuments([element("A"), node("n1"), file]);
  assert.deepEqual(docs.map((d) => [d.target, d.members.length]), [
    [{ ...S, node: null }, 2],
    [file.target, 1],
  ]);
});

test("a node is found in the document by its name, and is unknown without one", () => {
  assert.deepEqual(memberInDocument(node("n1"), ["Frame", "A"]), element("A"));
  assert.equal(memberInDocument(node("n1")), null);
  assert.deepEqual(memberInDocument({ target: { ...S, node: "n1" }, element: "P", path: ["Frame", "P"] }), element("P"));
  assert.deepEqual(memberInDocument({ target: { ...S, node: null }, element: null, path: [] })?.element, null);
});

function env(over: Partial<SourceLoadEnv> = {}) {
  const calls: string[] = [];
  const e: SourceLoadEnv = {
    inDocument: async (ms) => ms.map((m) => memberInDocument(m, ["Frame", "N"])),
    loadedAs: () => null,
    loadWhole: async (t) => (calls.push("load"), t.kind === "file" ? t.source_key : `assets:${t.subject}`),
    showOnly: async (name, ms) => (calls.push(`only:${name}:${ms.map((m) => m.element).join()}`), 7),
    extracts: () => ["extract"],
    unload: async (name) => void calls.push(`unload:${name}`),
    select: (g) => (calls.push(`select:${g.members.map((m) => m.element).join()}`), { ranges: 2, notLoaded: [], notFound: [] }),
    sceneEmpty: () => false,
    holdCamera: async () => () => void calls.push("release"),
    frameSelection: () => void calls.push("frame"),
    ...over,
  };
  return { calls, run: (members: GroupMember[]) => runSourceLoad({ id: "g", name: "g", created_at: "", members }, e) };
}

test("the source shows only the members and takes the extract's place", async () => {
  const t = env();
  const out = await t.run([element("A"), node("n1")]);
  assert.deepEqual(t.calls, ["load", "only:assets:S:A,N", "unload:extract", "release", "select:A,N"]);
  assert.deepEqual([out.loaded, out.already, out.hidden, out.failed.length], [1, 0, 7, 0]);
  const empty = env({ sceneEmpty: () => true, extracts: () => [] });
  assert.equal((await empty.run([element("A")])).framed, true);
});

test("a source already in the scene is not loaded again; a whole model hides nothing", async () => {
  const there = env({ loadedAs: () => "assets:S" });
  const out = await there.run([element("A")]);
  assert.deepEqual([out.loaded, out.already], [0, 1]);
  assert.ok(!there.calls.includes("load"));
  const whole = env({ extracts: () => [] });
  await whole.run([{ target: { ...S, node: null }, element: null, path: [] }]);
  assert.deepEqual(whole.calls.filter((c) => c.startsWith("only")), []);
});

test("the extract stays when the source fails, or does not hold every member", async () => {
  for (const over of [
    { loadWhole: async () => { throw new Error("gone"); } },
    { showOnly: async () => { throw new Error("none found"); } },
    { loadWhole: async () => null },
  ] as Partial<SourceLoadEnv>[]) {
    const t = env(over);
    const out = await t.run([element("A")]);
    assert.equal(out.failed.length, 1);
    assert.ok(!t.calls.some((c) => c.startsWith("unload")));
    assert.equal(t.calls.at(-1), "select:A");
  }
  const unnamed = env({ inDocument: async (ms) => ms.map((m) => memberInDocument(m)) });
  const out = await unnamed.run([element("A"), node("n1")]);
  assert.deepEqual([out.hidden, out.failed[0].members], [7, [node("n1")]]);
  assert.ok(!unnamed.calls.some((c) => c.startsWith("unload")));
  const cancelled = env({ loadWhole: async () => { throw new LoadCancelled(); } });
  assert.deepEqual((await cancelled.run([element("A"), file])).failed, []);
});
