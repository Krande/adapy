// Which GPU the WebGPU renderer got, as the Performance options show it. The browser may not honour the
// "high-performance" request (Chrome on Windows ignores it), so this line is how a user tells an
// integrated GPU from a discrete one.

import assert from "node:assert/strict";
import { test } from "node:test";

const { describeAdapter } = await import("@/viewport/adacpp/rendererModule");

test("vendor, architecture and description make one line", () => {
  const d = describeAdapter({ vendor: "nvidia", architecture: "ampere", description: "" });
  assert.equal(d.label, "nvidia ampere");
  assert.equal(d.vendor, "nvidia");
  assert.equal(d.description, null, "an empty description is no description");
  assert.equal(d.fallback, false);
});

test("a browser that withholds the details still names the renderer", () => {
  assert.equal(describeAdapter(undefined).label, "WebGPU");
  assert.equal(describeAdapter({}).label, "WebGPU");
});

test("a software adapter is called out", () => {
  const d = describeAdapter({ vendor: "google", architecture: "swiftshader", isFallbackAdapter: true });
  assert.equal(d.fallback, true);
  assert.equal(d.label, "google swiftshader (software)");
});
