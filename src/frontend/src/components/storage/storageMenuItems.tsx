// Single source of truth for the storage panel's file/folder action
// menus. Both entry points — the per-row kebab (touch/mobile) and the
// right-click context menu (desktop) — render the same items, so an
// action added here shows up in both without divergence.
//
// Mutating items (rename / move / delete / new subfolder) are included
// only when ``ctx.canMutate`` is set: personal scope for everyone,
// admin elsewhere (see useStorageMutations). VersionsTree rows pass
// ``canMutate: false`` regardless — CI version blobs stay read-only.

import {KebabMenuItem} from "@/components/common/PositionedMenu";
import {ServerFileEntry} from "@/state/serverInfoStore";

export interface FileMenuContext extends PlacementMenuContext, UpAxisMenuContext {
    isLoaded: boolean;
    /** This row (or another) is busy loading into the scene. */
    busy: boolean;
    /** No usable view target (legacy convert can't produce a GLB and
     * the format isn't a streaming source) — Load is disabled. */
    loadDisabled?: boolean;
    canMutate: boolean;
    onToggle: (nextChecked: boolean) => void;
    /** REST + convert mode only: streaming STEP load for big assemblies. */
    onLoadStreamer?: () => void;
    /** REST mode only. */
    onDownload?: () => void;
    /** Offered only when the host converts files. */
    onConvert?: () => void;
    /** A finite element mesh (`fem-model` subject): offer it to the FEA providers and open the
     *  Simulations panel with it chosen ("Run FEA on this…"). */
    onRunFea?: () => void;
    /** Copy the file's storage path (the key shown in the menu header). */
    onCopyPath?: () => void;
    onRename?: () => void;
    onMoveToFolder?: () => void;
    onDelete?: () => void;
    /** Stop this row's load; while set and busy, it takes the load toggle's place. */
    onCancelLoad?: () => void;
    /** Clear this row's load error or cancellation. */
    onDismissLoadStatus?: () => void;
    /** The selection's actions, on a row that is part of it. */
    selection?: SelectionMenuContext;
}

/** The actions on a selection of several rows, offered in a selected row's menu. */
export interface SelectionMenuContext {
    count: number;
    /** It includes CI version files, which cannot be moved or deleted. */
    hasVersions: boolean;
    /** A bulk action is running. */
    busy?: boolean;
    /** False when nothing selected can be shown. */
    canLoad?: boolean;
    onLoad: () => void;
    onUnload: () => void;
    /** Absent without mutate rights. */
    onMove?: () => void;
    /** Absent without mutate rights. */
    onDelete?: () => void;
    onClear: () => void;
}

/** The "N selected" group, for a selection of two or more; none otherwise. */
export function selectionMenuItems(sel: SelectionMenuContext | undefined): KebabMenuItem[] {
    if (!sel || sel.count < 2) return [];
    const n = sel.count;
    const versionsNote = sel.hasVersions ? "The selection includes CI version files, which are read-only." : undefined;
    const items: KebabMenuItem[] = [
        {
            key: "selection-load",
            label: `Load ${n} selected`,
            separatorBefore: true,
            disabled: sel.busy || sel.canLoad === false,
            onClick: sel.onLoad,
        },
        {key: "selection-unload", label: `Unload ${n} selected`, disabled: sel.busy, onClick: sel.onUnload},
    ];
    if (sel.onMove) {
        items.push({
            key: "selection-move",
            label: `Move ${n} selected to folder…`,
            disabled: sel.busy || sel.hasVersions,
            title: versionsNote,
            onClick: sel.onMove,
        });
    }
    items.push({key: "selection-clear", label: "Clear selection", disabled: sel.busy, onClick: sel.onClear});
    if (sel.onDelete) {
        items.push({
            key: "selection-delete",
            label: `Delete ${n} selected`,
            destructive: true,
            disabled: sel.busy || sel.hasVersions,
            title: versionsNote ?? "Deletes the selected items, and the files' converted view caches.",
            onClick: sel.onDelete,
        });
    }
    return items;
}

/** Placement entries shared by file rows and procedural-model rows.
 *
 * Any loaded scene source can be moved — an uploaded GLB, a converted file, a
 * model's compiled result — so "put this one over there" must not have a
 * different answer depending on what produced the geometry. Both entries appear
 * only when the thing is actually IN the scene; offering them for something
 * unloaded would be a control with nothing to act on. */
export interface PlacementMenuContext {
    /** True when this row's geometry is currently loaded. */
    isLoaded?: boolean;
    onPlaceNextTo?: () => void;
    onTranslate?: () => void;
    onResetPlacement?: () => void;
    /** True when it has been moved off the shared origin. */
    isOffset?: boolean;
}

function pushPlacementItems(items: KebabMenuItem[], ctx: PlacementMenuContext): void {
    if (!ctx.isLoaded) return;
    if (ctx.onPlaceNextTo) {
        items.push({
            key: "place-next-to",
            label: "Place next to existing",
            title: "Move this beside whatever else is loaded, along +X, with a gap.",
            separatorBefore: true,
            onClick: ctx.onPlaceNextTo,
        });
    }
    if (ctx.onTranslate) {
        items.push({
            key: "translate",
            label: "Translate…",
            title: "Set this item's offset from the shared origin.",
            onClick: ctx.onTranslate,
        });
    }
    if (ctx.isOffset && ctx.onResetPlacement) {
        items.push({
            key: "reset-placement",
            label: "Reset placement",
            title: "Return this item to the shared origin.",
            onClick: ctx.onResetPlacement,
        });
    }
}

export interface UpAxisMenuContext {
    /** Say which way is up in the GLB of this row, in the selected ones, or in a folder's. */
    onUpAxis?: () => void;
    /** How many files that is; the entry is left out for none. */
    upAxisCount?: number;
}

function pushUpAxisItem(items: KebabMenuItem[], ctx: UpAxisMenuContext & {canMutate: boolean}): void {
    if (!ctx.canMutate || !ctx.onUpAxis || !ctx.upAxisCount) return;
    items.push({
        key: "up-axis",
        label: ctx.upAxisCount > 1 ? `Which way is up… (${ctx.upAxisCount} GLB files)` : "Which way is up…",
        title: "For a GLB from another program that lies on its side.",
        onClick: ctx.onUpAxis,
    });
}

export function buildFileMenuItems(
    file: ServerFileEntry,
    ctx: FileMenuContext,
): KebabMenuItem[] {
    const items: KebabMenuItem[] = [];
    if (ctx.busy && ctx.onCancelLoad) {
        items.push({
            key: "cancel-load",
            label: "Cancel loading…",
            title: "Stop this load, and the conversion running for it.",
            onClick: ctx.onCancelLoad,
        });
    } else {
        items.push({
            key: "toggle-load",
            label: ctx.isLoaded ? "Unload from scene" : "Load into scene",
            disabled: ctx.busy || (!ctx.isLoaded && ctx.loadDisabled),
            title: !ctx.isLoaded && ctx.loadDisabled
                ? "No viewable target for this format"
                : undefined,
            onClick: () => ctx.onToggle(!ctx.isLoaded),
        });
    }
    if (ctx.onDismissLoadStatus) {
        items.push({
            key: "dismiss-load-status",
            label: "Dismiss load status",
            title: "Clear this file's load error or cancellation.",
            onClick: ctx.onDismissLoadStatus,
        });
    }
    if (ctx.onLoadStreamer && /\.(step|stp)$/i.test(file.name)) {
        items.push({
            key: "load-streamer",
            label: "Load using streamer",
            title: "Memory-bounded streaming STEP→GLB — for large assemblies that fail the normal load.",
            disabled: ctx.busy,
            onClick: ctx.onLoadStreamer,
        });
    }
    if (ctx.onConvert) {
        items.push({
            key: "convert",
            label: "Convert…",
            title: "Convert files: convert this file to another format.",
            onClick: ctx.onConvert,
        });
    }
    if (ctx.onRunFea) {
        const feaObject = file.name.toLowerCase().endsWith(".adafea");
        items.push({
            key: "run-fea",
            // An ADA Studio FEA object opens with its settings, its run history and its exports.
            label: feaObject ? "Open FEA object" : "Run FEA on this…",
            title: feaObject
                ? "Open this FEA object: its mesh, its settings and every run started from it; run it on any FEA provider or export its decks."
                : "Analyse this mesh: open Simulation runs with it chosen for an FEA provider.",
            onClick: ctx.onRunFea,
        });
    }
    if (ctx.onDownload) {
        items.push({
            key: "download",
            label: "Download",
            onClick: ctx.onDownload,
        });
    }
    if (ctx.onCopyPath) {
        items.push({
            key: "copy-path",
            label: "Copy as path",
            title: "Copy this file's storage path to the clipboard.",
            onClick: ctx.onCopyPath,
        });
    }
    pushPlacementItems(items, ctx);
    pushUpAxisItem(items, ctx);
    if (ctx.canMutate && ctx.onRename) {
        items.push({
            key: "rename",
            label: "Rename…",
            onClick: ctx.onRename,
        });
    }
    if (ctx.canMutate && ctx.onMoveToFolder) {
        items.push({
            key: "move-to-folder",
            label: "Move to folder…",
            onClick: ctx.onMoveToFolder,
        });
    }
    if (ctx.canMutate && ctx.onDelete) {
        items.push({
            key: "delete",
            label: "Delete",
            destructive: true,
            separatorBefore: true,
            title: "Deletes the file and its converted view caches.",
            onClick: ctx.onDelete,
        });
    }
    items.push(...selectionMenuItems(ctx.selection));
    return items;
}

export interface FolderMenuContext extends UpAxisMenuContext {
    canMutate: boolean;
    fileCount: number;
    /** The models anywhere under the folder that aren't in the scene, and their load. */
    loadCount?: number;
    onLoadAll?: () => void;
    onRename?: () => void;
    onMoveInto?: () => void;
    onNewSubfolder?: () => void;
    onUploadHere?: () => void;
    /** Walk this folder's files in the gallery (an export's output, typically). Read-only, so
     *  offered whatever `canMutate` says. */
    onOpenInGallery?: () => void;
    /** Why the walk can't start (nothing in the folder to show), or null. */
    walkDisabledReason?: string | null;
    onDelete?: () => void;
}

export interface ProceduralMenuContext extends PlacementMenuContext {
    canMutate: boolean;
    /** Which representation this model is showing while NOT active.
     *
     * The active model's representation is the cellbuilder's own three-way
     * switch; this is the same choice for a model that is only being looked
     * at, so the two do not compete for one control. */
    companionRep?: "topology" | "simulation" | "detail" | null;
    onShowRep?: (rep: "topology" | "simulation" | "detail") => void;
    /** False when the model has never compiled — simulation and detail then do
     *  not exist and must not be offered. */
    hasCompiled?: boolean;
    /** True when this model is the one the cellbuilder is editing. */
    isActive?: boolean;
    /** Make this the edited model (showing it if it is not), the one edited so far
     *  staying in the scene beside it. Exactly one is edited at a time. */
    onMakeActive?: () => void;
    /** Show this model's last compiled result in the scene beside the model being
     *  edited. Present only when there IS one; a model that has never compiled has
     *  nothing to show. */
    onViewResult?: () => void;
    onCopyPath?: () => void;
    onRename?: () => void;
    onMoveToFolder?: () => void;
    onDelete?: () => void;
    /** The selection's actions, on a row that is part of it. */
    selection?: SelectionMenuContext;
}

/** Menu for a procedural model rendered as a leaf of the storage tree.
 *
 * Same kebab as files and folders, deliberately: a model is filed alongside
 * them and "how do I move this" should not have a different answer depending
 * on what the row happens to be backed by.
 *
 * What it does NOT offer is the file half — load into the scene, download,
 * convert. A model is a database row; those controls would promise operations
 * that cannot work on it. Nor does it repeat the row's checkbox: ticking shows
 * the model (and edits it, when nothing else is being edited), unticking
 * removes it and closes the builder — "open" and "stop editing" were that box
 * said twice. What is left is what the box cannot say: WHICH of several shown
 * models is the edited one, and how a shown one is drawn. Rename and Move are
 * the two that genuinely mean the same thing here as for a file, and both are
 * the SAME server call, because the model's name is its path. */
export function buildProceduralMenuItems(
    displayName: string,
    ctx: ProceduralMenuContext,
): KebabMenuItem[] {
    const items: KebabMenuItem[] = [];
    // EDITED vs IN THE SCENE are two different things. Several models can sit in
    // the scene at once — each loads under its own source name — but only one
    // can be edited, because the cellbuilder edits one document. The checkbox
    // (and "Show compiled result") add to the scene; "Edit this model" changes
    // what you are editing. The edited model has no entry here: unticking it is
    // how editing stops.
    if (!ctx.isActive && ctx.onMakeActive) {
        items.push({
            key: "make-active",
            label: "Edit this model",
            title: "Edit this model in the builder; the one edited so far stays in the scene beside it.",
            onClick: ctx.onMakeActive,
        });
    }
    // Representation choice for a model that is present but not being edited.
    // Flat entries rather than a submenu: the menu has no submenu primitive,
    // and three checkable rows read faster than a nested one anyway.
    if (ctx.companionRep != null && ctx.onShowRep) {
        const rep = ctx.companionRep;
        const show = (
            key: "topology" | "simulation" | "detail",
            label: string,
            available: boolean,
            why: string,
        ) => {
            items.push({
                key: `show-${key}`,
                label: `${rep === key ? "✓ " : "\u2007\u2007"}${label}`,
                title: available ? why : "Compile this model once first — there is no result yet.",
                disabled: !available,
                onClick: () => ctx.onShowRep?.(key),
            });
        };
        show("topology", "Show topology", true, "Draw this model's cells, read-only, beside the one you are editing.");
        show("simulation", "Show simulation", !!ctx.hasCompiled, "Load this model's compiled result.");
        show("detail", "Show detail", !!ctx.hasCompiled, "Load this model's detailed result.");
    } else if (!ctx.isActive && ctx.onViewResult) {
        items.push({
            key: "view-result",
            label: "Show compiled result",
            title: "Show this model's last compiled result in the scene, beside the model being edited.",
            onClick: ctx.onViewResult,
        });
    }
    if (ctx.onCopyPath) {
        items.push({
            key: "copy-path",
            label: "Copy as path",
            title: "Copy this model's folder path to the clipboard.",
            onClick: ctx.onCopyPath,
        });
    }
    pushPlacementItems(items, ctx);
    if (ctx.canMutate && ctx.onRename) {
        items.push({
            key: "rename",
            label: "Rename…",
            title: `Rename "${displayName}" without moving it.`,
            onClick: ctx.onRename,
        });
    }
    if (ctx.canMutate && ctx.onMoveToFolder) {
        items.push({
            key: "move-to-folder",
            label: "Move to folder…",
            onClick: ctx.onMoveToFolder,
        });
    }
    if (ctx.canMutate && ctx.onDelete) {
        items.push({
            key: "delete",
            label: "Delete",
            destructive: true,
            separatorBefore: true,
            title: "Deletes the procedural model and its compiled outputs.",
            onClick: ctx.onDelete,
        });
    }
    items.push(...selectionMenuItems(ctx.selection));
    return items;
}

export function buildFolderMenuItems(
    folderPath: string,
    ctx: FolderMenuContext,
): KebabMenuItem[] {
    const items: KebabMenuItem[] = [];
    if (ctx.onLoadAll) {
        items.push({
            key: "load-all",
            label: ctx.loadCount ? `Load all (${ctx.loadCount})` : "Load all",
            disabled: !ctx.loadCount,
            title: ctx.loadCount
                ? "Loads every model under this folder, subfolders included. Results that replace the scene are left out."
                : "Everything here that can be added to the scene is in it.",
            onClick: ctx.onLoadAll,
        });
    }
    // Uploading is allowed in every scope the user can read, so
    // "Upload here…" stays available even when canMutate is off.
    if (ctx.onUploadHere) {
        items.push({
            key: "upload-here",
            label: "Upload here…",
            onClick: ctx.onUploadHere,
        });
    }
    if (ctx.onOpenInGallery) {
        items.push({
            key: "open-in-gallery",
            label: "Walk this folder",
            disabled: !!ctx.walkDisabledReason,
            title: ctx.walkDisabledReason
                ?? "Gallery walk: step through the files under this folder one at a time (in export order when it is an export's folder).",
            onClick: ctx.onOpenInGallery,
        });
    }
    if (!ctx.canMutate) return items;
    pushUpAxisItem(items, ctx);
    if (ctx.onNewSubfolder) {
        items.push({
            key: "new-subfolder",
            label: "New subfolder…",
            onClick: ctx.onNewSubfolder,
        });
    }
    if (ctx.onRename) {
        items.push({
            key: "rename",
            label: "Rename folder…",
            title: "Sibling-name rename. Subfolders preserved.",
            onClick: ctx.onRename,
        });
    }
    if (ctx.onMoveInto) {
        items.push({
            key: "move-into",
            label: "Move folder into…",
            title: "Move under a destination prefix. Subfolders preserved.",
            onClick: ctx.onMoveInto,
        });
    }
    if (ctx.onDelete) {
        items.push({
            key: "delete",
            label: `Delete folder (${ctx.fileCount} file${ctx.fileCount === 1 ? "" : "s"})`,
            destructive: true,
            separatorBefore: true,
            title: "Deletes every file under this folder, including their converted view caches.",
            onClick: ctx.onDelete,
        });
    }
    return items;
}
