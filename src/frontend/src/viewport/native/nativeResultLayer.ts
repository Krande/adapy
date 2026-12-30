// The result layer (viewport/api/resultLayer.ts) over the adacpp WebGPU renderer: one geometry with
// per-vertex colours and a morph (the displacement), one instance whose morph influence is the
// deformation scale, without a three.js object behind them. No three.js in this module.
import type {OutlinedLayer} from "@/viewport/native/movingOutline";
import type {ResultMeshData, ResultMeshLayer, ResultOverlayLook} from "@/viewport/api/resultLayer";
import {useAppearanceStore} from "@/state/appearanceStore";
import {resultExposure} from "@/utils/scene/fea/resultShading";
import {InstanceFlag, Topology, type AdacppModule, type WebRendererApi} from "@/viewport/adacpp/types";

const WHITE = 0xffffffff;
const IDENTITY = [1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1];
const TOPOLOGY = {triangles: Topology.Triangles, lines: Topology.Lines, points: Topology.Points} as const;

/**
 * The renderer's flags for an annotation that writes no depth (three.js' `depthWrite: false`). The
 * renderer leaves the depth alone only for what it blends, so such an annotation is blended whatever
 * its opacity (at full opacity that is its colour as it is). Lines and points that three.js draws
 * before everything else (a negative render order, as the builder's grid has) are drawn first here
 * too, under the faces and the lines that lie on them, which then win over them as on three.js.
 */
export function noDepthWriteFlags(overlay: ResultOverlayLook, triangles: boolean): number {
    if (overlay.depthWrite !== false || overlay.onTop) return 0;
    return InstanceFlag.Transparent | (!triangles && (overlay.renderOrder ?? 0) < 0 ? InstanceFlag.Underlay : 0);
}

export class NativeResultLayer implements ResultMeshLayer, OutlinedLayer {
    readonly vertexCount: number;
    /** The mesh as it was given, not copied: what the outline of its selected objects is made of. Empty for a
     *  mesh without objects, whose arrays are not kept. */
    readonly positions: Float32Array;
    readonly indices: Uint32Array | null;
    poseVersion = 0;
    private geometry: number;
    private instance: number;
    private alive = true;
    // Kept on the module heap for the layer's life, so a step or a frame allocates nothing: packed
    // RGBA8 per vertex and xyz displacement are allocated lazily on first setColors/setDisplacement
    // (overlays that never paint per-vertex colours or morph stay at zero heap/GPU cost).
    private colorsPtr = 0;
    private morphPtr = 0;
    private readonly matrixPtr: number;
    private readonly color: readonly [number, number, number];
    /** A plain colour given in place of the layer's own (setColor). */
    private plain: readonly [number, number, number] | null = null;
    private readonly baseFlags: number;
    /** A lit annotation's material; null draws an annotation unlit. */
    private readonly lit: {metalness: number; roughness: number} | null;
    /** Lit faces of a result (not an annotation, not lines or points): what a field paints. */
    private readonly faces: boolean;
    /** Lines' width and points' diameter in the drawing buffer's pixels, and the layer's opacity. */
    private readonly size: number;
    private opacity: number;
    /** Dashed lines: the dash and gap lengths; 0 draws them solid. */
    private dash = 0;
    private gap = 0;
    private painted = false;
    private colorsVisible = true;
    private visible = true;
    influence = 0;
    private order: number;

    constructor(
        private readonly module: AdacppModule,
        private readonly renderer: WebRendererApi,
        data: ResultMeshData,
        /** The picture is out of date: the scene draws a frame. */
        private readonly changed: () => void,
        /** CSS pixels to the drawing buffer's. */
        pixelRatio = 1,
        /** The index list cut into segments (start and count, two numbers each, covering it in
         *  order): each is picked, hidden and coloured on its own. */
        segments: Uint32Array | null = null,
    ) {
        const M = module;
        const n = data.positions.length / 3;
        this.vertexCount = n;
        this.positions = data.objects ? data.positions : new Float32Array(0);
        this.indices = data.objects ? data.indices : null;
        const triangles = data.topology === "triangles";
        this.color = data.color ?? (triangles ? [1, 1, 1] : [0, 0, 0]);
        // Faces: both sides (a shell has no inside), cut by the section planes, and just behind
        // coplanar lines so element edges draw cleanly on them. Lines and points are unlit overlays
        // that a click passes through.
        this.opacity = Math.max(0, Math.min(1, data.opacity ?? 1));
        this.size = Math.max(1, (data.sizePx ?? 1) * pixelRatio);
        const overlay = data.overlay;
        this.faces = triangles && !overlay;
        // A lit annotation (a three.js MeshStandardMaterial mirrored) is shaded with the model's lights.
        this.lit = triangles && overlay?.lit ? overlay.lit : null;
        if (overlay) {
            // An annotation: unlit unless asked, a click passes through it, and it wins over the faces it lies on.
            this.baseFlags = InstanceFlag.MorphRelative | (this.lit ? 0 : InstanceFlag.Unlit) | InstanceFlag.NoPick |
                // One-sided: the renderer draws both sides of a transparent instance unless told so.
                (triangles ? (overlay.frontOnly ? InstanceFlag.CullBack : InstanceFlag.DoubleSided) : 0) |
                (overlay.onTop ? InstanceFlag.OnTop : InstanceFlag.DepthOffset) |
                (overlay.clipped === false ? 0 : InstanceFlag.Clipped) |
                (this.opacity < 1 ? InstanceFlag.Transparent : 0) |
                noDepthWriteFlags(overlay, triangles);
            this.dash = overlay.dashed?.dash ?? 0;
            this.gap = overlay.dashed?.gap ?? 0;
        } else {
            this.baseFlags = InstanceFlag.MorphRelative | InstanceFlag.Clipped |
                (triangles ? InstanceFlag.DoubleSided | InstanceFlag.DepthBack : InstanceFlag.Unlit | InstanceFlag.NoPick) |
                (this.opacity < 1 ? InstanceFlag.Transparent : 0);
        }

        this.matrixPtr = M._malloc(64);
        M.HEAPF32.set(data.matrix ?? IDENTITY, this.matrixPtr >>> 2);

        const positionsPtr = M._malloc(Math.max(1, n) * 12);
        const indexCount = data.indices?.length ?? 0;
        const indicesPtr = indexCount ? M._malloc(indexCount * 4) : 0;
        // The parts of the index list that are picked and given a state one at a time.
        const segmentCount = segments ? segments.length / 2 : 0;
        const segmentsPtr = segmentCount ? M._malloc(segments!.byteLength) : 0;
        const distances = this.dash > 0 ? data.overlay!.dashed!.distances : null;
        const distancesPtr = distances ? M._malloc(Math.max(1, n) * 4) : 0;
        const normals = this.lit && overlay?.normals && overlay.normals.length >= n * 3 ? overlay.normals : null;
        const normalsPtr = normals ? M._malloc(Math.max(1, n) * 12) : 0;
        try {
            if (normalsPtr) M.HEAPF32.set(normals!.subarray(0, n * 3), normalsPtr >>> 2);
            if (distancesPtr) M.HEAPF32.set(distances!.length === n ? distances! : distances!.subarray(0, n), distancesPtr >>> 2);
            M.HEAPF32.set(data.positions, positionsPtr >>> 2);
            if (indicesPtr) M.HEAPU32.set(data.indices!, indicesPtr >>> 2);
            if (segmentsPtr) M.HEAPU32.set(segments!, segmentsPtr >>> 2);
            // No normals: the renderer shades each face by its own, which follows the deformed shape.
            // No colours or morph yet: allocated lazily on first setColors / setDisplacement.
            this.geometry = renderer.addGeometry(
                TOPOLOGY[data.topology], positionsPtr, n, normalsPtr, 0, 0, indicesPtr, indexCount,
                segmentsPtr, segmentCount, distancesPtr,
            );
        } finally {
            if (distancesPtr) M._free(distancesPtr);
            if (normalsPtr) M._free(normalsPtr);
            M._free(positionsPtr);
            if (indicesPtr) M._free(indicesPtr);
            if (segmentsPtr) M._free(segmentsPtr);
        }
        this.instance = renderer.addInstance(this.geometry);
        this.push();
        // Sorted among the see-through and on-top annotations as three.js sorts them (a module without
        // it draws them in the order they were made).
        this.order = overlay?.renderOrder ?? 0;
        if (this.order) renderer.setInstanceRenderOrder?.(this.instance, this.order);
        if (triangles && overlay?.depthReach) renderer.setInstanceDepthReach?.(this.instance, overlay.depthReach);
    }

    /** The instance's state: its matrix, colour, flags and the morph influence. */
    private push(): void {
        if (!this.alive) return;
        let flags = this.baseFlags;
        if (this.opacity < 1) flags |= InstanceFlag.Transparent;
        const painted = this.painted && this.colorsVisible;
        if (painted) flags |= InstanceFlag.VertexColors;
        // A painted result is drawn flat unless the user asked for shaded results: lighting darkens
        // a colour by how its face is turned, and a colour read against a legend must not depend
        // on that. Unpainted, the faces are lit like any model.
        const resultFaces = painted && this.faces;
        const shaded = resultFaces && useAppearanceStore.getState().shadeResults;
        if (resultFaces && !shaded) flags |= InstanceFlag.Unlit;
        if (!this.visible) flags |= InstanceFlag.Hidden;
        // Painted colours are drawn times the layer's own colour, so a given one waits for them to go.
        let [r, g, b] = this.plain && !painted ? this.plain : this.color;
        // A shaded result is its colours darkened by the diffuse light and nothing else, as the
        // three.js viewport draws it (utils/scene/fea/resultShading.ts): no highlight, which greys a
        // saturated colour, and the lights scaled so a face square to the headlight is at most its
        // legend colour, never a clipped, paler one. The renderer lights a colour by
        // (ambient + headlight N.L) / PI; the instance's colour is that scale.
        if (shaded) {
            const k = resultExposure();
            r *= k;
            g *= k;
            b *= k;
        }
        // Lit faces are a matte surface with the faint highlight three.js' standard material gives
        // one (metalness 0, roughness 1): what the three.js viewport draws an unpainted result's faces
        // with. A lit annotation has the material it was given.
        const lit = this.lit;
        this.renderer.setInstance(
            this.instance, this.matrixPtr, r, g, b, this.opacity, flags, this.influence,
            lit ? lit.metalness : 0, lit ? lit.roughness : 1, !shaded && (this.faces || !!lit), this.size, this.dash, this.gap,
        );
        this.changed();
    }

    /** How results are drawn has changed (state/appearanceStore.ts): the instance's state again. */
    refreshLook(): void {
        if (this.faces && this.painted) this.push();
    }

    setColors(rgb: Float32Array): void {
        if (!this.alive) return;
        if (!this.colorsPtr) {
            this.colorsPtr = this.module._malloc(Math.max(1, this.vertexCount) * 4);
            this.module.HEAPU32.fill(WHITE, this.colorsPtr >>> 2, (this.colorsPtr >>> 2) + this.vertexCount);
        }
        // Packed straight into the heap (linear RGBA8, as the renderer stores vertex colours). The
        // view is taken now: the heap may have grown since the layer was made.
        const out = this.module.HEAPU32;
        const at = this.colorsPtr >>> 2;
        const n = Math.min(this.vertexCount, Math.floor(rgb.length / 3));
        for (let v = 0, s = 0; v < n; v++, s += 3) {
            // Colour maps write channels in 0..1; `+ 0.5 | 0` rounds, and a stray value is clamped.
            const r = rgb[s] * 255 + 0.5, g = rgb[s + 1] * 255 + 0.5, b = rgb[s + 2] * 255 + 0.5;
            out[at + v] =
                ((r < 0 ? 0 : r > 255 ? 255 : r | 0) | ((g < 0 ? 0 : g > 255 ? 255 : g | 0) << 8) |
                    ((b < 0 ? 0 : b > 255 ? 255 : b | 0) << 16) | 0xff000000) >>> 0;
        }
        this.renderer.updateColors(this.geometry, this.colorsPtr, this.vertexCount);
        if (!this.painted) {
            this.painted = true;
            this.push();
        } else {
            this.changed();
        }
    }

    setDisplacement(xyz: Float32Array): void {
        if (!this.alive) return;
        const n = this.vertexCount * 3;
        if (!this.morphPtr) {
            this.morphPtr = this.module._malloc(Math.max(1, this.vertexCount) * 12);
            if (xyz.length < n) this.module.HEAPF32.fill(0, this.morphPtr >>> 2, (this.morphPtr >>> 2) + n);
        }
        this.module.HEAPF32.set(xyz.length === n ? xyz : xyz.subarray(0, n), this.morphPtr >>> 2);
        this.renderer.updateMorph(this.geometry, this.morphPtr, this.vertexCount);
        this.poseVersion++;
        this.changed();
    }

    /** Where the mesh stands in the world from now on: a column-major 4x4, null for the identity. */
    setMatrix(matrix: ArrayLike<number> | null): void {
        if (!this.alive) return;
        this.module.HEAPF32.set(matrix ?? IDENTITY, this.matrixPtr >>> 2);
        this.push();
    }

    setInfluence(influence: number): void {
        if (!Number.isFinite(influence) || influence === this.influence) return;
        this.influence = influence;
        this.poseVersion++;
        this.push();
    }

    setColorsVisible(visible: boolean): void {
        if (visible === this.colorsVisible) return;
        this.colorsVisible = visible;
        this.push();
    }

    setColor(rgb: readonly [number, number, number] | null): void {
        const now = this.plain;
        if (rgb === now || (rgb && now && rgb[0] === now[0] && rgb[1] === now[1] && rgb[2] === now[2])) return;
        this.plain = rgb ? [rgb[0], rgb[1], rgb[2]] : null;
        this.push();
    }

    setOpacity(opacity: number): void {
        const clamped = Math.max(0, Math.min(1, opacity));
        if (clamped === this.opacity) return;
        this.opacity = clamped;
        this.push();
    }

    setVisible(visible: boolean): void {
        if (visible === this.visible) return;
        this.visible = visible;
        this.poseVersion++;
        this.push();
    }

    /** Where the layer comes among the see-through and on-top annotations from now on (`renderOrder`). */
    setRenderOrder(order: number): void {
        if (!this.alive || order === this.order) return;
        this.order = order;
        this.renderer.setInstanceRenderOrder?.(this.instance, order);
        this.changed();
    }

    get shown(): boolean {
        return this.alive && this.visible;
    }

    displacement(): Float32Array | null {
        return this.morphPtr ? this.module.HEAPF32.subarray(this.morphPtr >>> 2, (this.morphPtr >>> 2) + this.vertexCount * 3) : null;
    }

    /** The renderer's instance of the layer: what a pick names. */
    get instanceId(): number {
        return this.instance;
    }

    /** Called when the layer is taken off the viewport by `remove`. */
    onRemove: (() => void) | null = null;

    remove(): void {
        if (!this.alive) return;
        this.renderer.removeInstance(this.instance);
        this.renderer.removeGeometry(this.geometry);
        this.detach();
        this.onRemove?.();
        this.changed();
    }

    /** The renderer dropped everything it drew (a new model, or it is going away): the layer's
     *  geometry is gone with it, and every later call does nothing. */
    detach(): void {
        if (!this.alive) return;
        this.alive = false;
        if (this.colorsPtr) {
            this.module._free(this.colorsPtr);
            this.colorsPtr = 0;
        }
        if (this.morphPtr) {
            this.module._free(this.morphPtr);
            this.morphPtr = 0;
        }
        this.module._free(this.matrixPtr);
    }
}
