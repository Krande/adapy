// The UI's one role check, for core and plugins alike (`@/viewer-core/app` re-exports it).
//
// Every admin-vs-user branch reads the EFFECTIVE role: an admin's, unless they turned on "Show as
// user" (`useMeStore.viewAsUser`), when the whole UI renders as a regular user's does. UI only --
// the API keeps the admin's real rights, so a request made from the "user" UI still runs as admin.
// Read the role here rather than from /api/me or a token: a check that reads it anywhere else
// ignores the toggle and shows an admin control in the "user" view.

import {useMeStore} from "./meStore";

/** The effective role, as a hook: re-renders when the role or the toggle changes. */
export function useIsAdmin(): boolean {
    return useMeStore((s) => s.isAdmin);
}

/** The effective role, read once (event handlers, commands, non-React code). */
export function isAdminNow(): boolean {
    return useMeStore.getState().isAdmin;
}

/** "Show as user": whether it is on, whether the signed-in user may use it (an admin), and its setter. */
export function useViewAsUser(): {on: boolean; available: boolean; set: (on: boolean) => void} {
    const on = useMeStore((s) => s.viewAsUser);
    const available = useMeStore((s) => s.realIsAdmin);
    const set = useMeStore((s) => s.setViewAsUser);
    return {on: on && available, available, set};
}
