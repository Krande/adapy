// Performance shape check over a ~41k-row synthetic spine: parse, merge,
// hierarchy build, view build and flatten (the expand path), and the view
// re-derived for another mode.
//
// A busy machine must not fail it, so nothing here is compared with a number of
// milliseconds. The real target is sub-100ms for each phase, and the timings are
// printed; what is ASSERTED are two ratios, each between pieces of work done in
// turn in this process:
//
//   cost    against a fixed piece of work of the same kind (maps and arrays of as
//           many rows, built and read). Fails on a constant slowdown.
//   growth  against a spine a quarter the size, worked through four times. Work
//           that is linear in the rows comes out near 1, work that goes with
//           their square near 4, whatever the machine.
//
// CPU TIME, AND THE MEDIAN, NOT THE BEST. With more busy processes than cores the
// clock mostly measures waiting for a turn, and the best of several runs favours
// the shorter piece, which fits into one turn where the longer does not: against
// the reference the same code went from 7 to 19 by the clock's best, and from 6.6
// to 5.9 by the median of CPU time. The pieces of a growth pair are of equal work
// for the same reason.

import assert from "node:assert/strict";
import { test } from "node:test";

import { HIERARCHY_FILENAME, MANIFEST_FILENAME, foldListing } from "../../assets/assetIndex";
import { buildAssetHierarchy, buildAssetView } from "../../assets/assetView";
import { flattenVisible } from "../../assets/hierarchy";
import { EMPTY_FOREST, mergeSpine } from "../../assets/merge";
import { parseHierarchySlice } from "../../assets/projection";
import type { ManifestSummary } from "../../assets/types";
import { BRANCH_COUNT, buildSyntheticSpine, SYNTHETIC_ROOT } from "./synthetic";

const ROUNDS = 5;
/** Rounds on the small spine run first and not counted: the compiler is still at work in them. */
const WARM_UP = 1;
/** How many times smaller the spine is that growth is judged against. */
const SHRINK = 4;

// About halfway (in ratio) between what the code costs now and three times that.
// Now: 5 to 7 for the expand path (by the version of Node), 2 for the mode change.
const EXPAND_COST_BOUND = 11;
const MODE_COST_BOUND = 4;
// Now: 0.8 to 1.6 (a larger spine misses the processor's caches more).
const GROWTH_BOUND = 2.5;
/** This many times past a cost bound is no noise. Looked for on the small spine first, so that a scan
 *  of all rows for each row fails in seconds and not after minutes: there it costs 60 to 180
 *  times the reference, where the code as it is stays below 11. */
const HOPELESS = 3;

const COLL = "plant-a";
const REVISION = "20260825T135553Z";
const K = (s: string, r: string, f: string): string => `assets/${COLL}/${s}/${r}/${f}`;

/** A spine of `branches` branches, published, with a mesh on one leaf of every group. */
function setUp(branches: number) {
  const synthetic = buildSyntheticSpine(branches);
  const manifest = (node: string | null, delivery: "none" | "mesh"): ManifestSummary => ({
    provider: "fixture-lines",
    node,
    delivery,
    producedAt: REVISION,
    hierarchyRevision: null,
    change: null,
  });
  const manifests = new Map<string, ManifestSummary>([
    [`${COLL}/${COLL}/${REVISION}`, manifest(null, "none")],
    [`${COLL}/${SYNTHETIC_ROOT}/${REVISION}`, manifest(SYNTHETIC_ROOT, "none")],
  ]);
  const keys = [
    K(COLL, REVISION, MANIFEST_FILENAME),
    K(COLL, REVISION, HIERARCHY_FILENAME),
    K(SYNTHETIC_ROOT, REVISION, MANIFEST_FILENAME),
    K(SYNTHETIC_ROOT, REVISION, HIERARCHY_FILENAME),
  ];
  for (const leafId of synthetic.sampleLeafIds) {
    keys.push(K(leafId, REVISION, MANIFEST_FILENAME));
    manifests.set(`${COLL}/${leafId}/${REVISION}`, manifest(leafId, "mesh"));
  }
  return { synthetic, index: foldListing(keys, manifests), expanded: new Set<string>([SYNTHETIC_ROOT, ...synthetic.branchIds]) };
}
type Spine = ReturnType<typeof setUp>;

/** CPU milliseconds this process has used. */
function cpuMs(): number {
  const { user, system } = process.cpuUsage();
  return (user + system) / 1000;
}

const PHASES = ["parse", "merge", "hierarchy", "view", "flatten"] as const;

/** What expanding the root costs, phase by phase. */
function expandPath({ synthetic, index, expanded }: Spine) {
  const at = [cpuMs()];
  const slice = parseHierarchySlice(synthetic.wire);
  at.push(cpuMs());
  const forest = mergeSpine(EMPTY_FOREST, slice.nodes, { subject: SYNTHETIC_ROOT, revision: REVISION, root: SYNTHETIC_ROOT });
  at.push(cpuMs());
  const hierarchy = buildAssetHierarchy(forest);
  at.push(cpuMs());
  const view = buildAssetView({ forest, index, collection: COLL, mode: { kind: "latest" }, indexRevisions: [REVISION], hierarchy });
  at.push(cpuMs());
  const rows = flattenVisible(hierarchy, expanded);
  at.push(cpuMs());
  return { slice, forest, hierarchy, view, rows, ms: at[5] - at[0], phases: PHASES.map((_, i) => at[i + 1] - at[i]) };
}

/** A mode-change re-derive: the hierarchy is already built, only resolution
 *  and its downstream passes redo work. */
function changeMode({ index }: Spine, { forest, hierarchy }: Pick<ReturnType<typeof expandPath>, "forest" | "hierarchy">) {
  const t0 = cpuMs();
  const view = buildAssetView({ forest, index, collection: COLL, mode: { kind: "run", revision: REVISION }, indexRevisions: [REVISION], hierarchy });
  return { view, ms: cpuMs() - t0 };
}

/** The fixed work costs are relative to: the same rows indexed by id, bucketed by
 *  parent and read back, with nothing of the code under test in it. */
function reference({ synthetic }: Spine): number {
  const t0 = cpuMs();
  const byId = new Map<string, { id: string; parent: string | null; label: string }>();
  for (const r of synthetic.wire.rows) byId.set(String(r[0]), { id: String(r[0]), parent: r[1] as string | null, label: String(r[2]) });
  const children = new Map<string | null, string[]>();
  for (const [id, n] of byId) {
    const bucket = children.get(n.parent);
    if (bucket) bucket.push(id);
    else children.set(n.parent, [id]);
  }
  const out: { id: string; label: string; kids: number }[] = [];
  for (const id of byId.keys()) out.push({ id, label: byId.get(id)!.label, kids: children.get(id)?.length ?? 0 });
  assert.equal(out.length, synthetic.rowCount);
  return cpuMs() - t0;
}

const sum = (v: readonly number[]) => v.reduce((a, b) => a + b, 0);
const median = (v: readonly number[]) => [...v].sort((a, b) => a - b)[v.length >> 1];
const times = <T,>(n: number, f: () => T): T[] => Array.from({ length: n }, f);

/** One round: every piece once, the reference on both sides of what is judged by it. */
function measure(big: Spine, small: Spine) {
  const before = times(2, () => reference(big));
  const { ms: expand, phases, forest, hierarchy } = expandPath(big);
  const mode = changeMode(big, { forest, hierarchy }).ms;
  const ref = sum([...before, ...times(2, () => reference(big))]) / 4;
  let expandSmall = 0;
  let modeSmall = 0;
  for (let i = 0; i < SHRINK; i++) {
    const s = expandPath(small);
    expandSmall += s.ms;
    modeSmall += changeMode(small, s).ms;
  }
  return { expand, mode, phases, ref, expandCost: expand / ref, modeCost: mode / ref, expandGrowth: expand / expandSmall, modeGrowth: mode / modeSmall };
}

test("a ~41k-row spine parses, merges, builds and flattens at a steady cost per row", () => {
  const big = setUp(BRANCH_COUNT);
  const small = setUp(BRANCH_COUNT / SHRINK);

  const bounded = (what: string, ratio: number, bound: number) =>
    assert.ok(ratio < bound, `${what} is ${ratio.toFixed(2)}, the bound is ${bound}`);
  const glimpse = times(WARM_UP + 2, () => measure(small, small)).slice(WARM_UP);
  const smallExpandCost = Math.min(...glimpse.map((r) => r.expandCost));
  const smallModeCost = Math.min(...glimpse.map((r) => r.modeCost));
  bounded("the expand path's cost against the reference, small spine,", smallExpandCost, HOPELESS * EXPAND_COST_BOUND);
  bounded("the mode change's cost against the reference, small spine,", smallModeCost, HOPELESS * MODE_COST_BOUND);

  // Sanity: the fixture is the shape it claims to be, and both views resolved.
  const { synthetic } = big;
  const once = expandPath(big);
  assert.equal(once.slice.nodes.length, synthetic.rowCount);
  assert.equal(once.forest.nodes.size, synthetic.rowCount);
  assert.ok(once.rows.length >= 1 + synthetic.branchIds.length);
  assert.ok(once.view.hierarchy.order.length === synthetic.rowCount);
  assert.equal(changeMode(big, once).view.summary.coeval, true);
  assert.ok(Math.abs(synthetic.rowCount / small.synthetic.rowCount - SHRINK) < 0.01);

  const rounds = times(ROUNDS, () => measure(big, small));
  const mid = (of: (r: (typeof rounds)[number]) => number) => median(rounds.map(of));
  const expandCost = mid((r) => r.expandCost);
  const modeCost = mid((r) => r.modeCost);
  const expandGrowth = mid((r) => r.expandGrowth);
  const modeGrowth = mid((r) => r.modeGrowth);

  console.log(
    `[assetViewPerf] CPU time, rows=${synthetic.rowCount} ` +
      PHASES.map((p, i) => `${p}=${mid((r) => r.phases[i]).toFixed(2)}ms `).join("") +
      `expand-path-total=${mid((r) => r.expand).toFixed(2)}ms mode-rederive=${mid((r) => r.mode).toFixed(2)}ms ` +
      `reference=${mid((r) => r.ref).toFixed(2)}ms | cost: expand=${expandCost.toFixed(2)} mode=${modeCost.toFixed(2)} ` +
      `(small spine: ${smallExpandCost.toFixed(2)}, ${smallModeCost.toFixed(2)}) ` +
      `growth: expand=${expandGrowth.toFixed(2)} mode=${modeGrowth.toFixed(2)}`,
  );

  bounded("the expand path's cost against the reference", expandCost, EXPAND_COST_BOUND);
  bounded("the mode change's cost against the reference", modeCost, MODE_COST_BOUND);
  bounded(`the expand path's growth over ${SHRINK} times the rows`, expandGrowth, GROWTH_BOUND);
  bounded(`the mode change's growth over ${SHRINK} times the rows`, modeGrowth, GROWTH_BOUND);
});
