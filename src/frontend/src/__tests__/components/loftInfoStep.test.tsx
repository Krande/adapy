// LoftInfo's station fields (Z/X/Y and Radius/Width/Height) are all lengths, so they step by
// the builder's own grid step, not a fixed 0.1. See fields.tsx's `lengthStep`.

import assert from "node:assert/strict";
import { test } from "node:test";

import type { BuilderCell, BuilderSelection } from "@/state/cellbuilder/types";

await import("../fixtures/panelRealm");

const React = (await import("react")).default;
const { renderToStaticMarkup } = await import("react-dom/server");
const { useCellBuilderStore } = await import("@/state/cellBuilderStore");
const { setServerState } = await import("../fixtures/panelRealm");
const { LoftInfo } = await import("@/components/info_box_selected_object/cellBuilderSelection/LoftInfo");
const { memberToBands } = await import("@/utils/cellbuilder/loft");

const h = React.createElement;

const box = { origin: [0, 0, 0] as [number, number, number], size: [2, 2, 2] as [number, number, number] };
const loftCell: BuilderCell = {
  id: "l1",
  name: "L1",
  kind: "loft",
  loft: {
    member: "M1",
    bay: 0,
    bandCount: 1,
    cellName: "M1_bay0",
    excludeFaces: [],
    stationLoIndex: 0,
    stationHiIndex: 1,
    stationLo: { TYPE: "rectangle", Z: 0, X: 0, Y: 0, WIDTH: 1, HEIGHT: 1 },
    stationHi: { TYPE: "rectangle", Z: 1, X: 0, Y: 0, WIDTH: 1, HEIGHT: 1 },
  },
  ...box,
} as unknown as BuilderCell;
const selection: BuilderSelection = { kind: "cell", cellId: "l1" };

function render() {
  setServerState(useCellBuilderStore, { loftMembers: [{ NAME: "M1", STATIONS: [] }] } as never);
  return renderToStaticMarkup(h(LoftInfo, { cell: loftCell, selection }));
}

test("LoftInfo's station fields step by the grid step when one is set", () => {
  setServerState(useCellBuilderStore, { gridStep: 0.65 } as never);
  const html = render();
  assert.match(html, /step="0\.65"[^>]*value="0"/, "Z station");
  assert.match(html, /step="0\.65"[^>]*value="1"/, "Width/Height station");
});

test("LoftInfo's station fields fall back to 0.1 with gridStep 0 (no snap)", () => {
  setServerState(useCellBuilderStore, { gridStep: 0 } as never);
  const html = render();
  assert.match(html, /step="0\.1"/);
  assert.doesNotMatch(html, /step="0"[^0-9]/);
});

// --- CORNER_RADIUS/SEGMENTS always shown; NAME/INCLUDE/LOFT_AXIS/intersection and the
// structure dropdown gated behind what the SELECTED engine actually advertises -----------------

test("CORNER_RADIUS (rectangle) and SEGMENTS (circle) are shown with no engine profile at all", () => {
  setServerState(useCellBuilderStore, { engines: [], selectedEngine: "adapy-default", groups: [] } as never);
  const html = render(); // rectangle stations (the fixture's stationLo/stationHi)
  assert.match(html, /Corner r/);
  const circleCell: BuilderCell = {
    ...loftCell,
    loft: {
      ...loftCell.loft!,
      stationLo: { TYPE: "circle", Z: 0, X: 0, Y: 0, RADIUS: 1 },
      stationHi: { TYPE: "circle", Z: 1, X: 0, Y: 0, RADIUS: 1 },
    },
  } as unknown as BuilderCell;
  const html2 = renderToStaticMarkup(h(LoftInfo, { cell: circleCell, selection }));
  assert.match(html2, /Segments/);
});

test("NAME/INCLUDE/LOFT_AXIS/intersection and the Structure dropdown stay hidden with no matching engine loft_profile", () => {
  setServerState(useCellBuilderStore, { engines: [], selectedEngine: "adapy-default", groups: [{ name: "Jacket", blueprint: "jacket" }] } as never);
  const html = render();
  assert.doesNotMatch(html, /name="?$|placeholder="name"/);
  assert.doesNotMatch(html, />included</);
  assert.doesNotMatch(html, /Axis/);
  assert.doesNotMatch(html, /intersection/);
  assert.doesNotMatch(html, /Structure/, "supports_grouping is false -- no structure dropdown either");
});

test("NAME/INCLUDE/LOFT_AXIS/intersection and the Structure dropdown appear once the engine advertises them", () => {
  setServerState(useCellBuilderStore, {
    engines: [
      {
        id: "adapy-default",
        slug: "adapy-default",
        name: "adapy-default",
        description: null,
        revision: 1,
        supports_grouping: true,
        loft_profile: { station_types: ["rectangle", "circle", "intersection"], owns_structure: true, honours: ["NAME", "INCLUDE", "LOFT_AXIS"] },
      },
    ],
    selectedEngine: "adapy-default",
    groups: [{ name: "Jacket", blueprint: "jacket" }],
  } as never);
  const html = render();
  assert.match(html, /placeholder="name"/, "NAME field shown");
  assert.match(html, />included</, "station INCLUDE checkbox shown");
  assert.match(html, /Axis/, "LOFT_AXIS select shown");
  assert.match(html, />intersection</, "intersection is a selectable TYPE");
  assert.match(html, /Structure/, "supports_grouping is true -- the structure dropdown shows");
  assert.match(html, />Jacket</);
});

// --- a band edits the RAW STATIONS index, not the included-only band.bay; every station of
// the member is shown (including an excluded one, so it can be re-included); excluding one more
// once only 2 included explicit stations remain is refused ------------------------------------

function withLoftEngine(patch: Record<string, unknown> = {}) {
  setServerState(useCellBuilderStore, {
    engines: [
      {
        id: "adapy-default",
        slug: "adapy-default",
        name: "adapy-default",
        description: null,
        revision: 1,
        supports_grouping: false,
        loft_profile: { station_types: ["rectangle", "circle", "intersection"], owns_structure: true, honours: ["NAME", "INCLUDE", "LOFT_AXIS"] },
      },
    ],
    selectedEngine: "adapy-default",
    groups: [],
    ...patch,
  } as never);
}

test("LoftInfo shows every station of a member once a middle one is excluded, and edits the bay's RAW stations (not band.bay among included stations)", () => {
  // [A, B(excluded), C, D]: with B excluded, memberToBands's first bay sweeps A -> C -- RAW
  // STATIONS indices 0 and 2, not band.bay (0) / band.bay + 1 (1, which is B). Before the fix,
  // editing "this bay's" two stations through band.bay/band.bay+1 would have edited A and B,
  // silently missing C (and B, excluded, has no business being edited as the bay's own "next").
  const member = {
    NAME: "M4",
    STATIONS: [
      { TYPE: "rectangle" as const, Z: 0, X: 0, Y: 0, WIDTH: 1, HEIGHT: 1, NAME: "A" },
      { TYPE: "rectangle" as const, Z: 1, X: 0, Y: 0, WIDTH: 1, HEIGHT: 1, NAME: "B", INCLUDE: false },
      { TYPE: "rectangle" as const, Z: 2, X: 0, Y: 0, WIDTH: 1, HEIGHT: 1, NAME: "C" },
      { TYPE: "rectangle" as const, Z: 3, X: 0, Y: 0, WIDTH: 1, HEIGHT: 1, NAME: "D" },
    ],
  };
  const bands = memberToBands(member);
  assert.equal(bands.length, 2, "A->C and C->D (B excluded, not swept at all)");
  withLoftEngine({ loftMembers: [member] });
  const cell = { id: "l1", name: "L1", kind: "loft", loft: bands[0], ...box } as unknown as BuilderCell;
  const html = renderToStaticMarkup(h(LoftInfo, { cell, selection }));

  // Every station of the member is shown -- not just this bay's two (A, C) -- so B (excluded)
  // can be found and re-included, and D (the other bay's own station) is visible too.
  for (const name of ["A", "B", "C", "D"]) {
    assert.match(html, new RegExp(`placeholder="name"[^>]*value="${name}"`), `station ${name} is shown`);
  }
  // This bay's own two bounding stations are A (RAW index 0) and C (RAW index 2) -- the "Station"
  // row names A, "→ next" names C; B is addressed by neither (the bug would have put B here).
  assert.match(html, /aria-label="Station name"[^>]*value="A"/);
  assert.match(html, /aria-label="→ next name"[^>]*value="C"/);
  // 3 explicit included stations remain (A, C, D) -- well above the 2-station floor -- so NONE
  // of the 4 stations' INCLUDE checkboxes are disabled; B's own can be re-included from here.
  // (Matched by the literal "included" label text right after, to exclude LoftFaces's own
  // per-face EXCLUDE checkboxes, which this band also renders.)
  const includeCheckboxes = html.match(/<input type="checkbox"[^>]*\/>included/g) ?? [];
  assert.equal(includeCheckboxes.length, 4, "one INCLUDE checkbox per station, all 4 shown");
  assert.equal(includeCheckboxes.filter((c) => c.includes("disabled")).length, 0);
});

test("LoftInfo refuses to exclude a station once only 2 included explicit stations would remain (the 2-station case)", () => {
  const member = {
    NAME: "M2",
    STATIONS: [
      { TYPE: "rectangle" as const, Z: 0, X: 0, Y: 0, WIDTH: 1, HEIGHT: 1 },
      { TYPE: "rectangle" as const, Z: 1, X: 0, Y: 0, WIDTH: 1, HEIGHT: 1 },
    ],
  };
  const bands = memberToBands(member);
  assert.equal(bands.length, 1);
  withLoftEngine({ loftMembers: [member] });
  const cell = { id: "l1", name: "L1", kind: "loft", loft: bands[0], ...box } as unknown as BuilderCell;
  const html = renderToStaticMarkup(h(LoftInfo, { cell, selection }));

  // Both of the member's only 2 (included, explicit) stations refuse to be excluded: their
  // INCLUDE checkbox is checked AND disabled -- excluding either would drop below the backend's
  // own >= 2 included explicit stations minimum (TopoLoftMember._station_poly_loops, and now the
  // doc validator too, comms/rest/procedural.py).
  const checkboxTags = html.match(/<input type="checkbox"[^>]*>/g) ?? [];
  const disabledCheckedCheckboxes = checkboxTags.filter((t) => t.includes("checked=") && t.includes("disabled="));
  assert.equal(disabledCheckedCheckboxes.length, 2, "both stations refuse to be excluded");
});
