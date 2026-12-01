// utils/mesh_select/handleClickMesh.ts
import {sourceOfModel} from "@/utils/tree_view/modelSource";
import * as THREE from "three";
import {CustomBatchedMesh} from "./CustomBatchedMesh";
import {useModelState} from "@/state/modelState";
import {sceneToModel} from "@/state/sceneFrameStore";
import {useObjectInfoStore} from "@/state/objectInfoStore";
import {queryMeshDrawRange, queryNameFromRangeId, queryFaceInfo} from "./queryMeshDrawRange";
import {useOptionsStore} from "@/state/optionsStore";
import {setFaceHighlight, clearFaceHighlight} from "./faceHighlight";
import {perform_selection} from "./perform_selection";
import {isAdditiveClick} from "./additiveClick";
import {query_ws_server_mesh_info} from "./handlers/send_mesh_selected_info_callback";
import {revealPickInTrees} from "@/utils/tree_view/revealPick";
import {useSelectedObjectStore} from "@/state/useSelectedObjectStore";
import {getViewerRuntime} from "@/state/viewerRuntime";
import {SimulationDataExtensionMetadata} from "@/extensions/design_and_analysis_extension";
import {offerScenePick, scenePicksHeld} from "@/plugins/scenePicks";

export async function handleClickMesh(
    intersect: THREE.Intersection,
    event: MouseEvent,
    prefilledRangeId?: string,
    // GPU face picking supplies the resolved face directly (start/length ABSOLUTE), so the
    // faceIndex→face worker round-trip (and the raycast that produced faceIndex) is skipped.
    prefilledFace?: {faceId: number; seq: number; start: number; length: number},
): Promise<void> {
    if (event.button === 2) return;

    const mesh = intersect.object as CustomBatchedMesh;
    const faceIndex = intersect.faceIndex ?? 0;
    const shiftKey = isAdditiveClick(event);

    // The point in the models' own coordinates, through the scene frame (state/sceneFrameStore).
    const clickPosition = new THREE.Vector3(...sceneToModel(intersect.point.toArray()));
    useObjectInfoStore.getState().setClickCoordinate(clickPosition);

    if (!mesh.is_design && mesh.ada_ext_data != null) {
        getViewerRuntime().simulationData.current = (mesh.ada_ext_data as SimulationDataExtensionMetadata);
    }

    // GPU-pick path supplies the rangeId directly so we skip the
    // faceIndex → rangeId worker round-trip entirely; the raycast
    // fallback still uses it.
    let rangeId: string;
    // The mesh-name key the metadata cache actually uses — mesh.name usually, but the native GLB path
    // keys by node<node_id>, so the draw-range lookup falls back to it. Track which one resolved so
    // face-level picking below queries the SAME key (its earlier bug was using mesh.name unconditionally).
    let resolvedMeshName = mesh.name;
    if (prefilledRangeId !== undefined) {
        rangeId = prefilledRangeId;
    } else {
        // ← await the worker lookup
        let drawRange = await queryMeshDrawRange(mesh.unique_key, resolvedMeshName, faceIndex);
        if (!drawRange) {
            if (mesh.userData?.node_id != null) {
                resolvedMeshName = `node${mesh.userData?.node_id}`;
                drawRange = await queryMeshDrawRange(mesh.unique_key, resolvedMeshName, faceIndex);
            }
            if (!drawRange) {
                console.warn("selected mesh has no draw range");
                return;
            }
        }
        [rangeId] = drawRange;
    }

    // A plugin holding the scene's clicks (`ctx.scene.pickObjects`) is handed this one first: a
    // click it takes selects nothing, highlights nothing and is no undo step.
    if (scenePicksHeld()) {
        const taken = offerScenePick({
            model: mesh.unique_key,
            id: rangeId,
            name: (await queryNameFromRangeId(mesh.unique_key, rangeId)) ?? null,
            sourceName: sourceOfModel(mesh.unique_key) ?? null,
            point: [clickPosition.x, clickPosition.y, clickPosition.z],
            additive: shiftKey,
        });
        if (taken) return;
    }

    const facePicking = useOptionsStore.getState().faceLevelPicking;

    // Face-level picking (opt-in): resolve the clicked triangle to its source face region (STEP/IFC
    // #id) and highlight just that face in the selection colour. Try both mesh-name keys (mesh.name /
    // node<node_id>) since the GPU-pick path supplies a prefilled rangeId and skips the draw-range
    // lookup that would otherwise resolve the key. faceIndex comes from the refined single-mesh raycast.
    if (facePicking && prefilledFace) {
        // GPU face picking already resolved the face — no worker query, no raycast.
        useObjectInfoStore.getState().setClickedFace({faceId: prefilledFace.faceId, seq: prefilledFace.seq});
        setFaceHighlight(mesh, prefilledFace.start, prefilledFace.length);
    } else if (facePicking && typeof intersect.faceIndex === "number") {
        let fi = await queryFaceInfo(mesh.unique_key, mesh.name, intersect.faceIndex);
        if (!fi && mesh.userData?.node_id != null) {
            fi = await queryFaceInfo(mesh.unique_key, `node${mesh.userData?.node_id}`, intersect.faceIndex);
        }
        useObjectInfoStore.getState().setClickedFace(fi ? {faceId: fi.faceId, seq: fi.seq} : null);
        if (fi) setFaceHighlight(mesh, fi.start, fi.length);
        else clearFaceHighlight();
    } else {
        useObjectInfoStore.getState().setClickedFace(null);
        clearFaceHighlight();
    }

    // Faces mode highlights ONLY the clicked face (the rest of the solid keeps its normal colour), so
    // skip the whole-object selection overlay and drop any lingering one. The Properties panel still
    // populates — it's gated on the object name set below, not on the selection store.
    if (!facePicking) {
        await perform_selection(mesh, shiftKey, rangeId);
    } else {
        useSelectedObjectStore.getState().clearSelectedObjects();
    }

    // Show the pick in the open tree (Scene or Sources) -- only in Solid mode, Faces mode doesn't
    // select the whole object. Before the name lookup below: an element with no name still has a
    // row, and returning early used to leave the tree on the previous pick.
    if (!facePicking) revealPickInTrees(mesh.unique_key, rangeId);

    // update object info
    const last_selected_name = await queryNameFromRangeId(mesh.unique_key, rangeId);
    if (!last_selected_name) {
        console.warn("selected mesh has no name");
        return;
    }
    useObjectInfoStore.getState().setName(last_selected_name);

    // Fire-and-forget the metadata request so the Properties panel
    // populates without blocking the rest of the click handler. The
    // file the clicked model was loaded from scopes the backend's lookup
    // so overlay loads don't collide on name, and is what links the object
    // to the models derived from the same design; ``loadedSourceName`` (the
    // most recently activated source) stands in for a model the tree
    // does not list.
    const activeFile = sourceOfModel(mesh.unique_key) ?? useModelState.getState().loadedSourceName;
    useObjectInfoStore.getState().setFileName(activeFile);
    useObjectInfoStore.getState().setJsonData(null);
    void query_ws_server_mesh_info(last_selected_name, faceIndex, activeFile);
}
