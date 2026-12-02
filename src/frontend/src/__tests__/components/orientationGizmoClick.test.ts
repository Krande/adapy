// The orientation gizmo's own click handler: `axisClickPayload`, pulled out of `onMouseClick`
// so this is testable without the widget's DOM (a custom element -- see panelRealm's own
// HTMLElement stub). `selectedAxis` is recomputed every render frame from `this.mouse`
// (OrientationGizmo.ts's `update()`) and is null whenever `this.mouse` itself is: before the
// first mousemove ever reaches the gizmo's own canvas, after a mouseout, or on a tap, which
// (unlike a real mouse) can fire "click" with no mousemove ever having set it. A click with
// nothing hovered crashed `onMouseClick` reading `.axis` straight off that null.

import assert from "node:assert/strict";
import { test } from "node:test";
import * as THREE from "three";

await import("../fixtures/panelRealm");

const { axisClickPayload } = await import("@/components/viewer/sceneHelpers/OrientationGizmo");

test("nothing hovered (selectedAxis null): no payload, not a crash", () => {
  assert.equal(axisClickPayload(null), null);
});

test("an axis bubble hovered: its axis and a cloned direction", () => {
  const direction = new THREE.Vector3(1, 0, 0);
  const payload = axisClickPayload({ axis: "x", direction });

  assert.deepEqual(payload, { axis: "x", direction: new THREE.Vector3(1, 0, 0) });
  assert.notEqual(payload!.direction, direction, "a clone, not the live bubble's own vector");
});
