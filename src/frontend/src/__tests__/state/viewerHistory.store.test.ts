import assert from "node:assert/strict";
import { beforeEach, test } from "node:test";

import { useNoticeToastStore } from "@/state/noticeToast";
import {
  describeViewerAction,
  diffSets,
  sameSelection,
  StepProblem,
  useViewerHistoryStore,
  VIEWER_HISTORY_LIMIT,
  type ViewerHistoryEntry,
} from "@/state/viewerHistoryStore";

// The undo / redo history of viewer operations (Ctrl+Z / Ctrl+Y). Entries are closure pairs; here
// they move a counter so each step is observable.

const st = () => useViewerHistoryStore.getState();

let value = 0;
function step(label: string, by = 1): ViewerHistoryEntry {
  value += by;
  return { label, undo: () => { value -= by; }, redo: () => { value += by; } };
}

beforeEach(() => {
  st().reset();
  useNoticeToastStore.getState().dismiss();
  value = 0;
});

test("record, undo and redo walk the history both ways", () => {
  st().record(step("a"));
  st().record(step("b", 10));
  assert.equal(value, 11);

  assert.equal(st().undo()?.label, "b");
  assert.equal(value, 1);
  assert.equal(st().undo()?.label, "a");
  assert.equal(value, 0);
  assert.equal(st().undo(), null, "nothing left to undo");

  assert.equal(st().redo()?.label, "a");
  assert.equal(st().redo()?.label, "b");
  assert.equal(value, 11);
  assert.equal(st().redo(), null, "nothing left to redo");
  assert.deepEqual(st().lastApplied && { d: st().lastApplied!.direction, l: st().lastApplied!.label }, { d: "redo", l: "b" });
});

test("a new action clears what could be redone", () => {
  st().record(step("a"));
  st().record(step("b"));
  st().undo();
  assert.equal(st().future.length, 1);
  st().record(step("c"));
  assert.equal(st().future.length, 0);
  assert.equal(st().redo(), null);
  assert.deepEqual(st().past.map((e) => e.label), ["a", "c"]);
});

test("the history is bounded: the oldest entry falls off", () => {
  for (let i = 0; i < VIEWER_HISTORY_LIMIT + 5; i++) st().record(step(`s${i}`));
  assert.equal(st().past.length, VIEWER_HISTORY_LIMIT);
  assert.equal(st().past[0].label, "s5");
  assert.equal(st().past[st().past.length - 1].label, `s${VIEWER_HISTORY_LIMIT + 4}`);
});

test("nothing records while an entry is being undone or redone", () => {
  const entry: ViewerHistoryEntry = {
    label: "outer",
    // An action triggered by the undo itself would try to record -- it must not.
    undo: () => st().record(step("inner")),
    redo: () => st().record(step("inner")),
  };
  st().record(entry);
  st().undo();
  assert.equal(st().applying, false);
  assert.deepEqual(st().past.map((e) => e.label), []);
  assert.deepEqual(st().future.map((e) => e.label), ["outer"]);
  st().redo();
  assert.deepEqual(st().past.map((e) => e.label), ["outer"]);
  assert.equal(st().future.length, 0);
});

test("reset forgets both stacks", () => {
  st().record(step("a"));
  st().record(step("b"));
  st().undo();
  st().reset();
  assert.equal(st().past.length, 0);
  assert.equal(st().future.length, 0);
  assert.equal(st().lastApplied, null);
  assert.equal(st().undo(), null);
  assert.equal(st().redo(), null);
});

test("diffSets reports what was added and removed", () => {
  const d = diffSets(new Set(["a", "b"]), new Set(["b", "c", "d"]));
  assert.deepEqual(d.added.sort(), ["c", "d"]);
  assert.deepEqual(d.removed, ["a"]);
});

test("sameSelection compares contents, not map identity", () => {
  const k1 = {};
  const k2 = {};
  assert.ok(sameSelection(new Map(), new Map()));
  assert.ok(sameSelection(new Map([[k1, new Set(["a", "b"])]]), new Map([[k1, new Set(["b", "a"])]])));
  assert.ok(sameSelection(new Map([[k1, new Set<string>()]]), new Map()), "an empty entry selects nothing");
  assert.ok(!sameSelection(new Map([[k1, new Set(["a"])]]), new Map([[k2, new Set(["a"])]])));
  assert.ok(!sameSelection(new Map([[k1, new Set(["a"])]]), new Map([[k1, new Set(["a", "b"])]])));
});

test("labels name what changed", () => {
  assert.equal(describeViewerAction("hide", { hidden: 12, shown: 0, selected: 0 }), "hide 12 objects");
  assert.equal(describeViewerAction("show", { hidden: 0, shown: 1, selected: 0 }), "show 1 object");
  assert.equal(describeViewerAction("select", { hidden: 0, shown: 0, selected: 500 }), "select 500 objects");
  assert.equal(describeViewerAction("select", { hidden: 0, shown: 0, selected: 0 }), "clear selection");
});

test("an async step holds every other undo / redo off until it settles", async () => {
  let release!: () => void;
  const gate = new Promise<void>((r) => { release = r; });
  st().record(step("sync"));
  st().record({ label: "async", undo: () => gate, redo: () => {} });
  assert.equal(st().undo()?.label, "async");
  assert.ok(st().applying);
  assert.equal(st().undo(), null, "busy: ignored");
  assert.equal(st().redo(), null, "busy: ignored");
  st().record(step("during"));
  assert.deepEqual(st().past.map((e) => e.label), ["sync"], "nothing records while busy");
  release();
  await st().pending;
  assert.ok(!st().applying);
  assert.equal(st().undo()?.label, "sync");
});

/** A step whose undo and redo fail, at once or later, until `mend` is called. */
function failing(label: string, how: "at once" | "later") {
  let broken = true;
  const done: string[] = [];
  const run = (direction: string) => () => {
    if (!broken) return how === "later" ? Promise.resolve().then(() => void done.push(direction)) : void done.push(direction);
    if (how === "later") return Promise.reject(new Error("load failed"));
    throw new Error("load failed");
  };
  return { entry: { label, undo: run("undo"), redo: run("redo") } as ViewerHistoryEntry, done, mend: () => { broken = false; } };
}
const labels = (entries: readonly ViewerHistoryEntry[]) => entries.map((e) => e.label);
const notice = () => useNoticeToastStore.getState().message;

for (const how of ["at once", "later"] as const) {
  test(`a step that fails ${how} says so, and stays where it was to be tried again`, async () => {
    const step2 = failing("remove a.glb", how);
    st().record(step("first"));
    st().record(step2.entry);

    st().undo();
    await st().pending;
    assert.equal(notice(), "Could not undo: remove a.glb. You can try Undo again.");
    assert.ok(!st().applying);
    assert.equal(st().lastApplied, null, "nothing was undone");
    assert.deepEqual([labels(st().past), labels(st().future)], [["first", "remove a.glb"], []]);

    step2.mend();
    assert.equal(st().undo()?.label, "remove a.glb");
    await st().pending;
    assert.deepEqual(step2.done, ["undo"]);
    assert.equal(st().lastApplied?.label, "remove a.glb");
    assert.deepEqual([labels(st().past), labels(st().future)], [["first"], ["remove a.glb"]]);
  });

  test(`a redo that fails ${how} can be redone again`, async () => {
    const entry = { ...failing("load a.glb", how).entry, undo: () => {} };
    st().record(entry);
    st().undo();
    st().redo();
    await st().pending;
    assert.equal(notice(), "Could not redo: load a.glb. You can try Redo again.");
    assert.deepEqual([labels(st().past), labels(st().future)], [[], ["load a.glb"]]);
  });
}

test("a full history loses nothing by a redo that fails", async () => {
  for (let i = 0; i < VIEWER_HISTORY_LIMIT; i++) st().record(step(`s${i}`));
  const redo = failing("boom", "later").entry.redo;
  useViewerHistoryStore.setState({ future: [{ label: "boom", undo: () => {}, redo }] });
  st().redo();
  await st().pending;
  assert.equal(st().past.length, VIEWER_HISTORY_LIMIT);
  assert.equal(st().past[0].label, "s0");
});

for (const outcome of ["fails", "succeeds"]) {
  test(`a reset during a step that then ${outcome} keeps its entry out`, async () => {
    let end!: () => void;
    const gate = new Promise<void>((resolve, reject) => { end = outcome === "fails" ? () => reject(new Error("load failed")) : resolve; });
    st().record({ label: "a", undo: () => gate, redo: () => {} });
    st().undo();
    st().reset();
    assert.ok(st().applying, "one step at a time, also after a reset");
    end();
    await st().pending;
    assert.deepEqual([st().past, st().future, st().lastApplied, st().applying], [[], [], null, false]);
    assert.equal(notice(), null, "there is nothing to try again");
  });
}

const skipped = {
  undo: "Could not undo again, so this step was skipped: gone. Undo goes on with the earlier steps.",
  redo: "Could not redo again, so this step was skipped: gone. Redo goes on with the later steps.",
};
for (const how of ["at once", "later"] as const) {
  for (const direction of ["undo", "redo"] as const) {
    /** Two steps to take in `direction`, of which the nearer one fails. */
    const withOneThatFails = () => {
      const near = failing("gone", how);
      const stack = [step("beyond"), near.entry];
      useViewerHistoryStore.setState(direction === "undo" ? { past: stack } : { future: stack });
      return near;
    };
    const go = async () => {
      const entry = st()[direction]();
      await st().pending;
      return entry?.label;
    };
    const left = () => labels(direction === "undo" ? st().past : st().future);
    const other = () => labels(direction === "undo" ? st().future : st().past);

    test(`${direction} that fails ${how} twice skips the step, and goes on with the one beyond it`, async () => {
      withOneThatFails();
      await go();
      assert.deepEqual(left(), ["beyond", "gone"]);
      await go();
      assert.equal(notice(), skipped[direction]);
      assert.deepEqual([left(), other()], [["beyond"], []]);
      assert.equal(st().lastApplied, null);
      assert.equal(await go(), "beyond");
      assert.deepEqual([left(), other()], [[], ["beyond"]]);
    });

    test(`${direction} that fails ${how}: a success in between starts the count over`, async () => {
      const near = withOneThatFails();
      await go();
      near.mend();
      await go();
      assert.deepEqual([left(), other()], [["beyond"], ["gone"]]);
      // Taken back, and failing anew.
      const again = { ...near.entry, [direction]: failing("gone", how).entry[direction] };
      useViewerHistoryStore.setState(direction === "undo" ? { past: [again] } : { future: [again] });
      await go();
      assert.deepEqual(left(), ["gone"]);
    });
  }
}

test("another step that succeeds in between starts the count over", async () => {
  const gone = failing("gone", "later").entry;
  st().record(gone);
  st().undo();
  await st().pending;
  st().record(step("hide"));
  st().undo();
  st().undo();
  await st().pending;
  assert.deepEqual(labels(st().past), ["gone"], "a first failure again");
  st().undo();
  await st().pending;
  assert.deepEqual(labels(st().past), []);
  assert.equal(notice(), "Could not undo again, so this step was skipped: gone. There is nothing more to undo.");
});

test("a reset starts the count over, and a failure the other way does not count", async () => {
  const gone = failing("gone", "later").entry;
  st().record(gone);
  st().undo();
  await st().pending;
  st().reset();
  st().record(gone);
  st().undo();
  await st().pending;
  assert.deepEqual(labels(st().past), ["gone"]);
  useViewerHistoryStore.setState({ past: [], future: [gone] });
  st().redo();
  await st().pending;
  assert.deepEqual(labels(st().future), ["gone"]);
});

const clash = (name: string) => new StepProblem(`Another model named ${name} is open: remove it first.`);
const SEVERAL: [string, unknown[], string][] = [
  ["two problems the user can solve", [clash("a.glb"), clash("b.glb")], "Another model named a.glb is open: remove it first. Another model named b.glb is open: remove it first. "],
  ["one of them, and a failure of another kind", [new Error("load failed"), clash("a.glb")], "Another model named a.glb is open: remove it first. "],
  ["the same one twice", [clash("a.glb"), clash("a.glb")], "Another model named a.glb is open: remove it first. "],
  ["three", ["a", "b", "c"].map(clash), "Another model named a is open: remove it first. Another model named b is open: remove it first. There is 1 more problem. "],
  ["many", ["a", "b", "c", "d", "e"].map(clash), "Another model named a is open: remove it first. Another model named b is open: remove it first. There are 3 more problems. "],
  ["none", [new Error("load failed"), new Error("no space")], ""],
];
for (const [what, errors, why] of SEVERAL) {
  test(`a step over several models that fails with ${what}`, async () => {
    st().record({ label: "remove 5 models", undo: () => Promise.reject(new AggregateError(errors, "load failed")), redo: () => {} });
    st().undo();
    await st().pending;
    assert.equal(notice(), `Could not undo: remove 5 models. ${why}You can try Undo again.`);
  });
}
