// "Show as user": an admin sees the UI exactly as a regular user does (`state/role.ts`).
//
// The toggle sits with the admin's other controls (Options ▸ the signed-in rows); the banner is
// pinned over the app for as long as it is on, so an admin cannot forget they are looking at the
// user view -- and it is the way out. UI only: the API keeps the admin's real rights.
//
// Switching reloads the page. What the UI fetched for an admin (the provider store in the scope
// list, admin-only listings, running admin pollers) is then fetched again for the role it now
// renders, instead of each of them having to notice the switch.

import React from "react";

import { useViewAsUser } from "@/state/role";

const reloadPage = (): void => {
    try {
        window.location.reload();
    } catch {
        // Not in a browser (tests): the store already says which view is wanted.
    }
};

/** The switch as drawn: nothing unless the signed-in user is an admin. */
export const ViewAsUserToggleView: React.FC<{ on: boolean; available: boolean; onChange: (on: boolean) => void }> = ({
    on,
    available,
    onChange,
}) => {
    if (!available) return null;
    return (
        <label
            className="flex items-center gap-2 text-xs text-gray-300"
            title="See the app as a regular user sees it. Only what is shown changes: your requests still run with your admin rights."
        >
            <input type="checkbox" checked={on} onChange={(e) => onChange(e.target.checked)} aria-label="Show as user" />
            Show as user
        </label>
    );
};

/** The banner as drawn: only while "Show as user" is on. */
export const ViewAsUserBannerView: React.FC<{ on: boolean; onExit: () => void }> = ({ on, onExit }) => {
    if (!on) return null;
    return (
        <div
            role="status"
            data-testid="view-as-user-banner"
            className="fixed bottom-2 left-1/2 -translate-x-1/2 z-[9999] flex items-center gap-2 rounded-md border border-amber-600 bg-amber-950/95 px-3 py-1 text-xs text-amber-100 shadow-lg"
        >
            <span>Viewing as user</span>
            <span aria-hidden="true">—</span>
            <button type="button" className="underline decoration-dotted hover:text-white" onClick={onExit}>
                exit
            </button>
        </div>
    );
};

/** The admin's "Show as user" switch. */
export const ViewAsUserToggle: React.FC<{ reload?: () => void }> = ({ reload = reloadPage }) => {
    const { on, available, set } = useViewAsUser();
    return (
        <ViewAsUserToggleView
            on={on}
            available={available}
            onChange={(next) => {
                set(next);
                reload();
            }}
        />
    );
};

/** Pinned while "Show as user" is on: says so, and ends it. */
export const ViewAsUserBanner: React.FC<{ reload?: () => void }> = ({ reload = reloadPage }) => {
    const { on, set } = useViewAsUser();
    return (
        <ViewAsUserBannerView
            on={on}
            onExit={() => {
                set(false);
                reload();
            }}
        />
    );
};
