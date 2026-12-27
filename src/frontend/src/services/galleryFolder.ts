// "Walk this folder" on a folder: the gallery's FILES walk, narrowed to the files under it.
//
// The folder may be in another scope than the one being viewed -- an export writes into whatever
// scope the user chose -- so the scope is switched first (the gallery walks the CURRENT scope's
// listing; switching re-reads it). The listing is asked for again either way: an export that just
// finished has written files the listing read before it does not have.

import {galleryFolderOrder} from "@/assets/searchExport";
import {NARROW_QUERY, mediaMatches} from "@/layout/breakpoints";
import {CORE_PANEL_IDS, hide} from "@/layout/panelActions";
import {canOpenInScene} from "@/utils/scene/fileKinds";
import {useGalleryStore} from "@/state/galleryStore";
import {scopeFromUrlPart, scopeUrlPart, useScopeStore} from "@/state/scopeStore";
import {request_list_of_files_from_server} from "@/utils/server_info/handlers/request_list_of_files_from_server";

/** Why a walk of ``folder`` (null: the whole scope) can't start now, or null: what `GalleryControls`
 *  would step through is counted, not what is stored. */
export function walkReason(keys: readonly string[], folder: string | null): string | null {
    const stops = folder === null ? keys.filter(canOpenInScene) : galleryFolderOrder(keys, folder, null, canOpenInScene);
    if (stops.length) return null;
    const under = folder ? `${folder.replace(/^\/+|\/+$/g, "")}/` : "";
    const any = keys.some((k) => k.startsWith(under));
    return any ? "Nothing here can be shown in 3D" : "Nothing is stored here yet";
}

/** On a phone the file list lies over the model being walked through. */
function makeRoom(): void {
    if (mediaMatches(NARROW_QUERY)) hide(CORE_PANEL_IDS.storage);
}

export function openFolderInGallery(scope: string, folder: string): void {
    const folderKey = folder.replace(/^\/+|\/+$/g, "");
    const scopes = useScopeStore.getState();
    if (scopeUrlPart(scopes.current) !== scope) {
        const option = scopes.available.find((s) => scopeUrlPart(s) === scope) ?? scopeFromUrlPart(scope);
        scopes.setCurrent(option);
    }
    const gallery = useGalleryStore.getState();
    gallery.setFolderFilter({scope, folder: folderKey});
    gallery.setWalk("files");
    gallery.setEnabled(true);
    makeRoom();
    void request_list_of_files_from_server();
}

/** "Walk this folder" from the storage panel's header: the FILES walk over the scope on show (no
 *  folder filter), the same gallery mode Shift+W turns on. */
export function walkScopeInGallery(): void {
    const gallery = useGalleryStore.getState();
    gallery.setFolderFilter(null);
    gallery.setWalk("files");
    gallery.setEnabled(true);
    makeRoom();
}
