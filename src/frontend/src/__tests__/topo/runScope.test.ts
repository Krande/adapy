// The subset badge: a run over some of the input bodies says so, counted against the bodies the
// full node partitions (the input less the ignored ones); the hover gives the model's count and
// the ignored ones. A whole run shows nothing.

import assert from "node:assert/strict";
import { describe, it } from "node:test";

import { runRow } from "@/components/partition/FeedBar";
import { excludedBodies, runScope, scopeBadge, scopeHover } from "@/utils/partition/runScope";

const subset = { kind: "subset", bodies: ["a", "b"], n_bodies: 8, n_input_bodies: 294 };

describe("runScope", () => {
  it("prefers the algorithm's count with the excludes applied", () => {
    const s = runScope({ scope: { ...subset, n_eligible_bodies: 54 } });
    assert.equal(scopeBadge(s), "Subset: 8 of 54 plates");
    assert.equal(scopeHover(s), "This run partitioned only some of the bodies (294 in the model, 240 ignored)");
    const t = runScope({ scope: { kind: "subset", n_bodies: 8, n_input_bodies: 54, excludes_applied: true } });
    assert.equal(scopeBadge(t), "Subset: 8 of 54 plates");
  });

  it("else takes the run's excludes off the input bodies", () => {
    // Two rules, overlapping by 10 bodies: 240 ignored.
    const excludes = [{ resolved: Array.from({ length: 200 }, (_, i) => `x${i}`) }, { resolved: Array.from({ length: 50 }, (_, i) => `x${i + 190}`) }];
    assert.equal(excludedBodies(excludes), 240);
    const s = runScope({ scope: subset, excludes });
    assert.equal(scopeBadge(s), "Subset: 8 of 54 plates");
    assert.match(scopeHover(s), /294 in the model, 240 ignored/);
    // The run list's count.
    assert.equal(scopeBadge(runScope({ scope: { ...subset, n_excluded: 240 } })), "Subset: 8 of 54 plates");
    // No excludes known: all the input bodies.
    assert.equal(scopeBadge(runScope({ scope: subset })), "Subset: 8 of 294 plates");
  });

  it("a whole run is no subset; without a scope the built bodies against the input's", () => {
    assert.equal(scopeBadge(runScope({ scope: { kind: "all", n_bodies: 54, n_input_bodies: 294, n_eligible_bodies: 54 } })), null);
    assert.equal(scopeBadge(runScope({}, { modelBodies: 3, inputBodies: 10 })), "Subset: 3 of 10 plates");
    assert.equal(scopeBadge(runScope({}, { modelBodies: 10, inputBodies: 10 })), null);
    assert.equal(runScope(null), null);
  });

  it("the picker's row carries it, with the hover", () => {
    const row = runRow({ run_id: "r1", finished_at: "2026-01-01T00:00:00Z", files: [], scope: { kind: "subset", n_bodies: 8, n_input_bodies: 294, n_excluded: 240 } });
    assert.equal(row.subset, "8/54 plates");
    assert.match(row.subsetHover, /240 ignored/);
    assert.equal(runRow({ run_id: "r2", finished_at: "2026-01-01T00:00:00Z", files: [] }).subset, null);
  });
});
