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

test("kindToggles: always includes Spaces/Equipment/Openings even when empty or loft-only", () => {
  const expectedBuiltins = [
    {key: "cell", label: CELL_KIND_LABELS.cell},
    {key: "equipment", label: CELL_KIND_LABELS.equipment},
    {key: "opening", label: CELL_KIND_LABELS.opening},
  ];
  assert.deepEqual(kindToggles({}, []), expectedBuiltins);
  assert.deepEqual(kindToggles({a: box("a", "loft")}, []), expectedBuiltins);
  assert.deepEqual(kindToggles({a: box("a", "cell"), b: box("b", "opening")}, []), expectedBuiltins);
});

test("kindToggles: includes extraKinds (registered providers) and ref kinds, de-duplicated by key", () => {
  const refs = [ref("a", {key: "loads", label: "Loads"}), ref("b", {key: "loads", label: "Loads"}), ref("c")];
  assert.deepEqual(
    kindToggles({}, refs, [{key: "supports", label: "Supports"}, {key: "loads", label: "Loads"}]),
    [
      {key: "cell", label: CELL_KIND_LABELS.cell},
      {key: "equipment", label: CELL_KIND_LABELS.equipment},
      {key: "opening", label: CELL_KIND_LABELS.opening},
      {key: "supports", label: "Supports"},
      {key: "loads", label: "Loads"},
    ],
  );
});
