import React, {useRef, useState} from "react";

import {confirmDialog} from "@/plugins/dialogs";
import {feedbackApi, type ReportShare, type ShareSummary} from "@/services/api/feedback";
import {failureSentence, requestFailure} from "@/utils/feedback/sendFailure";
import {dropShareJobs} from "@/utils/feedback/shareUploads";
import {sharingInWords, stopQuestion} from "@/utils/feedback/shareWords";

import {ACTION_CLASS, ALERT_CLASS} from "./feedbackStyles";

/** What is shared with a report and how often it was opened, or how that ended, with "Stop sharing" for as
 *  long as it goes on. For the reporter's list and the admin's page. */
export const ShareLine: React.FC<{id: string; title: string; share: ShareSummary & Partial<ReportShare>; mine: boolean; onShare?: (share: ShareSummary) => void}> = ({id, title, share, mine, onShare}) => {
    const [busy, setBusy] = useState(false);
    const [problem, setProblem] = useState<string | null>(null);
    const words = useRef<HTMLParagraphElement>(null);
    const stop = async () => {
        if (!(await confirmDialog({...stopQuestion(share.files_shared + share.files_waiting), confirmLabel: "Stop sharing", cancelLabel: "Keep sharing", tone: "danger"}))) return;
        setBusy(true);
        setProblem(null);
        try {
            const now = await feedbackApi.endShare(id);
            dropShareJobs(id);
            onShare?.(now);
            // The button is gone.
            setTimeout(() => words.current?.focus());
        } catch (err) {
            setProblem(`The sharing could not be stopped. ${failureSentence(requestFailure(err))}`);
        } finally {
            setBusy(false);
        }
    };
    return (
        <div className="space-y-1" data-share-line={share.shared ? "on" : "over"}>
            <div className="flex flex-wrap items-center gap-x-3 gap-y-1">
                <p ref={words} tabIndex={-1} className="min-w-0 text-gray-200 outline-hidden">
                    {sharingInWords(share, mine)}
                </p>
                {share.shared && onShare && (
                    <button
                        type="button"
                        className={`${ACTION_CLASS} min-h-6 pointer-coarse:min-h-11`}
                        disabled={busy}
                        aria-label={`Stop sharing, ${title}`}
                        onClick={() => void stop()}
                        data-stop-sharing=""
                    >
                        {busy ? "Stopping…" : "Stop sharing"}
                    </button>
                )}
            </div>
            {problem && (
                <p role="alert" className={ALERT_CLASS}>
                    {problem}
                </p>
            )}
        </div>
    );
};
