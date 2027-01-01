// Shared plumbing for every domain module under services/api/: the fetch
// wrapper (auth header, 401 refresh-then-retry, IdP bounce), the error type
// every method throws, and a couple of small building blocks reused by more
// than one domain (folder-move grouping, query-string assembly).
//
// Pure module — no React, no zustand. Domain modules import only from here
// (plus whatever backend-shaped types they need); callers compose with
// stores via the aggregating facade in services/viewerApi.ts.

import {
  getAccessToken,
  isAuthEnabled,
  isCompletingSignIn,
  refreshAccessToken,
  signIn,
} from "@/services/auth/oidc";

// Known-good target formats keep autocomplete on the call sites that
// hardcode a value (the GLB auto-convert path on upload, etc.), while
// the ``(string & {})`` trailer keeps the type open for whatever new
// targets the worker matrix advertises (.stl, .obj, .step, …) without
// each new pair needing a frontend release.
export type TargetFormat = "glb" | "ifc" | "xml" | (string & {});

export type ConvertStatus =
  | "queued"
  | "running"
  | "done"
  | "error"
  | "cancelled";

/** Wire-format scope identifier, one of: "shared", "user:me",
 *  "project:<id>". `user:me` is resolved server-side to the caller's
 *  sub so URLs are user-agnostic. */
export type ScopeUrl = string;

/** Group keys under ``oldFolder`` by their parent path relative to it,
 * mapping each group to its ``<newFolder>/<relative_parent>`` move
 * destination. Shared by the user and admin folder rename/move flows —
 * the move endpoint flattens inputs into one target folder, so a single
 * batch call would lose the folder's internal structure. */
export function groupKeysByRelativeParent(
  oldFolder: string,
  newFolder: string,
  allKeys: string[],
): Map<string, string[]> {
  const oldTrimmed = oldFolder.replace(/^\/+|\/+$/g, "");
  const newTrimmed = newFolder.replace(/^\/+|\/+$/g, "");
  const prefix = oldTrimmed + "/";
  const groups = new Map<string, string[]>();
  for (const k of allKeys) {
    if (!k.startsWith(prefix)) continue;
    const rest = k.slice(prefix.length);
    const lastSlash = rest.lastIndexOf("/");
    const relParent = lastSlash >= 0 ? rest.slice(0, lastSlash) : "";
    const dest = relParent ? `${newTrimmed}/${relParent}` : newTrimmed;
    if (!groups.has(dest)) groups.set(dest, []);
    groups.get(dest)!.push(k);
  }
  return groups;
}

export class ApiError extends Error {
  constructor(
    message: string,
    public status: number,
    public detail?: string,
  ) {
    super(message);
    this.name = "ApiError";
  }
}

export async function readDetail(r: Response): Promise<string> {
  try {
    return await r.text();
  } catch {
    return "";
  }
}

export async function jsonOrThrow<T>(r: Response, what: string): Promise<T> {
  if (!r.ok) throw answerError(what, r.status, r.statusText, await readDetail(r));
  return (await r.json()) as T;
}

/** The error for an answer that is not a success. The server's own sentence, where it sent one: "409
 *  Conflict" alone tells a user nothing about which of the route's refusals they hit, and every
 *  caller shows `message`. A file that is not the user's to replace is told by that sentence alone. */
export function answerError(what: string, status: number, statusText: string, body: string): ApiError {
  const reason = detailText(body);
  const failed = `${what} failed: ${status}${statusText ? ` ${statusText}` : ""}${reason ? ` — ${reason}` : ""}`;
  const error = new ApiError(failed, status, body);
  if (reason && isNotYours(error)) error.message = reason;
  return error;
}

/** Did the server refuse to replace a stored file, because only an administrator or its uploader may
 *  (`ada.comms.rest.replacing`)? The same routes answer 409 for other reasons too. */
export function isNotYours(error: unknown): error is ApiError {
  if (!(error instanceof ApiError) || error.status !== 409) return false;
  try {
    return (JSON.parse(error.detail ?? "") as { code?: unknown } | null)?.code === "file_not_yours";
  } catch {
    return false;
  }
}

/** The human part of an error body: FastAPI's `{"detail": "..."}` (or a list of validation
 *  errors), else short plain text. Empty when there is nothing worth showing. */
export function detailText(body: string): string {
  const raw = body.trim();
  if (!raw) return "";
  try {
    const parsed = JSON.parse(raw) as { detail?: unknown };
    const d = parsed?.detail;
    if (typeof d === "string") return d;
    if (Array.isArray(d)) {
      // Spelled out rather than as one `"msg" in e ? ... : ...` ternary: minified, that put two
      // quoted literals around code, and the bundle provenance check read the code as a string.
      const parts: string[] = [];
      for (const e of d) {
        const msg = e && typeof e === "object" ? (e as { msg?: unknown }).msg : undefined;
        parts.push(msg === undefined ? String(e) : String(msg));
      }
      return parts.join("; ");
    }
    // A refusal with a code (`{"code": "plugin_access_off", "message": "..."}`): its sentence.
    const message = d && typeof d === "object" ? (d as { message?: unknown }).message : undefined;
    if (typeof message === "string") return message;
    return "";
  } catch {
    // Not JSON: plain text is worth showing when short; an HTML error page is not.
    return raw.length <= 300 && !raw.startsWith("<") ? raw : "";
  }
}

export function authHeader(): Record<string, string> {
  const t = getAccessToken();
  return t ? { Authorization: `Bearer ${t}` } : {};
}

/** Marks a job submission that chose the server worker over an in-browser
 * alternative. Only these are judged by the server's worker-pool access policy;
 * a workload with no browser path is never refused (worker_access.py). */
export const RUN_ON_HEADER = "X-Ada-Run-On";

/** Which execution-policy operation an explicit worker choice is for, where the
 * job alone does not say: a conversion is either an explicit one ("convert") or a
 * source opened for viewing ("read"). See execution_policy.py. */
export const OPERATION_HEADER = "X-Ada-Operation";

export function runOnWorkerHeaders(explicit?: boolean, operation?: string): Record<string, string> {
  if (!explicit) return {};
  return operation ? { [RUN_ON_HEADER]: "worker", [OPERATION_HEADER]: operation } : { [RUN_ON_HEADER]: "worker" };
}

/** ``fetcher`` with the explicit-worker-choice header on every request. */
export function withRunOnWorker(fetcher: typeof authedFetch): typeof authedFetch {
  return (url, init = {}) => {
    const headers = new Headers(init.headers);
    headers.set(RUN_ON_HEADER, "worker");
    return fetcher(url, { ...init, headers });
  };
}

/**
 * Fetch with auth handling. Attaches the bearer token, and on a 401
 * tries one refresh-then-retry. If still unauthorized, redirects to
 * the IdP — by the time the user comes back, the SPA boots fresh and
 * resumes whatever it was doing.
 *
 * Routes that aren't gated server-side (e.g. /api/config) work
 * regardless because they don't return 401.
 */
export async function authedFetch(
  url: string,
  init: RequestInit = {},
): Promise<Response> {
  // Pre-flight: if our cached token has fallen out of the 30s skew
  // window, refresh before sending rather than letting the request
  // 401 first. Background pollers (e.g. the admin audit badge) fire
  // on a timer and would otherwise log a browser-level 401 on every
  // tick that straddles a token expiry.
  if (isAuthEnabled() && !getAccessToken()) {
    await refreshAccessToken();
  }
  const merged: RequestInit = {
    ...init,
    headers: {
      ...(init.headers as Record<string, string> | undefined),
      ...authHeader(),
    },
  };
  let r = await fetch(url, merged);
  if (r.status === 401 && isAuthEnabled()) {
    const refreshed = await refreshAccessToken();
    if (refreshed) {
      r = await fetch(url, {
        ...init,
        headers: {
          ...(init.headers as Record<string, string> | undefined),
          ...authHeader(),
        },
      });
      if (r.status !== 401) return r;
    }
    // A sign-in is being completed on this page: leave it alone, the
    // caller gets the 401.
    if (isCompletingSignIn()) return r;
    // No path forward — bounce through the IdP. The current URL
    // is preserved as the post-sign-in return target.
    await signIn(window.location.pathname + window.location.search);
    // signIn navigates away, but if it doesn't (popup blocker?),
    // surface the original 401 so callers don't hang.
  }
  return r;
}

/** ``?a=1&b=2`` for a non-empty ``URLSearchParams``, else ``""``. Several
 * admin listing endpoints build an optional filter/paging query the same
 * way; this is the one place that decides whether the ``?`` is worth it. */
export function toQueryString(params: URLSearchParams): string {
  const s = params.toString();
  return s ? `?${s}` : "";
}
