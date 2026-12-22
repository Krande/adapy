// The projects a user can open in the active scope: the Sources tab's collections (each fed by one
// or more providers), sorted as its collection picker lists them. Reads them on first use, as the
// tab does when it is first shown. Opening one: `openProject(collection)` in
// `utils/scene/openProject`, which also chooses it in the Sources tab.

import {useEffect, useMemo} from "react";

import {useAssetBrowserStore} from "@/state/assetBrowserStore";
import {scopeUrlPart, useScopeStore} from "@/state/scopeStore";
import {sortProjects} from "@/utils/sortProjects";

export function useProjectsToOpen(): string[] {
    const scope = scopeUrlPart(useScopeStore((s) => s.current));
    const storeScope = useAssetBrowserStore((s) => s.scope);
    const collections = useAssetBrowserStore((s) => s.collections);
    useEffect(() => {
        void import("@/utils/scene/openProject").then((m) => m.ensureProjectsLoaded(scope));
    }, [scope]);
    return useMemo(() => (storeScope === scope ? sortProjects([...(collections ?? [])]) : []), [collections, storeScope, scope]);
}
