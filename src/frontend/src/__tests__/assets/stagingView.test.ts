import assert from "node:assert/strict";
import { test } from "node:test";

import { discardable, sortStaged, stagedSubject, stagingTotals } from "@/assets/stagingView";
import type { WireStagedGroup } from "@/services/api/assets";

const g = (id: string, cls: WireStagedGroup["class"], size: number, newest = "2026-01-01T00:00:00Z", extra: Partial<WireStagedGroup> = {}): WireStagedGroup => ({
    staging_id: id,
    files: [],
    size,
    class: cls,
    newest,
    ...extra,
});

test("totals per class, in display order, only the classes present", () => {
    const totals = stagingTotals([g("a", "orphaned", 10), g("b", "publishable", 5), g("c", "orphaned", 1), g("d", undefined, 2)]);
    assert.deepEqual(totals, [
        { cls: "publishable", groups: 1, bytes: 5 },
        { cls: "orphaned", groups: 2, bytes: 11 },
        { cls: "unknown", groups: 1, bytes: 2 },
    ]);
});

test("discard offers the orphaned groups only, never publishable or in-use", () => {
    const ids = discardable([g("a", "orphaned", 1), g("b", "publishable", 1), g("c", "in_use", 1)]).map((x) => x.staging_id);
    assert.deepEqual(ids, ["a"]);
});

test("rows: publishable first, newest first within a class; a row names its export", () => {
    const sorted = sortStaged([
        g("o1", "orphaned", 1, "2026-01-02T00:00:00Z"),
        g("p1", "publishable", 1, "2026-01-01T00:00:00Z"),
        g("o2", "orphaned", 1, "2026-01-03T00:00:00Z"),
    ]).map((x) => x.staging_id);
    assert.deepEqual(sorted, ["p1", "o2", "o1"]);
    assert.equal(stagedSubject(g("x", "publishable", 1, undefined, { collection: "ABC", target: "tree" })), "ABC · tree");
    assert.equal(stagedSubject(g("x", "orphaned", 1)), null);
});
