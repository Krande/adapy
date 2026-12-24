// Keeping the Feedback draft: a stored draft comes back, never over what was typed meanwhile, never
// to another user, never after it was sent or cleared; and without storage nothing breaks.
// "Reloading" is a new store and a new keeper on the same storage.

import assert from "node:assert/strict";
import { test } from "node:test";

await import("../fixtures/panelRealm");

const { createDraftStore, isEmptyDraft } = await import("@/utils/feedback/draftStore");
const { createDraftKeeper, draftOwner, readFilesPart, readTextPart } = await import("@/utils/feedback/draftKeeper");
const { indexedDbBackend } = await import("@/utils/feedback/draftDb");
type Backend = import("@/utils/feedback/draftDb").DraftBackend;

const wait = (ms: number) => new Promise((r) => setTimeout(r, ms));
const DELAY = 5;
const image = (name: string) => ({ dataUrl: "data:image/png;base64,AAAA", name, bytes: 3 });
const trace = { format: "ada.viewer/feedback-trace@1" as const, started_at: "", duration_ms: 1, truncated: false, scene: null, env: {}, device: {}, events: [] };

/** Storage in memory; `writes` lists the keys of each write, `gate` holds reads or writes back. */
function memory() {
  const cells = new Map<string, unknown>();
  const m = {
    cells,
    writes: [] as string[][],
    fail: null as null | ((values: Record<string, unknown>) => boolean),
    readGate: Promise.resolve() as Promise<void>,
    writeGate: Promise.resolve() as Promise<void>,
    backend: {
      get: async (k) => {
        await m.readGate;
        return cells.get(k);
      },
      write: async (values) => {
        await m.writeGate;
        if (m.fail?.(values as Record<string, unknown>)) throw new DOMException("full", "QuotaExceededError");
        m.writes.push(Object.keys(values));
        for (const [k, v] of Object.entries(values)) {
          if (v === undefined) cells.delete(k);
          else cells.set(k, v);
        }
      },
    } as Backend,
  };
  return m;
}
type Memory = ReturnType<typeof memory>;

async function page(m: Memory, owner: string | null = "s|u1") {
  const store = createDraftStore();
  const keeper = createDraftKeeper(store, m.backend, DELAY);
  if (owner) await keeper.setOwner(owner);
  return { store, keeper, draft: () => store.getState() };
}

/** Storage with a draft of u1's in it. */
async function withDraft(): Promise<Memory> {
  const m = memory();
  const a = await page(m);
  a.draft().set({ category: "docs", summary: "Stored title", notes: "Stored notes", images: [image("a.png")], trace, video: new Blob(["v"]), recordingNote: "note" });
  await wait(DELAY * 3);
  await a.keeper.flush();
  assert.equal(a.draft().keeping, "browser");
  return m;
}

test("everything comes back after a reload", async () => {
  const d = (await page(await withDraft())).draft();
  assert.deepEqual([d.category, d.summary, d.notes, d.recordingNote, d.keeping], ["docs", "Stored title", "Stored notes", "note", "browser"]);
  assert.equal(d.images[0].name, "a.png");
  assert.equal(d.trace?.format, trace.format);
  assert.equal(await d.video!.text(), "v");
});

test("a change made just before the page goes is written by the flush, without its delay", async () => {
  const m = memory();
  const a = await page(m);
  a.draft().set({ summary: "Last words" });
  await a.keeper.flush();
  assert.equal((await page(m)).draft().summary, "Last words");
});

test("what is entered before the stored draft is read is kept; the rest is filled in", async () => {
  const m = await withDraft();
  let open = () => {};
  m.readGate = new Promise((r) => (open = r));
  const b = await page(m, null);
  const reading = b.keeper.setOwner("s|u1");
  await wait(0);
  b.draft().set({ summary: "Typed first" });
  b.draft().set({ category: "bug" }); // the default, but chosen
  b.draft().set({ images: [image("b.png")] });
  open();
  await reading;
  const d = b.draft();
  assert.deepEqual([d.summary, d.notes, d.category], ["Typed first", "Stored notes", "bug"]);
  assert.deepEqual(d.images.map((i) => i.name), ["a.png", "b.png"]);
  await b.keeper.flush();
  assert.equal((await page(m)).draft().summary, "Typed first");
});

test("an empty form writes nothing over a stored draft, before or after it is read", async () => {
  const m = await withDraft();
  const before = m.writes.length;
  let open = () => {};
  m.readGate = new Promise((r) => (open = r));
  const b = await page(m, null);
  const reading = b.keeper.setOwner("s|u1");
  b.draft().set({ category: "bug" });
  await b.keeper.flush();
  await wait(DELAY * 2);
  assert.equal(m.writes.length, before);
  open();
  await reading;
  assert.equal(b.draft().summary, "Stored title");
});

test("a draft belongs to one server and one user", async () => {
  const m = await withDraft();
  const other = await page(m, "s|u2");
  assert.ok(isEmptyDraft(other.draft()));
  // Another user signing in within the same page: the memory is emptied, the first draft stays stored.
  const a = await page(m);
  a.draft().set({ summary: "Mine" });
  await a.keeper.setOwner("s|u2");
  assert.ok(isEmptyDraft(a.draft()));
  assert.equal((await page(m)).draft().summary, "Mine");

  assert.equal(draftOwner("/api", "https://a.example.com/x", "u1"), "https://a.example.com/api|u1");
  assert.notEqual(draftOwner("/api", "https://a.example.com/", "u1"), draftOwner("https://b.example.com/api", "https://a.example.com/", "u1"));
  assert.equal(draftOwner("/api", "https://a.example.com/", null), null);
});

test("nothing is read or written while the user is not known", async () => {
  const m = memory();
  const a = await page(m, null);
  a.draft().set({ summary: "Early" });
  await a.keeper.flush();
  assert.equal(m.writes.length, 0);
  assert.equal(a.draft().keeping, "pending");
  await a.keeper.setOwner("s|u1");
  await a.keeper.flush();
  assert.equal((await page(m)).draft().summary, "Early");
});

test("a reset draft stays gone: neither a waiting nor a slow older write brings it back", async () => {
  const m = await withDraft();
  const a = await page(m);
  let open = () => {};
  m.writeGate = new Promise((r) => (open = r));
  a.draft().set({ summary: "Slow write" });
  void a.keeper.flush(); // under way, held back
  a.draft().set({ summary: "Waiting write" });
  a.draft().reset();
  open();
  await wait(DELAY * 3);
  await a.keeper.flush();
  assert.equal(m.cells.size, 0);
  assert.ok(isEmptyDraft((await page(m)).draft()));
});

test("a reset before the stored draft is read removes that one too", async () => {
  const m = await withDraft();
  let open = () => {};
  m.readGate = new Promise((r) => (open = r));
  const b = await page(m, null);
  const reading = b.keeper.setOwner("s|u1");
  await wait(0);
  b.draft().set({ summary: "Typed" });
  b.draft().reset();
  open();
  await reading;
  await b.keeper.flush();
  assert.ok(isEmptyDraft(b.draft()));
  assert.equal(m.cells.size, 0);
});

test("typing does not write the files again", async () => {
  const m = await withDraft();
  const a = await page(m);
  const from = m.writes.length;
  a.draft().set({ summary: "Another title" });
  await a.keeper.flush();
  assert.deepEqual(m.writes.slice(from), [["s|u1|text"]]);
  a.draft().set({ images: [] });
  await a.keeper.flush();
  assert.equal(m.writes.at(-1)!.length, 2);
});

test("full storage: the draft stays in memory, the text is still tried, and nothing is claimed", async () => {
  const m = memory();
  m.fail = (v) => "s|u1|files" in v;
  const a = await page(m);
  a.draft().set({ summary: "Kept here", images: [image("a.png")] });
  await a.keeper.flush();
  assert.deepEqual([a.draft().keeping, a.draft().summary, a.draft().images.length], ["memory", "Kept here", 1]);
  assert.deepEqual([...m.cells.keys()], ["s|u1|text"]);
  // Room again: the claim comes back.
  m.fail = null;
  a.draft().set({ summary: "Kept again" });
  await a.keeper.flush();
  assert.equal(a.draft().keeping, "browser");
  assert.equal((await page(m)).draft().images.length, 1);
});

test("no IndexedDB, or one that refuses: the draft stays in memory and nothing throws", async () => {
  const g = globalThis as { indexedDB?: unknown };
  const had = Object.getOwnPropertyDescriptor(g, "indexedDB");
  try {
    for (const get of [() => undefined, () => { throw new DOMException("denied", "SecurityError"); }]) {
      Object.defineProperty(g, "indexedDB", { configurable: true, get });
      const store = createDraftStore();
      const keeper = createDraftKeeper(store, indexedDbBackend(), DELAY);
      await keeper.setOwner("s|u1");
      store.getState().set({ summary: "Still here" });
      await keeper.flush();
      await wait(DELAY * 2);
      assert.deepEqual([store.getState().keeping, store.getState().summary], ["memory", "Still here"]);
    }
  } finally {
    if (had) Object.defineProperty(g, "indexedDB", had);
    else delete g.indexedDB;
  }
});

test("a stored draft of an unknown shape is ignored", async () => {
  const text = { v: 1, category: "bug", summary: "s", notes: "", expected: "", steps: "", includeTrail: true };
  const files = { v: 1, images: [image("a.png")], trace: null, video: null, recordingNote: null };
  assert.ok(readTextPart(text) && readFilesPart(files));
  for (const bad of [undefined, null, 7, "x", [], {}, { ...text, v: 2 }, { ...text, category: "other" }, { ...text, notes: 1 }]) assert.equal(readTextPart(bad), null);
  for (const bad of [undefined, {}, { ...files, v: 0 }, { ...files, images: [{}] }, { ...files, images: [{ ...image("a"), dataUrl: "javascript:x" }] }, { ...files, trace: { events: 1 } }, { ...files, video: "x" }]) {
    assert.equal(readFilesPart(bad), null);
  }
  const m = memory();
  m.cells.set("s|u1|text", { v: 99, summary: { a: 1 } });
  m.cells.set("s|u1|files", files);
  const d = (await page(m)).draft();
  assert.equal(d.summary, "");
  assert.equal(d.images.length, 1, "each part is read on its own");
});
