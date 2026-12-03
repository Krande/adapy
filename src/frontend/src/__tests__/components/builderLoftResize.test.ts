// startLoftResize (the S shortcut's loft-station resize) used to fall back to `cell.loft.bay`
// as if it were a raw `STATIONS` index. `bay` counts only among INCLUDED stations, so once any
// station in the member is excluded it addresses the wrong one -- the fix falls back to
// `cell.loft.stationLoIndex`/`stationHiIndex` instead (see loft.ts's `LoftBand` and
// LoftInfo.tsx, which already edits by these raw indices for the same reason).

import assert from "node:assert/strict";
import { test } from "node:test";

import type { BuilderCell } from "@/state/cellbuilder/types";

await import("../fixtures/panelRealm");

const { useCellBuilderStore } = await import("@/state/cellBuilderStore");
const { memberToBands } = await import("@/utils/cellbuilder/loft");
const { startLoftResize } = await import("@/components/viewer/cellbuilder/insertTools");
import type { CellBuilderScene } from "@/components/viewer/cellbuilder/sceneContext";

/** The handful of scene fields `startLoftResize` + `refreshNumEntry`'s loft-resize branch
 *  actually touch -- everything else about a real `CellBuilderScene` (gizmos, overlays, the
 *  3D viewport) is irrelevant to this keyboard-entry logic. */
function makeCtx(): CellBuilderScene {
  return {
    loftActive: null,
    numEntry: null,
    ghost: { visible: false },
    ringPreview: {
      visible: false,
      geometry: { setAttribute() {}, computeBoundingSphere() {} },
    },
    readout: { visible: false, position: { set() {} } },
    readoutCanvas: {
      getContext: () => ({
        clearRect() {},
        beginPath() {},
        moveTo() {},
        arcTo() {},
        fill() {},
        fillText() {},
        fillStyle: "",
        font: "",
        textAlign: "",
        textBaseline: "",
      }),
    },
    readoutTex: { needsUpdate: false },
    placeFrame: { position: { x: 0, y: 0, z: 0 } },
    container: { position: { x: 0, y: 0, z: 0 } },
  } as unknown as CellBuilderScene;
}

const box = { origin: [0, 0, 0] as [number, number, number], size: [1, 1, 1] as [number, number, number] };

test("startLoftResize falls back to the band's RAW stationLoIndex, not band.bay among included stations", () => {
  // [A, B(excluded), C, D]: memberToBands's SECOND bay sweeps C -> D, raw STATIONS indices 2
  // and 3 -- but its own `bay` is 1 (bays are numbered among the 3 included stations A/C/D).
  // The old code resized `member.STATIONS[cell.loft.bay]` = STATIONS[1] = B: excluded, and not
  // this bay's station at all.
  const member = {
    NAME: "M5",
    STATIONS: [
      { TYPE: "rectangle" as const, Z: 0, X: 0, Y: 0, WIDTH: 1, HEIGHT: 1, NAME: "A" },
      { TYPE: "rectangle" as const, Z: 1, X: 0, Y: 0, WIDTH: 99, HEIGHT: 99, NAME: "B", INCLUDE: false },
      { TYPE: "rectangle" as const, Z: 2, X: 0, Y: 0, WIDTH: 5, HEIGHT: 5, NAME: "C" },
      { TYPE: "rectangle" as const, Z: 3, X: 0, Y: 0, WIDTH: 7, HEIGHT: 7, NAME: "D" },
    ],
  };
  const bands = memberToBands(member);
  assert.equal(bands.length, 2, "A->C and C->D (B excluded, not swept at all)");
  const secondBand = bands[1];
  assert.equal(secondBand.bay, 1, "the second (and last) included bay");
  assert.equal(secondBand.stationLoIndex, 2, "but its lo station is raw index 2 (C)");

  useCellBuilderStore.setState({ loftMembers: [member] } as never);
  const cell = { id: "l2", name: "L2", kind: "loft", loft: secondBand, ...box } as unknown as BuilderCell;
  const ctx = makeCtx();

  const handled = startLoftResize(ctx, cell);
  assert.equal(handled, true);
  assert.ok(ctx.numEntry, "a numeric entry was started");
  assert.equal(ctx.numEntry.kind, "loftResize");
  const entry = ctx.numEntry as { stationIndex: number; defaultVal: number };
  assert.equal(entry.stationIndex, 2, "resizes C (raw index 2), not B (raw index 1)");
  assert.equal(entry.defaultVal, 5, "C's own WIDTH, not B's (99)");
});

test("startLoftResize still honours an active loft station over the band's own lo station", () => {
  const member = {
    NAME: "M6",
    STATIONS: [
      { TYPE: "rectangle" as const, Z: 0, X: 0, Y: 0, WIDTH: 1, HEIGHT: 1, NAME: "A" },
      { TYPE: "rectangle" as const, Z: 1, X: 0, Y: 0, WIDTH: 99, HEIGHT: 99, NAME: "B", INCLUDE: false },
      { TYPE: "rectangle" as const, Z: 2, X: 0, Y: 0, WIDTH: 5, HEIGHT: 5, NAME: "C" },
      { TYPE: "rectangle" as const, Z: 3, X: 0, Y: 0, WIDTH: 7, HEIGHT: 7, NAME: "D" },
    ],
  };
  const bands = memberToBands(member);
  useCellBuilderStore.setState({ loftMembers: [member] } as never);
  const cell = { id: "l2", name: "L2", kind: "loft", loft: bands[1], ...box } as unknown as BuilderCell;
  const ctx = makeCtx();
  ctx.loftActive = { member: "M6", index: 3 }; // D, raw index 3

  startLoftResize(ctx, cell);
  assert.ok(ctx.numEntry);
  const entry = ctx.numEntry as { stationIndex: number; defaultVal: number };
  assert.equal(entry.stationIndex, 3, "an explicit active station wins over the band fallback");
  assert.equal(entry.defaultVal, 7, "D's own WIDTH");
});
