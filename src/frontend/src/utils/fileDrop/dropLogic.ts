// The rules of the app-wide file drop, kept free of React and the viewer so they can be tested
// alone: which drags are ours, when the "drop here" overlay is up, which files go on to the
// dialog, which scopes it offers and where a stored file ends up.
import type {ScopeOption} from "@/state/scopeStore";
import {collectFolderPaths, isUiHiddenKey} from "@/utils/storage/fileTree";

/** A drag from the desktop carries "Files". An in-app drag (a storage row, a panel tab) does not,
 *  and is left to the target it is meant for. */
export function dragCarriesFiles(types: ArrayLike<string> | null | undefined): boolean {
    return Array.from(types ?? []).includes("Files");
}

/** Whether the window-level drop handler takes a drop: it carries files and no inner drop zone
 *  (the storage list, the convert page) has taken it with `preventDefault`. */
export function dropIsOurs(e: {defaultPrevented: boolean; types: ArrayLike<string> | null | undefined}): boolean {
    return !e.defaultPrevented && dragCarriesFiles(e.types);
}

/** `dragenter` / `dragleave` fire for every element the pointer crosses, so "the drag is over the
 *  window" is a depth count: up on enter, down on leave, zero when it left or the drop happened. */
export type DragDepthEvent = "enter" | "leave" | "end";

export function dragDepthStep(depth: number, ev: DragDepthEvent): number {
    if (ev === "enter") return depth + 1;
    if (ev === "leave") return Math.max(0, depth - 1);
    return 0;
}

export interface DroppedPlan {
    readonly kind: "scene" | "upload" | "refuse";
    readonly reason?: string;
}

export interface SplitDrop<F> {
    /** Refused files with the reason, to be told once. */
    readonly refused: {file: F; reason: string}[];
    /** The rest: what the dialog is about. */
    readonly accepted: F[];
    /** Every accepted file opens in the browser as it is (GLB / glTF): "Open without storing" applies. */
    readonly allLocal: boolean;
}

export function splitDropped<F extends {name: string}>(files: readonly F[], planOf: (name: string) => DroppedPlan): SplitDrop<F> {
    const refused: {file: F; reason: string}[] = [];
    const accepted: F[] = [];
    let allLocal = true;
    for (const file of files) {
        const plan = planOf(file.name);
        if (plan.kind === "refuse") {
            refused.push({file, reason: plan.reason ?? "This file cannot be opened in the viewer."});
            continue;
        }
        accepted.push(file);
        if (plan.kind !== "scene") allLocal = false;
    }
    return {refused, accepted, allLocal: accepted.length > 0 && allLocal};
}

const sameScope = (a: ScopeOption | null, b: ScopeOption | null) => !!a && !!b && a.kind === b.kind && a.id === b.id;

/** The scopes a drop can be stored in: the user's own and the projects they belong to, the shared
 *  scope for an admin (or when it is the one being browsed: the server decides there). Corpora and
 *  the provider store have their own admin upload flows and are never offered. */
export function uploadScopes(available: readonly ScopeOption[], current: ScopeOption | null, isAdmin: boolean): ScopeOption[] {
    return available.filter(
        (s) => s.kind === "user" || s.kind === "project" || (s.kind === "shared" && (isAdmin || sameScope(s, current))),
    );
}

/** The scope the dialog starts on: the current one when it is offered, else the first offered. */
export function defaultUploadScope(offered: readonly ScopeOption[], current: ScopeOption | null): ScopeOption | null {
    return offered.find((s) => sameScope(s, current)) ?? offered[0] ?? null;
}

/** Folders to offer for a scope's listing: every folder on a visible key, intermediate ones too. */
export function folderChoices(keys: readonly string[]): string[] {
    return collectFolderPaths(
        keys.filter((k) => !isUiHiddenKey(k)),
        (k) => k,
    );
}

/** The key a dropped file is stored under in `folder` ("" or undefined for the top level). */
export function storedKey(folder: string | undefined, name: string): string {
    const f = (folder ?? "").replace(/^\/+|\/+$/g, "");
    return f ? `${f}/${name}` : name;
}
