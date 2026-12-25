// Whether this page was opened by a run's link: a URL that names what to show, with
// ``?procedural=`` (a model) or ``?file=`` (a file) -- what a local viewer's launcher
// opens after a run.
//
// WHY. Such a page is about that run. Jobs this browser remembers from an earlier
// session (the toast's `resumeTrackedJobs`, the `my-jobs` restore) belong to some other
// run -- browser storage is per origin, so with local viewers it is shared by every
// store ever served on the same port, and the server that ran them may be long gone.
// Restoring them showed a stranger's "restoring" toast over the run the user asked for.
//
// CAPTURED AT MODULE LOAD, which is why index.tsx imports this first: useUrlParamLoad
// consumes the link's params, so anything asking later could see a plain page.
//
// NOT EVERY ?file= IS A LINK. The viewer keeps the file on screen in the address bar
// (hooks/fileUrlSync), so a page the user reloads has one too. The file the page wrote
// itself is noted for the tab, and a page opening with that one is a plain reload.

const OWN_LINK_KEY = "ada:own-file-link";

/** The page put ``file`` in its own address (null: took it out). */
export function noteOwnLink(file: string | null): void {
    try {
        if (file === null) sessionStorage.removeItem(OWN_LINK_KEY);
        else sessionStorage.setItem(OWN_LINK_KEY, file);
    } catch {
        // No session storage: a reload then reads as a link.
    }
}

function ownLink(): string | null {
    try {
        return sessionStorage.getItem(OWN_LINK_KEY);
    } catch {
        return null;
    }
}

/** Whether ``search`` (a location's query string) is a run's link; ``own``: the file the page itself put there. Pure, for tests. */
export function isRunLinkSearch(search: string, own: string | null = null): boolean {
    const params = new URLSearchParams(search);
    const file = params.get("file");
    return !!(params.get("procedural") || (file && file !== own));
}

const captured: boolean = (() => {
    try {
        return isRunLinkSearch(globalThis.location?.search ?? "", ownLink());
    } catch {
        return false;
    }
})();

/** Whether the page was opened by a run's link (read at load, before the params were stripped). */
export function openedByRunLink(): boolean {
    return captured;
}
