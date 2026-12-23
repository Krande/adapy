import assert from "node:assert/strict";
import {test} from "node:test";

import type {BuilderCell} from "@/state/cellbuilder/types";
import type {BuilderRef} from "@/state/cellbuilder/refsSlice";
import {CELL_KIND_LABELS, cellKindKey, isKindVisible, kindToggles, refKindKey} from "@/utils/cellbuilder/kindVisibility";

const box = (id: string, kind: BuilderCell["kind"]): BuilderCell => ({
  id,
  name: id,
  kind,
  origin: [0, 0, 0],
  size: [1, 1, 1],
  params: {},
});

const ref = (key: string, visibilityKind?: {key: string; label: string}): BuilderRef => ({
  id: `p:${key}`,
  owner: "p",
  key,
  name: key,
  kindLabel: "Load",
  origin: [0, 0, 0],
  size: [1, 1, 1],
  include: true,
  look: "box",
  edit: {move: false, resize: false, rename: false, remove: false},
  visibilityKind,
});

test("cellKindKey: a cell/equipment/opening's own kind, null for a loft band (no toggle covers it)", () => {
  assert.equal(cellKindKey(box("a", "cell")), "cell");
  assert.equal(cellKindKey(box("b", "equipment")), "equipment");
  assert.equal(cellKindKey(box("c", "opening")), "opening");
  assert.equal(cellKindKey(box("d", "loft")), null);
});

test("refKindKey: the ref's own provider-given visibilityKind, null when its provider never opted in", () => {
  assert.equal(refKindKey(ref("a", {key: "loads", label: "Loads"})), "loads");
  assert.equal(refKindKey(ref("b")), null);
});

test("isKindVisible: on by default (no entry at all), on for null (no toggle to ask), off only when explicitly false", () => {
  assert.equal(isKindVisible({}, "equipment"), true, "never toggled: on");
  assert.equal(isKindVisible({equipment: false}, "equipment"), false);
  assert.equal(isKindVisible({equipment: false}, "opening"), true, "a DIFFERENT kind's own entry never leaks");
  assert.equal(isKindVisible({equipment: false}, null), true, "null (no toggle covers this item) is always visible");
});

const BUILTIN = [
  {key: "cell", label: "Spaces"},
  {key: "equipment", label: "Equipment"},
  {key: "opening", label: "Openings"},
];
const ROWS = {key: "rows", label: "Rows"};
const MARKS = {key: "marks", label: "Marks"};

test("kindToggles: Spaces, Equipment, Openings always, in that order, whatever the model has", () => {
  assert.deepEqual(kindToggles({}, []), BUILTIN, "an empty model");
  assert.deepEqual(kindToggles({a: box("a", "loft")}, []), BUILTIN, "a loft has no toggle of its own");
  assert.deepEqual(kindToggles({a: box("a", "opening"), b: box("b", "cell")}, []), BUILTIN);
});

test("kindToggles: a registered kind is listed without any ref of it", () => {
  assert.deepEqual(kindToggles({}, [], [ROWS, MARKS]), [...BUILTIN, ROWS, MARKS]);
});

test("kindToggles: registered kinds in their order, then any other kind the refs carry, each key once", () => {
  const other = {key: "other", label: "Other"};
  const refs = [ref("a", other), ref("b", MARKS), ref("c", other), ref("d")];
  assert.deepEqual(kindToggles({}, refs, [ROWS, MARKS]), [...BUILTIN, ROWS, MARKS, other]);
  assert.deepEqual(kindToggles({}, refs), [...BUILTIN, other, MARKS], "the two-argument form");
});

test("kindToggles: a key shared by two providers, or with a built-in kind, is one toggle under its first label", () => {
  assert.deepEqual(kindToggles({}, [], [ROWS, {key: "rows", label: "Rows again"}, {key: "cell", label: "Mine"}]), [...BUILTIN, ROWS]);
});
