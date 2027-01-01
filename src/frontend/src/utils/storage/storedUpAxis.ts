// Saying which way is up in stored GLBs: each is read, turned (utils/glb/glbUpAxis.ts) and stored
// again under its name, by the same upload as any file, so the same rights and limits apply.
import {capabilities} from "@/services/capabilities";
import {withUpAxis, type UpAxis} from "@/utils/glb/glbUpAxis";
import {fetchModelBytes, readStoredBlob} from "@/utils/scene/storedBlob";

/** The files among `keys` this can be said of: GLBs, and not CI versions, which are read-only. */
export function turnableKeys(keys: Iterable<string>): string[] {
    return [...keys].filter((k) => /\.glb$/i.test(k) && !k.replace(/^\/+/, "").startsWith("versions/"));
}

export interface UpAxisDeps {
    read(scope: string, key: string): Promise<ArrayBuffer>;
    /** The stored version, or null where the store does not say. */
    version(scope: string, key: string): Promise<string | null>;
    store(scope: string, key: string, file: File): Promise<void>;
}

const stored: UpAxisDeps = {
    read: async (scope, key) =>
        (await readStoredBlob(scope, key, ({url, headers}) => fetchModelBytes(url, headers ? {headers} : undefined)))!,
    version: async (scope, key) => {
        try {
            return (await capabilities.files.requestDownloadUrl(scope, key)).etag ?? null;
        } catch {
            return null; // a store without links: nothing to compare
        }
    },
    store: async (scope, key, file) => {
        const {uploadFile} = await import("@/utils/scene/handlers/upload_source_file");
        await uploadFile(file, {scope, folder: key.includes("/") ? key.slice(0, key.lastIndexOf("/")) : undefined, autoConvert: false});
    },
};

/** Store `key` with its contents read as `up`. False when they already were, and nothing was stored. */
export async function setStoredUpAxis(scope: string, key: string, up: UpAxis, deps: UpAxisDeps = stored): Promise<boolean> {
    const before = await deps.version(scope, key);
    const turned = await withUpAxis(new Blob([await deps.read(scope, key)]), up);
    if (!turned) return false;
    // Somebody else's newer file must not be put back to the one read here.
    if (before !== (await deps.version(scope, key))) throw new Error("the file was replaced meanwhile; try again");
    await deps.store(scope, key, new File([turned], key.split("/").pop()!, {type: "model/gltf-binary"}));
    return true;
}
