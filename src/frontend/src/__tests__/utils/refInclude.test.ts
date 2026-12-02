// Whether a plugin's ref (a load/modification/support box) is taken by the build -- the ref
// analogue of include.test's itemIncludeState coverage, for `refIncludeState`
// (utils/cellbuilder/refInclude.ts).

import assert from "node:assert/strict";
import { test } from "node:test";

import { refIncludeState, setIncludeParents } from "@/utils/cellbuilder/refInclude";
import type { CellGroup } from "@/utils/cellbuilder/groups";
import type { BuilderCell } from "@/state/cellbuilder/types";

const GROUPS: CellGroup[] = [
  { name: "A", blueprint: "steel_stru" }, // included (no `include` key)
  { name: "B", blueprint: "steel_stru", include: false }, // excluded
];

/** A minimal space cell, enough for the `itemCell`/`isItemIncluded` reading `refIncludeState`'s
 *  space check uses -- no scene, no store. */
const spaceCell = (name: string, included: boolean): BuilderCell => ({
  id: `cell:${name}`,
  name,
  kind: "cell",
  origin: [0, 0, 0],
  size: [1, 1, 1],
  params: included ? {} : { INCLUDE: false },
});

test("a ref whose own include is false is excluded, whatever its structure", () => {
  assert.equal(refIncludeState({ include: false, structure: "A" }, GROUPS), "excluded");
  assert.equal(refIncludeState({ include: false, structure: "B" }, GROUPS), "excluded");
  assert.equal(refIncludeState({ include: false }, GROUPS), "excluded");
});

test('"*" and no structure count as included, regardless of any group', () => {
  assert.equal(refIncludeState({ include: true, structure: "*" }, GROUPS), "included");
  assert.equal(refIncludeState({ include: true }, GROUPS), "included");
  // Even with every group excluded, a ref naming none of them in particular is still included.
  const allExcluded: CellGroup[] = [{ name: "A", blueprint: "steel_stru", include: false }];
  assert.equal(refIncludeState({ include: true, structure: "*" }, allExcluded), "included");
});

test("a ref naming an included structure is included", () => {
  assert.equal(refIncludeState({ include: true, structure: "A" }, GROUPS), "included");
});

test("a ref naming an excluded structure is excluded-by-structure", () => {
  assert.equal(refIncludeState({ include: true, structure: "B" }, GROUPS), "excluded-by-structure");
});

test("a ref naming a structure the groups list does not have is included (no group to exclude it)", () => {
  assert.equal(refIncludeState({ include: true, structure: "Nonexistent" }, GROUPS), "included");
});

test("the ref's own exclusion wins over its structure's", () => {
  // Own include false + an included structure -> still excluded, not excluded-by-structure.
  assert.equal(refIncludeState({ include: false, structure: "A" }, GROUPS), "excluded");
});

test("a ref naming a space is included while `cells` is not given -- the structure-only reading", () => {
  assert.equal(refIncludeState({ include: true, space: "S1" }, GROUPS), "included");
});

test("a ref naming an excluded space is excluded-by-space, once `cells` is given", () => {
  const cells = { s1: spaceCell("S1", false) };
  assert.equal(refIncludeState({ include: true, space: "S1" }, GROUPS, cells), "excluded-by-space");
});

test("a ref naming an included space (or one the cells don't have) is included", () => {
  const cells = { s1: spaceCell("S1", true) };
  assert.equal(refIncludeState({ include: true, space: "S1" }, GROUPS, cells), "included");
  assert.equal(refIncludeState({ include: true, space: "Nonexistent" }, GROUPS, cells), "included");
});

test("the ref's own exclusion wins over its space's too", () => {
  const cells = { s1: spaceCell("S1", false) };
  assert.equal(refIncludeState({ include: false, space: "S1" }, GROUPS, cells), "excluded");
});

test("its structure's exclusion is read before its space's -- both report the structure first", () => {
  const cells = { s1: spaceCell("S1", false) };
  assert.equal(refIncludeState({ include: true, structure: "B", space: "S1" }, GROUPS, cells), "excluded-by-structure");
});

test('setIncludeParents: a plugin\'s rule for a reason core does not know -- "excluded-by-parent"', () => {
  // The smallest feature-detectable seam for this: core knows nothing of a "condition" -- it just
  // asks a registered rule, by the ref it is given (its `id`, here), whether some parent it does
  // not understand leaves it out.
  const EXCLUDED_IDS = new Set(["plugin:load-1"]);
  setIncludeParents((ref) => !!ref.id && EXCLUDED_IDS.has(ref.id));
  try {
    assert.equal(refIncludeState({ id: "plugin:load-1", include: true }, GROUPS), "excluded-by-parent");
    assert.equal(refIncludeState({ id: "plugin:load-2", include: true }, GROUPS), "included", "a different ref: the rule says no");
    // Own exclusion and a left-out structure/space are still read first.
    assert.equal(refIncludeState({ id: "plugin:load-1", include: false }, GROUPS), "excluded");
    assert.equal(refIncludeState({ id: "plugin:load-1", include: true, structure: "B" }, GROUPS), "excluded-by-structure");
  } finally {
    setIncludeParents(null);
  }
});

test("setIncludeParents(null) clears the rule -- feature-detectable, so an unset rule excludes nothing", () => {
  setIncludeParents(null);
  assert.equal(refIncludeState({ id: "whatever", include: true }, GROUPS), "included");
  assert.equal(typeof setIncludeParents, "function", "a plugin feature-detects with this");
});
