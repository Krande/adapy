import assert from "node:assert/strict";
import { afterEach, describe, it } from "node:test";

import type { FeaManifest, FeaManifestField } from "@/services/viewerApi";
import { useFeaCompareStore } from "@/state/feaCompareStore";
import { DEFAULT_CONTOUR } from "@/utils/scene/fea/contourScale";
import {
  matchFieldForManifest,
  matchReductionForField,
  matchStepForField,
  renderableFeaFields,
  stepHintFor,
} from "@/utils/scene/fea/feaCrossSolverMatch";
import { localFeaControlActions } from "@/utils/scene/fea/feaControls";
import {
  broadcastFeaSync,
  getActiveFeaViewportController,
  registerFeaViewportController,
  resetFeaViewportRegistryForTests,
  type FeaSyncPayload,
  type FeaViewportController,
  type FeaViewportSnapshot,
} from "@/utils/scene/fea/feaViewportRegistry";

function makeField(overrides: Partial<FeaManifestField>): FeaManifestField {
  return {
    name_canonical: "U",
    name_native: "U",
    category: "displacement",
    support: "nodal",
    kind: "vector3",
    components: ["U1", "U2", "U3"],
    unit: "m",
    n_steps: 2,
    steps: [
      { i: 0, value: 1, label: "Step 1", name: "LC1" },
      { i: 1, value: 2, label: "Step 2", name: "LC2" },
    ],
    scalar_range: { magnitude: [0, 0.01], U1: [-0.005, 0.005] },
    blob: { url: "u.bin", dtype: "float32", byte_order: "little", shape: [2, 10, 3] },
    ...overrides,
  } as FeaManifestField;
}

function makeManifest(fields: FeaManifestField[]): FeaManifest {
  return {
    version: 3,
    mesh: { url: "mesh.glb", n_nodes: 10, n_elements: 4 },
    fields,
  } as unknown as FeaManifest;
}

function makeFakeController(id: string, snap: Partial<FeaViewportSnapshot> = {}) {
  const synced: FeaSyncPayload[] = [];
  const calls: { name: string; args: unknown[] }[] = [];
  const fullSnap: FeaViewportSnapshot = {
    id,
    label: id.toUpperCase(),
    solver: id,
    sourceName: `${id}.rmed`,
    manifest: makeManifest([makeField({})]),
    fieldName: "U",
    reduction: "magnitude",
    stepIndex: 0,
    nSteps: 2,
    range: [0, 1],
    factor: 1,
    period: 2,
    isPlaying: false,
    colormap: "abaqus",
    contour: { ...DEFAULT_CONTOUR },
    warpEnabled: true,
    scaleFactor: 1,
    layer: "top",
    ipReduction: "max_abs",
    nodalAverage: false,
    timeHistory: false,
    autoRange: [0, 1],
    legendRange: [0, 1],
    ...snap,
  };
  const controller: FeaViewportController = {
    id,
    getSnapshot: () => fullSnap,
    selectField: (name) => {
      calls.push({ name: "selectField", args: [name] });
      broadcastFeaSync(id, { fieldName: name });
    },
    setReduction: (r) => {
      calls.push({ name: "setReduction", args: [r] });
      broadcastFeaSync(id, { reduction: r });
    },
    setStep: (i) => {
      calls.push({ name: "setStep", args: [i] });
      broadcastFeaSync(id, { step: { index: i } });
    },
    step: (d) => calls.push({ name: "step", args: [d] }),
    setFactor: (f) => calls.push({ name: "setFactor", args: [f] }),
    setScale: (s) => calls.push({ name: "setScale", args: [s] }),
    setPeriod: (p) => calls.push({ name: "setPeriod", args: [p] }),
    play: () => calls.push({ name: "play", args: [] }),
    pause: () => calls.push({ name: "pause", args: [] }),
    stop: () => calls.push({ name: "stop", args: [] }),
    setColormap: (c) => {
      calls.push({ name: "setColormap", args: [c] });
      broadcastFeaSync(id, { colormap: c });
    },
    setWarp: (on) => calls.push({ name: "setWarp", args: [on] }),
    setLayer: (l) => calls.push({ name: "setLayer", args: [l] }),
    setIpReduction: (r) => calls.push({ name: "setIpReduction", args: [r] }),
    setNodalAverage: (on) => calls.push({ name: "setNodalAverage", args: [on] }),
    setContour: (c) => calls.push({ name: "setContour", args: [c] }),
    resetContourRange: () => calls.push({ name: "resetContourRange", args: [] }),
    applySyncedUpdate: (p) => synced.push(p),
  };
  return { controller, synced, calls };
}

afterEach(() => {
  resetFeaViewportRegistryForTests();
  useFeaCompareStore.setState({
    overlayRuns: [],
    splitPanes: [],
    linkCamera: true,
    syncResults: true,
    activeViewportId: null,
  });
});

describe("feaCrossSolverMatch", () => {
  it("matches displacement and stress fields across Abaqus, Code_Aster, and Sestra", () => {
    const abaqusU = makeField({ name_canonical: "U", name_native: "U", category: "displacement", components: ["U1", "U2", "U3"] });
    const abaqusS = makeField({
      name_canonical: "S",
      name_native: "S",
      category: "stress",
      support: "gauss",
      kind: "tensor",
      components: ["VONMISES", "S11", "S22", "S33", "S12"],
      blob: undefined,
      per_type: [{ elem_type: "C3D20R", n_elements: 4, n_ips: 8, ip_layout: [], url: "s.bin" }] as unknown as FeaManifestField["per_type"],
    });
    const asterManifest = makeManifest([
      makeField({ name_canonical: "DEPL", name_native: "DEPL", category: "displacement", components: ["DX", "DY", "DZ"] }),
      makeField({ name_canonical: "SIEQ_NOEU", name_native: "SIEQ_NOEU", category: "stress", components: ["VMIS", "TRESCA"] }),
    ]);
    const sestraManifest = makeManifest([
      makeField({ name_canonical: "DISP", name_native: "R-DISPL", category: "displacement", components: ["TX", "TY", "TZ"] }),
      makeField({ name_canonical: "G-STRESS", name_native: "G-STRESS", category: "stress", components: ["SIGVM", "SXX", "SYY"] }),
    ]);

    assert.deepEqual(
      renderableFeaFields(makeManifest([abaqusU, abaqusS])).map((f) => f.name_canonical),
      ["U", "S"],
    );

    const asterDisp = matchFieldForManifest(asterManifest, abaqusU);
    assert.equal(asterDisp?.name_canonical, "DEPL");
    assert.equal(matchReductionForField(asterDisp!, "U1"), "DX");
    assert.equal(matchReductionForField(asterDisp!, "magnitude"), "magnitude");

    const sestraDisp = matchFieldForManifest(sestraManifest, abaqusU);
    assert.equal(sestraDisp?.name_canonical, "DISP");
    assert.equal(matchReductionForField(sestraDisp!, "U3"), "TZ");

    const asterStress = matchFieldForManifest(asterManifest, abaqusS);
    assert.equal(asterStress?.name_canonical, "SIEQ_NOEU");
    assert.equal(matchReductionForField(asterStress!, "VONMISES"), "VMIS");

    const sestraStress = matchFieldForManifest(sestraManifest, abaqusS);
    assert.equal(sestraStress?.name_canonical, "G-STRESS");
    assert.equal(matchReductionForField(sestraStress!, "VONMISES"), "SIGVM");
    assert.equal(matchReductionForField(sestraStress!, "S11"), "SXX");
  });

  it("matches analysis steps by case name, numeric value, or clamped index", () => {
    const srcField = makeField({
      n_steps: 3,
      steps: [
        { i: 0, value: 10, label: "Case 10", name: "WIND_X" },
        { i: 1, value: 20, label: "Case 20", name: "GRAVITY" },
        { i: 2, value: 30, label: "Case 30", name: "LIVE_LOAD" },
      ],
    });
    const srcManifest = makeManifest([srcField]);

    // Target has steps in a different order (GRAVITY is index 0)
    const dstField = makeField({
      n_steps: 2,
      steps: [
        { i: 0, value: 20, label: "LC 20", name: "gravity" },
        { i: 1, value: 10, label: "LC 10", name: "wind_x" },
      ],
    });
    const dstManifest = makeManifest([dstField]);

    assert.equal(matchStepForField(dstManifest, dstField, stepHintFor(srcManifest, srcField, 1)), 0);
    assert.equal(matchStepForField(dstManifest, dstField, stepHintFor(srcManifest, srcField, 0)), 1);
    // Unmatched name/value falls back to clamped index
    assert.equal(matchStepForField(dstManifest, dstField, stepHintFor(srcManifest, srcField, 2)), 1);
  });
});

describe("feaViewportRegistry & active viewport routing", () => {
  it("routes surrounding FEA controls to the last-clicked viewport and broadcasts when syncResults is on", () => {
    const abaqus = makeFakeController("abaqus");
    const sestra = makeFakeController("sestra");
    registerFeaViewportController("abaqus", abaqus.controller);
    registerFeaViewportController("sestra", sestra.controller);

    // Click inside Abaqus pane -> active viewport becomes Abaqus
    useFeaCompareStore.getState().setActiveViewportId("abaqus");
    assert.equal(getActiveFeaViewportController()?.id, "abaqus");

    localFeaControlActions.setStep(1);
    localFeaControlActions.setColormap("viridis");
    assert.deepEqual(abaqus.calls, [
      { name: "setStep", args: [1] },
      { name: "setColormap", args: ["viridis"] },
    ]);
    // Sestra receives both synced updates (and Abaqus never receives its own broadcast)
    assert.equal(abaqus.synced.length, 0);
    assert.equal(sestra.synced.length, 2);
    assert.equal(sestra.synced[0].step?.index, 1);
    assert.equal(sestra.synced[1].colormap, "viridis");

    // Disable syncResults -> changes on Abaqus stay local to Abaqus
    useFeaCompareStore.getState().setSyncResults(false);
    localFeaControlActions.setStep(0);
    assert.equal(sestra.synced.length, 2);
  });

  it("resets activeViewportId to null when the active split pane is closed", () => {
    const store = useFeaCompareStore.getState();
    store.addSplitPane({ id: "p1", kind: "result", label: "SESTRA", solver: "sestra", resultKey: "a.sin", scope: "shared" });
    store.setActiveViewportId("p1");
    assert.equal(useFeaCompareStore.getState().activeViewportId, "p1");

    useFeaCompareStore.getState().removeSplitPane("p1");
    assert.equal(useFeaCompareStore.getState().activeViewportId, null);
  });
});
