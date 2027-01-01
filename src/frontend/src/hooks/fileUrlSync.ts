import {useModelState} from "@/state/modelState";
import {useServerInfoStore} from "@/state/serverInfoStore";
import {scopeUrlPart, useScopeStore} from "@/state/scopeStore";
import {
    linkOfScene,
    originsAfterListing,
    searchWithFileLink,
    useFileLinkStore,
    type FileLink,
    type SourceOrigin,
} from "@/hooks/fileLink";
import {isSharedCopy} from "@/utils/groups/localSources";
import {noteOwnLink} from "@/utils/openedByRunLink";

export type {FileLink} from "@/hooks/fileLink";
export {currentFileLink, useFileLinkStore} from "@/hooks/fileLink";

// Keep ``?file=<storage key>&scope=<scope>`` in the address bar on the stored file the scene shows,
// so the address can be bookmarked and a reload opens the file again (REST mode).
//
// Only a STORED file is linked: one its scope's storage lists, or that a link opened. A file opened
// from disk and published geometry have no key; the address then stays on the last stored file still
// in the scene. A model belongs to the scope that was current as it loaded, so switching scope
// leaves the link where it was.
//
// Nothing is written while a link is being opened or the previous page's scene restored
// (`holdAddress`): the address says what is asked for until it is known what came of it. The entry
// in the history is replaced, never added to, and a burst of changes is written once (Safari refuses
// more than 100 history calls in 30 seconds).

const WRITE_DELAY_MS = 150;

let origins = new Map<string, SourceOrigin>();
/** What a link is opening now: known to be stored, whatever the listing says. */
let expected: FileLink | null = null;
/** The page's link while nothing was opened since: `under` is the model that was on top then. */
let kept: {file: string; under: string | null} | null = null;
/** The page's own link is held until it has been read. */
let linkRead = false;
let holds = 0;
/** Reloads of what the scene shows, running now (`holdLinksOverReload`). */
let reloads = 0;
let timer: ReturnType<typeof setTimeout> | null = null;
let following = 0;
let offStores: (() => void) | null = null;

function write(link: FileLink | null): void {
    const {pathname, search, hash} = window.location;
    const next = searchWithFileLink(search, link);
    if (next === search) return;
    try {
        window.history.replaceState(window.history.state, "", `${pathname}${next}${hash}`);
        noteOwnLink(link?.file ?? null);
    } catch (err) {
        console.warn("[fileUrlSync] the address could not be updated", err);
    }
}

function sync(): void {
    if (!following || !linkRead || holds > 0) return;
    const s = useModelState.getState();
    if (kept && kept.under !== s.loadedSourceName) kept = null;
    const link = linkOfScene(s.loadedSourceNames, kept?.file ?? s.loadedSourceName, origins);
    const now = useFileLinkStore.getState().link;
    if (link?.file !== now?.file || link?.scope !== now?.scope || link?.derived !== now?.derived) useFileLinkStore.setState({link});
    if (timer) clearTimeout(timer);
    timer = setTimeout(() => {
        timer = null;
        if (holds === 0) write(useFileLinkStore.getState().link);
    }, WRITE_DELAY_MS);
}

const currentScope = () => scopeUrlPart(useScopeStore.getState().current);
const listedKeys = () => new Set(useServerInfoStore.getState().serverFileObjects.map((f) => f.name));

function followModels(names: ReadonlySet<string>): void {
    const scope = currentScope();
    // (a reload takes the models out first: they come back from where they were)
    const fresh = new Map<string, SourceOrigin>(reloads > 0 ? origins : []);
    for (const name of names) {
        // A file of that name may be listed here: the copy is another one, and nothing links to it.
        if (isSharedCopy(name)) continue;
        const known = origins.get(name);
        if (known) fresh.set(name, known);
        else if (expected?.file === name) fresh.set(name, {scope: expected.scope, linkable: true, listed: false, derived: expected.derived});
        else fresh.set(name, {scope, linkable: false, listed: false});
    }
    const keys = listedKeys();
    // (a listing not read yet lists nothing: it takes no link away)
    origins = keys.size ? originsAfterListing(fresh, scope, keys) : fresh;
}

/** The link the page was opened with has been read (there may be none). */
export function pageLinkRead(): void {
    linkRead = true;
    sync();
}

/** ``link`` is being opened: the model that arrives under its name is that file. */
export function expectLinkedFile(link: FileLink): void {
    expected = link;
}

/** What is known of the model in the scene under `name`: the scope it came from, and whether storage has it. */
export function sourceOrigin(name: string): Readonly<SourceOrigin> | null {
    return origins.get(name) ?? null;
}

/** The link's file is in the scene, or did not open. The restore may have loaded other models on top
 *  of it: the address stays the link's until the user opens (or closes) something. */
export function linkedFileSettled(): void {
    const s = useModelState.getState();
    kept = expected && s.loadedSourceNames.has(expected.file) ? {file: expected.file, under: s.loadedSourceName} : null;
    expected = null;
}

/** Leave the address alone until the returned release is called. */
export function holdAddress(): () => void {
    holds += 1;
    let held = true;
    return () => {
        if (!held) return;
        held = false;
        holds -= 1;
        sync();
    };
}

/** The models on screen are about to be loaded again, into another viewport: until the returned release
 *  is called the address stays, and a model that leaves the scene keeps the link it had. */
export function holdLinksOverReload(): () => void {
    reloads += 1;
    const release = holdAddress();
    let held = true;
    return () => {
        if (!held) return;
        held = false;
        reloads -= 1;
        if (offStores) followModels(useModelState.getState().loadedSourceNames);
        release();
    };
}

/** Start following the scene's files; returns the stop. */
export function startFileUrlSync(): () => void {
    following += 1;
    if (!offStores) {
        const offModel = useModelState.subscribe((s, prev) => {
            if (s.loadedSourceNames === prev.loadedSourceNames && s.loadedSourceName === prev.loadedSourceName) return;
            followModels(s.loadedSourceNames);
            sync();
        });
        const offListing = useServerInfoStore.subscribe((s, prev) => {
            if (s.serverFileObjects === prev.serverFileObjects) return;
            origins = originsAfterListing(origins, currentScope(), listedKeys());
            sync();
        });
        offStores = () => {
            offModel();
            offListing();
        };
        followModels(useModelState.getState().loadedSourceNames);
    }
    return () => {
        following -= 1;
        if (following > 0) return;
        offStores?.();
        offStores = null;
    };
}

/** For tests: a page just opened. */
export function resetFileUrlSync(): void {
    if (timer) clearTimeout(timer);
    timer = null;
    offStores?.();
    offStores = null;
    following = 0;
    holds = 0;
    reloads = 0;
    linkRead = false;
    expected = null;
    kept = null;
    origins = new Map();
    useFileLinkStore.setState({link: null});
}
