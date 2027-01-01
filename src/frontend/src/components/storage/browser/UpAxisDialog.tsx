import React, {useEffect, useRef} from "react";
import {OverlayPortal} from "@/components/ui/OverlayPortal";
import type {UpAxis} from "@/utils/glb/glbUpAxis";

const CHOICE = "w-full rounded-sm border border-gray-600 bg-gray-700 px-3 py-2 text-left hover:bg-gray-600 focus-visible:outline-2";

/** Asks which way is up in the GLB files `keys`. */
const UpAxisDialog: React.FC<{keys: string[]; onPick: (up: UpAxis) => void; onClose: () => void}> = ({keys, onPick, onClose}) => {
    const first = useRef<HTMLButtonElement>(null);
    useEffect(() => first.current?.focus(), []);
    const one = keys.length === 1;
    const title = one ? `Which way is up in "${keys[0].split("/").pop()}"?` : `Which way is up in these ${keys.length} GLB files?`;
    return (
        <OverlayPortal>
            <div
                className="fixed inset-0 z-[70] flex items-start justify-center overflow-y-auto bg-black/40 p-4 sm:p-8"
                role="dialog"
                aria-modal="true"
                aria-label={title}
                onMouseDown={(e) => e.target === e.currentTarget && onClose()}
                onKeyDown={(e) => e.key === "Escape" && onClose()}
            >
                <div className="w-full max-w-md space-y-3 rounded-sm border border-gray-700 bg-gray-800 p-4 text-sm text-gray-100 shadow-xl">
                    <div className="font-semibold break-words">{title}</div>
                    <button ref={first} type="button" className={CHOICE} onClick={() => onPick("y")}>
                        <span className="block font-medium">Y is up</span>
                        <span className="block text-gray-300">The usual way for GLB files from other programs. Choose this if the model lies on its side.</span>
                    </button>
                    <button type="button" className={CHOICE} onClick={() => onPick("z")}>
                        <span className="block font-medium">Z is up</span>
                        <span className="block text-gray-300">As Ada Studio writes its own files. Also undoes &quot;Y is up&quot;.</span>
                    </button>
                    <p className="text-gray-300">
                        {one ? "The stored file is changed" : "The stored files are changed"}, so everyone who opens {one ? "it" : "them"} sees the model upright. The geometry itself stays as it is.
                    </p>
                    <div className="flex justify-end">
                        <button type="button" className="rounded-sm px-3 py-1.5 hover:bg-gray-700" onClick={onClose}>Cancel</button>
                    </div>
                </div>
            </div>
        </OverlayPortal>
    );
};

export default UpAxisDialog;
