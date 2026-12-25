// The pure half of the address bar's link to a stored file (fileUrlSync.ts writes it, useUrlParamLoad
// opens it, copyViewLink.ts shares it), apart from the stores so it is testable on its own and light
// enough for the command list to import.

import {create} from "zustand";

export interface FileLink {
    /** Key of the stored file. */
    file: string;
    /** URL form of the scope it is in (``user:me``, ``project:abc``). */
    scope: string;
    /** The converted blob a /convert hand-off named; belongs to that link's file only. */
    derived?: string;
}

/** Where the link's params are, and the camera's (a copied link only: see `encodeView`). */
export const VIEW_PARAM = "view";

/** ``search`` with ?file / ?scope / ?derived set to ``link`` (or removed when null); "" when nothing is left. */
export function searchWithFileLink(search: string, link: FileLink | null): string {
    const params = new URLSearchParams(search);
    const want = {file: link?.file, scope: link?.scope, derived: link?.derived};
    // Already so: the query is left as it is written (rewriting would re-encode everyone's params).
    if (Object.entries(want).every(([k, v]) => (params.get(k) ?? undefined) === v)) return search;
    for (const [k, v] of Object.entries(want)) {
        if (v) params.set(k, v);
        else params.delete(k);
    }
    const rest = params.toString();
    return rest ? `?${rest}` : "";
}

/** What is known of a model in the scene, by its scene name. */
export interface SourceOrigin {
    /** The scope it was loaded from. */
    scope: string;
    /** A link to it opens it: storage lists it, or a link just did open it. */
    linkable: boolean;
    /** Storage has listed it on this page (so a listing without it means it is gone). */
    listed: boolean;
    derived?: string;
}

/** ``origins`` after ``scope``'s storage listed ``keys``: what it lists can be linked, and what it no
 *  longer lists cannot (a file opened from disk, or published geometry, never was listed). */
export function originsAfterListing(
    origins: ReadonlyMap<string, SourceOrigin>,
    scope: string,
    keys: ReadonlySet<string>,
): Map<string, SourceOrigin> {
    const next = new Map(origins);
    for (const [name, o] of origins) {
        if (o.scope !== scope) continue;
        if (keys.has(name)) next.set(name, {...o, linkable: true, listed: true});
        else if (o.listed) next.set(name, {...o, linkable: false});
    }
    return next;
}

/** The link to what the scene shows: ``latest`` (the model on top) when it can be linked, else the
 *  last loaded one that can, else none. */
export function linkOfScene(
    names: Iterable<string>,
    latest: string | null,
    origins: ReadonlyMap<string, SourceOrigin>,
): FileLink | null {
    const inScene = [...names];
    const order = [...(latest !== null && inScene.includes(latest) ? [latest] : []), ...inScene.reverse()];
    for (const file of order) {
        const o = origins.get(file);
        if (o?.linkable) return o.derived ? {file, scope: o.scope, derived: o.derived} : {file, scope: o.scope};
    }
    return null;
}

/** Why "Copy link to this view" can't run now, or null. */
export function copyLinkReason(rest: boolean, linked: boolean): string | null {
    if (!rest) return "Needs a server: a viewer without one has no address to share a file by";
    if (!linked) return "Load a file from storage first";
    return null;
}

/** What to say once the link to ``link`` is copied. ``user:me`` is whoever opens it, so a link to a
 *  file in one's own storage leads anyone else to theirs. */
export function linkCopiedNotice(link: FileLink): string {
    return isPersonalScope(link.scope)
        ? "Link copied. The file is in your own storage, so the link works only for you."
        : "Link copied";
}

/** Whether ``scope`` (URL form) is the caller's own storage. */
function isPersonalScope(scope: string): boolean {
    return scope.split(":")[0] === "user";
}

// --- the camera ---------------------------------------------------------------------------------

type Vec3 = [number, number, number];

/** A camera in the model's own coordinates. */
export interface LinkedView {
    position: Vec3;
    target: Vec3;
    up: Vec3;
}

/** ``view`` as one short param: position, target and up, nine numbers. */
export function encodeView(view: LinkedView): string {
    const n = (digits: number) => (x: number) => String(Number(x.toPrecision(digits)));
    return [...view.position.map(n(7)), ...view.target.map(n(7)), ...view.up.map(n(4))].join(",");
}

/** The camera of a ``?view=``, or null when it is not one. */
export function parseView(raw: string | null): LinkedView | null {
    if (!raw) return null;
    const v = raw.split(",").map((s) => (s.trim() === "" ? NaN : Number(s)));
    if (v.length !== 9 || !v.every(Number.isFinite)) return null;
    const view = {position: v.slice(0, 3) as Vec3, target: v.slice(3, 6) as Vec3, up: v.slice(6, 9) as Vec3};
    // Nothing to look at, or no way up.
    if (view.position.every((x, i) => x === view.target[i]) || view.up.every((x) => x === 0)) return null;
    return view;
}

// --- sharing ------------------------------------------------------------------------------------

/** Params that let someone in, or sign a storage address: never in a link that is handed on. */
const SECRET_PARAM =
    /(token|secret|passw|passphrase|credential|signature|session|ticket|api-?_?key|access-?_?key|auth)|^(sig|sign|code|state|nonce|key|jwt|bearer|x-(amz|goog|ms)-.*)$/i;

/** A shareable URL of this view: the page's URL with the file, its scope and the camera, and without
 *  anything secret (null without a file). */
export function shareUrl(href: string, link: FileLink | null, view: LinkedView | null = null): string | null {
    if (!link) return null;
    const url = new URL(href);
    url.username = "";
    url.password = "";
    url.search = searchWithFileLink(url.search, link);
    for (const k of [...url.searchParams.keys()]) if (SECRET_PARAM.test(k)) url.searchParams.delete(k);
    const inHash = new URLSearchParams(url.hash.replace(/^#[/?]?/, ""));
    if ([...inHash.keys()].some((k) => SECRET_PARAM.test(k) && inHash.get(k))) url.hash = "";
    if (view) url.searchParams.set(VIEW_PARAM, encodeView(view));
    else url.searchParams.delete(VIEW_PARAM);
    return url.toString();
}

/** The stored file the address bar links to, or null (a store, so a Copy link button can follow it). */
export const useFileLinkStore = create<{link: FileLink | null}>(() => ({link: null}));

export function currentFileLink(): FileLink | null {
    return useFileLinkStore.getState().link;
}
