// The selection outline on the three.js viewport (viewport/api/selectionOutlineCore.ts has how it is
// drawn): passes on the viewer's own WebGLRenderer, after the scene, over whatever target the scene
// was drawn into -- the canvas, a screenshot's render target.
//
// The mask is drawn by one mesh per batched mesh holding a selection. Each shares its batched mesh's
// index, attributes and morph attributes (no copy), and holds groups of its own that cover only the
// selected, shown draw ranges. It is drawn with the batched mesh's placement, its morph influences and
// the section planes.

import * as THREE from "three";
import {CustomBatchedMesh} from "@/utils/mesh_select/CustomBatchedMesh";
import {sharedOverlayGeometry} from "@/utils/mesh_select/customBatchedMesh/selectionOverlay";
import {objectShown} from "@/utils/mesh_select/rangeVisibility";
import {sectionClippingPlanes} from "@/utils/scene/section_clipping";
import {useSelectedObjectStore} from "@/state/useSelectedObjectStore";
import {useAppearanceStore} from "@/state/appearanceStore";
import {requestRender} from "@/state/perfStore";
import {
    FULLSCREEN_TRIANGLE,
    FULLSCREEN_VERTEX,
    type IndexRun,
    maskRuns,
    outlineReach,
    outlineWidthPx,
    RING_FRAGMENT,
    ROW_DISTANCE_FRAGMENT,
    sameKey,
} from "@/viewport/api/selectionOutlineCore";

/** A batched mesh with something to outline, and the index runs that draw it. */
export interface OutlineSource {
    mesh: CustomBatchedMesh;
    runs: IndexRun[];
}

/** The batched meshes the selection is held in: each selected key that is one, and those under each
 *  key that is a group. Each once. */
export function selectedBatchedMeshes(keys: Iterable<THREE.Object3D>): CustomBatchedMesh[] {
    const out = new Set<CustomBatchedMesh>();
    for (const key of keys) {
        if (key instanceof CustomBatchedMesh) out.add(key);
        else if (!(key as THREE.Points).isPoints) key.traverse((o) => {
            if (o instanceof CustomBatchedMesh) out.add(o);
        });
    }
    return [...out];
}

/** Runs of a mesh, kept until its groups change (`groupsVersion`). */
const runCache = new WeakMap<CustomBatchedMesh, {version: number; runs: IndexRun[]}>();

function runsOf(mesh: CustomBatchedMesh): IndexRun[] {
    const cached = runCache.get(mesh);
    if (cached && cached.version === mesh.groupsVersion) return cached.runs;
    const selected = mesh.getSelectedRanges();
    let runs: IndexRun[] = [];
    if (selected.size > 0) {
        const segs = mesh.getSortedSegments();
        runs = maskRuns(segs.ids, segs.starts, segs.counts, selected, mesh.getHiddenRanges());
    }
    runCache.set(mesh, {version: mesh.groupsVersion, runs});
    return runs;
}

/** Whether `obj` hangs in `scene`. */
function inScene(obj: THREE.Object3D, scene: THREE.Object3D): boolean {
    for (let cur: THREE.Object3D | null = obj; cur; cur = cur.parent) if (cur === scene) return true;
    return false;
}

/**
 * What goes into the mask: each of `meshes` that is in `scene`, shown (it and every parent visible),
 * on a layer `camera` sees and has selected ranges that are not hidden, with those ranges as index
 * runs. Empty: nothing to outline, and no pass is drawn.
 */
export function outlineSources(meshes: readonly CustomBatchedMesh[], scene: THREE.Object3D, camera: THREE.Camera): OutlineSource[] {
    const out: OutlineSource[] = [];
    for (const mesh of meshes) {
        if (!mesh.geometry?.index || !inScene(mesh, scene) || !objectShown(mesh) || !camera.layers.test(mesh.layers)) continue;
        const runs = runsOf(mesh);
        if (runs.length) out.push({mesh, runs});
    }
    return out;
}

/** The sources of the selection held in the selection store. */
export function currentOutlineSources(scene: THREE.Object3D, camera: THREE.Camera): OutlineSource[] {
    const {selectedObjects} = useSelectedObjectStore.getState();
    if (selectedObjects.size === 0) return [];
    return outlineSources(selectedBatchedMeshes(selectedObjects.keys()), scene, camera);
}

interface MaskMesh {
    mesh: THREE.Mesh;
    /** The batched mesh's geometry it was made from, and the groups version its groups are from. */
    from: THREE.BufferGeometry;
    version: number;
}

/** The passes and what they keep between frames. One per renderer. */
export class SelectionOutlinePass {
    private maskTarget: THREE.WebGLRenderTarget | null = null;
    private rowsTarget: THREE.WebGLRenderTarget | null = null;
    private readonly maskScene = new THREE.Scene();
    private readonly maskMaterial = new THREE.MeshBasicMaterial({
        color: 0xffffff,
        side: THREE.DoubleSide,
        depthTest: false,
        depthWrite: false,
    });
    private readonly maskMeshes = new Map<CustomBatchedMesh, MaskMesh>();
    private readonly quadScene = new THREE.Scene();
    private readonly quadCamera = new THREE.OrthographicCamera(-1, 1, 1, -1, 0, 1);
    private readonly quad: THREE.Mesh;
    private readonly rowsMaterial: THREE.RawShaderMaterial;
    private readonly ringMaterial: THREE.RawShaderMaterial;
    /** What the mask (and the row distances) were last drawn for; null: draw them. */
    private key: number[] | null = null;
    /** How many mask redraws so far (for tests and the frame profile). */
    maskDraws = 0;

    constructor() {
        const geometry = new THREE.BufferGeometry();
        geometry.setAttribute("position", new THREE.BufferAttribute(FULLSCREEN_TRIANGLE, 2));
        this.rowsMaterial = new THREE.RawShaderMaterial({
            glslVersion: THREE.GLSL3,
            vertexShader: FULLSCREEN_VERTEX,
            fragmentShader: ROW_DISTANCE_FRAGMENT,
            uniforms: {uMask: {value: null}, uReach: {value: 1}},
            depthTest: false,
            depthWrite: false,
        });
        this.ringMaterial = new THREE.RawShaderMaterial({
            glslVersion: THREE.GLSL3,
            vertexShader: FULLSCREEN_VERTEX,
            fragmentShader: RING_FRAGMENT,
            uniforms: {
                uRows: {value: null},
                uReach: {value: 1},
                uWidth: {value: 2},
                uColor: {value: new THREE.Vector3(1, 1, 1)},
            },
            depthTest: false,
            depthWrite: false,
            transparent: true,
            blending: THREE.NormalBlending,
        });
        this.quad = new THREE.Mesh(geometry, this.rowsMaterial);
        this.quad.frustumCulled = false;
        this.quadScene.add(this.quad);
        this.maskScene.matrixWorldAutoUpdate = false; // placed from the batched meshes by hand
    }

    /**
     * Draw the outline of the current selection over what `renderer` just drew of `scene` into its
     * current target. `pxPerCss`: drawing-buffer pixels per CSS pixel of the view (the outline is
     * OUTLINE_CSS_PX of those wide); the renderer's pixel ratio by default. `force` redraws the mask
     * even when nothing it is keyed on changed (geometry moving under an animation). Returns whether
     * anything was drawn: nothing is while nothing shown is selected.
     */
    draw(renderer: THREE.WebGLRenderer, scene: THREE.Object3D, camera: THREE.Camera, pxPerCss = renderer.getPixelRatio(), force = false): boolean {
        const sources = currentOutlineSources(scene, camera);
        if (sources.length === 0) {
            this.release();
            return false;
        }
        const target = renderer.getRenderTarget();
        const size = target ? new THREE.Vector2(target.width, target.height) : renderer.getDrawingBufferSize(new THREE.Vector2());
        const width = Math.max(1, Math.floor(size.x));
        const height = Math.max(1, Math.floor(size.y));
        this.ensureTargets(width, height);

        const widthPx = outlineWidthPx(pxPerCss);
        const reach = outlineReach(widthPx);
        const key = this.keyFor(sources, camera, width, height, reach);

        const autoClear = renderer.autoClear;
        const autoReset = renderer.info.autoReset;
        const clearColor = renderer.getClearColor(new THREE.Color());
        const clearAlpha = renderer.getClearAlpha();
        renderer.info.autoReset = false; // the frame's counts stay the scene's
        try {
            if (force || !sameKey(this.key, key)) {
                this.syncMaskMeshes(sources);
                renderer.autoClear = true;
                renderer.setClearColor(0x000000, 0);
                renderer.setRenderTarget(this.maskTarget);
                renderer.render(this.maskScene, camera);

                this.rowsMaterial.uniforms.uMask.value = this.maskTarget!.texture;
                this.rowsMaterial.uniforms.uReach.value = reach;
                this.quad.material = this.rowsMaterial;
                renderer.setRenderTarget(this.rowsTarget);
                renderer.render(this.quadScene, this.quadCamera);
                this.key = key;
                this.maskDraws++;
            }
            this.ringMaterial.uniforms.uRows.value = this.rowsTarget!.texture;
            this.ringMaterial.uniforms.uReach.value = reach;
            this.ringMaterial.uniforms.uWidth.value = widthPx;
            setRingColor(this.ringMaterial.uniforms.uColor.value, target);
            this.quad.material = this.ringMaterial;
            renderer.autoClear = false;
            renderer.setRenderTarget(target);
            renderer.render(this.quadScene, this.quadCamera);
        } finally {
            renderer.setRenderTarget(target);
            renderer.autoClear = autoClear;
            renderer.setClearColor(clearColor, clearAlpha);
            renderer.info.autoReset = autoReset;
        }
        return true;
    }

    /** What the mask depends on, as numbers: the size and the outline's reach, the camera, the section
     *  planes, and per source its identity, groups, placement and morph influences. */
    private keyFor(sources: readonly OutlineSource[], camera: THREE.Camera, width: number, height: number, reach: number): number[] {
        camera.updateMatrixWorld();
        const key: number[] = [width, height, reach];
        key.push(...camera.matrixWorldInverse.elements, ...camera.projectionMatrix.elements);
        const planes = sectionClippingPlanes();
        key.push(planes?.length ?? 0);
        if (planes) for (const p of planes) key.push(p.normal.x, p.normal.y, p.normal.z, p.constant);
        for (const {mesh} of sources) {
            mesh.updateWorldMatrix(true, false);
            key.push(mesh.id, mesh.groupsVersion, mesh.geometry.id, ...mesh.matrixWorld.elements);
            const influences = mesh.morphTargetInfluences;
            if (influences) key.push(influences.length, ...influences);
        }
        return key;
    }

    /** One mask mesh per source, its groups the source's runs; those of meshes no longer outlined go. */
    private syncMaskMeshes(sources: readonly OutlineSource[]): void {
        const planes = sectionClippingPlanes();
        const before = this.maskMaterial.clippingPlanes?.length ?? 0;
        this.maskMaterial.clippingPlanes = planes;
        if ((planes?.length ?? 0) !== before) this.maskMaterial.needsUpdate = true;

        const keep = new Set<CustomBatchedMesh>();
        for (const {mesh, runs} of sources) {
            keep.add(mesh);
            let entry = this.maskMeshes.get(mesh);
            if (entry && entry.from !== mesh.geometry) {
                this.dropMaskMesh(mesh);
                entry = undefined;
            }
            if (!entry) {
                const geometry = sharedOverlayGeometry(mesh.geometry);
                geometry.boundingSphere = mesh.geometry.boundingSphere;
                geometry.boundingBox = mesh.geometry.boundingBox;
                const maskMesh = new THREE.Mesh(geometry, [this.maskMaterial]);
                maskMesh.matrixAutoUpdate = false;
                this.maskScene.add(maskMesh);
                entry = {mesh: maskMesh, from: mesh.geometry, version: -1};
                this.maskMeshes.set(mesh, entry);
            }
            const maskMesh = entry.mesh;
            if (entry.version !== mesh.groupsVersion) {
                const geometry = maskMesh.geometry;
                geometry.clearGroups();
                for (const run of runs) geometry.addGroup(run.start, run.count, 0);
                entry.version = mesh.groupsVersion;
            }
            maskMesh.matrixWorld.copy(mesh.matrixWorld);
            maskMesh.layers.mask = mesh.layers.mask;
            maskMesh.frustumCulled = mesh.frustumCulled;
            maskMesh.morphTargetInfluences = mesh.morphTargetInfluences;
            maskMesh.morphTargetDictionary = mesh.morphTargetDictionary;
        }
        for (const mesh of [...this.maskMeshes.keys()]) if (!keep.has(mesh)) this.dropMaskMesh(mesh);
    }

    private dropMaskMesh(mesh: CustomBatchedMesh): void {
        const entry = this.maskMeshes.get(mesh);
        if (!entry) return;
        this.maskScene.remove(entry.mesh);
        // The geometry holds the batched mesh's own buffers: it is disposed with them detached, so
        // three.js drops what it keeps for this geometry (its vertex-array states) and not the buffers.
        const geometry = entry.mesh.geometry;
        geometry.attributes = {};
        geometry.index = null;
        geometry.morphAttributes = {} as THREE.BufferGeometry["morphAttributes"];
        geometry.dispose();
        this.maskMeshes.delete(mesh);
    }

    private ensureTargets(width: number, height: number): void {
        if (this.maskTarget && this.maskTarget.width === width && this.maskTarget.height === height) return;
        this.disposeTargets();
        const options = {
            format: THREE.RedFormat,
            type: THREE.UnsignedByteType,
            depthBuffer: false,
            stencilBuffer: false,
            minFilter: THREE.NearestFilter,
            magFilter: THREE.NearestFilter,
            generateMipmaps: false,
        };
        this.maskTarget = new THREE.WebGLRenderTarget(width, height, options);
        this.rowsTarget = new THREE.WebGLRenderTarget(width, height, options);
        this.key = null;
    }

    private disposeTargets(): void {
        this.maskTarget?.dispose();
        this.rowsTarget?.dispose();
        this.maskTarget = null;
        this.rowsTarget = null;
        this.key = null;
    }

    /** Nothing selected: let go of the targets and the mask meshes. */
    release(): void {
        if (!this.maskTarget && this.maskMeshes.size === 0) return;
        for (const mesh of [...this.maskMeshes.keys()]) this.dropMaskMesh(mesh);
        this.disposeTargets();
    }

    dispose(): void {
        this.release();
        this.maskMaterial.dispose();
        this.rowsMaterial.dispose();
        this.ringMaterial.dispose();
        this.quad.geometry.dispose();
    }
}

const ringColor = new THREE.Color();

/** The outline colour setting into `out`, as the ring's raw shader must write it into `target`: an
 *  sRGB render target (a screenshot's) encodes on write and takes linear values; the canvas takes the
 *  sRGB values as they are. */
function setRingColor(out: THREE.Vector3, target: THREE.WebGLRenderTarget | null): void {
    ringColor.set(useAppearanceStore.getState().selectionOutlineColor); // held linear
    const encodes = !!target && target.texture.colorSpace === THREE.SRGBColorSpace;
    if (!encodes) ringColor.convertLinearToSRGB();
    out.set(ringColor.r, ringColor.g, ringColor.b);
}

// A new outline colour shows at once: the ring reads it at every draw, so one frame is enough.
useAppearanceStore.subscribe((s, prev) => {
    if (s.selectionOutlineColor !== prev.selectionOutlineColor) requestRender();
});

const passes = new WeakMap<THREE.WebGLRenderer, SelectionOutlinePass>();

/** The outline pass of `renderer`, made on first use. */
export function selectionOutlineOf(renderer: THREE.WebGLRenderer): SelectionOutlinePass {
    let pass = passes.get(renderer);
    if (!pass) {
        pass = new SelectionOutlinePass();
        passes.set(renderer, pass);
    }
    return pass;
}

/** `renderer` is going away: let go of its outline pass, which holds meshes of the model. */
export function dropSelectionOutline(renderer: THREE.WebGLRenderer): void {
    passes.get(renderer)?.dispose();
    passes.delete(renderer);
}

/** Draw the selection outline over what `renderer` just drew (see `SelectionOutlinePass.draw`). */
export function drawSelectionOutline(
    renderer: THREE.WebGLRenderer,
    scene: THREE.Object3D,
    camera: THREE.Camera,
    pxPerCss?: number,
    force = false,
): boolean {
    return selectionOutlineOf(renderer).draw(renderer, scene, camera, pxPerCss, force);
}
