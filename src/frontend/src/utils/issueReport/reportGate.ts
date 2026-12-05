// The minimum information a user-reported issue must carry before it can be sent (Help > Report an
// issue). The same rule the server applies (`ada.comms.rest.issue_report.missing_fields`): what
// happened and what was expected are always the user's to say; how to get there may be written as
// steps, or be captured -- an action trail (the undo history) or a recorded sequence stands in for
// written steps.
//
// Pure, no React and no stores: the dialog and its tests share it.

export const SUMMARY_MIN = 8;
export const SUMMARY_MAX = 120;
export const WHAT_HAPPENED_MIN = 20;
export const EXPECTED_MIN = 10;
export const STEPS_MIN = 10;

export type ReportField = "summary" | "what_happened" | "expected" | "steps";

export interface ReportDraft {
    summary: string;
    whatHappened: string;
    expected: string;
    steps: string;
    /** Steps in the captured action trail that will be sent. */
    trailSteps: number;
    /** A recorded sequence will be attached. */
    hasSequence: boolean;
}

/** What `draft` still lacks, in the dialog's order. Empty: it may be sent. */
export function missingReportFields(draft: ReportDraft): ReportField[] {
    const missing: ReportField[] = [];
    if (draft.summary.trim().length < SUMMARY_MIN) missing.push("summary");
    if (draft.whatHappened.trim().length < WHAT_HAPPENED_MIN) missing.push("what_happened");
    if (draft.expected.trim().length < EXPECTED_MIN) missing.push("expected");
    if (draft.steps.trim().length < STEPS_MIN && draft.trailSteps === 0 && !draft.hasSequence) missing.push("steps");
    return missing;
}

/** Why each field is held back, for the dialog to show beside it. */
export const REPORT_FIELD_HINT: Readonly<Record<ReportField, string>> = {
    summary: `A one-line summary (at least ${SUMMARY_MIN} characters).`,
    what_happened: `Say what happened (at least ${WHAT_HAPPENED_MIN} characters).`,
    expected: `Say what you expected instead (at least ${EXPECTED_MIN} characters).`,
    steps: "Write the steps that lead to it, or include the captured action trail or a recorded sequence.",
};
