// The open scope's simulation runs, read at sign-in and again on every scope switch -- not only
// when the Simulations panel opens -- because whether the panel is offered at all depends on them
// (`simulationsOffered`): with no worker online the server lists no provider, and the runs already
// made must still be reachable to replay. Only the runs the caller may see are listed (the server
// leaves out a gated plugin's where it is off).

import type { ScopeUrl } from "@/services/api/client";

import { scopeUrlPart, useScopeStore, type ScopeOption } from "./scopeStore";
import { useSimulationStore } from "./simulationStore";

/** Read the runs of `scope` unless they are the ones held (the panel keeps them current itself). */
export function loadRunsUnlessHeld(scope: ScopeUrl, store = useSimulationStore): void {
  if (store.getState().runsScope === scope) return;
  void store.getState().loadRuns(scope);
}

/** Read the open scope's runs now and on every scope switch; returns the unsubscribe. */
export function subscribeSimulationRunsToScope(): () => void {
  const urlOf = (s: ScopeOption | null) => scopeUrlPart(s) as ScopeUrl;
  let last = urlOf(useScopeStore.getState().current);
  loadRunsUnlessHeld(last);
  return useScopeStore.subscribe((state) => {
    const next = urlOf(state.current);
    if (next === last) return;
    last = next;
    loadRunsUnlessHeld(next);
  });
}
