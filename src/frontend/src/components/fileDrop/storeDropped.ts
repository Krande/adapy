// Upload dropped files to a chosen scope and folder, then (optionally) open them. Sequential, as
// the storage panel's batch upload is (each file is its own presigned PUT); a failed file is
// collected and reported at the end rather than stopping the rest.
import {requestScopeChange} from "@/utils/scope/scopeChange";
import {useLoadQueueStore} from "@/state/loadQueueStore";
import {type ScopeOption, scopeUrlPart, useScopeStore} from "@/state/scopeStore";
import {storedKey} from "@/utils/fileDrop/dropLogic";
import {uploadFile} from "@/utils/scene/handlers/upload_source_file";

export interface StoreDroppedOptions {
    scope: ScopeOption;
    /** "" for the top level. */
    folder: string;
    open: boolean;
    onProgress?: (name: string, loaded: number, total: number) => void;
}

export interface StoreDroppedResult {
    /** Keys (within the scope) of the files that were stored. */
    stored: string[];
    failed: {name: string; error: unknown}[];
}

export async function storeDroppedFiles(files: readonly File[], opts: StoreDroppedOptions): Promise<StoreDroppedResult> {
    const scopeUrl = scopeUrlPart(opts.scope);
    const stored: string[] = [];
    const failed: StoreDroppedResult["failed"] = [];
    for (let i = 0; i < files.length; i++) {
        const file = files[i];
        const label = files.length > 1 ? `${file.name} (${i + 1}/${files.length})` : file.name;
        opts.onProgress?.(label, 0, file.size);
        try {
            // No conversion on upload: opening a file is what converts it (the load queue).
            await uploadFile(file, {
                scope: scopeUrl,
                folder: opts.folder || undefined,
                autoConvert: false,
                onProgress: (loaded, total) => opts.onProgress?.(label, loaded, total || file.size),
            });
            stored.push(storedKey(opts.folder, file.name));
        } catch (error) {
            console.error("upload failed", file.name, error);
            failed.push({name: file.name, error});
        }
    }

    if (opts.open && stored.length) {
        // The load queue opens keys of the CURRENT scope, so a drop stored elsewhere switches to
        // it first (asking, as any scope switch does, when that would unload models).
        const cur = useScopeStore.getState().current;
        const here = cur?.kind === opts.scope.kind && cur?.id === opts.scope.id;
        if (here || (await requestScopeChange(opts.scope))) {
            for (const key of stored) useLoadQueueStore.getState().enqueue({name: key});
        }
    }
    return {stored, failed};
}
