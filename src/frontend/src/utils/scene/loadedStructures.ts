// The structures on screen, for a shell or plugin that treats them one by one: gives each its own paint
// (`ctx.presentation`) or writes them to a file format of its own. Plain data on either viewport, no
// three.js.
//
// A structure is a row directly under a loaded source's root row in the Scene tree: one per group for a
// procedural model, the file's own top level for any other.
import type {TreeNodeData} from "@/components/tree_view/CustomNode";
import {useSceneFrameStore} from "@/state/sceneFrameStore";
import {useTreeViewStore} from "@/state/treeViewStore";
import {refsUnder} from "@/utils/tree_view/treeRefs";
import {activeViewport, type ViewportCameraPose} from "@/viewport/api/viewportApi";

export interface LoadedStructure {
    /** The source name its model was loaded from. */
    model: string;
    name: string;
    /** The ids of every object in it. */
    ids: string[];
}

export interface PartGeometry {
    name: string;
    /** xyz per vertex, in the scene's coordinates (metres, z up). */
    positions: Float32Array;
    /** Three per triangle, into `positions`. */
    indices: Uint32Array;
}

export interface ModelGeometry {
    /** What was added to the model's own coordinates to get the scene's. */
    offset: readonly [number, number, number];
    structures: {name: string; parts: PartGeometry[]}[];
}

const sourceRows = (tree: TreeNodeData | null): TreeNodeData[] =>
    !tree ? [] : tree.id === "__roots__" ? (tree.children ?? []) : [tree];

/** Every structure of every loaded model, in the tree's order. */
export function listLoadedStructures(): LoadedStructure[] {
    return sourceRows(useTreeViewStore.getState().treeData).flatMap((root) =>
        !root.source_name
            ? []
            : (root.children ?? []).map((row) => ({
                  model: root.source_name!,
                  name: row.name,
                  ids: refsUnder([row]).map((ref) => ref.id),
              })),
    );
}

/** `listener` is called when models were loaded or taken away. Returns an unsubscribe function. */
export function subscribeLoadedStructures(listener: () => void): () => void {
    return useTreeViewStore.subscribe((now, before) => {
        if (now.treeData !== before.treeData) listener();
    });
}

/** The triangles of the model loaded from `model`, hidden objects left out; null when it is not loaded or
 *  the viewport on screen cannot read them (only the native one can). */
export function structureGeometry(model: string): ModelGeometry | null {
    const viewport = activeViewport();
    // A reload can briefly leave two rows; the newest is last.
    const root = sourceRows(useTreeViewStore.getState().treeData).filter((r) => r.source_name === model).at(-1);
    if (!root || !viewport?.objectTriangles) return null;
    const visibility = viewport.objectVisibility();
    const partsOf = (structure: TreeNodeData): PartGeometry[] => {
        const parts: PartGeometry[] = [];
        const stack = [structure];
        while (stack.length) {
            const row = stack.pop()!;
            // Reversed onto the stack, so the parts come out in the tree's order.
            stack.push(...[...(row.children ?? [])].reverse());
            if (!row.model_key || row.rangeId == null) continue;
            const id = String(row.rangeId);
            if (visibility(row.model_key, id) !== "shown") continue;
            const triangles = viewport.objectTriangles!({model: row.model_key, id, node: row.node_name});
            if (triangles) parts.push({name: row.name, ...triangles});
        }
        return parts;
    };
    return {
        offset: useSceneFrameStore.getState().offset ?? [0, 0, 0],
        structures: (root.children ?? [])
            .map((row) => ({name: row.name, parts: partsOf(row)}))
            .filter((structure) => structure.parts.length > 0),
    };
}

/** Where the camera of the viewport on screen is, in the scene's coordinates; null before there is one. */
export const currentCameraPose = (): ViewportCameraPose | null => activeViewport()?.cameraPose() ?? null;
