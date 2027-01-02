// What the panels do for a viewport that builds no three.js scene: list its model in the Scene tree, and
// answer its clicks as the three.js click handler answers its own (the row revealed, the object named).
// The viewport only announces (viewport/api: a model loaded, a click picked); this side holds the
// panels' code, which the viewport's own chunk must not import.
import {cacheAndBuildTree} from "@/state/model_worker/cacheModelUtils";
import {useModelState} from "@/state/modelState";
import {useClashContactPickStore} from "@/state/clashContactPickStore";
import {useConnectionGraphStore} from "@/state/connectionGraphStore";
import {useLineageStore} from "@/state/lineageStore";
import {useObjectInfoStore} from "@/state/objectInfoStore";
import {setScenePickDescriber} from "@/plugins/scenePicks";
import {clearSourceExtensions, setSourceExtension} from "@/state/sourceExtensions";
import {useTreeViewStore} from "@/state/treeViewStore";
import {registerLineageFromExtension} from "@/utils/lineage/registerLineageFromExtension";
import {tellObjectsNotListed} from "@/utils/scene/objectsNotListed";
import {describeObject, sourceOfModel} from "@/utils/tree_view/modelSource";
import {revealPickInTrees} from "@/utils/tree_view/revealPick";
import {announcedExtension} from "@/viewport/api/modelExtension";
import {onModelLoaded, onViewportPick, pickCoordinate, type LoadedModelInfo, type ViewportPick} from "@/viewport/api/viewportApi";

function listModel(info: LoadedModelInfo): void {
    // A model that replaced what the viewport showed starts the lists over; one that joined adds a root.
    // First of all: whatever fails below, no panel goes on describing the model that is gone.
    if (!info.added) {
        useTreeViewStore.getState().clearTreeData();
        useObjectInfoStore.getState().forgetPick();
    }
    let extras: Record<string, unknown> = info.extras ?? {};
    try {
        if (info.sceneExtras) extras = JSON.parse(info.sceneExtras) as Record<string, unknown>;
    } catch (err) {
        tellObjectsNotListed(err);
    }
    cacheAndBuildTree(info.model, extras, info.sourceName, info.displayName).catch(tellObjectsNotListed);
    keepExtension(info);
}

/** What the model's `ADA_EXT_data` extension says beside the geometry, where the panels look for it:
 *  the analysis concepts (state/sourceExtensions.ts) and the link between a design model and the
 *  analysis models made from it (the lineage store). */
function keepExtension(info: LoadedModelInfo): void {
    if (!info.sourceName || info.adaExtData === undefined) return;
    const extension = announcedExtension(info);
    if (!info.added) {
        clearSourceExtensions();
        useConnectionGraphStore.getState().clearIndex();
    }
    setSourceExtension(info.sourceName, extension);
    useLineageStore.getState().unregister(info.sourceName);
    // Its joints (which connection each member and weld is part of), as the three.js loader keeps them.
    useConnectionGraphStore.getState().register(info.sourceName, extension);
    if (!extension) return;
    // The ids of a large group are in a buffer view, copied now: the reader is good for this call only.
    const read = info.bufferView;
    const bufferView = (index: number) => read?.(index)?.slice() ?? null;
    void registerLineageFromExtension({bufferView, extension, fileName: info.sourceName, root: null}).catch((err) =>
        console.warn("lineage: register failed for", info.sourceName, err),
    );
}

function showPick(pick: ViewportPick): void {
    // What was clicked is what the Selected Object panel describes now, not a clash contact (a click
    // on a contact's marker or patch is taken before the viewport picks: `takeClashClick`).
    useClashContactPickStore.getState().clear();
    const info = useObjectInfoStore.getState();
    info.setClickedFace(null);
    // The clicked coordinate of the Selected Object panel, as a click in the other viewport sets it;
    // none for empty space, or for an object the viewport found without a surface point.
    info.setClickCoordinate(pickCoordinate(pick));
    if (!pick.ref) {
        info.setName(null);
        info.setSelectedNodeId(null);
        return;
    }
    revealPickInTrees(pick.ref.model, pick.ref.id);
    const node = useTreeViewStore.getState().findNodeByRangeId(pick.ref.model, pick.ref.id);
    if (!node?.name) return;
    info.setName(node.name);
    info.setSelectedNodeId(node.id);
    // The file the picked model was loaded from (what links it to the models derived from the
    // same design), not whichever file was loaded last.
    const activeFile = sourceOfModel(pick.ref.model) ?? useModelState.getState().loadedSourceName;
    info.setFileName(activeFile);
    info.setJsonData(null);
}

let installed = false;

/** Start listening; once per page. */
export function installViewportPanelBridge(): void {
    if (installed) return;
    installed = true;
    onModelLoaded(listModel);
    onViewportPick(showPick);
    // A plugin holding the scene's clicks (`ctx.scene.pickObjects`) is told an object's name and
    // file; the three.js-free viewport knows only its model and id, and the trees are read here.
    // (The name: `useTreeViewStore.getState().findNodeByRangeId(model, id)?.name ?? null`; the
    // source: `sourceOfModel(model) ?? null` -- `describeObject`.)
    setScenePickDescriber(describeObject);
}
