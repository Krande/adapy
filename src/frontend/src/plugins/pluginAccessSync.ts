// Keeps the scope-gated plugins' answer (`./pluginAccess`) in step with the open scope: asked when the
// first gated thing is registered, again on every scope switch, and when the tab comes back into view
// (an admin may have flipped a switch meanwhile). A change has the slot hosts look again.

import { isAuthEnabled } from "@/services/auth/oidc";
import { scopeUrlPart, useScopeStore, type ScopeOption } from "@/state/scopeStore";
import { viewerApi } from "@/services/viewerApi";

import {
  anyGatedRegistration,
  refreshPluginAccess,
  setPluginAccessFetcher,
  subscribePluginAccess,
  whenGatedRegistered,
} from "./pluginAccess";
import { usePluginUiStore } from "./pluginUiStore";
import { notifyPluginActivationChanged } from "./registry";

let started = false;

const scopeKey = (s: ScopeOption | null): string | null => (s ? scopeUrlPart(s) : null);

/** Whether the server may be asked. The open scope alone does not say so: a tab remembers it across a
 *  reload, also when the sign-in has run out. The list of scopes comes from `/api/me`, so it is there
 *  only once signed in. A request before that is a 401, which starts a sign-in of its own. */
const mayAsk = (available: readonly ScopeOption[]): boolean => available.length > 0 || !isAuthEnabled();

/** Ask for the open scope, once there is one and the user is signed in. */
function ask(): void {
  const { current, available } = useScopeStore.getState();
  const key = scopeKey(current);
  if (key && mayAsk(available)) void refreshPluginAccess(key);
}

export function startPluginAccessSync(): void {
  if (started) return;
  started = true;
  setPluginAccessFetcher((scope) => viewerApi.scopePluginAccess(scope));
  subscribePluginAccess(() => {
    // Panels with an activation predicate, and every host that reads the registry on render.
    notifyPluginActivationChanged();
    usePluginUiStore.setState((s) => ({ visible: { ...s.visible } }));
  });
  whenGatedRegistered(ask);
  useScopeStore.subscribe((s, prev) => {
    const isSwitched = scopeKey(s.current) !== scopeKey(prev.current);
    const isNowSignedIn = mayAsk(s.available) && !mayAsk(prev.available);
    if (anyGatedRegistration() && (isSwitched || isNowSignedIn)) ask();
  });
  if (typeof document !== "undefined") {
    document.addEventListener("visibilitychange", () => {
      if (document.visibilityState === "visible" && anyGatedRegistration()) ask();
    });
  }
}
