// setCellIncludeRule's own behaviour (utils/cellbuilder/include.ts): keyed by owner, not a single
// global slot -- a different owner's registration must not silently replace another's, the SAME
// owner's later call must still replace its own, and a throwing rule must disable only the owner
// that registered it, never break `itemIncludeState` for every other plugin or cell. The ORDER a
// cell's own flag/structure/space are checked before any rule runs is already covered by
// modelTree.test.ts and componentListTree.test.tsx; this file is about the registry itself.

import assert from "node:assert/strict";
import { test } from "node:test";

import type { BuilderCell } from "@/state/cellbuilder/types";
import { itemIncludeState, setCellIncludeRule } from "@/utils/cellbuilder/include";

const cell = (id: string): BuilderCell => ({
  id,
  name: id,
  kind: "equipment",
  origin: [0, 0, 0],
  size: [1, 1, 1],
  params: {},
});

const pump = cell("pump");
const tank = cell("tank");

test("two different owners' rules coexist: a later, different owner does not replace an earlier one", () => {
  try {
    setCellIncludeRule((c) => c.name === "pump", "pluginA");
    setCellIncludeRule((c) => c.name === "tank", "pluginB");
    assert.equal(itemIncludeState(pump, {}, []), "excluded-by-parent", "pluginA's rule still runs");
    assert.equal(itemIncludeState(tank, {}, []), "excluded-by-parent", "pluginB's rule runs too, not instead");
    assert.equal(itemIncludeState(cell("other"), {}, []), "included", "neither rule names it");
  } finally {
    setCellIncludeRule(null, "pluginA");
    setCellIncludeRule(null, "pluginB");
  }
});

test("the SAME owner's later call replaces its own rule", () => {
  try {
    setCellIncludeRule((c) => c.name === "pump", "pluginA");
    assert.equal(itemIncludeState(pump, {}, []), "excluded-by-parent");
    setCellIncludeRule((c) => c.name === "tank", "pluginA"); // same owner, new rule
    assert.equal(itemIncludeState(pump, {}, []), "included", "the old rule is gone");
    assert.equal(itemIncludeState(tank, {}, []), "excluded-by-parent", "the new one runs instead");
  } finally {
    setCellIncludeRule(null, "pluginA");
  }
});

test("setCellIncludeRule(null, owner) clears only that owner, leaving another's rule running", () => {
  try {
    setCellIncludeRule((c) => c.name === "pump", "pluginA");
    setCellIncludeRule((c) => c.name === "tank", "pluginB");
    setCellIncludeRule(null, "pluginA");
    assert.equal(itemIncludeState(pump, {}, []), "included", "pluginA's rule is cleared");
    assert.equal(itemIncludeState(tank, {}, []), "excluded-by-parent", "pluginB's is untouched");
  } finally {
    setCellIncludeRule(null, "pluginB");
  }
});

test("a throwing rule is disabled for its own owner only, with one console warning -- every other owner and cell keeps working", () => {
  const warnings: unknown[][] = [];
  const realWarn = console.warn;
  console.warn = (...args: unknown[]) => void warnings.push(args);
  try {
    setCellIncludeRule(() => {
      throw new Error("boom");
    }, "broken");
    setCellIncludeRule((c) => c.name === "tank", "healthy");

    // The throwing rule's own cell: caught, not propagated, and the healthy rule still gets a say.
    assert.doesNotThrow(() => itemIncludeState(pump, {}, []));
    assert.equal(itemIncludeState(pump, {}, []), "included", "pump matches neither rule once 'broken' is gone");
    assert.equal(itemIncludeState(tank, {}, []), "excluded-by-parent", "'healthy' never stopped running");
    assert.equal(warnings.length, 1, "exactly one warning, the first time it throws");

    // Disabled for good: a second read of the SAME cell does not throw or warn again.
    itemIncludeState(pump, {}, []);
    assert.equal(warnings.length, 1, "not retried -- the owner stays disabled");
  } finally {
    console.warn = realWarn;
    setCellIncludeRule(null, "broken");
    setCellIncludeRule(null, "healthy");
  }
});

test("owner defaults to a shared slot: an old, owner-less call still behaves as the single global slot once did", () => {
  try {
    setCellIncludeRule((c) => c.name === "pump"); // no owner given
    assert.equal(itemIncludeState(pump, {}, []), "excluded-by-parent");
    setCellIncludeRule((c) => c.name === "tank"); // another owner-less call: replaces the first, as before
    assert.equal(itemIncludeState(pump, {}, []), "included");
    assert.equal(itemIncludeState(tank, {}, []), "excluded-by-parent");
  } finally {
    setCellIncludeRule(null);
  }
});
