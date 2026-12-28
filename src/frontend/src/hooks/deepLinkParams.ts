import {VIEW_PARAM} from "@/hooks/fileLink";
import {PROCEDURAL_PARAM} from "@/hooks/proceduralDeepLink";
import {REPORT_PARAM} from "@/hooks/reportLink";

// The query params useUrlParamLoad reads once and takes out of the address: they say how the page
// was opened, not what it shows. ``?file``, ``?scope`` and ``?derived`` stay and follow the scene
// (fileUrlSync.ts), and the rest belong to someone else and may not have been read yet: ``?mode=``
// is the shell's, read when the shell installs - which can be AFTER the scope list arrives in
// useUrlParamLoad, so stripping the whole query string made a ``?file=...&mode=capacity`` link open
// in whichever mode won that race.
// A module of its own so it is testable without the hook's imports.

export const READ_ONCE_PARAMS = [VIEW_PARAM, PROCEDURAL_PARAM, REPORT_PARAM] as const;

/** ``search`` without those params ("" when none remain); as it is written when it has none. */
export function withoutReadParams(search: string): string {
    const params = new URLSearchParams(search);
    if (!READ_ONCE_PARAMS.some((k) => params.has(k))) return search;
    for (const key of READ_ONCE_PARAMS) params.delete(key);
    const rest = params.toString();
    return rest ? `?${rest}` : "";
}
