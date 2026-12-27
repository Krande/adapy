// What a report says about the view: which renderer draws it, and on which graphics card.

import assert from "node:assert/strict";
import { afterEach, test } from "node:test";

const { viewFacts } = await import("@/utils/issueReport/viewFacts");
const { captureEnv } = await import("@/utils/issueReport/collectReport");
const { deviceInfo } = await import("@/utils/feedback/recording");
const { describeAdapter, useWebGpuAdapter } = await import("@/viewport/adacpp/rendererModule");
const { setActiveViewport } = await import("@/viewport/api/viewportApi");
const { getViewerRuntime } = await import("@/state/viewerRuntime");

let leave = () => {};
const show = (kind: "native" | "three") => (leave = setActiveViewport({ kind } as unknown as Parameters<typeof setActiveViewport>[0]));
const runtime = () => getViewerRuntime() as unknown as { renderer: { current: unknown } };

afterEach(() => {
  leave();
  runtime().renderer.current = null;
  useWebGpuAdapter.setState(describeAdapter(undefined));
});

test("the native view names the card its renderer got, in the report and in a trace", () => {
  useWebGpuAdapter.setState(describeAdapter({ vendor: "intel", architecture: "gen-11" }));
  show("native");
  assert.deepEqual(viewFacts(), { renderer: "webgpu", gpu: "intel gen-11" });
  const env = captureEnv();
  assert.equal(env.renderer, "webgpu");
  assert.equal(env.gpu, "intel gen-11");
  assert.equal(deviceInfo().gpu_renderer, "intel gen-11");
});

test("the three.js view names the card of its canvas, not the one of an earlier native view", () => {
  useWebGpuAdapter.setState(describeAdapter({ vendor: "intel", architecture: "gen-11" }));
  show("three");
  const name = "ANGLE (Vendor, Card 1 (0x00001234) Direct3D11 vs_5_0 ps_5_0, D3D11)";
  runtime().renderer.current = { getContext: () => ({ getExtension: () => ({ UNMASKED_RENDERER_WEBGL: 7 }), getParameter: (k: number) => (k === 7 ? name : "") }) };
  assert.deepEqual(viewFacts(), { renderer: "three.js", gpu: name });
  runtime().renderer.current = { getContext: () => ({ getExtension: () => null }) };
  assert.deepEqual(viewFacts(), { renderer: "three.js" });
  runtime().renderer.current = { getContext: () => { throw new Error("lost"); } };
  assert.deepEqual(viewFacts(), { renderer: "three.js" });
});

test("nothing is said without a view", () => {
  assert.deepEqual(viewFacts(), {});
  assert.ok(!("gpu_renderer" in deviceInfo()));
});
