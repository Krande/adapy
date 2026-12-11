// Local-bridge requests the viewer follows ("Open in Abaqus CAE..." exports): each one's form, request
// id, status, log, progress and result, kept here rather than in the dialog so it survives closing
// and re-opening it. A request keeps streaming (long-poll) while its dialog is minimised into the
// toast stack; several can run at once, each with its own toast.

import { create } from "zustand";

import { ApiError } from "@/services/api/client";
import { localBridgeApi, type BridgeRequest } from "@/services/api/localBridge";
import { caeParams, type CaeMode } from "@/services/localBridge/logic";

export interface BridgeTask {
  /** The viewer's own key for it (a request id only exists once it is sent). */
  id: string;
  runId: string;
  mode: CaeMode;
  outputDir: string;
  /** The computer it runs on, as its bridge names it. */
  host: string | null;
  /** True while `localBridgeApi.run` is still in flight (before a requestId is returned). */
  submitting?: boolean;
  requestId: string | null;
  /** The request as last polled: status, events (the log), result. */
  req: BridgeRequest | null;
  /** Why sending or polling it failed, if it did. */
  note: string | null;
  /** In the toast stack instead of its dialog. */
  minimised: boolean;
}

interface BridgeTaskState {
  tasks: Record<string, BridgeTask>;
  /** Show the dialog for a run: its unsent form if one is open, else a new one. */
  open: (runId: string) => string;
  edit: (id: string, patch: Partial<Pick<BridgeTask, "mode" | "outputDir">>) => void;
  /** Send it to a bridge and follow it to its end. */
  submit: (id: string, action: string, clientId?: string, host?: string | null) => Promise<void>;
  minimise: (id: string) => void;
  restore: (id: string) => void;
  /** Close the dialog: a running or in-flight request minimises (it keeps going); otherwise it is dismissed. */
  close: (id: string) => void;
  cancel: (id: string) => Promise<void>;
  dismiss: (id: string) => void;
}

/** Whether a task's request is in flight or sent and not yet finished. */
export function isRunning(t: BridgeTask): boolean {
  return !!t.submitting || (!!t.requestId && !t.req?.final);
}

let seq = 0;
/** Long-poll wait, seconds; retry pause and consecutive-error cap (tests shorten them). */
export const bridgePoll = { waitS: 20, retryMs: 2000, maxFailures: 3 };

function errorStatus(err: unknown): number | null {
  if (err instanceof ApiError) return err.status;
  if (typeof err === "object" && err !== null && "status" in err && typeof (err as { status: unknown }).status === "number") {
    return (err as { status: number }).status;
  }
  return null;
}

export const useBridgeTaskStore = create<BridgeTaskState>((set, get) => {
  const patch = (id: string, p: Partial<BridgeTask>) => {
    const t = get().tasks[id];
    if (t) set({ tasks: { ...get().tasks, [id]: { ...t, ...p } } });
  };

  // Follow one request until it is final, lost (404 / repeated errors), or its task is dismissed.
  const follow = async (id: string, requestId: string) => {
    let after = 0;
    let events: BridgeRequest["events"] = [];
    let failures = 0;
    while (get().tasks[id]?.requestId === requestId) {
      try {
        const r = await localBridgeApi.status(requestId, after, bridgePoll.waitS);
        failures = 0;
        events = events.concat(r.events);
        after = r.next;
        patch(id, { req: { ...r, events }, note: null });
        if (r.final) return;
      } catch (e) {
        const msg = e instanceof Error ? e.message : String(e);
        const is404 = errorStatus(e) === 404;
        failures += 1;
        if (is404 || failures >= bridgePoll.maxFailures) {
          const cur = get().tasks[id];
          if (cur?.requestId === requestId) {
            patch(id, {
              note: msg,
              req: cur.req ? { ...cur.req, status: is404 ? "gone" : "error", final: true } : cur.req,
            });
          }
          return;
        }
        patch(id, { note: msg });
        await new Promise((res) => setTimeout(res, bridgePoll.retryMs));
      }
    }
  };

  return {
    tasks: {},
    open: (runId) => {
      const draft = Object.values(get().tasks).find((t) => t.runId === runId && !t.requestId && !t.submitting);
      const id = draft?.id ?? `cae-${++seq}`;
      if (!draft) {
        set({ tasks: { ...get().tasks, [id]: { id, runId, mode: "with_partitions", outputDir: "", host: null, submitting: false, requestId: null, req: null, note: null, minimised: true } } });
      }
      get().restore(id);
      return id;
    },
    edit: (id, p) => patch(id, p),
    submit: async (id, action, clientId, host = null) => {
      const t = get().tasks[id];
      if (!t || t.requestId || t.submitting) return;
      patch(id, { submitting: true, note: null, host });
      try {
        const r = await localBridgeApi.run(action, caeParams(t.runId, t.mode, t.outputDir), clientId);
        patch(id, { submitting: false, requestId: r.request_id, req: { ...r, events: r.events ?? [] } });
        if (!r.final) void follow(id, r.request_id);
      } catch (e) {
        patch(id, { submitting: false, note: e instanceof Error ? e.message : String(e) });
      }
    },
    minimise: (id) => patch(id, { minimised: true }),
    restore: (id) => {
      // One dialog at a time: any other open one goes to the toast stack (or away, if unsent).
      for (const t of Object.values(get().tasks)) if (t.id !== id && !t.minimised) get().close(t.id);
      patch(id, { minimised: false });
    },
    close: (id) => {
      const t = get().tasks[id];
      if (!t) return;
      if (isRunning(t)) patch(id, { minimised: true });
      else get().dismiss(id);
    },
    cancel: async (id) => {
      const t = get().tasks[id];
      if (!t?.requestId) return;
      try {
        await localBridgeApi.cancel(t.requestId);
      } catch (e) {
        patch(id, { note: e instanceof Error ? e.message : String(e) });
      }
    },
    dismiss: (id) => {
      const { [id]: _gone, ...rest } = get().tasks;
      set({ tasks: rest });
    },
  };
});
