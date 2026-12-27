import {runtime} from "@/runtime/config";
import {copyLinkReason, currentFileLink, linkCopiedNotice, shareUrl} from "@/hooks/fileLink";

// "Copy link to this view": the page's URL with the stored file the scene shows, its scope and where
// the camera stands (useUrlParamLoad opens it). Light to import (the command list does); the camera,
// the clipboard and the toast load when it runs.

/** Why the link can't be copied now, or null. */
export function copyLinkDisabledReason(linked = currentFileLink() !== null): string | null {
    return copyLinkReason(runtime.isRestMode(), linked);
}

export async function copyViewLink(): Promise<boolean> {
    if (copyLinkDisabledReason()) return false;
    const [{captureLoadingView}, {writeToClipboard}, {showNotice}] = await Promise.all([
        import("@/utils/scene/loadingView"),
        import("./copySelectionNames"),
        import("@/state/noticeToast"),
    ]);
    const link = currentFileLink();
    const url = shareUrl(window.location.href, link, captureLoadingView());
    if (!link || !url) return false;
    const ok = await writeToClipboard(url);
    const notice = ok ? linkCopiedNotice(link) : "Could not copy the link; the file is in the address bar";
    // A sentence needs longer than two words do.
    showNotice(notice, notice.length > 20 ? {ms: 6000} : undefined);
    return ok;
}
