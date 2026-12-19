import assert from "node:assert/strict";
import { test } from "node:test";

import * as THREE from "three";

import type { FeaSessionHandle } from "../../state/modelSession";
import { useFeaAnimationStore } from "../../state/feaAnimationStore";
import {
  fieldHasResultPointMarkers,
  installResultPointMarkers,
  resultPointMarkers,
  resultPointMarkersShown,
} from "../../utils/scene/fea/resultPointMarkers";
import { feaSession } from "../../utils/scene/fea/streaming/session";
import {
  setFeaResultColorsVisible,
  setFeaResultPointMarkersVisible,
  syncFeaOverlayVisibility,
} from "../../utils/scene/fea/streaming/visibility";

// The result-point markers of a result-point field can be switched off. The switch
// is a flag on the markers, kept across the repaints that rebuild them.

function install(mesh: THREE.Mesh): void {
  installResultPointMarkers(mesh, new Float32Array([0, 0, 0, 1, 0, 0]), new Float32Array(6), new Float32Array(6));
}

function setup(): { mesh: THREE.Mesh; repaints: number[] } {
  const mesh = new THREE.Mesh(new THREE.BufferGeometry(), new THREE.MeshBasicMaterial());
  feaSession.active = { mesh, resultColorsShown: true } as unknown as FeaSessionHandle;
  const repaints: number[] = [];
  useFeaAnimationStore.setState({
    resultColorsVisible: true,
    resultPointMarkersVisible: true,
    applyStep: async (step: number) => {
      repaints.push(step);
    },
  } as never);
  return { mesh, repaints };
}

test("only result-point fields offer the markers toggle", () => {
  assert.equal(fieldHasResultPointMarkers({ support: "result_point" } as never), true);
  assert.equal(fieldHasResultPointMarkers({ support: "line_result_point" } as never), true);
  assert.equal(fieldHasResultPointMarkers({ support: "element_nodal" } as never), false);
  assert.equal(fieldHasResultPointMarkers({} as never), false);
  assert.equal(fieldHasResultPointMarkers(null), false);
});

test("markers show only while result colours show and the user wants them", () => {
  assert.equal(resultPointMarkersShown(true, true), true);
  assert.equal(resultPointMarkersShown(true, false), false);
  assert.equal(resultPointMarkersShown(false, true), false);
});

test("the preference defaults on and survives a scene reset", () => {
  assert.equal(useFeaAnimationStore.getInitialState().resultPointMarkersVisible, true);
  useFeaAnimationStore.getState().setResultPointMarkersVisible(false);
  useFeaAnimationStore.getState().reset();
  assert.equal(useFeaAnimationStore.getState().resultPointMarkersVisible, false);
  useFeaAnimationStore.getState().setResultPointMarkersVisible(true);
});

test("switching the markers off hides them without a repaint", async () => {
  const { mesh, repaints } = setup();
  install(mesh);
  assert.equal(resultPointMarkers(mesh)?.visible, true);
  setFeaResultPointMarkersVisible(false);
  assert.equal(useFeaAnimationStore.getState().resultPointMarkersVisible, false);
  assert.equal(resultPointMarkers(mesh)?.visible, false);
  await new Promise((resolve) => setTimeout(resolve, 5));
  assert.deepEqual(repaints, []);
  setFeaResultPointMarkersVisible(true);
  assert.equal(resultPointMarkers(mesh)?.visible, true);
  feaSession.active = null;
});

test("markers rebuilt by a step or field change stay hidden", () => {
  const { mesh } = setup();
  setFeaResultPointMarkersVisible(false);
  install(mesh);
  assert.equal(resultPointMarkers(mesh)?.visible, false);
  syncFeaOverlayVisibility();
  assert.equal(resultPointMarkers(mesh)?.visible, false);
  setFeaResultPointMarkersVisible(true);
  feaSession.active = null;
});

test("result colours off hides the markers; back on restores the user's choice", () => {
  const { mesh } = setup();
  install(mesh);
  setFeaResultColorsVisible(false);
  assert.equal(resultPointMarkers(mesh)?.visible, false);
  setFeaResultColorsVisible(true);
  assert.equal(resultPointMarkers(mesh)?.visible, true);
  setFeaResultPointMarkersVisible(false);
  setFeaResultColorsVisible(true);
  assert.equal(resultPointMarkers(mesh)?.visible, false);
  setFeaResultPointMarkersVisible(true);
  feaSession.active = null;
});
