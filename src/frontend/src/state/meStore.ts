import {create} from "zustand";

// Mirrors the subset of /api/me the UI cares about beyond the scope
// list (which lives in scopeStore). Populated by AuthGate after sign-in
// and read by the menu-bar admin button + AdminPanel. Kept tiny on
// purpose -- /api/me itself is not persisted; we always re-fetch it on boot.
//
// THE ONE ROLE CHECK. `isAdmin` is the EFFECTIVE role every admin-vs-user branch of the UI reads
// (through `useIsAdmin` / `isAdminNow` in `./role`, or this store's `isAdmin`): the signed-in
// user's real role (`realIsAdmin`, from /api/me) unless an admin turned on "Show as user"
// (`viewAsUser`), which makes the whole UI render what a regular user sees. The toggle is the UI's
// only: the API keeps the admin's real rights, and only the toggle itself and its banner read
// `realIsAdmin`. Remembered per browser (localStorage, best effort).

/** Where "Show as user" is remembered, per browser. */
export const VIEW_AS_USER_KEY = "ada.viewAsUser";

function readViewAsUser(): boolean {
    try {
        return typeof localStorage !== "undefined" && localStorage.getItem(VIEW_AS_USER_KEY) === "1";
    } catch {
        return false;
    }
}

function writeViewAsUser(on: boolean): void {
    try {
        if (typeof localStorage === "undefined") return;
        if (on) localStorage.setItem(VIEW_AS_USER_KEY, "1");
        else localStorage.removeItem(VIEW_AS_USER_KEY);
    } catch {
        // Private window or blocked storage: the toggle still works for this page.
    }
}

/** The role the UI renders for: an admin's, unless they chose to see it as a user does. */
export function effectiveIsAdmin(realIsAdmin: boolean, viewAsUser: boolean): boolean {
    return realIsAdmin && !viewAsUser;
}

interface MeState {
    sub: string | null;
    email: string | null;
    displayName: string | null;
    /** The EFFECTIVE role: what every admin-vs-user branch of the UI renders for. */
    isAdmin: boolean;
    /** The signed-in user's real role, from /api/me. Read only by the "Show as user" toggle. */
    realIsAdmin: boolean;
    /** "Show as user": an admin sees the UI a regular user sees. UI only. */
    viewAsUser: boolean;
    set: (m: {sub: string; email: string; displayName: string; isAdmin: boolean}) => void;
    setViewAsUser: (on: boolean) => void;
    clear: () => void;
}

export const useMeStore = create<MeState>((set, get) => ({
    sub: null,
    email: null,
    displayName: null,
    isAdmin: false,
    realIsAdmin: false,
    viewAsUser: readViewAsUser(),
    set: (m) =>
        set({
            sub: m.sub,
            email: m.email,
            displayName: m.displayName,
            realIsAdmin: m.isAdmin,
            isAdmin: effectiveIsAdmin(m.isAdmin, get().viewAsUser),
        }),
    setViewAsUser: (on) => {
        writeViewAsUser(on);
        set({viewAsUser: on, isAdmin: effectiveIsAdmin(get().realIsAdmin, on)});
    },
    clear: () => set({sub: null, email: null, displayName: null, isAdmin: false, realIsAdmin: false}),
}));
