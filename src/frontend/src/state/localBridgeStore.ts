// The local bridge as the viewer sees it: the signed-in user's connected computers (polled while
// anything shows the bridge) and their actions. services/localBridge/logic.ts reads it.

import { useEffect } from "react";
import { create } from "zustand";

import { localBridgeApi, type BridgeClient } from "@/services/api/localBridge";

export const BRIDGE_POLL_MS = 5000;

interface LocalBridgeState {
  clients: BridgeClient[] | null;
  error: string | null;
  refresh: () => Promise<void>;
}

export const useLocalBridgeStore = create<LocalBridgeState>((set) => ({
  clients: null,
  error: null,
  refresh: async () => {
    try {
      set({ clients: await localBridgeApi.clients(), error: null });
    } catch (e) {
      set({ clients: null, error: e instanceof Error ? e.message : String(e) });
    }
  },
}));

let watchers = 0;
let timer: number | undefined;

function tick(): void {
  void useLocalBridgeStore.getState().refresh().finally(() => {
    if (watchers > 0) timer = window.setTimeout(tick, BRIDGE_POLL_MS);
  });
}

/** Keep the bridge's clients fresh while the calling component is mounted. */
export function useLocalBridgePolling(): void {
  useEffect(() => {
    watchers += 1;
    if (watchers === 1) tick();
    return () => {
      watchers -= 1;
      if (watchers === 0 && timer !== undefined) {
        window.clearTimeout(timer);
        timer = undefined;
      }
    };
  }, []);
}
