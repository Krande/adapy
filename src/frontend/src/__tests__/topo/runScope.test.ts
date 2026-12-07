// The subset badge: a run over some of the input bodies says so (report.json `scope`), else the
// bodies it built against the input bodies; a whole run shows nothing.

import assert from "node:assert/strict";
import { describe, it } from "node:test";

import { runRow } from "@/components/partition/FeedBar";
import { runScope, scopeBadge } from "@/utils/partition/runScope";

describe("runScope", () => {
  it("reads the report's scope", () => {
    const s = runScope({ scope: { kind: "subset", bodies: ["a", "b"], n_bodies: 8, n_input_bodies: 294 } });
    assert.deepEqual(s, { subset: true, n: 8, of: 294 });
    assert.equal(scopeBadge(s), "Subset: 8 of 294 plates");
  });

  it("a whole run is no subset; without a scope the built bodies against the input's", () => {
    assert.equal(scopeBadge(runScope({ scope: { kind: "all", n_bodies: 294, n_input_bodies: 294 } })), null);
    assert.equal(scopeBadge(runScope({}, { modelBodies: 3, inputBodies: 10 })), "Subset: 3 of 10 plates");
    assert.equal(scopeBadge(runScope({}, { modelBodies: 10, inputBodies: 10 })), null);
    assert.equal(runScope(null), null);
  });

  it("the picker's row carries it", () => {
    const row = runRow({ run_id: "r1", finished_at: "2026-01-01T00:00:00Z", files: [], scope: { kind: "subset", n_bodies: 8, n_input_bodies: 294 } });
    assert.equal(row.subset, "8/294 plates");
    assert.equal(runRow({ run_id: "r2", finished_at: "2026-01-01T00:00:00Z", files: [] }).subset, null);
  });
});
