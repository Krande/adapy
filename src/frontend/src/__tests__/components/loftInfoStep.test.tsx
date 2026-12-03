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
