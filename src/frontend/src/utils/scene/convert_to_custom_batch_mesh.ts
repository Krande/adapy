import {ensureIndexed, ensureNormals} from "./ensureIndexed";
import {CustomBatchedMesh} from "../mesh_select/CustomBatchedMesh";
import * as THREE from "three";
import {DesignDataExtension, SimulationDataExtensionMetadata} from "@/extensions/design_and_analysis_extension";
import {usePerfStore} from "@/state/perfStore";
import {gpuMeshPicker} from "../mesh_select/GpuMeshPicker";
import {defaultBlackColor} from "./defaultBlackColor";

// Geometries already handed to a CustomBatchedMesh.
//
// GLTFLoader caches primitives by their accessor key, so several glTF meshes
// referencing the same accessors resolve to ONE shared BufferGeometry.
// CustomBatchedMesh stores per-mesh selection state *on* that geometry (the
// 'color' attribute written by setRangeColors/updateSelectionGroups, plus draw
// groups), so sharing an instance across meshes makes selecting a single mesh
// visibly highlight every other mesh backed by the same geometry.
//
// A GLB whose meshes are merged into per-model buffers uses each geometry
// exactly once and never hits this; one that keeps meshes separate and reuses
// geometry between them does.
//
// WeakSet so a disposed geometry isn't pinned in memory here.
const claimedGeometries = new WeakSet<THREE.BufferGeometry>();

/** Whether `mat` is lit by the vertex normals: lit, and not flat (which takes them from derivatives). */
function readsNormals(mat: THREE.Material): boolean {
    return (mat instanceof THREE.MeshStandardMaterial || mat instanceof THREE.MeshLambertMaterial) && !mat.flatShading;
}

export function convert_to_custom_batch_mesh(original: THREE.Mesh, drawRanges: Map<string, [number, number]>, unique_key: string, is_design: boolean = true, ada_ext_data: SimulationDataExtensionMetadata | DesignDataExtension | null = null) {
    // CustomBatchedMesh holds a single base material; if the source was
    // a multi-material mesh, take the first one. Multi-material support
    // would need a wider refactor (per-group materials).
    const sourceMaterial = Array.isArray(original.material)
        ? original.material[0]
        : original.material;
    defaultBlackColor(sourceMaterial);
    const perf = usePerfStore.getState();
    const isBeamSolid = original.userData?.feaBeamSolids === true;

    // Material substitution: if the perf store asks for Lambert, swap
    // the FEA-baked MeshStandardMaterial for a MeshLambertMaterial.
    // Lambert drops the full PBR fragment shader (metallic/roughness/
    // IBL) which is the dominant cost on Intel iGPUs for ~M-fragment
    // scenes. Copy across only the bits that survive a Standard→Lambert
    // swap (colour, transparency, vertex-colour flag). When the toggle
    // is "standard" we keep the original material untouched.
    const baseMaterial = (() => {
        if (perf.materialMode !== "lambert") return sourceMaterial;
        if (sourceMaterial instanceof THREE.MeshStandardMaterial) {
            const lam = new THREE.MeshLambertMaterial({
                color: sourceMaterial.color.clone(),
                map: sourceMaterial.map ?? null,
                transparent: sourceMaterial.transparent,
                opacity: sourceMaterial.opacity,
                vertexColors: sourceMaterial.vertexColors,
                side: sourceMaterial.side,
            });
            lam.name = sourceMaterial.name;
            return lam;
        }
        return sourceMaterial;
    })();

    // Give this mesh sole ownership of its geometry (see claimedGeometries).
    // clone() carries over attributes, index, groups, morphAttributes and any
    // bounds already computed, so the copy is a drop-in. Only the 2nd+ user of
    // a shared geometry pays for a clone; when every geometry is used once
    // this allocates nothing extra.
    let geometry = original.geometry;
    if (claimedGeometries.has(geometry)) {
        geometry = geometry.clone();
    }
    claimedGeometries.add(geometry);
    ensureIndexed(geometry);
    // adacpp's record and STEP/IFC writers write no NORMAL attribute, and a loaded model needs none:
    // every material of it is flat (normals from derivatives; assignDefaultMaterial.ts). What draws
    // its attributes with a smooth material of its own -- the selection overlay on a mesh drawn by
    // vertex colour, the face highlight -- makes them first (CustomBatchedMesh). Beam solids can be
    // smooth themselves: they get theirs below, once their materials are set.

    const customMesh = new CustomBatchedMesh(
        geometry,
        baseMaterial,
        drawRanges,
        unique_key,
        is_design,
        ada_ext_data
    );

    // Copy over properties from original mesh to customMesh
    customMesh.position.copy(original.position);
    customMesh.rotation.copy(original.rotation);
    customMesh.scale.copy(original.scale);
    customMesh.name = original.name;
    customMesh.userData = original.userData;
    customMesh.castShadow = original.castShadow;
    customMesh.receiveShadow = original.receiveShadow;
    customMesh.visible = original.visible;
    customMesh.frustumCulled = original.frustumCulled;
    customMesh.renderOrder = original.renderOrder;
    customMesh.layers.mask = original.layers.mask;

    // Decide side + shading based on perf-store toggles. Solid beams
    // are watertight extrusions and benefit most from FrontSide-only
    // rendering (halves rasterised fragments). Shells genuinely need
    // DoubleSide because they may be drawn from either side. The
    // smooth-shading toggle only applies to beam solids — keeping
    // shells flat-shaded preserves the existing visual.
    const wantsBackfaceCull = perf.solidsBackfaceCull && isBeamSolid;
    const wantsFlatShading = !(perf.solidsSmoothShading && isBeamSolid);
    const targetSide = wantsBackfaceCull ? THREE.FrontSide : THREE.DoubleSide;

    const applyFlags = (mat: THREE.Material) => {
        if (mat instanceof THREE.MeshStandardMaterial) {
            mat.side = targetSide;
            mat.flatShading = wantsFlatShading;
            mat.needsUpdate = true;
        } else if (mat instanceof THREE.MeshLambertMaterial) {
            // Beam solids are drawn smooth in this mode; anything else flat, as a loaded model's
            // materials all are in the end (assignDefaultMaterial.ts).
            mat.side = targetSide;
            mat.flatShading = !isBeamSolid;
            mat.needsUpdate = true;
        } else {
            console.warn(`Unexpected base material type: ${mat.type}`);
        }
    };

    if (Array.isArray(customMesh.material)) {
        customMesh.material.forEach(applyFlags);
    } else {
        applyFlags(customMesh.material);
    }
    if ([customMesh.material].flat().some(readsNormals)) ensureNormals(geometry);

    // Eager picker registration. The worker build runs off the main
    // thread, so kicking it off here doesn't delay the model showing
    // up — by the time the user makes their first selection, the
    // picker is typically already installed. For FEA streaming meshes
    // that wire morphAttributes after construction, the picker first
    // builds with zero morph slots; once applyWarp adds the morph,
    // ``refreshMorphIfStale`` detects the count change on the next
    // pick and triggers a fresh worker rebuild. That rebuild costs
    // one extra worker round-trip per FEA mesh, but lazy registration
    // would cost the same round-trip on every first-click anyway.
    gpuMeshPicker.registerMesh(customMesh);

    return customMesh;
}
