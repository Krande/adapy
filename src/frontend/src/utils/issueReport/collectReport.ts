// What a user-reported issue captures on its own (Help > Report an issue): the action trail (the
// viewer's undo / redo history), recent console errors and warnings, the viewer's versions and
// execution path, the open models, the sequence on the clock, and a screenshot of the view.
//
// All of it goes to the server's admin-only issue-report log, never to the issue tracker
// (`ada.comms.rest.issue_report.report_issue_body` quotes versions and counts only).

import {sourceOrigin} from "@/hooks/fileUrlSync";
import {PLUGIN_API_VERSION, getRegisteredPlugins} from "@/plugins/registry";
import {activeUiShellId} from "@/plugins/uiShells";
import {runtime} from "@/runtime/config";
import type {ReportConsoleEntry, TrailStep} from "@/services/api/issueReports";
import {currentScopePart} from "@/state/cellbuilder/shared";
import {useCellBuilderStore} from "@/state/cellbuilder/store";
import {useConsoleLogStore, type ConsoleEntry} from "@/state/consoleLogStore";
import {useExecutionPolicyStore, useExecutionPreferenceStore} from "@/state/executionPolicyStore";
import {useModelSessionStore} from "@/state/modelSession";
import {useViewerHistoryStore, type ViewerHistoryEntry} from "@/state/viewerHistoryStore";
import {VIEWER_CORE_API_VERSION} from "@/viewer-core";
import {activeViewport} from "@/viewport/api/viewportApi";

import {viewFacts} from "./viewFacts";

/** At most this many console entries go with a report: the latest warnings and errors. */
export const REPORT_CONSOLE_MAX = 50;

/** The action trail from the viewer's history: what was done, oldest first, then what was undone
 *  and could still be redone (latest undo last). Labels only -- the closures stay behind. */
export function trailFromHistory(past: readonly Pick<ViewerHistoryEntry, "label">[], future: readonly Pick<ViewerHistoryEntry, "label">[]): TrailStep[] {
    return [
        ...past.map((e) => ({label: e.label, source: "viewer" as const, state: "done" as const})),
        ...[...future].reverse().map((e) => ({label: e.label, source: "viewer" as const, state: "undone" as const})),
    ].filter((s) => s.label.trim().length > 0);
}

/** The latest warnings and errors of the Console panel's store, newest last. */
export function consoleForReport(entries: readonly ConsoleEntry[], max = REPORT_CONSOLE_MAX): ReportConsoleEntry[] {
    return entries
        .filter((e) => e.level === "error" || e.level === "warn")
        .slice(-max)
        .map((e) => ({level: e.level as "error" | "warn", message: e.stack && !e.text.includes(e.stack) ? `${e.text}\n${e.stack}` : e.text, at: e.t}));
}

export function captureTrail(): TrailStep[] {
    const {past, future} = useViewerHistoryStore.getState();
    return trailFromHistory(past, future);
}

export function captureConsole(): ReportConsoleEntry[] {
    return consoleForReport(useConsoleLogStore.getState().entries);
}

/** Versions, plugins and the execution path in effect. */
export function captureEnv(): Record<string, unknown> {
    const preferred = useExecutionPreferenceStore.getState().preferred;
    return {
        adapy_version: runtime.adapyVersion(),
        frontend_sha: runtime.frontendSha(),
        viewer_image_tag: runtime.viewerImageTag(),
        plugin_api: PLUGIN_API_VERSION,
        viewer_core_api: VIEWER_CORE_API_VERSION,
        ui_shell: activeUiShellId(),
        plugins: getRegisteredPlugins().map((p) => ({id: p.id, version: p.version})),
        // The engine the user prefers per operation (the admin policy below decides what is allowed).
        execution_path: {...preferred},
        execution_policy: useExecutionPolicyStore.getState().policy,
        user_agent: typeof navigator !== "undefined" ? navigator.userAgent : "",
        viewport: typeof window !== "undefined" ? {width: window.innerWidth, height: window.innerHeight, dpr: window.devicePixelRatio || 1} : null,
        ...viewFacts(),
    };
}

/** The procedural model open in the builder, with its undo depth, or null. */
export function captureBuilder(): Record<string, unknown> | null {
    const {active, past, future} = useCellBuilderStore.getState() as unknown as {active?: object | null; past?: readonly unknown[]; future?: readonly unknown[]};
    return active ? {...active, undoable: past?.length ?? 0, redoable: future?.length ?? 0} : null;
}

/** The models open in the viewer and the builder (scope, source keys, builder model and its undo depth). */
export function captureModel(): Record<string, unknown> | null {
    const session = useModelSessionStore.getState().session;
    const builder = captureBuilder();
    const sources = session ? [...session.groups.keys()] : [];
    if (!sources.length && !builder && !session?.identity.sourceName) return null;
    return {
        // The scope the model came from: the storage browser may be in another one by now.
        scope: sourceOrigin(session?.identity.sourceName ?? "")?.scope ?? currentScopePart(),
        kind: session?.identity.kind ?? null,
        source: session?.identity.sourceName ?? null,
        sources,
        builder,
    };
}

/** The sequence on the clock as JSON text, or null when none is loaded. Loaded lazily: the
 *  sequences module brings the player with it. */
export async function captureSequence(): Promise<{text: string; name: string; duration: number} | null> {
    const {loadedSequence} = await import("@/state/animation/sequences");
    const doc = loadedSequence();
    if (!doc) return null;
    const {serialiseSequence} = await import("@/state/animation/animatedSequence");
    return {text: serialiseSequence(doc), name: doc.name, duration: doc.duration};
}

/** A screenshot of the view on screen, whichever renderer draws it, as a PNG data URL (960 x 540, enough to see what is wrong), or null. */
export async function captureScreenshot(): Promise<string | null> {
    try {
        const viewport = activeViewport();
        const canvas = viewport?.picture ? viewport.picture(960, 540) : (await import("@/utils/takeScreenshot")).screenshotCanvas(960, 540);
        return canvas ? canvas.toDataURL("image/png") : null;
    } catch (err) {
        console.warn("issue report: no screenshot", err);
        return null;
    }
}
