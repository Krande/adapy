// "Open as reported": the models of a stored report that this admin may read, with the camera, the
// section planes and the display settings as they were. In the viewer it runs in place; from the admin
// page on its own the viewer opens on `/?report=<id>` and runs it (`hooks/useReportLink.ts`).

import {expectLinkedFile, holdAddress, linkedFileSettled} from "@/hooks/fileUrlSync";
import {linkProblemText, loadLinkedFile, whyNotOpened} from "@/hooks/linkedFile";
import {viewportUp} from "@/hooks/viewportUp";
import {confirmDialog} from "@/plugins/dialogs";
import {ApiError} from "@/services/api/client";
import type {SharedFile} from "@/services/api/feedback";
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
import {canOpen, copyInWords, copyOf, engineNote, sourceOf, stateInWords, whyNoneOpens} from "./reportedModels";
import {applyReportPlanes, backToOwnLook, borrowLook, dropPlanes, readReportView} from "./reportView";
import {copyWasStopped, loadSharedCopy, whyCopyFailed} from "./sharedCopy";

/** What opening in place would lose, in words, or null. */
function unsavedWork(): string | null {
    const builder = useCellBuilderStore.getState();
    if (builder.active && builder.dirty) return `The changes to "${builder.active.name}" are not saved.`;
    const local = [...useModelState.getState().loadedSourceNames].filter(isLocalSource);
    if (local.length) return `${local.join(", ")} ${local.length === 1 ? "was" : "were"} opened from your computer and would have to be opened again.`;
    return null;
}

interface Wanted {
    model: ReportedModel;
    copy: SharedFile | null;
    from: "original" | "copy";
}

/** A result that replaces the scene goes first, then a copy that gives way to one when it can't be opened, then
 *  the others in the reporter's order from the bottom up. */
const loadOrder = (wanted: readonly Wanted[]) => {
    const turn = ({model, from}: Wanted) => (!isStreamingFEAResult(model.path) || !canOpen(model) ? 2 : from === "original" ? 0 : 1);
    return [...wanted].reverse().sort((a, b) => turn(a) - turn(b));
};

/** How a load went: the name the model is in the scene under, or why it isn't. */
type Outcome = {name: string} | {problem: string; stopped?: boolean};

/** Load one model from its scope. */
async function openModel(m: ReportedModel): Promise<Outcome> {
    if (useModelState.getState().loadedSourceNames.has(m.path)) return {problem: `${m.path} was left out: another model of that name is open.`};
    const scope = m.scope!;
    const {available, current, setCurrent} = useScopeStore.getState();
    // As a link to the file does.
    if (scopeUrlPart(current) !== scope) setCurrent(available.find((s) => scopeUrlPart(s) === scope) ?? scopeFromUrlPart(scope));
    expectLinkedFile({file: m.path, scope});
    try {
        const {ok, error, cancelled} = await loadLinkedFile(m.path);
        if (ok) return {name: m.path};
        if (cancelled) return {problem: `${modelName(m)} was not opened: its load was stopped.`, stopped: true};
        const why = await whyNotOpened(scope, m.path, error);
        return {problem: why === "gone" ? `${modelName(m)} can't be opened: it was deleted or moved.` : linkProblemText(why, m.path, scope, error)};
    } finally {
        linkedFileSettled();
    }
}

/** Load the copy shared with report `id`. The storage browser stays where it is. `taken`: the names of the models
 *  that are still to be opened. */
async function openCopy(id: string, copy: SharedFile, m: ReportedModel, taken: readonly string[]): Promise<Outcome> {
    const loaded = useModelState.getState().loadedSourceNames;
    const name = [copy.name, m.path].find((n) => !loaded.has(n) && !taken.includes(n));
    if (!name) return {problem: `${m.path} was left out: another model of that name is opened.`};
    try {
        await loadSharedCopy(id, copy, name);
        return {name};
    } catch (err) {
        // (not its message, which has the address of a failed download in it)
        console.warn("[openReport] the shared copy could not be opened:", err instanceof Error ? err.name : "unknown error");
        const problem = await whyCopyFailed(id, copy.name, err);
        return {problem, stopped: copyWasStopped(err, problem)};
    }
}

/** What to say of a model that was opened and has left the scene; `after`: what was opened after it. */
function whyGone(name: string, after: readonly {name: string; from: Wanted["from"]}[]): string {
    const by = after.find((o) => o.from === "original" && isStreamingFEAResult(o.name));
    return `${name} is no longer open: ${by ? `${by.name} was opened after it, and a result takes the place of everything that is open.` : "it was closed while the others were opened."}`;
}

let running = false;

export interface OpenedReport {
    /** At least one of its models is on screen; what did not open is said in the viewer. */
    opened: boolean;
    /** Why none is; null when one is, or when the user kept what is open. */
    problem: string | null;
}
const notOpened = (problem: string | null): OpenedReport => ({opened: false, problem});

/** Open report `id` as it was. `pressed`: by a press of the button; without one, opening a shared copy, which is
 *  recorded, is asked about first. */
export async function openReport(id: string, {pressed = true}: {pressed?: boolean} = {}): Promise<OpenedReport> {
    if (running) return notOpened(null);
    running = true;
    /** The scene is this report's from here on. */
    let ours = false;
    try {
        let shareUnread = false;
        const [report, {models}, share] = await Promise.all([
            issueReportsApi.get(id),
            issueReportsApi.models(id),
            issueReportsApi.share(id).catch((err) => {
                console.warn("[openReport] what is shared could not be read", err);
                shareUnread = true;
                return null;
            }),
        ]);
        const none = whyNoneOpens(models, share);
        const missing = shareUnread && models.some((m) => sourceOf(m, null) !== "original") ? ["Whether a copy is shared could not be read."] : [];
        if (none) return notOpened([none, ...missing].join(" "));
        const wanted = loadOrder(
            models.flatMap((model) => {
                const copy = copyOf(model, share);
                const from = sourceOf(model, copy);
                return from ? [{model, copy, from}] : [];
            }),
        );
        let agreed: Promise<boolean> | null = pressed ? Promise.resolve(true) : null;
        /** Whether copies may be opened: asked at most once for the report. */
        const mayOpenCopy = () =>
            (agreed ??= confirmDialog({title: "Open the shared copy?", body: ["The reporter shared a copy of it with this report. That you open it is recorded."], confirmLabel: "Open"}));
        if (wanted.some((w) => w.from === "copy") && !(await mayOpenCopy())) return notOpened(null);
        const lost = unsavedWork();
        if (lost && !(await confirmDialog({title: "Open the report's models?", body: [lost, "What is open now is closed first."], confirmLabel: "Close and open", tone: "danger"}))) return notOpened(null);
        await viewportUp();

        const [{clearScene}, {applyLoadingView, beginBulkLoad, captureLoadingView, endBulkLoad}] = await Promise.all([import("@/utils/scene/handlers/clear_scene"), import("@/utils/scene/loadingView")]);
        const view = readReportView((report.model as {view?: unknown} | null)?.view);
        const camera = view?.camera ? {v: 1 as const, ...view.camera} : null;
        const inWords = (m: ReportedModel) => `${modelName(m)} ${stateInWords(m)}.`;
        for (const m of models) {
            const copy = copyOf(m, share);
            if (!sourceOf(m, copy)) missing.push(copy ? `${modelName(m)}: ${copyInWords(m, copy)}` : inWords(m));
        }
        const notes: string[] = [];
        let loaded = 0;
        /** What was opened, in that order, each with what there is to know of it. */
        const opened: {name: string; from: Wanted["from"]; note: string | null}[] = [];
        // What an earlier report left goes with its models: its settings, and the planes that cut them.
        ours = true;
        backToOwnLook();
        dropPlanes();
        const release = holdAddress();
        try {
            await clearScene({reason: "a report's models"});
            useViewerHistoryStore.getState().reset();
            const before = captureLoadingView();
            const session = beginBulkLoad(wanted[0].model.scope ?? "report", "report", {view: camera, save: false});
            try {
                const said = (m: ReportedModel, words: string) => (models.length > 1 ? `${modelName(m)}: ${words}` : words);
                for (const [i, {model: m, copy, from}] of wanted.entries()) {
                    const taken = wanted.slice(i + 1).map((w) => w.model.path);
                    const open = {original: () => openModel(m), copy: () => openCopy(id, copy!, m, taken)};
                    let got = from;
                    let went = await open[from]();
                    if ("problem" in went && !went.stopped && copy && canOpen(m) && copy.opens !== "download" && (from === "copy" || (await mayOpenCopy()))) {
                        // The other one, then.
                        notes.push(said(m, went.problem));
                        got = from === "copy" ? "original" : "copy";
                        went = await open[got]();
                    }
                    if ("problem" in went) {
                        missing.push(from === "copy" ? said(m, went.problem) : went.problem);
                        continue;
                    }
                    let note: string | null = null;
                    if (copy && got === from) note = said(m, copyInWords(m, copy, true));
                    else if (got === "copy") note = said(m, "The shared copy is opened instead.");
                    else if (m.state !== "ok") note = inWords(m);
                    opened.push({name: went.name, from: got, note});
                }
            } finally {
                endBulkLoad(session);
            }
            const there = useModelState.getState().loadedSourceNames;
            for (const [i, {name, note}] of opened.entries()) {
                if (!there.has(name)) missing.push(whyGone(name, opened.slice(i + 1)));
                else {
                    loaded++;
                    if (note) notes.push(note);
                }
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
