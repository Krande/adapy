// What the Feedback panel says when a request failed: the one place with these words, pure, so a
// message shared by the whole viewer can replace it. Never the server's raw answer.

import {ApiError} from "@/services/api/client";
import {ReportRefused} from "@/services/api/issueReports";

export interface RequestFailure {
    /** The server's status; null when no answer came. */
    status: number | null;
    /** No answer because the request could not be made (`fetch` rejects with a TypeError). */
    offline?: boolean;
    /** The server's own sentence, where it sent a readable one. */
    detail?: string;
    /** The fields the server says are missing. */
    fields?: readonly string[];
}

/** A thrown value of a request as data. */
export function requestFailure(err: unknown): RequestFailure {
    if (err instanceof ReportRefused) return {status: 422, detail: err.message, fields: err.missing};
    if (err instanceof ApiError) return {status: err.status, detail: err.detail};
    return {status: null, offline: err instanceof TypeError};
}

const readable = (text: string | undefined): string | null => {
    const t = text?.trim() ?? "";
    return t && t.length <= 300 && !/^[[{<]/.test(t) ? t : null;
};

const sentence = (text: string) => {
    const t = text.charAt(0).toUpperCase() + text.slice(1);
    return /[.!?]$/.test(t) ? t : `${t}.`;
};

/** One plain sentence on why the request failed. */
export function failureSentence(f: RequestFailure, perHour?: number): string {
    switch (f.status) {
        case null:
            return f.offline ? "There is no connection to the server." : "Something went wrong in this browser.";
        case 413:
            return "It is too large for this server: remove an image or the recording.";
        case 422: {
            const said = readable(f.detail);
            return said ? sentence(said) : "The server says some information is missing.";
        }
        case 429:
            return perHour
                ? `You have sent ${perHour} in the last hour, the most this server takes: try again later.`
                : "You have sent too many in the last hour: try again later.";
        default:
            return `The server answered with an error (${f.status}).`;
    }
}
