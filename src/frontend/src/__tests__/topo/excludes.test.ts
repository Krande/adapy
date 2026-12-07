// Ignored input bodies (the feed's excludes.json): matching by name and prefix, the change the UI
// sends (only its own entries), entries no body matches, and the run state a body shows.
// Synthetic names only.
import assert from "node:assert/strict";
import { describe, it } from "node:test";

import {
  applyChange,
  bodyRunState,
  entryFor,
  ignoreChange,
  isIgnored,
  parseExcludes,
  unignoreChange,
  unmatchedEntries,
  type ExcludeEntry,
} from "@/utils/partition/excludes";

const entries: ExcludeEntry[] = [
  { match: "name", value: "plate_a", reason: "a lug", added_by: "ui" },
  { match: "prefix", value: "stiff_", reason: "stiffeners", added_by: "algo" },
  { match: "cell_locator", value: [0.1, 0.2, 0.3], reason: "a sliver", added_by: "algo" },
];

describe("ignored bodies", () => {
  it("match a body by exact name, else by prefix; a cell locator matches no body", () => {
    assert.equal(entryFor(entries, "plate_a")?.match, "name");
    assert.equal(entryFor(entries, "stiff_3")?.match, "prefix");
    assert.equal(isIgnored(entries, "plate_b"), false);
    assert.deepEqual(unmatchedEntries(entries, ["plate_a", "stiff_3"]).map((e) => e.match), ["cell_locator"]);
    assert.deepEqual(unmatchedEntries(entries, ["plate_b"]).map((e) => e.match), ["name", "prefix", "cell_locator"]);
  });

  it("the UI adds only what is not ignored yet, and removes only the entries that ignore the bodies", () => {
    assert.deepEqual(ignoreChange(entries, ["plate_a", "plate_b", "stiff_9"], "why"), { upsert: [{ match: "name", value: "plate_b", reason: "why" }], remove: [] });
    assert.deepEqual(unignoreChange(entries, ["plate_a", "stiff_1", "stiff_2", "plate_z"]), {
      upsert: [],
      remove: [
        { match: "name", value: "plate_a" },
        { match: "prefix", value: "stiff_" },
      ],
    });
    const after = applyChange(entries, { upsert: [{ match: "name", value: "plate_a", reason: "edited" }, { match: "name", value: "plate_c", reason: "" }], remove: [{ match: "prefix", value: "stiff_" }] }, "me");
    assert.deepEqual(after.map((e) => [e.match, e.value, e.reason, e.added_by]), [
      ["name", "plate_a", "edited", "ui"],
      ["cell_locator", [0.1, 0.2, 0.3], "a sliver", "algo"],
      ["name", "plate_c", "", "me"],
    ]);
  });

  it("a body shows what the run did with it, or that it waits for the next run", () => {
    const report = [{ name: "plate_x", status: "excluded", reason: "in excludes.json" }, { name: "plate_y", status: "dropped", reason: "too thin" }, { name: "plate_a", status: "kept" }];
    assert.equal(bodyRunState("plate_x", entries, report), "excluded: in excludes.json");
    assert.equal(bodyRunState("plate_y", entries, report), "dropped: too thin");
    assert.equal(bodyRunState("plate_a", entries, report), "ignored, pending next run");
    assert.equal(bodyRunState("plate_q", entries, report), null);
  });

  it("reads the stored document leniently", () => {
    assert.deepEqual(parseExcludes(null).entries, []);
    const doc = parseExcludes({ schema: "ada.hexpipe/excludes@1", entries: [{ match: "name", value: "p" }, { match: "glob", value: "x" }, 7] });
    assert.deepEqual(doc.entries, [{ match: "name", value: "p", reason: "" }]);
  });
});
