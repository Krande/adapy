import {useEffect} from "react";

import {pageReport, takePressed} from "@/hooks/reportLink";
import {runtime} from "@/runtime/config";
import {useScopeStore} from "@/state/scopeStore";

let started = false;

/** Open the report this page was opened on (`/?report=<id>`), once the user and the scopes are known. */
export function useReportLink(): void {
    const ready = useScopeStore((s) => s.available.length > 0);
    useEffect(() => {
        const id = pageReport();
        if (started || !id || !ready || !runtime.isRestMode()) return;
        started = true;
        void (async () => {
            const [{openReport}, {showNotice}] = await Promise.all([import("@/utils/feedback/openReport"), import("@/state/noticeToast")]);
            const {problem: why} = await openReport(id, {pressed: takePressed(id)});
            if (why) showNotice(why, {stay: true});
        })();
    }, [ready]);
}
