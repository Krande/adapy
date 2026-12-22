// Applying and resetting a property on a mesh without results, on each kind of viewport. The
// three.js-free viewport follows the store's colour switch; the three.js mesh has to be told.

import assert from "node:assert/strict";
import { test } from "node:test";

import * as THREE from "three";

import type { FeaSessionHandle } from "../../state/modelSession";
import type { ViewportApi } from "../../viewport/api/viewportApi";

await import("../fixtures/panelRealm");

const { useFeaAnimationStore } = await import("../../state/feaAnimationStore");
const { useColorStore } = await import("../../state/colorLegendStore");
const { useColorByStore } = await import("../../state/colorByStore");
const { feaSession } = await import("../../utils/scene/fea/streaming/session");
const { setActiveViewport } = await import("../../viewport/api/viewportApi");
const CB = await import("../../utils/scene/colorBy");

for (const kind of ["three", "native"] as const) {
  test(`apply and reset of a property on a mesh without results, on the ${kind} viewport`, async () => {
    const fea = useFeaAnimationStore.getState();
    fea.reset();
    fea.setResultColorsVisible(true);
    fea.setManifest({ fields: [{ name_canonical: "props.material", category: "property" }] } as never);
    const withdraw = setActiveViewport({ kind } as ViewportApi);
    // The three.js viewport has a mesh of its own, painted by the load; the other has none here.
    const material = new THREE.MeshStandardMaterial({ vertexColors: true });
    const geometry = new THREE.BufferGeometry();
    geometry.setAttribute("color", new THREE.BufferAttribute(new Float32Array(9), 3));
    feaSession.active = kind === "three" ? ({ mesh: new THREE.Mesh(geometry, material) } as unknown as FeaSessionHandle) : null;
    const state = () => {
      const s = useFeaAnimationStore.getState();
      return {
        sessionActive: s.sessionActive,
        fieldName: s.fieldName,
        coloured: kind === "three" ? material.vertexColors : s.resultColorsVisible,
        legend: useColorStore.getState().showLegend,
      };
    };
    const off = { sessionActive: false, fieldName: null, coloured: false, legend: false };
    try {
      for (let cycle = 0; cycle < 3; cycle++) {
        await CB.applyColorBy("fea:props.material");
        assert.equal(state().coloured, true, `cycle ${cycle}: applied`);
        // What the loader leaves after painting the property.
        useFeaAnimationStore.getState().setSessionActive(true);
        useFeaAnimationStore.getState().setFieldName("props.material");
        await CB.resetColorBy();
        assert.deepEqual(state(), off, `cycle ${cycle}: reset`);
      }
      // Another mesh arrives: the colours are on again, for what is painted from then on.
      useFeaAnimationStore.getState().setManifest({ fields: [] } as never);
      assert.equal(state().coloured, true, "another manifest");
    } finally {
      useColorByStore.getState().set({ activeId: null, legend: null, previousField: null });
      feaSession.active = null;
      useFeaAnimationStore.getState().reset();
      useFeaAnimationStore.getState().setResultColorsVisible(true);
      withdraw();
    }
  });
}
