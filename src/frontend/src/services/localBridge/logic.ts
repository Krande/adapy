// The local bridge's pure logic: the command that turns it on, whether an action may be offered,
// and how a request's events read. The components (components/localBridge) only render these.

import type { BridgeAction, BridgeClient, BridgeEvent, BridgeRequest } from "@/services/api/localBridge";

/** The action "Open in Abaqus CAE" runs: any advertised action named `<package>.cae.open_partition`
 *  (a name starting with "." matches by suffix; the CAE tooling's package registers it). */
export const CAE_OPEN_PARTITION = ".cae.open_partition";

/** `want` is an exact action name, or a ".suffix" any action name may end with. */
export function matchesAction(name: string, want: string): boolean {
  return want.startsWith(".") ? name.endsWith(want) : name === want;
}

export type CaeMode = "input_only" | "with_partitions";

/** This studio's base URL as the bridge needs it: the API's origin (`apiBase` may be absolute or
 *  relative to the page) plus any path prefix in front of `/api`, without a trailing slash. */
export function studioUrl(pageUrl: string, apiBase: string): string {
  const url = new URL(apiBase || "/api", pageUrl);
  const path = url.pathname.replace(/\/+$/, "").replace(/\/api$/, "");
  return `${url.origin}${path}`;
}

/** The command that starts the bridge for this studio. */
export function bridgeCommand(studio: string): string {
  return `ada client start --studio ${studio}`;
}

/** The action `name` as the first connected client advertising it offers it, or null. */
export function findAction(clients: BridgeClient[] | null, name: string): { client: BridgeClient; action: BridgeAction } | null {
  for (const client of clients ?? []) {
    const action = client.actions.find((a) => matchesAction(a.name, name));
    if (action) return { client, action };
  }
  return null;
}

export type BridgeState = "unknown" | "unavailable" | "none" | "connected";

/** Where the bridge stands: still asking (`unknown`), the studio has no bridge routes
 *  (`unavailable`), no computer connected (`none`), or at least one (`connected`). */
export function bridgeState(clients: BridgeClient[] | null, error: string | null): BridgeState {
  if (error) return "unavailable";
  if (clients === null) return "unknown";
  return clients.length ? "connected" : "none";
}

export interface Enablement {
  enabled: boolean;
  /** Why not, for a tooltip; null when enabled. */
  reason: string | null;
  /** Show the "start the bridge" prompt instead of the action. */
  needsBridge: boolean;
}

/** May "run `name`" be offered: a client must be connected and advertise it, and the extra
 *  `precondition` (e.g. a partition run is open) must hold. */
export function actionEnablement(clients: BridgeClient[] | null, error: string | null, name: string, precondition: string | null = null): Enablement {
  const state = bridgeState(clients, error);
  if (state === "unknown") return { enabled: false, reason: "Checking for a local bridge...", needsBridge: false };
  if (state === "unavailable") return { enabled: false, reason: "This studio has no local bridge", needsBridge: false };
  if (state === "none") return { enabled: false, reason: "No local bridge connected", needsBridge: true };
  if (!findAction(clients, name)) {
    return { enabled: false, reason: `Your connected computer does not offer ${name.startsWith(".") ? `*${name}` : name} (is the package that provides it installed?)`, needsBridge: false };
  }
  if (precondition) return { enabled: false, reason: precondition, needsBridge: false };
  return { enabled: true, reason: null, needsBridge: false };
}

/** The params "Open in Abaqus CAE" sends (studio_url is the bridge's to fill in). */
export function caeParams(runId: string, mode: CaeMode, outputDir: string): Record<string, unknown> {
  const p: Record<string, unknown> = { run_id: runId, mode };
  if (outputDir.trim()) p.output_dir = outputDir.trim();
  return p;
}

const STATUS_TEXT: Record<string, string> = {
  sent: "Sent to your computer",
  awaiting_approval: "Waiting for approval in the terminal",
  running: "Running",
  done: "Done",
  error: "Failed",
  rejected: "Refused on your computer",
  cancelled: "Cancelled",
  gone: "Your computer disconnected",
};

export function statusText(req: Pick<BridgeRequest, "status" | "error">): string {
  const base = STATUS_TEXT[req.status] ?? req.status;
  return req.error && req.status !== "done" ? `${base}: ${req.error}` : base;
}

/** The status lines a request's events read as. */
export function eventLines(events: BridgeEvent[]): string[] {
  return events.map((e) => e.message ?? STATUS_TEXT[e.status] ?? e.status).filter(Boolean);
}

/** The newest progress fraction, or null. */
export function lastFraction(events: BridgeEvent[]): number | null {
  for (let i = events.length - 1; i >= 0; i--) if (typeof events[i].fraction === "number") return events[i].fraction!;
  return null;
}
