// `POST /api/scopes/{scope}/fem/partition-runs/from-selection` -- a selection of loaded models
// partitioned on the server (`routes/fem_jobs.py`). A plain worker job: the browser has no reader
// for a provider's objects, so no core-job headers are sent. Polled through `/convert/{job_id}`
// like every other job; the run's files land under `run_prefix`. WIRE shapes only:
// `@/utils/feaSetup/partitionSelection` decides whether a selection can be partitioned.

import { runtime } from "@/runtime/config";
import type { PartitionSelectionResponse } from "@/utils/feaSetup/partitionSelection";

import { authedFetch, jsonOrThrow, type ScopeUrl } from "./client";

export const femPartitionApi = {
  async partitionFromSelection(scope: ScopeUrl, body: Record<string, unknown>): Promise<PartitionSelectionResponse> {
    const r = await authedFetch(`${runtime.apiBase()}/scopes/${encodeURIComponent(scope)}/fem/partition-runs/from-selection`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
    });
    return jsonOrThrow<PartitionSelectionResponse>(r, "partitionFromSelection");
  },
};
