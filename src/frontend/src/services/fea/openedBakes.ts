// Which bake of each FEA source this page has read, so that a page that stays open does not mix two.
//
// The field blobs, element tables and sidecars read from ``_derived/<source>.fea/`` are kept in memory
// by their key, which is the same for every bake of a source. When a source is opened again and its
// bake is of another version (the file was replaced, or baked anew), what is kept is dropped first.

import {clearElemFieldBlobCache} from "@/services/feaElemFieldBlob";
import {clearFeaElementPropsCache} from "@/services/feaElementProps";
import {clearFieldBlobCache} from "@/services/feaFieldBlob";
import type {FeaManifest} from "@/services/viewerApi";
import {clearFeaSidecarCache} from "./feaFieldDetail";

const opened = new Map<string, string>();

/** Called with each manifest a load is about to draw, before it reads a blob of it. */
export function noteOpenedBake(scope: string, sourceKey: string, manifest: FeaManifest): void {
    const id = `${scope}::${sourceKey.replace(/^\/+/, "")}`;
    // Without a version (a transport that names none) it may be another bake: start over.
    const version = manifest.source_etag ? `${manifest.bake_version ?? 0}|${manifest.source_etag}` : null;
    if (version !== null && opened.get(id) === version) return;
    const first = !opened.has(id);
    opened.set(id, version ?? "");
    if (first) return; // nothing of this source was read
    clearFieldBlobCache();
    clearElemFieldBlobCache();
    clearFeaSidecarCache();
    clearFeaElementPropsCache();
}
