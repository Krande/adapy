// The short-notice toast row (state/noticeToast.ts): registers itself into core's one toast stack
// when first imported, lazily from `showNotice`.

import React from "react";
import {registerToastSlot} from "@/layout/toastSlots";
import {useNoticeToastStore} from "@/state/noticeToast";

/** How long a screen reader gets to take notice of the empty region, in ms. */
const REGION_KNOWN_AFTER_MS = 100;

export const NoticeToastRow: React.FC = () => {
    const message = useNoticeToastStore((s) => s.message);
    const dismiss = useNoticeToastStore((s) => s.dismiss);
    // A screen reader announces what changes in a region it knows already: the region is there before its first text.
    const [regionKnown, setRegionKnown] = React.useState(false);
    React.useEffect(() => {
        const timer = setTimeout(() => setRegionKnown(true), REGION_KNOWN_AFTER_MS);
        return () => clearTimeout(timer);
    }, []);
    const shown = regionKnown ? message : null;
    return (
        // Out of the stack's flow while it is empty, or the stack would leave a gap for it.
        <div role="status" className={shown ? undefined : "sr-only"}>
            {shown && (
                <div
                    data-testid="notice-toast"
                    className="bg-gray-800 text-gray-100 rounded-sm shadow-lg px-3 py-2 text-xs border border-gray-700 flex items-center gap-2"
                >
                    {/* A path or an address in it has no spaces to break at. */}
                    <span className="min-w-0 flex-1 max-h-40 overflow-y-auto [overflow-wrap:anywhere]">{shown}</span>
                    <button
                        type="button"
                        aria-label="Dismiss"
                        className="text-gray-400 hover:text-gray-200 shrink-0"
                        onClick={dismiss}
                    >
                        ×
                    </button>
                </div>
            )}
        </div>
    );
};

registerToastSlot({id: "core:notice", order: -2, render: () => <NoticeToastRow />}, "core");
