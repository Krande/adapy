// The viewer's side of `/api/local-bridge/...` (src/ada/comms/rest/routes/local_bridge.py): the
// signed-in user's computers connected with `ada client start`, the actions they offer, running one
// and following its progress, and pairing a bridge by the code its terminal shows.

import { runtime } from "@/runtime/config";

import { authedFetch, jsonOrThrow } from "./client";

export interface BridgeAction {
  name: string;
  title: string;
  description: string;
  params_schema: Record<string, unknown>;
}

export interface BridgeClient {
  client_id: string;
  connected_at: number;
  last_seen: number;
  client: { host?: string; platform?: string; adapy?: string };
  actions: BridgeAction[];
}

export type BridgeRequestStatus = "sent" | "awaiting_approval" | "running" | "done" | "error" | "rejected" | "cancelled" | "gone";

export interface BridgeEvent {
  at: number;
  status: string;
  message?: string;
  fraction?: number;
  data?: Record<string, unknown>;
}

export interface BridgeRequest {
  request_id: string;
  client_id: string;
  action: string;
  params: Record<string, unknown>;
  status: BridgeRequestStatus;
  final: boolean;
  events: BridgeEvent[];
  next: number;
  result: { output_path?: string; message?: string; [k: string]: unknown } | null;
  error: string | null;
}

const json = { "Content-Type": "application/json" };

export const localBridgeApi = {
  async clients(): Promise<BridgeClient[]> {
    const r = await jsonOrThrow<{ clients: BridgeClient[] }>(await authedFetch(`${runtime.apiBase()}/local-bridge/clients`), "localBridge.clients");
    return r.clients;
  },
  async run(action: string, params: Record<string, unknown>, clientId?: string): Promise<BridgeRequest> {
    return jsonOrThrow<BridgeRequest>(
      await authedFetch(`${runtime.apiBase()}/local-bridge/requests`, {
        method: "POST",
        headers: json,
        body: JSON.stringify({ action, params, client_id: clientId }),
      }),
      "localBridge.run",
    );
  },
  async status(requestId: string, after: number, waitS: number): Promise<BridgeRequest> {
    const q = new URLSearchParams({ after: String(after), wait_s: String(waitS) });
    return jsonOrThrow<BridgeRequest>(
      await authedFetch(`${runtime.apiBase()}/local-bridge/requests/${encodeURIComponent(requestId)}?${q}`),
      "localBridge.status",
    );
  },
  async cancel(requestId: string): Promise<void> {
    await jsonOrThrow(await authedFetch(`${runtime.apiBase()}/local-bridge/requests/${encodeURIComponent(requestId)}/cancel`, { method: "POST" }), "localBridge.cancel");
  },
  async pair(code: string): Promise<void> {
    await jsonOrThrow(
      await authedFetch(`${runtime.apiBase()}/local-bridge/pair/confirm`, { method: "POST", headers: json, body: JSON.stringify({ code }) }),
      "localBridge.pair",
    );
  },
  async revoke(): Promise<void> {
    await jsonOrThrow(await authedFetch(`${runtime.apiBase()}/local-bridge/revoke`, { method: "POST" }), "localBridge.revoke");
  },
};
