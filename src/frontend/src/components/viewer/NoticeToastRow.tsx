// The short-notice toast row (state/noticeToast.ts): registers itself into core's one toast stack
// when first imported, lazily from `showNotice`.

import React from "react";
import {registerToastSlot} from "@/layout/toastSlots";
import {useNoticeToastStore} from "@/state/noticeToast";

export const NoticeToastRow: React.FC = () => {
    const message = useNoticeToastStore((s) => s.message);
    const dismiss = useNoticeToastStore((s) => s.dismiss);
    if (!message) return null;
    return (
        <div
            role="status"
            data-testid="notice-toast"
            className="bg-gray-800 text-gray-100 rounded-sm shadow-lg px-3 py-2 text-xs border border-gray-700 flex items-center gap-2"
        >
            {/* A path or an address in it has no spaces to break at. */}
            <span className="min-w-0 flex-1 max-h-40 overflow-y-auto [overflow-wrap:anywhere]">{message}</span>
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

registerToastSlot({id: "core:notice", order: -2, render: () => <NoticeToastRow />}, "core");
