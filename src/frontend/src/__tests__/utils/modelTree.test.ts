import assert from "node:assert/strict";
import { test } from "node:test";

import type { BuilderCell } from "@/state/cellbuilder/types";
import type { BuilderRef } from "@/state/cellbuilder/refsSlice";
import type { CellGroup } from "@/utils/cellbuilder/groups";
import { isItemIncluded, itemCell, itemIncludeState, itemStructure, setCellIncludeRule, withInclude } from "@/utils/cellbuilder/include";
import {
  buildModelTree,
  cascadeMark,
  type GroupNode,
  type ModelNode,
} from "@/utils/cellbuilder/modelTree";

// The Model panel's tree over a two-structure model, the way the viewer gets it from
// the workbook: spaces carry STRUCTURE_NAME (the cell's `group`), equipment and
// openings carry SPACE_NAME (and sometimes STRUCTURE_NAME) in their params.

const box = (
  id: string,
  kind: BuilderCell["kind"],
  origin: [number, number, number],
  size: [number, number, number],
  extra: Partial<BuilderCell> = {},
): BuilderCell => ({ id, name: id, kind, origin, size, params: {}, ...extra });

const groups: CellGroup[] = [
  { name: "Topside", blueprint: "steel_stru" },
  { name: "Jacket", blueprint: "jacket", include: false },
];

const cells: Record<string, BuilderCell> = Object.fromEntries(
  [
    box("deckA", "cell", [0, 0, 0], [10, 10, 4], { group: "Topside" }),
    box("deckB", "cell", [10, 0, 0], [10, 10, 4], { group: "Topside" }),
    box("leg", "cell", [0, 0, -30], [4, 4, 30], { group: "Jacket" }),
    box("loose", "cell", [50, 50, 0], [2, 2, 2]),
    // Named into deckA by SPACE_NAME, although it stands over deckB.
    box("pumpA", "equipment", [12, 2, 0], [1, 1, 1], { params: { SPACE_NAME: "deckA", SPACE_LOC: "FLOOR" } }),
    // No SPACE_NAME: placed in deckB by geometry.
    box("tankB", "equipment", [15, 5, 0], [2, 2, 2], { params: {} }),
    // Excluded itself, inside deckA.
    box("doorA", "opening", [2, 0, 0], [1, 0.2, 2], { params: { SPACE_NAME: "deckA", INCLUDE: false } }),
    // STRUCTURE_NAME says Jacket; sits in no space.
    box("clamp", "equipment", [60, 60, 0], [1, 1, 1], { params: { STRUCTURE_NAME: "Jacket" } }),
    // In no structure and in no space.
    box("buoy", "equipment", [-20, -20, 0], [1, 1, 1], { params: {} }),
  ].map((c) => [c.id, c]),
);

const labels = (nodes: ModelNode[]): string[] => nodes.map((n) => (n.type === "item" ? n.cell.id : `${n.label}(${n.itemIds.length})`));
const group = (nodes: ModelNode[], label: string): GroupNode => {
  const g = nodes.find((n) => n.type === "group" && n.label === label);
  assert.ok(g && g.type === "group", `group ${label}`);
  return g;
};

test("include: own flag, structure of each component, and the space it is placed in", () => {
  assert.equal(isItemIncluded(cells.deckA), true);
  assert.equal(isItemIncluded(cells.doorA), false);
  assert.equal(isItemIncluded({ kind: "loft", params: { INCLUDE: false } }), true, "a loft band reads its PARENT MEMBER's flag (loft.included), never its own params");
  assert.equal(
    isItemIncluded({ kind: "loft", params: {}, loft: { included: false } as never }),
    false,
    "...and that flag, when carried on the band, is what actually excludes it",
  );
  assert.deepEqual(withInclude({ X: 1 }, false), { X: 1, INCLUDE: false });
  assert.deepEqual(withInclude({ X: 1, INCLUDE: false }, true), { X: 1 }, "included = no key, as the writer defaults it");

  assert.equal(itemCell(cells.pumpA, cells)?.id, "deckA", "SPACE_NAME wins over geometry");
  assert.equal(itemCell(cells.tankB, cells)?.id, "deckB", "geometry when SPACE_NAME is absent");
  assert.equal(itemCell(cells.clamp, cells), null);
  assert.equal(itemCell(cells.deckA, cells), null);

  assert.equal(itemStructure(cells.deckA, cells, groups), "Topside");
  assert.equal(itemStructure(cells.pumpA, cells, groups), "Topside", "through its space");
  assert.equal(itemStructure(cells.clamp, cells, groups), "Jacket", "its own STRUCTURE_NAME");
  assert.equal(itemStructure(cells.buoy, cells, groups), undefined);
  assert.equal(itemStructure(cells.loose, cells, groups), undefined);
  assert.equal(
    itemStructure({ ...cells.buoy, params: { STRUCTURE_NAME: "Nope" } }, cells, groups),
    undefined,
    "a STRUCTURE_NAME naming no structure counts for nothing",
  );

  assert.equal(itemIncludeState(cells.deckA, cells, groups), "included");
  assert.equal(itemIncludeState(cells.doorA, cells, groups), "excluded");
  assert.equal(itemIncludeState(cells.leg, cells, groups), "excluded-by-structure");
  assert.equal(itemIncludeState(cells.clamp, cells, groups), "excluded-by-structure");
  assert.equal(itemIncludeState({ ...cells.leg, params: { INCLUDE: false } }, cells, groups), "excluded", "its own flag is reported first");
});

test("a plugin's setCellIncludeRule excludes a cell (equipment, an opening, ...) the same way setIncludeParents already excludes a ref", () => {
  try {
    assert.equal(itemIncludeState(cells.pumpA, cells, groups), "included", "unset by default: no cell is excluded this way");

    const excludedNames = new Set(["pumpA"]);
    setCellIncludeRule((cell) => excludedNames.has(cell.name));
    assert.equal(itemIncludeState(cells.pumpA, cells, groups), "excluded-by-parent");
    assert.equal(itemIncludeState(cells.tankB, cells, groups), "included", "a rule excludes by name, not every cell");

    // Checked LAST: a cell's own flag, its structure and its space are reported before the rule
    // ever runs (the same order refIncludeState checks a ref in).
    assert.equal(itemIncludeState(cells.doorA, cells, groups), "excluded", "its own flag first");
    assert.equal(itemIncludeState(cells.leg, cells, groups), "excluded-by-structure", "its structure first");

    setCellIncludeRule(null);
    assert.equal(itemIncludeState(cells.pumpA, cells, groups), "included", "cleared: back to unset");
  } finally {
    setCellIncludeRule(null);
  }
});

test("flat: every component in document order, with its effective state", () => {
  const nodes = buildModelTree("flat", { cells, groups });
  assert.deepEqual(labels(nodes), Object.keys(cells));
  assert.ok(nodes.every((n) => n.type === "item" && n.depth === 0));
  const states = Object.fromEntries(nodes.map((n) => [n.type === "item" ? n.cell.id : "", n.state]));
  assert.equal(states.leg, "excluded-by-structure");
  assert.equal(states.doorA, "excluded");
  assert.equal(states.pumpA, "included");
});

test("the structure tree: structure -> space -> what is placed in it; Unassigned for the rest", () => {
  const nodes = buildModelTree("tree", { cells, groups });
  assert.deepEqual(labels(nodes), ["Topside(5)", "Jacket(2)", "No structure(2)"]);
  const topside = group(nodes, "Topside");
  assert.deepEqual(labels(topside.children), ["deckA(3)", "deckB(2)"]);
  const deckA = group(topside.children, "deckA");
  assert.equal(deckA.kind, "cell");
  assert.equal(deckA.cell?.id, "deckA");
  assert.deepEqual(deckA.itemIds, ["deckA", "pumpA", "doorA"], "the space itself and what is in it");
  assert.deepEqual(labels(deckA.children), ["pumpA", "doorA"]);
  assert.equal(deckA.include, "on", "the space's OWN flag -- not a cascade; the door in it is out but deckA's own INCLUDE is absent");
  assert.ok(deckA.children.every((n) => n.depth === 2));
  const deckB = group(topside.children, "deckB");
  assert.deepEqual(labels(deckB.children), ["tankB"]);
  assert.equal(deckB.include, "on");

  const jacket = group(nodes, "Jacket");
  assert.deepEqual(labels(jacket.children), ["leg(1)", "Unassigned(1)"]);
  const unassigned = group(jacket.children, "Unassigned");
  assert.equal(unassigned.kind, "unassigned");
  assert.deepEqual(labels(unassigned.children), ["clamp"]);
  assert.equal(unassigned.state, "excluded-by-structure");

  const none = group(nodes, "No structure");
  assert.deepEqual(labels(none.children), ["loose(1)", "Unassigned(1)"]);
});

test("with no structure defined the structure layer is left out", () => {
  const plain = Object.fromEntries(
    Object.values(cells)
      .filter((c) => c.id !== "clamp")
      .map((c) => [c.id, { ...c, group: undefined, params: { ...c.params, STRUCTURE_NAME: undefined } }]),
  );
  const tree = buildModelTree("tree", { cells: plain, groups: [] });
  assert.deepEqual(labels(tree), ["deckA(3)", "deckB(2)", "leg(1)", "loose(1)", "Unassigned(1)"]);
  assert.ok(tree.every((n) => n.depth === 0));
});

test("cascade marks: on, off, mixed", () => {
  const on = { kind: "cell" as const, params: {} };
  const off = { kind: "equipment" as const, params: { INCLUDE: false } };
  assert.equal(cascadeMark([on, on]), "on");
  assert.equal(cascadeMark([off, off]), "off");
  assert.equal(cascadeMark([on, off]), "mixed");
  assert.equal(cascadeMark([]), "on");
});

test("a loft band belongs to its member's structure, filed as a PEER of its spaces -- never swept into Unassigned", () => {
  const band = box("riser_bay0", "loft", [0, 0, 0], [1, 1, 5], {
    loft: { member: "riser", bay: 0, bandCount: 1, cellName: "riser_bay0", rings: [[], []], stationLo: { TYPE: "circle" }, stationHi: { TYPE: "circle" }, excludeFaces: [], included: true } as never,
  });
  const members = [{ NAME: "riser", STRUCTURE_NAME: "Jacket" }];
  assert.equal(itemStructure(band, cells, groups, members), "Jacket");
  assert.equal(itemStructure(band, cells, groups, []), undefined);
  const nodes = buildModelTree("tree", { cells: { ...cells, riser_bay0: band }, groups, loftMembers: members });
  const jacket = group(nodes, "Jacket");
  // "The structure row IS the loft": riser_bay0 sits directly under Jacket, a peer of the
  // space "leg" -- "clamp" (an unplaced equipment) is the only one left in "Unassigned".
  assert.deepEqual(labels(jacket.children), ["leg(1)", "riser_bay0", "Unassigned(1)"]);
  assert.deepEqual(labels(group(jacket.children, "Unassigned").children), ["clamp"]);
});

test("a loft-ONLY structure (adapy's loft-* templates: no spaces at all) files under its own group, not Unassigned, once the member's STRUCTURE_NAME names a real group", () => {
  // Mirrors the fix to templates_data/loft-box.json: one loft member, STRUCTURE_NAME = the
  // member's own structure, and a matching top-level `groups` entry -- both were missing before,
  // which left `itemStructure` with nothing to match and bucketed the whole model as Unassigned.
  const band = box("box_bay0", "loft", [0, 0, 0], [5, 5, 5], {
    loft: { member: "Box", bay: 0, bandCount: 1, cellName: "box_bay0", rings: [[], []], stationLo: { TYPE: "rectangle" }, stationHi: { TYPE: "rectangle" }, excludeFaces: [] } as never,
  });
  const boxGroup: CellGroup[] = [{ name: "Box", blueprint: "steel_stru" }];
  const members = [{ NAME: "Box", STRUCTURE_NAME: "Box" }];
  assert.equal(itemStructure(band, { box_bay0: band }, boxGroup, members), "Box", "resolves via its own group");
  assert.equal(itemStructure(band, { box_bay0: band }, [], members), undefined, "and only when that group actually exists -- the bug this pins");
  const nodes = buildModelTree("tree", { cells: { box_bay0: band }, groups: boxGroup, loftMembers: members });
  assert.deepEqual(labels(nodes), ["Box(1)"], "a loft-only model is ONE structure, no 'Unassigned' bucket at all");
});

// Topology Input's per-kind "Show" toggles (kindVisibility.ts): a toggled-off kind stays listed
// in the tree (kindHidden, not removed) -- only the 3D view and picking drop it.

test("kindHidden: false throughout with no kindVisible given at all -- an older caller sees nothing new", () => {
  const flat = buildModelTree("flat", { cells, groups });
  assert.ok(flat.every((n) => n.type === "item" && n.kindHidden === false));
});

test("kindHidden: an item's own cell kind, read off kindVisible -- equipment off leaves spaces/openings alone", () => {
  const flat = buildModelTree("flat", { cells, groups, kindVisible: (key) => key !== "equipment" });
  const byId = Object.fromEntries(flat.filter((n) => n.type === "item").map((n) => [n.cell.id, n]));
  assert.equal(byId.deckA.kindHidden, false, "a space ('cell' kind) is unaffected by equipment's own toggle");
  assert.equal(byId.doorA.kindHidden, false, "an opening likewise");
  assert.equal(byId.pumpA.kindHidden, true, "equipment IS this toggle's own kind");
  assert.equal(byId.tankB.kindHidden, true);
});

test("kindHidden: a space's own GroupNode (kind: 'cell') is gated by the SAME toggle as its item rows", () => {
  const nodes = buildModelTree("tree", { cells, groups, kindVisible: (key) => key !== "cell" });
  const topside = group(nodes, "Topside");
  const deckA = group(topside.children, "deckA");
  assert.equal(deckA.kindHidden, true, "Spaces' own toggle gates the space's GROUP row too, not only loose items");
  // What is PLACED in it keeps its own (different) kind's answer -- "cell" being off never
  // cascades onto equipment/openings sitting inside the space, same independence hide/unhide has.
  const pump = deckA.children.find((n) => n.type === "item" && n.cell.id === "pumpA");
  assert.ok(pump && pump.kindHidden === false, "equipment placed in a kind-hidden space is not itself kind-hidden");
});

test("kindHidden: structure/No-structure/Unassigned rows are never kind-hidden themselves -- they are not an item of any kind", () => {
  const nodes = buildModelTree("tree", { cells, groups, kindVisible: () => false });
  const topside = group(nodes, "Topside");
  assert.equal(topside.kindHidden, false, "a structure row is not itself a toggleable kind");
  // Jacket's own "clamp" (equipment, no space) is the one Unassigned bucket this fixture has.
  const jacket = group(nodes, "Jacket");
  const unassigned = group(jacket.children, "Unassigned");
  assert.equal(unassigned.kindHidden, false);
});

test("kindHidden: a ref reads its PROVIDER's own visibilityKind, never a per-ref override", () => {
  const ref = (key: string, visibilityKind?: {key: string; label: string}): BuilderRef => ({
    id: `p:${key}`, owner: "p", key, name: key, kindLabel: "Load", origin: [0, 0, 0],
    size: [1, 1, 1], include: true, look: "box",
    edit: {move: false, resize: false, rename: false, remove: false}, visibilityKind,
  });
  const refs = [ref("a", {key: "loads", label: "Loads"}), ref("b")];
  const nodes = buildModelTree("flat", {cells: {}, groups: [], refs, kindVisible: (key) => key !== "loads"});
  const trailing = group(nodes, "Other");
  const byId = Object.fromEntries((trailing.refs ?? []).map((n) => [n.ref.id, n]));
  assert.equal(byId["p:a"].kindHidden, true, "opted into 'loads', and 'loads' is off");
  assert.equal(byId["p:b"].kindHidden, false, "no visibilityKind at all: never gated");
});
