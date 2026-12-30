// A model's root row out of the Scene tree.
import {useTreeViewStore} from "@/state/treeViewStore";

export function removeModelRoot(isThisModel: (root: {model_key?: string | null; source_name?: string | null}) => boolean): void {
    const ts = useTreeViewStore.getState();
    const td = ts.treeData;
    if (!td) return;
    // Single un-containered root (first/only model).
    if (isThisModel(td)) return ts.clearTreeData();
    if (!Array.isArray(td.children)) return;
    const remaining = td.children.filter((c) => !isThisModel(c));
    if (remaining.length === td.children.length) return;
    if (remaining.length === 0) ts.clearTreeData();
    else ts.setTreeData({...td, children: remaining});
}
