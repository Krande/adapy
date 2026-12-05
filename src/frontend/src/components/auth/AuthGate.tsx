import React, {useEffect, useState} from "react";
import {bootstrap, isAuthEnabled, isSignedIn, signIn} from "@/services/auth/oidc";
import {viewerApi} from "@/services/viewerApi";
import {useScopeStore, withProviderStore} from "@/state/scopeStore";
import {followScope, recallScope} from "@/state/lastScope";
import {useMeStore} from "@/state/meStore";
import {subscribeSpecsToScope} from "@/state/componentSpecsStore";
import {subscribeSimulationRunsToScope} from "@/state/simulationScopeSync";
import {useSimulationStore} from "@/state/simulationStore";
import {loadInitialServerState} from "@/utils/websocket/initWebSocket";
import {ViewAsUserBanner} from "./ViewAsUser";
import {subscribeFileListToScope} from "@/utils/scope/scopeChange";

// Gates the REST-mode app behind a verified bearer token. When auth
// is disabled (default in dev / desktop) it's a transparent
// pass-through. When enabled and there's no usable token, shows a
// minimal sign-in prompt instead of the app.
//
// The bootstrap call attempts a silent token refresh from the stashed
// refresh token (sessionStorage) so reload-in-tab doesn't always
// bounce through the IdP. After auth resolves we also fetch /api/me
// and populate the scope + me stores so the project picker and admin
// button have data immediately.
async function loadMe(): Promise<void> {
    try {
        const me = await viewerApi.me();
        // Who the user is first: a scope switch runs every scope subscriber, and one failing
        // there must not leave the user without their admin rights.
        useMeStore.getState().set({
            sub: me.sub,
            email: me.email,
            displayName: me.displayName,
            isAdmin: me.isAdmin,
        });
        // A tab without a scope of its own (a new window, a restarted browser) starts in the one
        // this user last browsed.
        // The provider store is an admin's scope: listed by the EFFECTIVE role, so "Show as user"
        // lists the scopes a regular user has (`state/role.ts`).
        useScopeStore.getState().setAvailable(withProviderStore(me.scopes, useMeStore.getState().isAdmin), recallScope(me.sub));
        if (me.sub) followScope(me.sub);
    } catch (err) {
        console.warn("failed to load /api/me", err);
    }
}

const AuthGate: React.FC<{children: React.ReactNode}> = ({children}) => {
    const enabled = isAuthEnabled();
    const [ready, setReady] = useState(!enabled);
    const [signedIn, setSignedIn] = useState(!enabled || isSignedIn());

    useEffect(() => {
        let cancelled = false;
        const finish = async () => {
            if (cancelled) return;
            const live = isSignedIn() || !enabled;
            setSignedIn(live);
            setReady(true);
            // Load /api/me whenever we have something to talk to: either
            // a valid token (auth on) or the synthetic local-dev user
            // (auth off). Skip when the sign-in prompt is being shown.
            if (live) {
                await loadMe();
                // Now that the scope store is populated, wire the
                // component-specs cache to scope changes — the Menu
                // button visibility and the panel dropdown both
                // refresh whenever the user switches scopes.
                subscribeSpecsToScope();
                // And the Storage list, so it never lists another scope than the one loads use.
                subscribeFileListToScope();
                // Which simulation providers the server lists decides whether the
                // Simulations panel is offered at all, so ask once, now that a
                // token is in hand. A failure only leaves the panel unoffered.
                void useSimulationStore.getState().loadProviders();
                // ...and so do the open scope's runs: with no worker online there is no provider,
                // and the runs already made must still be reachable to replay.
                subscribeSimulationRunsToScope();
                // initWebSocket's onConnect skipped the legacy RPCs
                // when auth is enabled and no token was in hand yet
                // (REST onConnect fires during initWebSocket, before
                // bootstrap resolves). Now that we have a token,
                // ship them once. Auth-disabled mode already fired
                // them from initWebSocket — don't double-fire.
                if (enabled) loadInitialServerState();
            }
        };
        if (!enabled) {
            void finish();
            return () => { cancelled = true; };
        }
        bootstrap()
            .catch(() => {/* refresh failed → show the sign-in button */})
            .finally(finish);
        return () => {
            cancelled = true;
        };
    }, [enabled]);

    if (!enabled || signedIn) {
        return (
            <>
                {children}
                <ViewAsUserBanner/>
            </>
        );
    }
    if (!ready) {
        return (
            <div className="flex h-full w-full items-center justify-center bg-gray-900 text-white text-sm">
                Loading…
            </div>
        );
    }

    return (
        <div className="flex h-full w-full items-center justify-center bg-gray-900 text-white">
            <div className="max-w-sm rounded-sm bg-gray-800 p-6 space-y-4 shadow-xl">
                <h1 className="text-lg font-bold">Ada Studio</h1>
                <p className="text-sm text-gray-300">
                    Sign in with your organisation account to continue.
                </p>
                <button
                    className="bg-blue-700 hover:bg-blue-600 px-4 py-2 rounded-sm text-white w-full"
                    onClick={() => {
                        void signIn();
                    }}
                >
                    Sign in
                </button>
                <button
                    className="text-xs text-gray-400 hover:text-gray-200 underline w-full"
                    onClick={() => {
                        void signIn(undefined, {forceLogin: true});
                    }}
                >
                    Sign in with a different account
                </button>
            </div>
        </div>
    );
};

export default AuthGate;
