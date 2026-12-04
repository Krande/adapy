// Model actions (plugin API 1.46.0): what backend plugins offer for one model, and running one.
//
// `GET /scopes/{scope}/model-actions?model=<ref>` answers each action a plugin declared for the
// model (`ref`: `procedural/<id>` or `file/<key>`) with whether it can run now and, when not, why.
// Running one is an ordinary plugin job; an action whose `result` is `report` answers an
// `ada.report@1` document (utils/reports/adaReport). Core names no plugin here.

import { runtime } from "@/runtime/config";
import { isAdaReport, type AdaReport } from "@/utils/reports/adaReport";

import { authedFetch, jsonOrThrow, type ScopeUrl } from "./client";
import { filesApi } from "./files";
import { pluginsApi } from "./plugins";

export interface ModelActionState {
  plugin_id: string;
  id: string;
  label: string;
  title?: string | null;
  enabled: boolean;
  /** Why it cannot run yet, when `enabled` is false. */
  reason?: string | null;
  /** The job options to send, the model included. */
  options: Record<string, unknown>;
  result?: string | null;
  /** Earlier results (`ada.report@1` keys), newest first. */
  reports: string[];
  online?: boolean;
}

async function readJson(scope: ScopeUrl, key: string): Promise<unknown> {
  const buf = await filesApi.getBlob(scope, key);
  return JSON.parse(new TextDecoder().decode(buf));
}

export const modelActionsApi = {
  async list(scope: ScopeUrl, modelRef: string): Promise<ModelActionState[]> {
    const url = `${runtime.apiBase()}/scopes/${encodeURIComponent(scope)}/model-actions?model=${encodeURIComponent(modelRef)}`;
    const r = await authedFetch(url);
    const body = await jsonOrThrow<{ actions: ModelActionState[] }>(r, "modelActions");
    return body.actions ?? [];
  },

  /** Run `action` as a plugin job; resolves with its summary (the report, for a report action). */
  async run(
    scope: ScopeUrl,
    action: ModelActionState,
    opts: { pollMs?: number; timeoutMs?: number; onStage?: (stage: string) => void } = {},
  ): Promise<{ summary: Record<string, unknown>; report: AdaReport | null }> {
    // A fresh token: re-running an action is a new run, never the cached answer of the last one.
    const options = { ...action.options, requested_at: new Date().toISOString() };
    const started = await pluginsApi.pluginJob(action.plugin_id, { options }, { scope });
    const where = (started.scope as ScopeUrl | undefined) ?? scope;
    const deadline = Date.now() + (opts.timeoutMs ?? 900_000);
    for (;;) {
      const s = await authedFetch(`${runtime.apiBase()}/convert/${encodeURIComponent(started.job_id)}`);
      const job = await jsonOrThrow<{ status: string; stage?: string; error?: string | null }>(s, "modelActionStatus");
      opts.onStage?.(job.stage ?? job.status);
      if (job.status === "done") break;
      if (job.status === "error" || job.status === "cancelled" || job.status === "failed") {
        throw new Error(job.error || `${action.label} ${job.status}`);
      }
      if (Date.now() > deadline) throw new Error(`${action.label} took too long`);
      await new Promise((res) => setTimeout(res, opts.pollMs ?? 1500));
    }
    const summary = (await readJson(where, started.derived_key)) as Record<string, unknown>;
    const report = isAdaReport(summary.report) ? summary.report : null;
    return { summary, report };
  },

  async report(scope: ScopeUrl, key: string): Promise<AdaReport> {
    const doc = await readJson(scope, key);
    if (!isAdaReport(doc)) throw new Error(`${key} is not a report`);
    return doc;
  },
};
