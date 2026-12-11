// "Open in Abaqus CAE..." minimised into the toast stack: the request keeps streaming while its
// dialog is closed, its toast shows status/progress then the result, "Open" brings the dialog back
// with its log, and Cancel / Dismiss do what they say.
import assert from "node:assert/strict";
import test from "node:test";

import React from "react";
import { renderToStaticMarkup } from "react-dom/server";

import { BRIDGE_TASK_SLOT, BridgeTaskToast, OpenInCaeDialogView } from "@/components/localBridge/LocalBridge";
import { listToastSlots } from "@/layout/toastSlots";
import { ApiError } from "@/services/api/client";
import { localBridgeApi, type BridgeEvent, type BridgeRequest } from "@/services/api/localBridge";
import { bridgePoll, isRunning, useBridgeTaskStore, type BridgeTask } from "@/state/bridgeTaskStore";

bridgePoll.retryMs = 1;

function request(id: string, status: BridgeRequest["status"], events: BridgeEvent[], next: number, extra: Partial<BridgeRequest> = {}): BridgeRequest {
  const final = ["done", "error", "rejected", "cancelled", "gone"].includes(status);
  return { request_id: id, client_id: "c1", action: "vendor.cae.open_partition", params: {}, status, final, events, next, result: null, error: null, ...extra };
}

/** A fake bridge: each status() call waits for the test to push the next reply. */
function fakeBridge() {
  const replies: Array<(r: BridgeRequest) => void> = [];
  const calls = { run: [] as unknown[], cancel: [] as string[], status: 0 };
  localBridgeApi.run = async (action, params, clientId) => {
    calls.run.push({ action, params, clientId });
    return request(`req-${calls.run.length}`, "sent", [], 0);
  };
  localBridgeApi.status = () => {
    calls.status += 1;
    return new Promise((res) => replies.push(res));
  };
  localBridgeApi.cancel = async (id) => {
    calls.cancel.push(id);
  };
  const tick = () => new Promise((r) => setTimeout(r, 5));
  return {
    calls,
    async reply(r: BridgeRequest) {
      while (!replies.length) await tick();
      replies.shift()!(r);
      await tick();
    },
  };
}

const store = () => useBridgeTaskStore.getState();
const task = (id: string): BridgeTask => store().tasks[id];
const noop = () => undefined;
const toast = (t: BridgeTask) => renderToStaticMarkup(<BridgeTaskToast task={t} onOpen={noop} onCancel={noop} onDismiss={noop} />);
const dialog = (t: BridgeTask) =>
  renderToStaticMarkup(<OpenInCaeDialogView task={t} offered={null} onEdit={noop} onSubmit={noop} onMinimise={noop} onCancel={noop} onClose={noop} />);

test("minimise keeps the request streaming; its toast shows status and progress; Open restores the dialog with its log", async () => {
  const bridge = fakeBridge();
  const id = store().open("run-7");
  assert.ok(listToastSlots().some((s) => s.id === BRIDGE_TASK_SLOT), "the slot hosts the dialog");
  store().edit(id, { mode: "input_only", outputDir: " C:/out " });
  await store().submit(id, "vendor.cae.open_partition", "c1", "pc-1");
  assert.deepEqual(bridge.calls.run[0], { action: "vendor.cae.open_partition", params: { run_id: "run-7", mode: "input_only", output_dir: "C:/out" }, clientId: "c1" });
  assert.equal(task(id).requestId, "req-1");
  assert.match(dialog(task(id)), /data-testid="cae-minimise"/);

  store().minimise(id);
  assert.equal(task(id).minimised, true);
  await bridge.reply(request("req-1", "running", [{ at: 1, status: "progress", message: "Downloading", fraction: 0.4 }], 1));
  await bridge.reply(request("req-1", "running", [{ at: 2, status: "progress", message: "Opening CAE", fraction: 0.6 }], 2));
  assert.equal(bridge.calls.status >= 3, true, "still polling while minimised");
  assert.equal(task(id).req!.events.length, 2);

  const html = toast(task(id));
  assert.match(html, /Abaqus CAE export: run-7/);
  assert.match(html, /Running/);
  assert.match(html, /Opening CAE/);
  assert.match(html, /width:60%/);
  assert.match(html, /data-testid="cae-toast-open"/);
  assert.match(html, /data-testid="cae-toast-cancel"/);
  assert.doesNotMatch(html, /cae-toast-dismiss/);

  store().restore(id);
  assert.equal(task(id).minimised, false);
  const d = dialog(task(id));
  assert.match(d, /Downloading/);
  assert.match(d, /Opening CAE/);
  assert.match(d, /value="C:\/out "|value=" C:\/out "/);

  // Close while running minimises rather than dropping it.
  store().close(id);
  assert.equal(task(id).minimised, true);

  await bridge.reply(
    request("req-1", "done", [{ at: 3, status: "done" }], 3, { result: { output_path: "C:/out/run-7.cae", message: "merged 7/8; 1 left whole" } }),
  );
  const done = toast(task(id));
  assert.match(done, /Done/);
  assert.match(done, /merged 7\/8; 1 left whole/);
  assert.match(done, /data-testid="cae-toast-output-path"[^>]*>C:\/out\/run-7.cae</);
  assert.match(done, /data-testid="cae-toast-open"/);
  assert.match(done, /data-testid="cae-toast-dismiss"/);
  assert.doesNotMatch(done, /cae-toast-cancel/);
  assert.doesNotMatch(dialog(task(id)), /cae-minimise/);

  store().dismiss(id);
  assert.equal(task(id), undefined);
  assert.ok(!listToastSlots().some((s) => s.id === BRIDGE_TASK_SLOT), "no tasks, no slot");
});

test("Cancel and failure: a cancelled request ends as failed in its toast; several requests keep their own state", async () => {
  const bridge = fakeBridge();
  const a = store().open("run-a");
  await store().submit(a, "x.cae.open_partition");
  store().minimise(a);
  const b = store().open("run-b");
  assert.notEqual(a, b);
  await store().submit(b, "x.cae.open_partition");
  store().minimise(b);

  await store().cancel(a);
  assert.deepEqual(bridge.calls.cancel, ["req-1"]);
  // Replies go to the polls in the order they were made: a's first, then b's.
  await bridge.reply(request("req-1", "cancelled", [{ at: 1, status: "cancelled" }], 1));
  await bridge.reply(request("req-2", "error", [{ at: 1, status: "error" }], 1, { error: "CAE not found" }));

  const ta = toast(task(a));
  assert.match(ta, /Abaqus CAE export: run-a/);
  assert.match(ta, /text-red-400[^>]*>Cancelled</);
  const tb = toast(task(b));
  assert.match(tb, /Abaqus CAE export: run-b/);
  assert.match(tb, /Failed: CAE not found/);
  assert.match(tb, /cae-toast-dismiss/);

  // Opening one puts the other open dialog (if any) away; both stay until dismissed.
  store().restore(a);
  store().restore(b);
  assert.equal(task(a), undefined, "a finished dialog closed by opening another is dismissed");
  assert.equal(task(b).minimised, false);
  store().close(b);
  assert.deepEqual(store().tasks, {});
});

test("follow() records status errors in note and stops immediately on 404 or after maxFailures", async () => {
  const tick = () => new Promise((r) => setTimeout(r, 10));

  // 1. 404 stops immediately, records error in note, marks request gone/final, and switches toast to Dismiss
  let polls404 = 0;
  localBridgeApi.run = async () => request("req-404", "running", [], 0);
  localBridgeApi.status = async () => {
    polls404 += 1;
    throw new ApiError("localBridge.status failed: 404 Not Found — unknown request", 404);
  };
  const a = store().open("run-404");
  await store().submit(a, "vendor.cae.open_partition", "c1", "pc-1");
  store().minimise(a);
  await tick();
  await tick();
  assert.equal(polls404, 1, "404 must stop polling immediately");
  assert.equal(isRunning(task(a)), false);
  assert.equal(task(a).req?.status, "gone");
  assert.equal(task(a).req?.final, true);
  assert.match(task(a).note ?? "", /404 Not Found/);
  const t404 = toast(task(a));
  assert.match(t404, /404 Not Found/);
  assert.match(t404, /cae-toast-dismiss/);
  assert.doesNotMatch(t404, /cae-toast-cancel/);
  store().dismiss(a);

  // 2. Transient error keeps error in note, clears on recovery, and stops after maxFailures consecutive errors
  let polls = 0;
  localBridgeApi.run = async () => request("req-err", "running", [], 0);
  localBridgeApi.status = async () => {
    polls += 1;
    if (polls === 1) throw new Error("temporary network glitch");
    if (polls === 2) return request("req-err", "running", [{ at: 1, status: "progress", message: "Still going", fraction: 0.5 }], 1);
    throw new Error("bridge unreachable");
  };
  const b = store().open("run-err");
  await store().submit(b, "vendor.cae.open_partition", "c1", "pc-1");
  store().minimise(b);
  for (let i = 0; i < 10 && isRunning(task(b)); i++) await tick();
  assert.equal(polls, 2 + bridgePoll.maxFailures, "stops after maxFailures consecutive failures post-recovery");
  assert.equal(isRunning(task(b)), false);
  assert.equal(task(b).req?.status, "error");
  assert.equal(task(b).req?.final, true);
  assert.equal(task(b).note, "bridge unreachable");
  assert.match(toast(task(b)), /bridge unreachable/);
  assert.match(toast(task(b)), /cae-toast-dismiss/);
  store().dismiss(b);
});

test("closing the dialog while submit is in flight minimises instead of dismissing, then follows and allows cancelling", async () => {
  const tick = () => new Promise((r) => setTimeout(r, 10));
  let resolveRun!: (r: BridgeRequest) => void;
  const cancelled: string[] = [];
  const replies: Array<(r: BridgeRequest) => void> = [];
  localBridgeApi.run = () => new Promise<BridgeRequest>((res) => { resolveRun = res; });
  localBridgeApi.status = () => new Promise<BridgeRequest>((res) => { replies.push(res); });
  localBridgeApi.cancel = async (id) => { cancelled.push(id); };

  const id = store().open("run-inflight");
  const submitting = store().submit(id, "vendor.cae.open_partition", "c1", "pc-1");
  assert.equal(task(id).submitting, true);
  assert.equal(isRunning(task(id)), true);

  // Closing while submit is awaiting run() must minimise, NOT dismiss.
  store().close(id);
  assert.ok(task(id), "in-flight task survives close()");
  assert.equal(task(id).minimised, true);
  assert.match(toast(task(id)), /Sending/);

  // Once run() resolves, the task gains its requestId, starts following, and can be cancelled.
  resolveRun(request("req-inflight", "sent", [], 0));
  await submitting;
  assert.equal(task(id).submitting, false);
  assert.equal(task(id).requestId, "req-inflight");
  assert.equal(isRunning(task(id)), true);
  await tick();
  assert.ok(replies.length >= 1, "follow() started after in-flight run() resolved");

  await store().cancel(id);
  assert.deepEqual(cancelled, ["req-inflight"]);
  replies.shift()!(request("req-inflight", "cancelled", [{ at: 1, status: "cancelled" }], 1));
  await tick();
  assert.equal(isRunning(task(id)), false);
  store().dismiss(id);
});
