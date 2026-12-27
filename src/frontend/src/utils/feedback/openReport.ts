// "Open as reported": the models of a stored report that this admin may read, with the camera, the
// section planes and the display settings as they were. In the viewer it runs in place; from the admin
// page on its own the viewer opens on `/?report=<id>` and runs it (`hooks/useReportLink.ts`).

import {expectLinkedFile, holdAddress, linkedFileSettled} from "@/hooks/fileUrlSync";
import {linkProblemText, loadLinkedFile, whyNotOpened} from "@/hooks/linkedFile";
import {viewportUp} from "@/hooks/viewportUp";
import {confirmDialog} from "@/plugins/dialogs";
import {ApiError} from "@/services/api/client";
import {issueReportsApi, type ReportedModel} from "@/services/api/issueReports";
import {useCellBuilderStore} from "@/state/cellBuilderStore";
import {useModelState} from "@/state/modelState";
import {showReportedView} from "@/state/reportedView";
import {scopeFromUrlPart, scopeUrlPart, useScopeStore} from "@/state/scopeStore";
import {useViewerHistoryStore} from "@/state/viewerHistoryStore";
import {isLocalSource} from "@/utils/groups/localSources";
import {viewFacts} from "@/utils/issueReport/viewFacts";
import {isStreamingFEAResult} from "@/utils/scene/fileKinds";

import {modelName} from "./modelChoice";
import {canOpen, engineNote, stateInWords, whyNoneOpens} from "./reportedModels";
import {applyReportPlanes, backToOwnLook, borrowLook, dropPlanes, readReportView} from "./reportView";

/** What opening in place would lose, in words, or null. */
function unsavedWork(): string | null {
    const builder = useCellBuilderStore.getState();
    if (builder.active && builder.dirty) return `The changes to "${builder.active.name}" are not saved.`;
    const local = [...useModelState.getState().loadedSourceNames].filter(isLocalSource);
    if (local.length) return `${local.join(", ")} ${local.length === 1 ? "was" : "were"} opened from your computer and would have to be opened again.`;
    return null;
}

/** A result that replaces the scene goes first, then in the reporter's order from the bottom up. */
const loadOrder = (models: readonly ReportedModel[]) => {
    const up = [...models].reverse();
    return [...up.filter((m) => isStreamingFEAResult(m.path)), ...up.filter((m) => !isStreamingFEAResult(m.path))];
};

/** Load one model from its scope; why it did not open, or null. */
async function openModel(m: ReportedModel): Promise<string | null> {
    if (useModelState.getState().loadedSourceNames.has(m.path)) return `${m.path} was left out: another model of that name is open.`;
    const scope = m.scope!;
    const {available, current, setCurrent} = useScopeStore.getState();
    // As a link to the file does.
    if (scopeUrlPart(current) !== scope) setCurrent(available.find((s) => scopeUrlPart(s) === scope) ?? scopeFromUrlPart(scope));
    expectLinkedFile({file: m.path, scope});
    try {
        const {ok, error, cancelled} = await loadLinkedFile(m.path);
        if (ok) return null;
        if (cancelled) return `${modelName(m)} was not opened: its load was stopped.`;
        const why = await whyNotOpened(scope, m.path, error);
        return why === "gone" ? `${modelName(m)} can't be opened: it was deleted or moved.` : linkProblemText(why, m.path, scope, error);
    } finally {
        linkedFileSettled();
    }
}

let running = false;

export interface OpenedReport {
    /** At least one of its models is on screen; what did not open is said in the viewer. */
    opened: boolean;
    /** Why none is; null when one is, or when the user kept what is open. */
    problem: string | null;
}
const notOpened = (problem: string | null): OpenedReport => ({opened: false, problem});

/** Open report `id` as it was. */
export async function openReport(id: string): Promise<OpenedReport> {
    if (running) return notOpened(null);
    running = true;
    /** The scene is this report's from here on. */
    let ours = false;
    try {
        const [report, {models}] = await Promise.all([issueReportsApi.get(id), issueReportsApi.models(id)]);
        const none = whyNoneOpens(models);
        if (none) return notOpened(none);
        const lost = unsavedWork();
        if (lost && !(await confirmDialog({title: "Open the report's models?", body: [lost, "What is open now is closed first."], confirmLabel: "Close and open", tone: "danger"}))) return notOpened(null);
        await viewportUp();

        const [{clearScene}, {applyLoadingView, beginBulkLoad, captureLoadingView, endBulkLoad}] = await Promise.all([import("@/utils/scene/handlers/clear_scene"), import("@/utils/scene/loadingView")]);
        const view = readReportView((report.model as {view?: unknown} | null)?.view);
        const camera = view?.camera ? {v: 1 as const, ...view.camera} : null;
        const wanted = loadOrder(models.filter(canOpen));
        const inWords = (m: ReportedModel) => `${modelName(m)} ${stateInWords(m)}.`;
        const missing = models.filter((m) => !canOpen(m)).map(inWords);
        const notes: string[] = [];
        let loaded = 0;
        // What an earlier report left goes with its models: its settings, and the planes that cut them.
        ours = true;
        backToOwnLook();
        dropPlanes();
        const release = holdAddress();
        try {
            await clearScene({reason: "a report's models"});
            useViewerHistoryStore.getState().reset();
            const before = captureLoadingView();
            const session = beginBulkLoad(wanted[0].scope!, "report", {view: camera, save: false});
            try {
                for (const m of wanted) {
                    const problem = await openModel(m);
                    if (problem) missing.push(problem);
                    else {
                        loaded++;
                        if (m.state !== "ok") notes.push(inWords(m));
                    }
                }
            } finally {
                endBulkLoad(session);
            }
            // Nothing to look at from there. (No offset: with an empty scene there is no frame to put back.)
            if (!loaded && camera && before) applyLoadingView({...before, translation: null});
        } finally {
            release();
        }
        if (!loaded) return notOpened(missing.join(" "));
        const builder = (report.model as {builder?: {name?: unknown} | null} | null)?.builder;
        if (builder) missing.push(`The model in the reporter's builder${typeof builder.name === "string" ? ` (${builder.name})` : ""} is not opened from a report.`);
        if (view) {
            borrowLook(view);
            // (again: a viewport that does not ask the session has framed the model itself)
            if (camera) applyLoadingView(camera);
            applyReportPlanes(view);
        }
        const engine = engineNote(report.env.renderer, viewFacts().renderer);
        const how = missing.length ? "Opened in part." : view ? "Opened as reported." : "Opened.";
        const unsaid = view ? (camera ? [] : ["The report does not say where the camera was."]) : ["The report does not say how the view looked."];
        showReportedView([how, ...missing, ...notes, ...unsaid, ...(engine ? [engine] : [])]);
        return {opened: true, problem: null};
    } catch (err) {
        console.warn("[openReport] the report could not be opened", err);
        if (ours) {
            backToOwnLook();
            dropPlanes();
        }
        const status = err instanceof ApiError ? err.status : null;
        if (status === 401 || status === 403) return notOpened("Only an administrator can open a report.");
        return notOpened(status === 404 ? "The report is not on this server." : "The report could not be opened. Try again.");
    } finally {
        running = false;
    }
}
