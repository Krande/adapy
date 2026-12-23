// The provider grants last read for each scope, for code that cannot wait for a request (a command's
// `disabledReason`). Nothing here fetches by itself: the Sources tab reads them with each geometry
// roll-up, and "Load project models" when it runs, both through `readScopeGrants`.

import {create} from "zustand";

import type {OpenProjectGrant} from "@/assets/openProject";

interface ScopeGrantsState {
    /** scope url -> its grants. A scope not read yet, or whose last read failed, is absent. */
    byScope: Readonly<Record<string, readonly OpenProjectGrant[]>>;
}

export const useScopeGrantsStore = create<ScopeGrantsState>(() => ({byScope: {}}));

const latest = new Map<string, number>();

/** Read `scope`'s grants with `read` and keep them. A failed read forgets the scope's and answers
 *  none, so what is kept is what the caller goes by. The last read started is the one kept. */
export async function readScopeGrants(
    scope: string,
    read: (scope: string) => Promise<readonly OpenProjectGrant[]>,
): Promise<readonly OpenProjectGrant[]> {
    const turn = (latest.get(scope) ?? 0) + 1;
    latest.set(scope, turn);
    let grants: readonly OpenProjectGrant[] | null = null;
    try {
        grants = await read(scope);
    } catch {
        // A server without the route, or a hiccup: unknown.
    }
    if (latest.get(scope) === turn) {
        useScopeGrantsStore.setState((s) => {
            const byScope = {...s.byScope};
            if (grants) byScope[scope] = grants;
            else delete byScope[scope];
            return {byScope};
        });
    }
    return grants ?? [];
}
