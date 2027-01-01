// Which models the model cache holds for this page, and when one is let go: when its root leaves the
// Scene tree. Every way a model leaves the scene -- unloaded, replaced, everything cleared, on either
// viewport -- takes its root out of the tree, so none of them has to know about the cache.
import type {TreeNodeData} from "@/components/tree_view/CustomNode";
import {useTreeViewStore} from "@/state/treeViewStore";

function rootKeys(tree: TreeNodeData | null): Set<string> {
    const keys = new Set<string>();
    // The container of the loaded models has no key itself; a tree of one model may come without it.
    for (const root of tree ? [tree, ...(tree.model_key ? [] : tree.children)] : []) if (root.model_key) keys.add(root.model_key);
    return keys;
}

export class CachedModels {
    private readonly cached = new Set<string>();
    /** Keys being cached now, whose own root is not in the tree yet: a root of the same key that goes
     *  meanwhile is an earlier load's (a result opened again keeps its key). */
    private readonly adding = new Map<string, number>();

    constructor(private readonly remove: (key: string) => void) {
        useTreeViewStore.subscribe((s, prev) => {
            if (s.treeData === prev.treeData || !this.cached.size) return;
            const now = rootKeys(s.treeData);
            for (const key of rootKeys(prev.treeData)) {
                // Only what this page cached: a pop-out window's mirrored tree names another's models.
                if (now.has(key) || this.adding.has(key) || !this.cached.delete(key)) continue;
                this.remove(key);
            }
        });
    }

    /** Let model `key` go, whose rows were not listed (asked by its `work`). Not one that is listed, or that
     *  another `add` is caching again. */
    forget(key: string): void {
        if ((this.adding.get(key) ?? 0) > 1 || rootKeys(useTreeViewStore.getState().treeData).has(key)) return;
        if (this.cached.delete(key)) this.remove(key);
    }

    /** Cache model `key` and list it (`work`). */
    async add(key: string, work: () => Promise<void>): Promise<void> {
        this.cached.add(key);
        this.adding.set(key, (this.adding.get(key) ?? 0) + 1);
        try {
            await work();
        } finally {
            const left = this.adding.get(key)! - 1;
            if (left) this.adding.set(key, left);
            else this.adding.delete(key);
        }
    }
}
