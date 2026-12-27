// The toast row of a report opened as it was: what differs from what the reporter saw, and the way back
// to one's own display settings. Dismissed, it is one line for as long as the reporter's settings are shown:
// the user's own are not kept meanwhile, so the way back stays.

import React, {useEffect, useRef} from "react";

import {registerToastSlot} from "@/layout/toastSlots";
import {useReportedView} from "@/state/reportedView";
import {backToOwnLook} from "@/utils/feedback/reportView";

const BUTTON = "min-h-6 shrink-0 rounded-sm bg-gray-700 px-2 py-1 hover:bg-gray-600 focus-visible:outline-2 focus-visible:outline-blue-400 pointer-coarse:min-h-11";

export const ReportedViewRow: React.FC = () => {
    const {notes, borrowed} = useReportedView();
    const root = useRef<HTMLDivElement>(null);
    // The button pressed is gone: the focus goes to the one that stays.
    const pressed = useRef(false);
    useEffect(() => {
        if (!pressed.current) return;
        pressed.current = false;
        root.current?.querySelector<HTMLElement>("button")?.focus();
    });
    if (!notes && !borrowed) return null;
    const back = borrowed && (
        <button
            type="button"
            className={BUTTON}
            onClick={() => {
                pressed.current = true;
                backToOwnLook();
            }}
        >
            Back to my settings
        </button>
    );
    return (
        <div
            ref={root}
            role="status"
            data-testid="reported-view"
            className={`rounded-sm border border-gray-700 bg-gray-800 text-xs text-gray-100 shadow-lg ${notes ? "space-y-2 px-3 py-2" : "flex items-center justify-between gap-2 px-2 py-1"}`}
        >
            {notes ? (
                <>
                    <div className="max-h-40 space-y-1 overflow-y-auto [overflow-wrap:anywhere]">
                        {notes.map((n) => (
                            <p key={n}>{n}</p>
                        ))}
                        {borrowed && <p>The display settings are the reporter&apos;s. Changes to them aren&apos;t kept until you go back to yours.</p>}
                    </div>
                    <div className="flex flex-wrap gap-2">
                        {back}
                        <button
                            type="button"
                            className={BUTTON}
                            onClick={() => {
                                pressed.current = true;
                                useReportedView.setState({notes: null});
                            }}
                        >
                            Dismiss
                        </button>
                    </div>
                </>
            ) : (
                <>
                    <span className="min-w-0">The reporter&apos;s display settings</span>
                    {back}
                </>
            )}
        </div>
    );
};

registerToastSlot({id: "core:reported-view", order: -3, render: () => <ReportedViewRow />}, "core");
