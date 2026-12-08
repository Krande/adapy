// Local-bridge requests the viewer follows ("Open in Abaqus CAE..." exports): each one's form, request
// id, status, log, progress and result, kept here rather than in the dialog so it survives closing
// and re-opening it. A request keeps streaming (long-poll) while its dialog is minimised into the
// toast stack; several can run at once, each with its own toast.

import { create } from "zustand";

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
  requestId: string | null;
  /** The request as last polled: status, events (the log), result. */
  req: BridgeRequest | null;
  /** Why sending it failed, if it did. */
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
  /** Close the dialog: a running request minimises (it keeps going); otherwise it is dismissed. */
  close: (id: string) => void;
  cancel: (id: string) => Promise<void>;
  dismiss: (id: string) => void;
}

/** Whether a task's request is sent and not yet finished. */
export function isRunning(t: BridgeTask): boolean {
  return !!t.requestId && !t.req?.final;
}

let seq = 0;
/** Long-poll wait, seconds; tests shorten the retry pause. */
export const bridgePoll = { waitS: 20, retryMs: 2000 };

export const useBridgeTaskStore = create<BridgeTaskState>((set, get) => {
  const patch = (id: string, p: Partial<BridgeTask>) => {
    const t = get().tasks[id];
    if (t) set({ tasks: { ...get().tasks, [id]: { ...t, ...p } } });
  };

  // Follow one request until it is final or its task is dismissed.
  const follow = async (id: string, requestId: string) => {
    let after = 0;
    let events: BridgeRequest["events"] = [];
    while (get().tasks[id]?.requestId === requestId) {
      try {
        const r = await localBridgeApi.status(requestId, after, bridgePoll.waitS);
        events = events.concat(r.events);
        after = r.next;
        patch(id, { req: { ...r, events } });
        if (r.final) return;
      } catch {
        await new Promise((res) => setTimeout(res, bridgePoll.retryMs));
      }
    }
  };

  return {
    tasks: {},
    open: (runId) => {
      const draft = Object.values(get().tasks).find((t) => t.runId === runId && !t.requestId);
      const id = draft?.id ?? `cae-${++seq}`;
      if (!draft) {
        set({ tasks: { ...get().tasks, [id]: { id, runId, mode: "with_partitions", outputDir: "", host: null, requestId: null, req: null, note: null, minimised: true } } });
      }
      get().restore(id);
      return id;
    },
    edit: (id, p) => patch(id, p),
    submit: async (id, action, clientId, host = null) => {
      const t = get().tasks[id];
      if (!t || t.requestId) return;
      patch(id, { note: null, host });
      try {
        const r = await localBridgeApi.run(action, caeParams(t.runId, t.mode, t.outputDir), clientId);
        patch(id, { requestId: r.request_id, req: { ...r, events: r.events ?? [] } });
        if (!r.final) void follow(id, r.request_id);
      } catch (e) {
        patch(id, { note: e instanceof Error ? e.message : String(e) });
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
