// The cascading-delete toast row (cascadeDeleteToast.ts's own header note): registers itself
// into core's one toast stack the moment this module is first imported (lazily, from
// `showCascadeDeleteToast`, so a session that never deletes anything with children never pays
// for it) -- never unregistered, since this is core's own feature, not a plugin's that could be
// taken down.

import React from "react";
import {registerToastSlot} from "@/layout/toastSlots";
import {useCascadeDeleteToastStore} from "@/state/cellbuilder/cascadeDeleteToast";

export const CascadeDeleteToastRow: React.FC = () => {
    const current = useCascadeDeleteToastStore((s) => s.current);
    const dismiss = useCascadeDeleteToastStore((s) => s.dismiss);
    if (!current) return null;
    return (
        <div className="bg-gray-800 text-gray-100 rounded-sm shadow-lg px-3 py-2 text-xs border border-gray-700 flex items-center gap-2">
            <span className="flex-1">{current.message}</span>
            <button
                type="button"
                className="text-blue-300 hover:text-blue-200 font-semibold shrink-0"
                onClick={() => {
                    current.undo();
                    dismiss();
                }}
            >
                Undo
            </button>
            <button
                type="button"
                aria-label="Dismiss"
                className="text-gray-400 hover:text-gray-200 shrink-0"
                onClick={dismiss}
            >
                ×
            </button>
        </div>
    );
};

registerToastSlot({id: "core:cascade-delete", order: -1, render: () => <CascadeDeleteToastRow />}, "core");
