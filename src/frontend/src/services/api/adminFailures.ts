// Admin > Issues: the server's own failures (GET /admin/failures).

import { runtime } from "@/runtime/config";

import { authedFetch, jsonOrThrow } from "./client";

/** One failure of the server, however often it happened (``ada.comms.rest.failures``). */
export interface ServerFailure {
  fp: string;
  kind: "route_error" | "server_death" | "server_restarted" | "over_cap";
  /** The route's template, never the path that was asked for. */
  route: string | null;
  method: string | null;
  status: number | null;
  exc_type: string | null;
  frames: string[];
  version: string | null;
  count: number;
  /** How many users met it: about, as nobody is remembered from one day to the next. */
  users: number;
  first_seen: string;
  last_seen: string;
  instance: string | null;
  /** Of a server that died or was restarted: its last memory reading and the requests in progress. */
  rss_kb: number | null;
  in_flight: Record<string, number> | null;
  issue_number: number | null;
  issue_url: string | null;
  /** Why there is no issue; null when there is one. */
  no_issue: string | null;
}

export interface ServerFailures {
  failures: ServerFailure[];
  /** Audit failures that were not posted and are not tried again by themselves. */
  audit_unposted: { old: number; given_up: number };
}

export const adminFailuresApi = {
  async list(): Promise<ServerFailures> {
    const r = await authedFetch(`${runtime.apiBase()}/admin/failures`);
    return jsonOrThrow(r, "adminFailures");
  },
};
