import {useEffect, useRef} from "react";
import {type ScopeOption, scopeFromUrlPart, scopeUrlPart, useScopeStore} from "@/state/scopeStore";
import {useViewerRefs} from "@/state/AdaViewerContext";
import {useSceneRestoreStore} from "@/state/sceneRestoreStore";
import {runtime} from "@/runtime/config";
import {capabilities} from "@/services/capabilities";
import {dispatchPluginUrlParams} from "@/plugins/urlParams";
import {loadedByShellSwitch} from "@/plugins/uiShells";
import {pollUntilTerminal} from "@/hooks/useJobPoll";
import {useModelState} from "@/state/modelState";
import {PROCEDURAL_PARAM, openProceduralFromUrl} from "@/hooks/proceduralDeepLink";
import {withoutReadParams} from "@/hooks/deepLinkParams";
import {applyViewParams} from "@/hooks/viewParams";
import {VIEW_PARAM, parseView} from "@/hooks/fileLink";
import {expectLinkedFile, holdAddress, linkedFileSettled, pageLinkRead, startFileUrlSync} from "@/hooks/fileUrlSync";
import {type LinkProblem, linkProblemText, loadLinkedFile, scopeReadable, whyNotOpened} from "@/hooks/linkedFile";
import {type PageLink, hasRestore, setPageLink, whenRestored} from "@/hooks/pageRestore";

// Consume ``?scope=...&file=...`` query params on viewer mount.
//
// Counterpart to the /convert page's "View in 3D" deep-link. The
// /convert UI hands off the converted source name through the URL;
// this hook waits for both the scope list (populated by AuthGate's
// /api/me call) and the three.js scene (mounted by ThreeCanvas) to
// be ready, then switches scope if requested and dispatches the
// regular `overlay_file_in_scene` load.
//
// Params consumed:
//   ?file   — source key under the active scope (e.g. ``cantilever.step``)
//   ?scope  — optional scopeUrlPart token (``user:me`` / ``project:abc``)
//   ?derived — the converted blob to load for it (a /convert hand-off)
//   ?view   — where the camera stands (a copied link, fileLink.ts)
//   ?procedural — a procedural model id, opened in the cell builder (see
//                 proceduralDeepLink.ts; ``?mode=build`` puts the shell there). With
//                 ``?file=`` as well, both open: the file in the scene, the model in
//                 the builder - they are separate states, and dropping either would
//                 lose a link's half without a word.
//   ?grid ?snap — the builder's grid step and snap distance (viewParams.ts; kept in the URL)
//
// ?file / ?scope / ?derived stay in the address while the link opens, and from then on
// say what is in the scene (fileUrlSync.ts): the file once it is open, nothing when it did
// not open. ?view (a copied link's camera) and ?procedural go once they are read: they
// say how the page was opened, not what it shows now. The other params belong to someone
// else and may not have been read yet: ``?mode=`` is the shell's, read when the shell
// installs - which can be AFTER the scope list arrives here.
//
// The link is opened ONCE a page, however often the hook is mounted, and not at all when
// the scene restore is about to open the same file (a reload): the restore brings its
// camera, hidden objects and the other models back too.
//
// REST-only; in WS / desktop builds we never get here.

/** Take what is read once out of the address, keeping the rest and the history entry. */
function dropReadParams(): void {
    const {pathname, search, hash} = window.location;
    const next = withoutReadParams(search);
    if (next !== search) window.history.replaceState(window.history.state, "", `${pathname}${next}${hash}`);
}

const SCENE_WAIT_INTERVAL_MS = 100;
const SCENE_WAIT_MAX_MS = 15000;

/** The page's link has been taken up. Of the page, not of the hook: a remount opens nothing again. */
let consumed = false;

/** For tests: a page just opened. */
export function resetUrlParamLoad(): void {
    consumed = false;
}

/** Whether the scene restore of this page will load ``file`` of ``scope``. */
async function restoreBrings(scope: string, file: string): Promise<boolean> {
    if (!hasRestore() || !capabilities.files.supports("blobUrl")) return false;
    if (!useSceneRestoreStore.getState().enabled && !loadedByShellSwitch()) return false;
    const {readSceneRecord, recordedSourceName} = await import("@/utils/scene/sceneRecord");
    return readSceneRecord(scope).models.some((m) => m.kind === "file" && recordedSourceName(m) === file);
}

/** The scope a link names: one of the user's, or another the server lets them read (an admin's). */
async function linkedScope(part: string, available: readonly ScopeOption[]): Promise<ScopeOption | null> {
    const own = available.find((s) => scopeUrlPart(s) === part);
    if (own) return own;
    const other = scopeFromUrlPart(part);
    if (scopeUrlPart(other) !== part) return null;
    return (await scopeReadable(part)) === "yes" ? other : null;
}

async function say(problem: LinkProblem, file: string, scope: string): Promise<void> {
    const {showNotice} = await import("@/state/noticeToast");
    showNotice(linkProblemText(problem, file, scope), {stay: true});
}

export function useUrlParamLoad(): void {
    // The scene of the provider this hook is mounted under — the one whose
    // canvas the deep-linked file is about to be loaded into.
    const {scene: sceneRef} = useViewerRefs();
    const pluginParamsOffered = useRef(false);
    const available = useScopeStore((s) => s.available);

    // The address follows the stored file the scene shows (fileUrlSync.ts).
    useEffect(() => {
        if (!runtime.isRestMode()) return;
        return startFileUrlSync();
    }, []);

    useEffect(() => {
        if (consumed) return;
        if (!runtime.isRestMode()) return;

        // Offer the deep-link query params to registered plugin url-param
        // handlers once on mount (independent of core's ?file= handling below,
        // and before it — a plugin may claim params even with no file load).
        // Fully isolated; core routing is unchanged.
        if (!pluginParamsOffered.current) {
            pluginParamsOffered.current = true;
            void dispatchPluginUrlParams(window.location.search);
            // ?grid= / ?snap=: the builder's grid for the model the link opens (viewParams.ts).
            applyViewParams(window.location.search);
        }

        // Need the scope list before we can resolve ``?scope=user:me``.
        // AuthGate populates ``available`` from /api/me; until then the
        // hook re-runs each store update without doing anything.
        if (available.length === 0) return;
        consumed = true;

        const params = new URLSearchParams(window.location.search);
        const file = params.get("file");
        const scopeParam = params.get("scope");
        const derived = params.get("derived") ?? undefined;
        const procedural = params.get(PROCEDURAL_PARAM);
        const view = parseView(params.get(VIEW_PARAM));
        const release = holdAddress();
        pageLinkRead();
        dropReadParams();

        let linkDone: () => void = () => undefined;
        const done = new Promise<void>((resolve) => (linkDone = resolve));
        // Known at once, so that the restore waits for this link; who opens the file is settled below.
        const link: PageLink | null = file ? {file, byRestore: false, view, done, decided: Promise.resolve()} : null;

        const open = async (): Promise<void> => {
            // A link with only ?scope= (a local viewer's, say) still picks the scope: else the
            // tab keeps the one it had and Storage lists another scope than the link names.
            if (scopeParam) {
                const scope = await linkedScope(scopeParam, available);
                if (!scope) {
                    // Not the same name in whatever scope is open: that would be another file.
                    if (file || procedural) await say("scope", file ?? "", scopeParam);
                    return;
                }
                if (scopeUrlPart(useScopeStore.getState().current) !== scopeParam) useScopeStore.getState().setCurrent(scope);
            }
            const scopeKey = scopeUrlPart(useScopeStore.getState().current);
            if (procedural) {
                // A model: no scene to wait for (the cell builder draws once it has the
                // document).
                void openProceduralFromUrl(scopeKey, procedural);
            }
            if (!file || !link) return;
            link.byRestore = !derived && (await restoreBrings(scopeKey, file));
            decide();
            const loaded = () => useModelState.getState().loadedSourceNames.has(file);
            expectLinkedFile({file, scope: scopeKey, derived});
            const camera = view ? {v: 1 as const, translation: null, ...view} : null;
            let error: unknown;
            let cancelled = false;
            if (link.byRestore) {
                await whenRestored();
            } else if (!loaded()) {
                // Wait for the three.js scene to be mounted before dispatching: ThreeCanvas sets
                // ``sceneRef.current`` in its ``onCreated``, a few render ticks into a cold load.
                const waited = await pollUntilTerminal({
                    fetch: async () => sceneRef.current,
                    terminal: (scene) => scene != null,
                    fetchFirst: true,
                    intervalMs: SCENE_WAIT_INTERVAL_MS,
                    deadlineMs: SCENE_WAIT_MAX_MS,
                });
                if (waited.outcome !== "terminal") {
                    // eslint-disable-next-line no-console
                    console.warn("[useUrlParamLoad] scene never mounted; giving up on", file);
                    return;
                }
                // Placed by the session: the loader's own fit comes a frame after the model, and would
                // move the camera away from where the link puts it.
                const {beginBulkLoad, endBulkLoad} = await import("@/utils/scene/loadingView");
                const session = camera ? beginBulkLoad(scopeKey, "page-link", {view: camera, save: false}) : null;
                const load = await loadLinkedFile(file, derived).finally(() => session && endBulkLoad(session));
                error = load.error;
                cancelled = !!load.cancelled;
            }
            if (loaded()) {
                // (again: a viewport that does not ask the session has framed the model itself)
                if (camera) (await import("@/utils/scene/loadingView")).applyLoadingView(camera);
                return;
            }
            const problem = await whyNotOpened(scopeKey, file, error);
            if (!(cancelled && problem === "failed")) await say(problem, file, scopeKey);
        };
        let decide: () => void = () => undefined;
        if (link) {
            link.decided = new Promise<void>((resolve) => (decide = resolve));
            setPageLink(link);
        }
        void open()
            .catch((err) => console.warn("[useUrlParamLoad] the link could not be opened", file, err))
            .finally(() => {
                decide();
                linkDone();
                // The restore may still be loading other models: the address waits for them too.
                void (hasRestore() ? whenRestored() : Promise.resolve()).then(() => {
                    linkedFileSettled();
                    release();
                });
            });
    }, [available, sceneRef]);
}
