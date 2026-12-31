// The mass overlay's COG marker is drawn through the viewport on screen, at the same scene position
// on either one. A viewport that records what it is asked to draw stands in for both kinds.

import assert from "node:assert/strict";
import { test } from "node:test";

import type { OverlayLines, OverlayPoints } from "@/viewport/api/overlayLayer";
import type { ViewportApi } from "@/viewport/api/viewportApi";

const dom = await import("../fixtures/miniDom");
await import("../fixtures/panelRealm");

const React = (await import("react")).default;
const { act } = await import("react");
const { createRoot } = await import("react-dom/client");
const { default: MassOverlayController } = await import("@/layout/MassOverlayController");
const { useMassOverlayStore } = await import("@/state/massStore");
const { useLineageStore } = await import("@/state/lineageStore");
const { setSceneOffset } = await import("@/state/sceneFrameStore");
const { setActiveViewport } = await import("@/viewport/api/viewportApi");

function recordingViewport(kind: "three" | "native") {
  const points: OverlayPoints[] = [];
  const lines: OverlayLines[] = [];
  const viewport = {
    kind,
    modelBounds: () => null,
    selectionCount: () => 0,
    selectionToken: () => null,
    onSelectionChange: () => () => {},
    overlays: () => ({
      addPoints: (p: OverlayPoints) => points.push(p),
      addLines: (l: OverlayLines) => lines.push(l),
      clear: () => {
        points.length = 0;
        lines.length = 0;
      },
      dispose: () => {},
    }),
  } as unknown as ViewportApi;
  return { viewport, points, lines };
}

for (const kind of ["three", "native"] as const) {
  test(`the COG marker is drawn on the ${kind} viewport, moved by the scene offset`, async () => {
    const metadataByName = new Map([["a", { mass: 10, cog: [1, 2, 3], type: "Shape" }]]);
    useLineageStore.setState({ entries: new Map([["g1", { assemblyGuid: "g1", cad: { metadataByName }, fea: [] }]]) } as never);
    useMassOverlayStore.setState({ enabled: true, included: {} });
    setSceneOffset([100, 200, 300]);
    const rec = recordingViewport(kind);
    const withdraw = setActiveViewport(rec.viewport);
    const root = createRoot(dom.container() as unknown as Element);
    try {
      await act(async () => root.render(<MassOverlayController />));

      assert.equal(rec.points.length, 1);
      assert.deepEqual([...rec.points[0].positions], [101, 202, 303]);
      assert.equal(rec.lines.length, 1, "the axis cross");
    } finally {
      await act(async () => root.unmount());
      withdraw();
      setSceneOffset(null);
    }
  });
}
