// "Load all" picks, per provider, the topmost rows that carry a deliverable claim.
import assert from "node:assert/strict";
import { test } from "node:test";

import { loadAllTargets } from "@/components/asset_browser/assetsTab/loadAll";

/** parent -> children; claims: row -> providers with a solid/ghost claim there. */
function tree(kids: Record<string, string[]>, claims: Record<string, string[]>, providers = ["web3d", "csg"]) {
    return {
        roots: ["P"],
        childrenOf: (id: string) => kids[id] ?? [],
        claimedBy: (id: string) => claims[id] ?? [],
        providers,
    };
}

test("a project without a claim yields its sites, not their children", () => {
    const t = tree(
        { P: ["S1", "S2"], S1: ["A", "B"] },
        { S1: ["web3d"], A: ["web3d"], B: ["web3d"], S2: ["web3d"] },
    );
    assert.deepEqual([...loadAllTargets(t)], [["web3d", ["S1", "S2"]]]);
});

test("each provider gets its own rows; a row claimed by one is still descended for the other", () => {
    const t = tree(
        { P: ["S1", "S2"], S1: ["A"] },
        { S1: ["web3d"], A: ["csg"], S2: ["web3d", "csg"] },
    );
    const out = loadAllTargets(t);
    assert.deepEqual(out.get("web3d"), ["S1", "S2"]);
    assert.deepEqual(out.get("csg"), ["A", "S2"]);
});

test("a claim at the root covers everything below it", () => {
    const t = tree({ P: ["S1"] }, { P: ["web3d"], S1: ["web3d"] });
    assert.deepEqual(loadAllTargets(t).get("web3d"), ["P"]);
});

test("a provider with no claim has no entry", () => {
    const t = tree({ P: ["S1"] }, { S1: ["web3d"] });
    assert.equal(loadAllTargets(t).has("csg"), false);
    assert.equal(loadAllTargets(tree({ P: ["S1"] }, {})).size, 0);
});
