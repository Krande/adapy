// On REST-mode app mount (and on scope change) re-attach to any
// conversions the current user started in the active scope that
// haven't finished yet. Without this hook a long bake the user
// kicked off on Monday and came back to on Tuesday would have its
// progress toast silently missing — the conversion store is purely
// in-memory and page reload wipes it.
//
// Flow:
//   1. Fetch /api/scopes/{scope}/my-jobs which the backend scopes to
//      (current user, current scope, status in [queued, running]).
//   2. Seed useConversionStore with those rows.
//   3. For each entry that still has a job_id, kick off a poll loop
//      that mirrors serverPipeline.ts's pattern — query
//      convertStatus(jobId) on an interval and update the same
//      store entry until status reaches done or error.
//
// Cleanup: scope changes abort outstanding polls and restart with
// the new scope's in-flight set. Polls don't run on initial mount
// before auth is ready — guarded by the scope's truthiness.

import {useEffect} from "react";
import {viewerApi, ApiError} from "@/services/viewerApi";
import {useConversionStore} from "@/state/conversionStore";
import {
    forgetRememberedJobs,
    isJobTracked,
    isJobWatchedElsewhere,
    pollJobUntilTerminal,
    resumeTrackedJobs,
} from "@/services/jobTracking";
// Registers the rescan's finisher, so a rescan resumed after a reload finishes too.
import "@/services/providerRescan";
import {resumeTrackedSweeps} from "@/services/sweepTracking";
import {useScopeStore, scopeUrlPart} from "@/state/scopeStore";
import {runtime} from "@/runtime/config";
import {openedByRunLink} from "@/utils/openedByRunLink";

// The poll loop lives in services/jobTracking.ts, shared with `trackJob`. Two
// implementations of "poll a job to terminal" drift, and the 404 handling in it was
// learned the hard way -- a second copy would not have it.

export function useRestoreInflightJobs(): void {
    const current = useScopeStore((s) => s.current);

    useEffect(() => {
        if (!runtime.isRestMode()) return;
        if (!current) return;
        const scopeUrl = scopeUrlPart(current);
        if (!scopeUrl) return;

        // Provider sweeps an admin chose to watch in the toast. Not scoped like the jobs below,
        // and idempotent, so a scope change re-attaching them is harmless.
        resumeTrackedSweeps();
        // A page a run's link opened is about that run: it restores no job of an earlier
        // session, and forgets the remembered ones so a later plain reload does not bring
        // them back either (utils/openedByRunLink). Jobs it starts itself are tracked as usual.
        if (openedByRunLink()) {
            forgetRememberedJobs();
            return;
        }
        // Jobs handed to the toast with `persist` (a provider rescan, say): first, so the
        // my-jobs rows below that follow the same job are seen as already tracked.
        resumeTrackedJobs();

        const cancel = {aborted: false};

        (async () => {
            let jobs;
            try {
                jobs = await viewerApi.myJobs(scopeUrl);
            } catch (err) {
                // Endpoint may not exist on older API deployments;
                // fail silently rather than break the rest of the
                // viewer on first paint.
                // eslint-disable-next-line no-console
                console.warn("[restore-jobs] my-jobs fetch failed", err);
                return;
            }
            if (cancel.aborted) return;

            const store = useConversionStore.getState();
            for (const j of jobs) {
                if (!j.job_id) continue;
                // Terminal-state jobs (``error`` / ``cancelled``) are
                // useless to restore: the user already saw the toast
                // in the originating tab, the data is final, and
                // re-registering them undoes a dismissal the user
                // made in another tab. The previous code coerced
                // these to "queued" which briefly flashed a
                // dismissable-as-Cancel toast before the next poll
                // corrected it to "error" — confusing the buttons.
                if (j.status !== "queued" && j.status !== "running") continue;
                // In-browser (WASM) conversions run in a page-bound worker that
                // dies on reload, so a wasm- job can never be reattached or
                // polled (convertStatus only knows worker jobs) — restoring it
                // sits on a "restoring" toast forever and its kill button can't
                // cancel a worker that doesn't exist. Skip it, and best-effort
                // mark the orphaned audit row cancelled so it stops showing as
                // running in the panel.
                if (j.job_id.startsWith("wasm-")) {
                    if (j.status === "running") {
                        void viewerApi
                            .auditLocalUpdate(scopeUrl, j.job_id, {
                                status: "cancelled",
                                error: "interrupted by page reload",
                            })
                            .catch(() => {});
                    }
                    continue;
                }
                // Match serverPipeline.ts's key shape so a fresh
                // conversion of the same source won't clobber the
                // restored entry: ``${sourceKey}::${target_format}``.
                // FEA bakes use the synthetic ``fea`` target.
                const target = j.target_format ?? "fea";
                const storeKey = `${j.key ?? ""}::${target}`;
                if (store.jobs[storeKey]) continue; // already tracked
                if (isJobTracked(j.job_id)) continue; // under its own key (a persisted entry)
                // A driver with side effects of its own (the cell builder's compile job) is
                // already polling this id -- marked the moment it learned it, see
                // `markJobWatchedElsewhere`. A second poll here would just double the load on
                // the status endpoint and race that driver's own writes under this exact
                // "my-jobs sees it before this tab's own enqueue call returns" ordering.
                if (isJobWatchedElsewhere(j.job_id)) continue;
                store.setJob(storeKey, {
                    sourceKey: j.key ?? "(unknown)",
                    jobId: j.job_id,
                    derivedKey: "",
                    status: j.status,
                    progress: 0,
                    stage: "restoring",
                    error: j.error,
                    startedAt: Date.now(),
                });
                void pollJobUntilTerminal(j.job_id, storeKey, scopeUrl, cancel);
            }
        })();

        return () => {
            cancel.aborted = true;
        };
    }, [current]);
}
