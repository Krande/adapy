// Whether a feedback report's console lines and trace go to its issue, in words for the admins. Pure.

import type {LogsState} from "@/services/api/feedback";
import type {TrackerLogs} from "@/services/api/issueReports";

/** Where the file is on a GitHub target (`feedback_logs.RELEASE`). */
const RELEASE = "the draft release \u201cFeedback logs\u201d";

/** What is different on a GitHub target (Admin > Issues). */
export const LOGS_ON_GITHUB =
    `On GitHub the file goes on ${RELEASE} and the issue links it: only people with write access to the repository can open it. ` +
    "The token needs the right to write contents (Contents: Read and write) beside issues.";

/** What the setting does now (Admin > Issues). */
export const LOGS_STATE_WORDS: Record<LogsState, string> = {
    off: "Not attached.",
    attached: "Will be attached: the repository is private.",
    no_target: "Not attached: no issue target is ready.",
    no_files: "Not attached: this kind of issue tracker can't take files.",
    public: "Not attached: the repository is public.",
    unknown: "Not attached: whether the repository is private can't be told.",
};

const WHY_NOT: Record<string, string> = {
    off: "the setting was off when the issue was posted",
    not_told: "the reporter was not told that they would be",
    nothing: "there were none",
    no_files: "this kind of issue tracker can't take files",
    public: "the repository is public",
    unknown: "the tracker did not say whether the repository is private",
    too_large: "the file is too large",
    refused: "the tracker refused the file",
    no_right: "the token may not write contents, which a file on GitHub needs beside the right to write issues",
    no_release: "the tracker had no draft release ready for the file",
    error: "something went wrong on this server; its log says what",
};

/** What became of one report's (Admin > Reports), or null when there is nothing to say. */
export function logsInWords(logs: TrackerLogs | null | undefined): string | null {
    if (!logs) return null;
    const look = `Look at the issue, or on GitHub at ${RELEASE}.`;
    if (logs.state === "attached" && logs.on_release) {
        return logs.issue_says === false ? `on ${RELEASE}, but the issue's text could not be changed to link the file.` : `linked from the issue, on ${RELEASE}.`;
    }
    if (logs.state === "attached") return `attached to the issue${logs.issue_says === false ? ", but its text could not be changed to say so" : ""}.`;
    if (logs.state === "sending") return `being attached. If this stays, the server stopped meanwhile. ${look}`;
    if (logs.state !== "not_attached") return "attached once the issue is posted.";
    if (logs.reason === "no_answer") return `not known to be attached: the tracker gave no clear answer. ${look}`;
    return `not attached: ${WHY_NOT[logs.reason ?? ""] ?? "the reason is not known"}${logs.http ? ` (${logs.http})` : ""}.`;
}
