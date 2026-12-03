// The "Procedural: <name>" toast of a browser build must end done and leave the toast stack.
//
// runBrowserCompile (state/cellbuilder/jobsSlice.ts) marks the toast done once the model is
// shown, then stores the GLB on the server in the background and updates the toast with the
// stored key. That late update once carried no `status`, and setProceduralToast
// (state/cellbuilder/shared.ts) filled a missing status with "queued": every browser build whose
// upload succeeded put its finished toast back to "queued", where it stayed on screen for good,
// covering whatever sat under it. A status-less patch now updates the toast as it stands, and
// the stored-key update says "done" itself.

import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { test } from "node:test";

await import("../fixtures/panelRealm");

const { setProceduralToast, proceduralToastKey } = await import("@/state/cellbuilder/shared");
const { useConversionStore } = await import("@/state/conversionStore");
const { toastRows } = await import("@/components/conversion/conversionProgress/toastRows");

const jobs = () => useConversionStore.getState().jobs;
const shown = () =>
  toastRows(jobs(), { loadCurrentName: null, currentClaimed: false }).inProgress.map((j) => j.storeKey);

test("a browser build's toast stays done and leaves the stack once its upload is stored", () => {
  const label = "upload-model";
  const key = proceduralToastKey(label);
  // runBrowserCompile's writes, in order.
  setProceduralToast(label, { status: "running", stage: "compiling in browser…", progress: 0, startedAt: 1 });
  setProceduralToast(label, { stage: "installing engine" }); // onLog
  assert.deepEqual(shown(), [key], "listed while it builds");
  setProceduralToast(label, { status: "done", progress: 1, stage: "rendered in browser" });
  assert.deepEqual(shown(), [], "cleared once shown");
  // The background upload is stored: the toast gets the stored key and stays done.
  setProceduralToast(label, {
    status: "done",
    progress: 1,
    stage: "rendered in browser, stored on the server",
    derivedKey: "stored/key.glb",
  });
  assert.equal(jobs()[key].status, "done");
  assert.equal(jobs()[key].derivedKey, "stored/key.glb");
  assert.deepEqual(shown(), [], "still cleared after the upload");
  useConversionStore.getState().clearJob(key);
});

test("a patch without a status never moves the toast's status or progress", () => {
  const label = "stage-only";
  const key = proceduralToastKey(label);
  setProceduralToast(label, { status: "done", progress: 1, stage: "rendered in browser" });
  // The shape the stored-key update had: before the fix this flipped it back to "queued".
  setProceduralToast(label, { stage: "rendered in browser, stored on the server", derivedKey: "k" });
  assert.equal(jobs()[key].status, "done");
  assert.equal(jobs()[key].progress, 1);
  assert.equal(jobs()[key].derivedKey, "k");
  assert.deepEqual(shown(), []);

  // A stage line mid-build keeps it running at its progress (onLog, "exporting in browser…").
  setProceduralToast(label, { status: "running", progress: 0.4, stage: "building" });
  setProceduralToast(label, { stage: "meshing" });
  assert.equal(jobs()[key].status, "running");
  assert.equal(jobs()[key].progress, 0.4);
  assert.equal(jobs()[key].stage, "meshing");
  useConversionStore.getState().clearJob(key);
});

test("a patch that sets a status starts fresh: an earlier error does not linger", () => {
  const label = "rerun";
  const key = proceduralToastKey(label);
  setProceduralToast(label, { status: "error", error: "boom", stage: "browser compile failed" });
  setProceduralToast(label, { status: "running", progress: 0, stage: "compiling in browser…" });
  assert.equal(jobs()[key].error, null);
  assert.equal(jobs()[key].status, "running");
  // With no toast yet, a status-less patch still makes a queued one, as before.
  useConversionStore.getState().clearJob(key);
  setProceduralToast(label, { stage: "waiting" });
  assert.equal(jobs()[key].status, "queued");
  useConversionStore.getState().clearJob(key);
});

test("runBrowserCompile's stored-key update says done itself", () => {
  const src = readFileSync(new URL("../../state/cellbuilder/jobsSlice.ts", import.meta.url), "utf8");
  const start = src.indexOf("const runBrowserCompile = async");
  const b = src.slice(start, src.indexOf("const routeBuild", start));
  assert.ok(start >= 0);
  assert.match(
    b,
    /setProceduralToast\(label, \{\s*status: "done",\s*progress: 1,\s*stage: "rendered in browser, stored on the server",\s*derivedKey: stored\.key,?\s*\}\)/,
  );
});
