import React, {useEffect, useMemo, useState} from "react";

import {ModalButton, ModalFrame} from "@/components/ui/ModalFrame";
import {alertDialog, errorText} from "@/plugins/dialogs";
import {viewerApi} from "@/services/viewerApi";
import {useMeStore} from "@/state/meStore";
import {type ScopeOption, scopeUrlPart, useScopeStore} from "@/state/scopeStore";
import {defaultUploadScope, folderChoices, storedKey, uploadScopes} from "@/utils/fileDrop/dropLogic";

// "Store dropped files": where files dropped on the window are kept (a scope and a folder in it),
// whether they are opened once stored, and -- for GLB / glTF, which open without the server --
// opening them without storing at all. The destination is picked as the storage panel's upload
// prompt does: top level, an existing folder, or a new path.

type FolderMode = "root" | "existing" | "new";

export interface StoreDroppedFilesDialogProps {
    files: File[];
    /** Every file opens in the browser as it is, so "Open without storing" is offered. */
    allLocal: boolean;
    onCancel: () => void;
    onOpenLocal: () => void;
    onDone: (files: File[]) => void;
}

const scopeKeyOf = (s: ScopeOption) => `${s.kind}:${s.id ?? ""}`;

export const StoreDroppedFilesDialog: React.FC<StoreDroppedFilesDialogProps> = ({files, allLocal, onCancel, onOpenLocal, onDone}) => {
    const available = useScopeStore((s) => s.available);
    const current = useScopeStore((s) => s.current);
    const isAdmin = useMeStore((s) => s.isAdmin);
    const offered = useMemo(() => uploadScopes(available, current, isAdmin), [available, current, isAdmin]);
    const [scope, setScope] = useState<ScopeOption | null>(() => defaultUploadScope(offered, current));
    const [folders, setFolders] = useState<string[]>([]);
    const [mode, setMode] = useState<FolderMode>("root");
    const [existing, setExisting] = useState("");
    const [newPath, setNewPath] = useState("");
    const [open, setOpen] = useState(true);
    const [busy, setBusy] = useState<string | null>(null);
    const [pct, setPct] = useState(0);

    // The scope's folders, listed again whenever the scope changes.
    useEffect(() => {
        let live = true;
        setFolders([]);
        setMode("root");
        if (!scope) return;
        viewerApi
            .listFiles(scopeUrlPart(scope))
            .then((entries) => {
                if (!live) return;
                const list = folderChoices(entries.map((e) => e.key));
                setFolders(list);
                setExisting(list[0] ?? "");
            })
            .catch((e) => console.warn("could not list folders for the drop dialog", e));
        return () => {
            live = false;
        };
    }, [scope]);

    const folder = mode === "root" ? "" : (mode === "existing" ? existing : newPath).trim().replace(/^\/+|\/+$/g, "");
    const canStore = !!scope && !busy && (mode === "root" || folder !== "");

    const store = async () => {
        if (!scope) return;
        const {storeDroppedFiles} = await import("./storeDropped");
        const result = await storeDroppedFiles(files, {
            scope,
            folder,
            open,
            onProgress: (name, loaded, total) => {
                setBusy(name);
                setPct(total ? Math.round((100 * loaded) / total) : 0);
            },
        });
        if (result.failed.length) {
            void alertDialog({
                title: result.failed.length === 1 ? "Upload failed" : `${result.failed.length} uploads failed`,
                body: result.failed.map((f) => `${f.name}: ${errorText(f.error)}`),
                tone: "danger",
            });
        }
        onDone(files);
    };

    return (
        <ModalFrame
            title="Store dropped files"
            onClose={() => (busy ? undefined : onCancel())}
            testId="store-dropped-files"
            footer={
                <>
                    {allLocal && (
                        <ModalButton onClick={onOpenLocal} disabled={!!busy} title="Show the files in the viewer without uploading them">
                            Open without storing
                        </ModalButton>
                    )}
                    <ModalButton onClick={onCancel} disabled={!!busy}>Cancel</ModalButton>
                    <ModalButton primary onClick={() => void store()} disabled={!canStore}>
                        {busy ? "Storing..." : "Store"}
                    </ModalButton>
                </>
            }
        >
            <div className="space-y-3">
                <ul className="max-h-28 overflow-y-auto rounded-sm bg-gray-900/60 px-2 py-1 font-mono text-xs">
                    {files.map((f) => (
                        <li key={f.name} className="truncate" title={f.name}>
                            {storedKey(folder, f.name)}
                        </li>
                    ))}
                </ul>

                <label className="block">
                    <span className="mb-1 block text-gray-300">Scope</span>
                    <select
                        value={scope ? scopeKeyOf(scope) : ""}
                        disabled={!!busy || offered.length === 0}
                        onChange={(e) => setScope(offered.find((s) => scopeKeyOf(s) === e.target.value) ?? null)}
                        className="w-full rounded-sm border border-gray-600 bg-gray-700 px-2 py-1 text-xs"
                    >
                        {offered.map((s) => (
                            <option key={scopeKeyOf(s)} value={scopeKeyOf(s)}>{`${s.name} (${s.kind})`}</option>
                        ))}
                    </select>
                </label>

                <fieldset disabled={!!busy} className="space-y-2">
                    <legend className="mb-1 text-gray-300">Folder</legend>
                    <label className="flex cursor-pointer items-center gap-2">
                        <input type="radio" checked={mode === "root"} onChange={() => setMode("root")} />
                        <span>Top level <span className="font-mono text-xs text-gray-400">/</span></span>
                    </label>
                    {folders.length > 0 && (
                        <label className="flex items-start gap-2">
                            <input type="radio" className="mt-1" checked={mode === "existing"} onChange={() => setMode("existing")} />
                            <span className="min-w-0 flex-1">
                                <span className="mb-1 block">Existing folder</span>
                                <select
                                    value={existing}
                                    onChange={(e) => {
                                        setExisting(e.target.value);
                                        setMode("existing");
                                    }}
                                    className="w-full rounded-sm border border-gray-600 bg-gray-700 px-2 py-1 font-mono text-xs"
                                >
                                    {folders.map((p) => (
                                        <option key={p} value={p}>{p}</option>
                                    ))}
                                </select>
                            </span>
                        </label>
                    )}
                    <label className="flex items-start gap-2">
                        <input type="radio" className="mt-1" checked={mode === "new"} onChange={() => setMode("new")} />
                        <span className="min-w-0 flex-1">
                            <span className="mb-1 block">{folders.length > 0 ? "New folder" : "Folder path"}</span>
                            <input
                                type="text"
                                value={newPath}
                                onChange={(e) => {
                                    setNewPath(e.target.value);
                                    setMode("new");
                                }}
                                placeholder="e.g. projects/alpha/inputs"
                                className="w-full rounded-sm border border-gray-600 bg-gray-700 px-2 py-1 font-mono text-xs"
                            />
                        </span>
                    </label>
                </fieldset>

                <label className="flex cursor-pointer items-center gap-2">
                    <input type="checkbox" checked={open} disabled={!!busy} onChange={(e) => setOpen(e.target.checked)} />
                    <span>Open after storing</span>
                </label>
                {open && scope && current && scopeKeyOf(scope) !== scopeKeyOf(current) && (
                    <p className="text-xs text-gray-400">
                        Opening switches to {scope.name}; models loaded from the current scope are unloaded.
                    </p>
                )}

                {busy && (
                    <div className="space-y-1 text-xs">
                        <div className="truncate">{busy}</div>
                        <div className="h-1.5 w-full overflow-hidden rounded-sm bg-gray-700">
                            <div className="h-full bg-blue-500" style={{width: `${pct}%`}} />
                        </div>
                    </div>
                )}
            </div>
        </ModalFrame>
    );
};
