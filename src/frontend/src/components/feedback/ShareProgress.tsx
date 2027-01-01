import React, {useEffect, useId, useRef} from "react";

import {canRetry, cancelUpload, retryUpload, useShareJobs, watchShareJobs, type ShareJob} from "@/utils/feedback/shareUploads";
import {sizeInWords} from "@/utils/feedback/shareWords";

import {ACTION_CLASS} from "./feedbackStyles";

// The models shared with one report, on their way to the server: how far each is, Cancel and Try again.

const BUTTON = `${ACTION_CLASS} min-h-6 shrink-0 pointer-coarse:min-h-11`;

function inWords(job: ShareJob): string {
    switch (job.state) {
        case "waiting":
            return "waits for its upload.";
        case "uploading":
            return "is being uploaded.";
        case "copying":
            return job.file ? "is being checked on the server." : "is being copied on the server.";
        case "shared":
            return "is shared.";
        default:
            return `isn't shared. ${job.why ?? ""} The report was sent.`;
    }
}

const Job: React.FC<{job: ShareJob}> = ({job}) => {
    const id = useId();
    const root = useRef<HTMLLIElement>(null);
    // The button pressed is gone: the focus stays with the file.
    const pressed = useRef(false);
    useEffect(() => {
        if (!pressed.current) return;
        pressed.current = false;
        (root.current?.querySelector<HTMLElement>("button") ?? root.current)?.focus();
    }, [job.state]);
    const press = (work: (job: ShareJob) => void) => () => {
        pressed.current = true;
        work(job);
    };
    const size = job.file?.size ?? 0;
    const percent = size ? Math.floor((job.sent / size) * 100) : 0;
    return (
        <li ref={root} tabIndex={-1} className="space-y-1 outline-hidden" data-share-job={job.state}>
            <div className="flex flex-wrap items-center gap-x-3 gap-y-1">
                <p role="status" className="min-w-0 flex-1 basis-48 [overflow-wrap:anywhere]">
                    <span id={id} className="text-gray-100">
                        {job.name}
                    </span>{" "}
                    {inWords(job)}
                </p>
                {(job.state === "uploading" || job.state === "waiting") && (
                    <button type="button" className={BUTTON} aria-label={`Cancel the upload of ${job.name}`} onClick={press(cancelUpload)} data-share-cancel="">
                        Cancel
                    </button>
                )}
                {canRetry(job) && (
                    <button type="button" className={BUTTON} aria-label={`Try again to share ${job.name}`} onClick={press(retryUpload)} data-share-retry="">
                        Try again
                    </button>
                )}
            </div>
            {job.state === "uploading" && (
                <div className="flex items-center gap-2">
                    <div
                        role="progressbar"
                        aria-labelledby={id}
                        aria-valuemin={0}
                        aria-valuemax={100}
                        aria-valuenow={percent}
                        className="h-2 min-w-0 flex-1 overflow-hidden rounded-sm bg-gray-950"
                    >
                        <div className="h-full bg-blue-500" style={{width: `${percent}%`}} />
                    </div>
                    <span className="shrink-0 tabular-nums">
                        {sizeInWords(job.sent)} of {sizeInWords(size)}
                    </span>
                </div>
            )}
        </li>
    );
};

/** `unfinished`: only those that aren't shared (a list that says the rest itself). */
export const ShareProgress: React.FC<{report: string; unfinished?: boolean}> = ({report, unfinished}) => {
    const jobs = useShareJobs((s) => s.jobs).filter((j) => j.report === report && !(unfinished && j.state === "shared"));
    useEffect(() => watchShareJobs(report), [report]);
    if (!jobs.length) return null;
    return (
        <ul className="space-y-2 text-xs text-gray-300" aria-label="Shared models" data-share-jobs="">
            {jobs.map((job) => (
                <Job key={job.id ?? job.name} job={job} />
            ))}
        </ul>
    );
};
