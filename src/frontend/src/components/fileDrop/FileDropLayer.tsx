import React, {useCallback, useEffect, useRef, useState, useSyncExternalStore} from "react";

import {dragCarriesFiles, dragDepthStep, dropIsOurs, splitDropped} from "@/utils/fileDrop/dropLogic";
import {getFileDropSetting, subscribeFileDropSetting} from "@/utils/fileDrop/fileDropHandler";
import {localOpenEnv, localOpenPlan} from "@/utils/scene/handlers/localOpenPlan";
import {acceptedSourceExts} from "@/utils/scene/handlers/sourceExts";

import {StoreDroppedFilesDialog} from "./StoreDroppedFilesDialog";

// Files dragged from the desktop and dropped anywhere on the window: a dialog asks where to keep
// them, then they are stored and opened. Mounted once under core's root (`AppRoot`), so every UI
// has it, and bound to the window rather than to a view, so it covers panels, the 3D view and
// the three.js-free viewport alike. Inner drop zones (the storage list, the convert page) keep
// their drops: they call `preventDefault`, and this handler runs after them (bubble phase).
// A shell can replace it or turn it off (`setFileDropHandler`).

interface Pending {
    files: File[];
    allLocal: boolean;
}

export const FileDropLayer: React.FC = () => {
    const setting = useSyncExternalStore(subscribeFileDropSetting, getFileDropSetting, getFileDropSetting);
    const [over, setOver] = useState(false);
    const [pending, setPending] = useState<Pending | null>(null);
    const depth = useRef(0);

    const begin = useCallback(async (files: File[]) => {
        const {openLocalFiles, reportRefused} = await import("@/utils/scene/handlers/open_local_file");
        const env = localOpenEnv();
        // Without a storage server there is nothing to choose: GLB / glTF open, the rest is refused.
        if (!env.rest) {
            await openLocalFiles(files, {placement: "add"});
            return;
        }
        const split = splitDropped(files, (name) => localOpenPlan(name, env));
        await reportRefused(split.refused);
        if (split.accepted.length) setPending({files: split.accepted, allLocal: split.allLocal});
    }, []);

    useEffect(() => {
        if (setting === false) return;
        const step = (ev: "enter" | "leave" | "end") => {
            depth.current = dragDepthStep(depth.current, ev);
            setOver(depth.current > 0);
        };
        const types = (e: DragEvent) => e.dataTransfer?.types;
        const onEnter = (e: DragEvent) => {
            if (dragCarriesFiles(types(e))) step("enter");
        };
        const onLeave = (e: DragEvent) => {
            if (dragCarriesFiles(types(e))) step("leave");
        };
        const onOver = (e: DragEvent) => {
            // Without this the browser refuses the drop (and would navigate to the file).
            if (!dropIsOurs({defaultPrevented: false, types: types(e)})) return;
            e.preventDefault();
            if (e.dataTransfer) e.dataTransfer.dropEffect = "copy";
        };
        const onDrop = (e: DragEvent) => {
            step("end");
            if (!dropIsOurs({defaultPrevented: e.defaultPrevented, types: types(e)})) return;
            e.preventDefault();
            const files = Array.from(e.dataTransfer?.files ?? []);
            if (files.length === 0) return;
            const custom = getFileDropSetting();
            if (typeof custom === "function") void custom(files);
            else void begin(files);
        };
        // A drag that ends outside every target (Escape) fires no drop.
        const onEnd = () => step("end");
        window.addEventListener("dragenter", onEnter);
        window.addEventListener("dragleave", onLeave);
        window.addEventListener("dragover", onOver);
        window.addEventListener("drop", onDrop);
        window.addEventListener("dragend", onEnd);
        return () => {
            window.removeEventListener("dragenter", onEnter);
            window.removeEventListener("dragleave", onLeave);
            window.removeEventListener("dragover", onOver);
            window.removeEventListener("drop", onDrop);
            window.removeEventListener("dragend", onEnd);
            depth.current = 0;
            setOver(false);
        };
    }, [setting, begin]);

    const types = acceptedSourceExts().join(" ");
    return (
        <>
            {over && (
                <div
                    // Over the panels and floating windows, under the dialogs; it takes no pointer
                    // events so the drag keeps seeing the element it is really over.
                    className="pointer-events-none fixed inset-0 z-[64] flex items-center justify-center bg-blue-900/40 p-8"
                    data-testid="file-drop-overlay"
                >
                    <div className="max-w-lg rounded-sm border-2 border-dashed border-blue-300 bg-gray-900/80 px-6 py-5 text-center text-gray-100">
                        <div className="text-base font-semibold">Drop files to store and open</div>
                        <div className="mt-2 break-words font-mono text-xs text-gray-300">{types}</div>
                    </div>
                </div>
            )}
            {pending && (
                <StoreDroppedFilesDialog
                    files={pending.files}
                    allLocal={pending.allLocal}
                    onCancel={() => setPending(null)}
                    onDone={() => setPending(null)}
                    onOpenLocal={() => {
                        const files = pending.files;
                        setPending(null);
                        void import("@/utils/scene/handlers/open_local_file").then((m) => m.openLocalFiles(files, {placement: "add"}));
                    }}
                />
            )}
        </>
    );
};

export default FileDropLayer;
