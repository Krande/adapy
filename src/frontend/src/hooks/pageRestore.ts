// What the page's link (useUrlParamLoad) and the scene restore (useSceneRestore) tell each other, so
// that a file both know about is opened once.

import type {LinkedView} from "@/hooks/fileLink";

export interface PageLink {
    file: string;
    /** The restore opens the file, with the camera and the other models it recorded: the link does not. */
    byRestore: boolean;
    /** `byRestore` is known. */
    decided: Promise<void>;
    view: LinkedView | null;
    /** The link's own load has finished, or was given up. */
    done: Promise<void>;
}

let link: PageLink | null = null;
let restoreMounted = false;
let restoreDone: () => void = () => undefined;
let restored = new Promise<void>((resolve) => (restoreDone = resolve));

/** The page has a scene restore, which will settle (a shell can mount the link hook alone). */
export function noteRestoreMounted(): void {
    restoreMounted = true;
}
export const hasRestore = (): boolean => restoreMounted;

export function setPageLink(l: PageLink): void {
    link = l;
}
export const pageLink = (): PageLink | null => link;

/** The restore is over (or there was nothing to restore). */
export function settleRestore(): void {
    restoreDone();
}
export const whenRestored = (): Promise<void> => restored;

/** For tests: a page just opened. */
export function resetPageRestore(): void {
    link = null;
    restoreMounted = false;
    restored = new Promise<void>((resolve) => (restoreDone = resolve));
}
